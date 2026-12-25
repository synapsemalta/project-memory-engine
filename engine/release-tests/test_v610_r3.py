# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Focused R2 audit reproductions and recovery/receipt boundaries on scratch stores."""
import contextlib
import copy
import hashlib
import importlib.util
import json
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from test_v610_r2 import fixture
import benchmark_completed_workflows as measurement

PROFILES = ('local-direct', 'offline-copy')
ROOT = Path(__file__).resolve().parents[1]


def seeded(t, count=1):
    t.worker();t.enable_provider()
    result=t.commit([t.mutation(record_id=f'R3-SOURCE-{i}') for i in range(count)])
    assert result['ok'],result
    return result


def restore_request(t):
    t.commit([t.mutation(record_id='RESTORE-BEFORE')]);t.worker()
    durable=t.memory/'r3-durable.bak';continuity=t.memory/'r3-continuity.bak'
    t.legacy._sqlite_snapshot(str(t.db),str(durable));t.legacy._sqlite_snapshot(t.core.cdb,str(continuity))
    t.commit([t.mutation(record_id='RESTORE-AFTER')])
    return t.req(operation_id=str(uuid.uuid4()),confirmed=True,accept_data_loss=True,
                 durable_backup=str(durable),continuity_backup=str(continuity),reason='Disposable R3 regression',deadline_ms=30000)


class WorkerOutcomeRegressionTests(unittest.TestCase):
    def test_r3_processing_deadline_preserves_commit_and_releases_own_claim(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                seeded(t);hit=[]
                def fault(name,core,details):
                    if name=='job_claimed' and details['job']['kind']=='embedding' and not hit:
                        hit.append(details['job']);core.deadline=time.monotonic()-1
                t.core.fault_hook=fault
                result=t.core.execute('jobs_run',t.req(max_jobs=100,deadline_ms=30000));t.core.fault_hook=None
                self.assertTrue(hit);self.assertFalse(result['ok']);self.assertTrue(result['durable_committed'])
                self.assertEqual(result['commit_state'],'committed');self.assertFalse(result['retry_safe'])
                row=t.rows("SELECT * FROM pm_jobs WHERE kind='embedding'")[0]
                self.assertEqual(row['state'],'retry_wait');self.assertIsNone(row['claim_token'])
                self.assertTrue(any(x['job_id']==row['job_id'] and x['state']=='retry_wait' for x in result['data']['processed']))
                self.assertEqual(len(t.rows("SELECT * FROM tasks WHERE task_id='R3-SOURCE-0'")),1)
                now=t.core.now();t.core.clock=lambda:now+2000
                recovered=t.core.execute('jobs_run',t.req(max_jobs=100,deadline_ms=30000))
                self.assertTrue(recovered['ok']);self.assertEqual(len(t.rows('SELECT * FROM pm_vectors')),1)
                self.assertEqual(t.rows("SELECT state FROM pm_jobs WHERE kind='embedding'")[0]['state'],'succeeded')

    def test_r3_exhausted_cleanup_reports_unresolved_claim_and_expiry_recovery(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                seeded(t);hit=[]
                def fault(name,core,details):
                    if name=='job_claimed' and details['job']['kind']=='embedding' and not hit:
                        hit.append(details['job']);core.deadline=core.worker_cleanup_deadline=time.monotonic()-1
                t.core.fault_hook=fault
                result=t.core.execute('jobs_run',t.req(max_jobs=100,deadline_ms=30000));t.core.fault_hook=None
                self.assertTrue(hit);self.assertFalse(result['ok']);self.assertTrue(result['durable_committed']);self.assertFalse(result['retry_safe'])
                unresolved=result['data']['unresolved_claim'];row=t.rows("SELECT * FROM pm_jobs WHERE kind='embedding'")[0]
                self.assertEqual(unresolved['job_id'],row['job_id']);self.assertEqual(unresolved['claim_generation'],row['claim_generation'])
                self.assertEqual(unresolved['claim_expires_at_ms'],row['claim_expires_at_ms']);self.assertEqual(row['state'],'running')
                now=t.core.now();t.core.clock=lambda:now+121000
                self.assertTrue(t.core.execute('jobs_run',t.req(max_jobs=100,deadline_ms=30000))['ok'])
                self.assertEqual(len(t.rows('SELECT * FROM pm_vectors')),1)

    def test_r3_claim_commit_observer_error_retains_claim_identity_and_commit(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                seeded(t);hit=[]
                def fault(name,core,details):
                    if name=='after_commit' and details['plane']=='durable' and not hit:
                        hit.append(True);raise OSError('post-claim observer failed')
                t.core.fault_hook=fault
                result=t.core.execute('jobs_run',t.req(max_jobs=100));t.core.fault_hook=None
                self.assertTrue(hit);self.assertFalse(result['ok']);self.assertTrue(result['durable_committed'])
                self.assertFalse(result['retry_safe']);self.assertEqual(len(result['data']['processed']),1)
                self.assertEqual(result['data']['processed'][0]['state'],'retry_wait')
                self.assertFalse(t.rows("SELECT * FROM pm_jobs WHERE state='running'"))

    def test_r3_worker_retains_processed_prefix_after_later_deadline(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                seeded(t,2);hit=[]
                def fault(name,core,details):
                    if name=='job_claimed':
                        hit.append(details['job']['job_id'])
                        if len(hit)==2:core.deadline=time.monotonic()-1
                t.core.fault_hook=fault
                result=t.core.execute('jobs_run',t.req(max_jobs=100));t.core.fault_hook=None
                self.assertFalse(result['ok']);self.assertEqual(len(result['data']['processed']),2)
                self.assertEqual(result['data']['processed'][0]['job_id'],hit[0])
                self.assertIn(result['data']['processed'][0]['state'],{'succeeded','obsolete'})
                self.assertEqual(result['data']['processed'][1]['state'],'retry_wait')
                self.assertGreater(result['data']['committed_control_transactions']['durable'],0)

    def test_r3_worker_preserves_both_committed_planes_after_later_deadline(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                seeded(t)
                with t.core.connection(write=True) as conn:
                    conn.pm_authorized=True
                    conn.execute("UPDATE pm_jobs SET created_at_ms=0 WHERE kind='continuity_delivery' AND state='queued'")
                hit=[]
                def fault(name,core,details):
                    if name=='job_claimed' and details['job']['kind']=='embedding' and not hit:
                        hit.append(True);core.deadline=time.monotonic()-1
                t.core.fault_hook=fault
                result=t.core.execute('jobs_run',t.req(max_jobs=100));t.core.fault_hook=None
                self.assertFalse(result['ok']);self.assertTrue(result['durable_committed']);self.assertTrue(result['continuity_committed'])
                self.assertGreater(result['data']['committed_control_transactions']['continuity'],0)
                self.assertEqual(result['data']['processed'][0]['kind'],'continuity_delivery')
                self.assertEqual(result['data']['processed'][0]['state'],'succeeded')

    def test_r3_cleanup_cannot_release_a_newer_worker_claim(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                seeded(t);hit=[];replacement=[]
                def fault(name,core,details):
                    if name=='job_claimed' and details['job']['kind']=='embedding' and not hit:
                        hit.append(details['job']);now=core.now();core.clock=lambda:now+121000
                        other=t.module.Core(t.legacy,str(t.db),direct_io=profile=='local-direct',clock=core.clock)
                        other.request=dict(core.request);other.deadline=time.monotonic()+10
                        replacement.append(other._claim_job('new-owner',[details['job']['job_id']]))
                        core.deadline=time.monotonic()-1
                t.core.fault_hook=fault
                result=t.core.execute('jobs_run',t.req(max_jobs=100,deadline_ms=30000));t.core.fault_hook=None
                row=t.rows("SELECT * FROM pm_jobs WHERE kind='embedding'")[0]
                self.assertEqual(row['claim_token'],replacement[0]['claim_token'])
                self.assertGreater(row['claim_generation'],hit[0]['claim_generation']);self.assertEqual(row['state'],'running')
                self.assertTrue(any(x['state']=='lost_claim' for x in result['data']['processed']))

    def test_r3_unknown_claim_publication_is_not_reported_as_rollback(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                seeded(t);hit=[]
                original=t.legacy.MemoryConnection.commit if profile=='local-direct' else t.legacy._streamed_atomic_copy
                def uncertain(*args,**kwargs):
                    value=original(*args,**kwargs)
                    if not hit:
                        hit.append(True)
                        if profile=='local-direct':args[0].commit_unknown=True
                        raise OSError('commit acknowledgement lost')
                    return value
                owner=t.legacy.MemoryConnection if profile=='local-direct' else t.legacy
                name='commit' if profile=='local-direct' else '_streamed_atomic_copy'
                from compat_publication import publication_patch
                with publication_patch(t.core,owner,name,uncertain):result=t.core.execute('jobs_run',t.req(max_jobs=100))
                self.assertTrue(hit);self.assertFalse(result['ok']);self.assertEqual(result['commit_state'],'unknown')
                self.assertIsNone(result['durable_committed']);self.assertFalse(result['retry_safe']);self.assertIsNone(result['same_request_retry_safe'])
                self.assertIn('unresolved_claim',result['data']);self.assertTrue(t.rows("SELECT * FROM pm_jobs WHERE state='running'"))

    def test_r3_worker_does_not_claim_without_finalization_budget(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                seeded(t);before=t.rows('SELECT * FROM pm_jobs')
                result=t.core.execute('jobs_run',t.req(max_jobs=100,deadline_ms=1))
                t.core.deadline=time.monotonic()+10
                self.assertFalse(result['durable_committed']);self.assertEqual(before,t.rows('SELECT * FROM pm_jobs'))
                self.assertEqual(result['data']['stop_reason'],'deadline_budget')


class WorkerScopeRegressionTests(unittest.TestCase):
    def test_r3_receipt_scoped_drain_and_final_status_preserve_other_work(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                first=seeded(t);second=t.commit([t.mutation(record_id='OTHER-SOURCE')]);self.assertTrue(second['ok'])
                before=t.rows("SELECT * FROM pm_jobs WHERE receipt_id='"+second['receipt_id']+"'")
                result=t.core.execute('jobs_run',t.req(receipt_id=first['receipt_id'],max_jobs=100))
                self.assertTrue(result['ok']);self.assertTrue(result['data']['processed'])
                self.assertTrue(all(x['receipt_id']==first['receipt_id'] for x in result['data']['processed']))
                self.assertEqual(before,t.rows("SELECT * FROM pm_jobs WHERE receipt_id='"+second['receipt_id']+"'"))
                status=t.core.execute('jobs_status',t.req(receipt_id=first['receipt_id'],include_completed=True,limit=100))
                self.assertTrue(status['ok']);self.assertFalse(status['data']['has_more']);self.assertFalse(status['data']['pending'])
                self.assertTrue(all(x['state']=='succeeded' and x['receipt_id']==first['receipt_id'] for x in status['data']['jobs']))
                self.assertEqual({x['record_id'] for x in t.rows('SELECT record_id FROM pm_vectors')},{'R3-SOURCE-0'})

    def test_r3_empty_and_slot_blocked_polls_do_not_publish_control_changes(self):
        for profile in PROFILES:
            for mode in ('empty','slot_blocked'):
                with self.subTest(profile=profile,mode=mode),fixture(profile) as t:
                    receipt=seeded(t,2)
                    if mode=='empty':
                        t.worker();selection={'receipt_id':receipt['receipt_id']}
                    else:
                        ids=[row['job_id'] for row in t.rows("SELECT job_id FROM pm_jobs WHERE kind='embedding' ORDER BY job_id")]
                        t.core._claim_job('busy-owner',[ids[0]]);selection={'job_ids':[ids[1]]}
                    before=t.rows('SELECT * FROM pm_jobs');clock=t.rows("SELECT value FROM meta WHERE key='pm_last_clock_ms'")
                    from compat_publication import copy_publication
                    with mock.patch.object(t.legacy,'_streamed_atomic_copy',side_effect=AssertionError('empty poll published')),copy_publication(t.core,AssertionError('empty poll published')):
                        result=t.core.execute('jobs_run',t.req(max_jobs=100,**selection))
                    self.assertTrue(result['ok'],result);self.assertFalse(result['durable_committed'])
                    self.assertEqual(before,t.rows('SELECT * FROM pm_jobs'));self.assertEqual(clock,t.rows("SELECT value FROM meta WHERE key='pm_last_clock_ms'"))


class RestoreFinalizationRegressionTests(unittest.TestCase):
    def run_restore_boundary(self,profile,mode):
        with fixture(profile) as t:
            request=restore_request(t);armed=[];fired=[];atomic=t.legacy.atomic_write_text
            def fault(name,core,details):
                if name=='restore_durable_receipt_committed':armed.append(True)
                if armed and name==mode and (name=='restore_stage_5' or details.get('plane')=='continuity') and not fired:
                    fired.append(name);raise OSError('R3 restore finalization boundary')
            def publication(path,text,*args,**kwargs):
                if mode=='stage5_journal' and str(path).endswith('restore-v7.json') and json.loads(text)['stage']==5 and not fired:
                    fired.append(mode);raise OSError('R3 journal publication failed')
                return atomic(path,text,*args,**kwargs)
            t.core.fault_hook=fault
            with mock.patch.object(t.legacy,'atomic_write_text',side_effect=publication):result=t.core.execute('restore_project',request)
            t.core.fault_hook=None
            self.assertTrue(fired);self.assertTrue(result['durable_committed']);self.assertFalse(result['retry_safe'])
            stage=json.loads((t.memory/'runtime/restore-v7.json').read_text())['stage']
            self.assertEqual(result['continuity_committed'],mode!='before_commit')
            self.assertEqual(result['data']['paired_restore_complete'],mode=='restore_stage_5')
            self.assertEqual(result['ok'],mode=='restore_stage_5');self.assertEqual(stage,5 if mode=='restore_stage_5' else 4)
            before=t.rows('SELECT task_run_id,context_generation FROM pm_task_state',plane='continuity')
            if mode!='restore_stage_5':self.assertEqual(t.core.execute('prepare_context',t.req(query='blocked'))['error']['code'],'RECOVERY_REQUIRED')
            replay=t.core.execute('restore_project',request);self.assertTrue(replay['ok']);self.assertEqual(replay['receipt_id'],result['receipt_id'])
            self.assertTrue(replay['data']['paired_restore_complete']);self.assertEqual(json.loads((t.memory/'runtime/restore-v7.json').read_text())['stage'],5)
            if mode!='before_commit':self.assertEqual(before,t.rows('SELECT task_run_id,context_generation FROM pm_task_state',plane='continuity'))

    def test_r3_restore_preserves_known_continuity_commit(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):self.run_restore_boundary(profile,'after_commit')

    def test_r3_restore_requires_persisted_final_journal(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):self.run_restore_boundary(profile,'stage5_journal')

    def test_r3_restore_precommit_failure_keeps_continuity_uncommitted(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):self.run_restore_boundary(profile,'before_commit')

    def test_r3_restore_after_persisted_marker_retains_complete_result(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):self.run_restore_boundary(profile,'restore_stage_5')

    def test_r3_unknown_continuity_commit_preserves_durable_receipt_and_replays(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                request=restore_request(t);armed=[];hit=[]
                def fault(name,core,details):
                    if name=='restore_durable_receipt_committed':armed.append(True)
                original=t.legacy.MemoryConnection.commit if profile=='local-direct' else t.legacy._streamed_atomic_copy
                def uncertain(*args,**kwargs):
                    value=original(*args,**kwargs)
                    is_continuity=t.legacy._conn_meta.get(id(args[0]),{}).get('original')==t.core.cdb if profile=='local-direct' else str(args[1])==t.core.cdb
                    if armed and is_continuity and not hit:
                        hit.append(True)
                        if profile=='local-direct':args[0].commit_unknown=True
                        raise OSError('continuity acknowledgement lost')
                    return value
                t.core.fault_hook=fault
                from compat_publication import publication_patch
                with publication_patch(t.core,t.legacy.MemoryConnection if profile=='local-direct' else t.legacy,
                                       'commit' if profile=='local-direct' else '_streamed_atomic_copy',uncertain):
                    result=t.core.execute('restore_project',request)
                t.core.fault_hook=None
                self.assertTrue(hit);self.assertFalse(result['ok']);self.assertTrue(result['durable_committed'])
                self.assertIsNone(result['continuity_committed']);self.assertEqual(result['commit_state'],'unknown');self.assertTrue(result['same_request_retry_safe'])
                before=t.rows('SELECT task_run_id,context_generation FROM pm_task_state',plane='continuity')
                replay=t.core.execute('restore_project',request);self.assertTrue(replay['ok']);self.assertEqual(replay['receipt_id'],result['receipt_id'])
                self.assertEqual(before,t.rows('SELECT task_run_id,context_generation FROM pm_task_state',plane='continuity'))


class CorpusEvidenceRegressionTests(unittest.TestCase):
    def setUp(self):
        spec=importlib.util.spec_from_file_location('r3_verifier',ROOT/'release/verify_v610.py')
        self.verifier=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.verifier)
        if not hasattr(self.verifier,'required_content_corpora'):
            self.skipTest('6.1.0 release-evidence tooling, replaced in 6.2.0 by verify_v620 (release/verify_v610.py is its front door)')
        self.policy=json.loads((ROOT/'release-tests/v610-gates.json').read_text())
        self.corpora=self.verifier.required_content_corpora(measurement,self.policy)

    def evidence(self,scoped=False):
        # Independent literal oracle is the predeclared twenty policy records.
        entries=[]
        for i in range(20):
            digest=hashlib.sha256(measurement.encoded({'summary':f'POLICY-{i:02} retain source before enrichment',
                'rule':'Required policy text: do not discard committed records.'})).hexdigest()
            entries.append({'id':f'DEC-{i:05}','expected_sha256':digest,'returned_sha256':digest})
        if scoped:
            row=measurement.overlays()[2];digest=hashlib.sha256(measurement.encoded({'summary':row['summary'],'rule':row['body']})).hexdigest()
            entries.append({'id':row['id'],'expected_sha256':digest,'returned_sha256':digest})
        return entries

    def verify(self,evidence,scoped=False,completed=True,size='small'):
        return self.verifier.verify_required_content({'corpus':size,'history_mode':'scoped' if scoped else 'basic'},
            {'client':2,'completed':completed,'required_content_evidence':evidence},self.corpora,measurement.overlays())

    def test_r3_corpus_anchored_positive_content_and_scope(self):
        for size in ('small','large'):
            for scoped in (False,True):
                with self.subTest(corpus=size,scoped=scoped):self.verify(self.evidence(scoped),scoped,size=size)

    def test_r3_correlated_false_hashes_are_rejected(self):
        entries=self.evidence();entries[0].update(expected_sha256='0'*64,returned_sha256='0'*64)
        with self.assertRaises(ValueError):self.verify(entries)

    def test_r3_invented_unique_required_record_is_rejected(self):
        entries=self.evidence();entries[0]['id']='DEC-NOT-IN-CORPUS'
        with self.assertRaises(ValueError):self.verify(entries)

    def test_r3_wrong_branch_and_duplicate_or_missing_records_are_rejected(self):
        for mode in ('wrong_branch','duplicate','missing'):
            with self.subTest(mode=mode):
                entries=self.evidence(True)
                if mode=='wrong_branch':
                    row=measurement.overlays()[3];digest=hashlib.sha256(measurement.encoded({'summary':row['summary'],'rule':row['body']})).hexdigest()
                    entries[-1]={'id':row['id'],'expected_sha256':digest,'returned_sha256':digest}
                elif mode=='duplicate':entries[-1]=copy.deepcopy(entries[0])
                else:entries.pop()
                with self.assertRaises(ValueError):self.verify(entries,True)

    def test_r3_partial_failed_workflow_evidence_must_still_be_authentic(self):
        self.verify([],completed=False);entries=self.evidence()[:1];self.verify(entries,completed=False)
        entries[0].update(expected_sha256='0'*64,returned_sha256='0'*64)
        with self.assertRaises(ValueError):self.verify(entries,completed=False)


class CandidateRetryRegressionTests(unittest.TestCase):
    def test_r3_successful_worker_progress_avoids_redundant_status_polls(self):
        now=[0.0];calls=[];workers=[0];receipt='receipt-A';ids={'job-A','job-B'}
        rows=[{'job_id':i,'receipt_id':receipt,'kind':'embedding','state':'queued','attempts':0,'claim_generation':0} for i in sorted(ids)]
        def call(label,operation,**request):
            calls.append(label);now[0]+=1
            if label=='follow_up_status':return {'ok':True,'data':{'has_more':False,'jobs':copy.deepcopy(rows)}}
            if label=='follow_up':
                workers[0]+=1;processed=[]
                if workers[0]>1:processed=[dict(rows[workers[0]-2],state='succeeded')]
                return {'ok':True,'data':{'processed':processed}}
            self.assertEqual(label,'final_receipt_jobs')
            return {'ok':True,'data':{'has_more':False,'jobs':[dict(row,state='succeeded') for row in rows]}}
        result=measurement.drain_receipt(call,receipt,ids,'enabled',clock=lambda:now[0],sleep=lambda _:None,wall_ms=lambda:0)
        self.assertTrue(result['follow_up_complete'],result)
        self.assertEqual(calls,['follow_up_status','follow_up','follow_up','follow_up','final_receipt_jobs'])

    def test_r3_worker_error_is_reobserved_before_next_drain(self):
        now=[0.0];calls=[];workers=[0];receipt='receipt-A';ids={'job-A'}
        job={'job_id':'job-A','receipt_id':receipt,'kind':'embedding','state':'queued','attempts':0,'claim_generation':0}
        def call(label,operation,**request):
            calls.append(label);now[0]+=1
            if label=='follow_up_status':return {'ok':True,'data':{'has_more':False,'jobs':[dict(job)]}}
            if label=='follow_up':
                workers[0]+=1
                if workers[0]==1:return {'ok':False,'error':{'code':'COMMIT_UNKNOWN'},'data':{'processed':[]}}
                return {'ok':True,'data':{'processed':[dict(job,state='succeeded')]}}
            return {'ok':True,'data':{'has_more':False,'jobs':[dict(job,state='succeeded')]}}
        result=measurement.drain_receipt(call,receipt,ids,'enabled',clock=lambda:now[0],sleep=lambda _:None,wall_ms=lambda:0)
        self.assertTrue(result['follow_up_complete'],result)
        self.assertEqual(calls,['follow_up_status','follow_up','follow_up_status','follow_up','final_receipt_jobs'])

    def test_r3_final_observation_recovers_exhausted_status_budget(self):
        for mode in ('status_timeout','worker_deadline','unknown_worker'):
            with self.subTest(mode=mode):
                now=[0.0];calls=[];receipt='receipt-A';ids={'job-A'}
                job={'job_id':'job-A','receipt_id':receipt,'kind':'embedding','state':'queued','attempts':0,'claim_generation':0}
                def call(label,operation,**request):
                    calls.append((label,operation,request['_deadline']))
                    if label=='follow_up_status':
                        if mode=='status_timeout':
                            now[0]=30;return {'ok':False,'error':{'code':'STORAGE_BUSY'}}
                        return {'ok':True,'data':{'has_more':False,'jobs':[dict(job)]}}
                    if label=='follow_up':
                        now[0]=30
                        return {'ok':mode!='unknown_worker','error':{'code':'COMMIT_UNKNOWN'} if mode=='unknown_worker' else None,'data':{'processed':[]}}
                    self.assertEqual(label,'final_receipt_jobs');self.assertEqual(request['_deadline'],35)
                    now[0]+=1
                    return {'ok':True,'data':{'has_more':False,'jobs':[dict(job,state='succeeded')]}}
                result=measurement.drain_receipt(call,receipt,ids,'enabled',clock=lambda:now[0],sleep=lambda _:None,wall_ms=lambda:0)
                self.assertTrue(result['follow_up_complete'],result);self.assertEqual(now[0],31)
                self.assertEqual(sum(label=='final_receipt_jobs' for label,_,_ in calls),1)
                self.assertTrue(all(operation in {'jobs_status','jobs_run'} for _,operation,_ in calls))
                self.assertEqual(calls[-1][2],35);self.assertTrue(all(deadline==30 for _,_,deadline in calls[:-1]))

    def test_r3_final_observation_does_not_hide_pending_or_unsafe_outcomes(self):
        for mode in ('pending','wrong_receipt','missing','duplicate','truncated','semantic_error','final_busy'):
            with self.subTest(mode=mode):
                now=[0.0];calls=[];receipt='receipt-A';ids={'job-A','job-B'}
                jobs=[{'job_id':i,'receipt_id':receipt,'kind':'embedding','state':'succeeded'} for i in sorted(ids)]
                def call(label,operation,**request):
                    calls.append(label)
                    if label=='follow_up_status':
                        now[0]=30;return {'ok':False,'error':{'code':'OWNER_MISMATCH' if mode=='semantic_error' else 'STORAGE_BUSY'}}
                    self.assertEqual(label,'final_receipt_jobs');self.assertEqual(request['_deadline'],35)
                    now[0]=35
                    if mode=='final_busy':return {'ok':False,'error':{'code':'STORAGE_BUSY'}}
                    rows=copy.deepcopy(jobs)
                    if mode=='pending':rows[0]['state']='queued'
                    elif mode=='wrong_receipt':rows[0]['receipt_id']='receipt-B'
                    elif mode=='missing':rows.pop()
                    elif mode=='duplicate':rows[1]=copy.deepcopy(rows[0])
                    return {'ok':True,'data':{'has_more':mode=='truncated','jobs':rows}}
                result=measurement.drain_receipt(call,receipt,ids,'enabled',clock=lambda:now[0],sleep=lambda _:None,wall_ms=lambda:0)
                self.assertFalse(result['follow_up_complete'],result)
                self.assertEqual(calls,['follow_up_status','final_receipt_jobs']);self.assertEqual(now[0],35)
                if mode=='semantic_error':self.assertEqual(result['stop_error']['code'],'OWNER_MISMATCH')

    def test_r3_caller_retries_only_proven_precommit_refusals(self):
        response={'ok':False,'error':{'code':'STORAGE_BUSY'},'commit_state':'not_committed','retry_safe':True,
                  'durable_committed':False,'continuity_committed':False}
        self.assertTrue(measurement.retryable_candidate('commit_memory',response,str(uuid.uuid4())))
        for field,value in [('durable_committed',True),('continuity_committed',True),('durable_committed',None),('retry_safe',False),('commit_state','unknown')]:
            with self.subTest(field=field,value=value):
                self.assertFalse(measurement.retryable_candidate('commit_memory',dict(response,**{field:value}),str(uuid.uuid4())))

    def test_r3_caller_requires_an_identical_receipt_replay_for_committed_effects(self):
        for state in ('committed','unknown'):
            with self.subTest(state=state):
                response={'ok':False,'error':{'code':'COMMIT_UNKNOWN'},'commit_state':state,'retry_safe':False,
                          'same_request_retry_safe':True,'receipt_id':str(uuid.uuid4())}
                self.assertTrue(measurement.retryable_candidate('commit_memory',response,str(uuid.uuid4())))
                self.assertFalse(measurement.retryable_candidate('commit_memory',response))
                self.assertFalse(measurement.retryable_candidate('commit_memory',dict(response,receipt_id=None),str(uuid.uuid4())))
                self.assertFalse(measurement.retryable_candidate('commit_memory',dict(response,same_request_retry_safe=None),str(uuid.uuid4())))

    def test_r3_caller_reobserves_workers_and_refuses_semantic_retry(self):
        response={'ok':False,'error':{'code':'STORAGE_BUSY'},'commit_state':'committed','durable_committed':True,
                  'same_request_retry_safe':True,'receipt_id':str(uuid.uuid4())}
        self.assertFalse(measurement.retryable_candidate('jobs_run',response,str(uuid.uuid4())))
        for code in ('EPOCH_CHANGED','REBASE_REQUIRED','STALE_RECORD','OWNER_MISMATCH','VALIDATION_ERROR'):
            with self.subTest(code=code):
                self.assertFalse(measurement.retryable_candidate('commit_memory',dict(response,error={'code':code}),str(uuid.uuid4())))


if __name__=='__main__':unittest.main(verbosity=2)
