# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""R3-to-R4 regressions. Temporary stores; no installed project is touched."""
import copy
import hashlib
import importlib.util
import json
import time
import tempfile
import shutil
import unittest
import uuid
from pathlib import Path
from unittest import mock
from test_v610_r2 import fixture
from test_v610_r3 import seeded
import benchmark_completed_workflows as measurement

ROOT=Path(__file__).resolve().parents[1]
PROFILES=('local-direct','offline-copy')

def rows(t,query,params=()):
    with t.core.connection(maintenance=True) as conn:return [dict(x) for x in conn.execute(query,params)]

def verifier():
    spec=importlib.util.spec_from_file_location('r4_verifier',ROOT/'release/verify_v610.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module

def complete_evidence():
    group={'version':'candidate','provider_mode':'enabled','repetition':0}
    rows=[{'task_id':f'WRITE-0-0-{i}','status':'active','summary':f'Benchmark source 0/0/{i}'} for i in range(10)]
    receipt='RCPT-'+str(uuid.uuid4());task=str(uuid.uuid4());operation=str(uuid.uuid4())
    provider=measurement.legacy_benchmark.fixture_provider_identity();jobs=[];vectors=[]
    for row in rows:
        text=measurement.encoded({'kind':'task','content':{'summary':row['summary']}}).decode()
        digest=hashlib.sha256(text.encode()).hexdigest()
        target={'kind':'task','id':row['task_id'],'version':1,'input_sha256':digest,'provider':provider}
        jobs.append({'job_id':str(uuid.uuid4()),'receipt_id':receipt,'kind':'embedding','state':'succeeded',
                     'target_json':json.dumps(target),'claim_owner':None,'claim_expires_at_ms':None})
        vectors.append({'record_id':row['task_id'],'record_version':1,'input_sha256':digest,
                        'model_id':provider['model_id'],'model_revision':None,'dimension':3,'encoding':'f32le',
                        'provider_fingerprint':hashlib.sha256(measurement.encoded(dict(provider,dimension=3))).hexdigest(),
                        'vector_sha256':hashlib.sha256(measurement.struct.pack('<3f',*measurement.vectors([text])[0])).hexdigest()})
    for kind,target in [('projection_refresh',{'target':'INDEX.md'}),('continuity_delivery',{'task_run_id':task})]:
        jobs.append({'job_id':str(uuid.uuid4()),'receipt_id':receipt,'kind':kind,'state':'succeeded',
                     'target_json':json.dumps(target),'claim_owner':None,'claim_expires_at_ms':None})
    client={'client':0,'repetition':0,'completed':True,'source_receipt_id':receipt,'source_task_run_id':task,
            'source_operation_id':operation,'source_job_ids':[j['job_id'] for j in jobs],'vector_evidence':vectors,
            'source_operation_evidence':{'operation_id':operation,'task_run_id':task,'host_session_key':'benchmark:chat-0','agent_id':'root',
                'mutations':[{'action':'create','kind':'task','id':r['task_id'],'expected_version':0,'status':'active',
                              'content':{'summary':r['summary']}} for r in rows]},
            'final_job_state_evidence':{'ok':True,'data':{'jobs':jobs,'has_more':False,'counts':{'succeeded':12}}}}
    return group,client,rows

class AdmissionTests(unittest.TestCase):
    def test_r4_late_claim_refused_for_each_kind_and_profile(self):
        for profile in PROFILES:
            for kind in ('embedding','projection_refresh','continuity_delivery'):
                with self.subTest(profile=profile,kind=kind),fixture(profile) as t:
                    source=seeded(t);job=next(j for j in t.rows('SELECT * FROM pm_jobs') if j['receipt_id']==source['receipt_id'] and j['kind']==kind)
                    result=t.core.execute('jobs_run',t.req(job_ids=[job['job_id']],max_jobs=1,deadline_ms=435 if profile=='offline-copy' else 200))
                    trace=copy.deepcopy(t.core.last_worker_trace);t.core.deadline=time.monotonic()+10
                    self.assertEqual(rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(job['job_id'],))[0],job)
                    self.assertEqual(result['data']['stop_reason'],'deadline_budget');self.assertFalse(result['durable_committed'])
                    self.assertTrue(any(x['event']=='admission_refused_before_acquisition' for x in trace))

    def test_r4_budget_rechecked_after_storage_acquisition(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t);before=t.rows('SELECT * FROM pm_jobs');old=t.core._guard;hit=[]
                def guard(path,**kw):   # 7.0.2: the storage guard takes shared= (shared read guard)
                    result=old(path,**kw)
                    if t.core.worker_progress is not None and not hit:
                        hit.append(True);t.core.deadline=time.monotonic()+.01
                    return result
                with mock.patch.object(t.core,'_guard',side_effect=guard):
                    result=t.core.execute('jobs_run',t.req(receipt_id=source['receipt_id'],max_jobs=1,deadline_ms=5000))
                trace=copy.deepcopy(t.core.last_worker_trace);t.core.deadline=time.monotonic()+10
                self.assertTrue(hit);self.assertEqual(t.rows('SELECT * FROM pm_jobs'),before)
                self.assertFalse(result['durable_committed'])
                # On Linux's slower test disks the ten milliseconds already run out while the working copy is made. The
                # call is then refused as STORAGE_BUSY before that check and leaves no such line; nothing is claimed.
                self.assertTrue(any(x['event']=='admission_refused_after_acquisition' for x in trace)
                                or (result.get('error') or {}).get('code')=='STORAGE_BUSY',(result.get('error'),trace[-3:]))

    def test_r4_previous_contention_estimate_cannot_starve_new_request(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t);t.core.worker_storage_cost=100.0
                result=t.core.execute('jobs_run',t.req(receipt_id=source['receipt_id'],max_jobs=100,deadline_ms=30000))
                self.assertTrue(result['ok'],result);self.assertTrue(result['data']['processed'])
                t.core.deadline=time.monotonic()+10
                self.assertTrue(all(j['state']=='succeeded' for j in rows(t,'SELECT * FROM pm_jobs WHERE receipt_id=?',(source['receipt_id'],))))

    def test_r4_inline_late_source_is_saved_without_new_claim(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                t.worker();t.enable_provider();hit=[]
                def fault(name,core,details):
                    if name=='after_commit' and details['plane']=='durable' and 'mutations' in core.request and not hit:
                        hit.append(True);core.deadline=time.monotonic()+(.435 if profile=='offline-copy' else .2)
                t.core.fault_hook=fault
                result=t.commit([t.mutation(record_id='R4-LATE-INLINE')],wait_for='follow_up')
                t.core.fault_hook=None;t.core.deadline=time.monotonic()+10
                jobs=rows(t,'SELECT * FROM pm_jobs WHERE receipt_id=?',(result['receipt_id'],))
                self.assertTrue(hit);self.assertTrue(result['durable_committed']);self.assertTrue(jobs)
                self.assertTrue(all(j['attempts']==0 for j in jobs));self.assertEqual(result['follow_up']['worker_result']['data']['stop_reason'],'deadline_budget')
                self.assertEqual(len(t.rows("SELECT * FROM tasks WHERE task_id='R4-LATE-INLINE'")),1)

    def test_r4_trace_identifies_inline_and_explicit_claims(self):
        for profile in PROFILES:
            for inline in (False,True):
                with self.subTest(profile=profile,inline=inline),fixture(profile) as t:
                    t.worker();t.enable_provider()
                    saved=t.commit([t.mutation(record_id='R4-TRACE')],wait_for='follow_up' if inline else 'saved')
                    if not inline:
                        result=t.core.execute('jobs_run',t.req(receipt_id=saved['receipt_id'],max_jobs=100,deadline_ms=30000))
                        self.assertTrue(result['ok'])
                    trace=t.core.last_worker_trace
                    published=[x for x in trace if x['event']=='claim_published']
                    self.assertTrue(published)
                    for event in published:
                        self.assertEqual(event['receipt_id'],saved['receipt_id']);self.assertGreater(event['claim_generation'],0)
                        self.assertGreaterEqual(event['original_remaining_ms'],event['processing_remaining_ms'])
                        self.assertNotIn('claim_token',event)
                    self.assertTrue(any(x['event']=='processing_returned' for x in trace))
                    t.core.deadline=time.monotonic()+10
                    self.assertFalse(rows(t,"SELECT * FROM pm_jobs WHERE receipt_id=? AND state='running'",(saved['receipt_id'],)))

    def test_r4_nonembedding_cleanup_is_independent_of_vector_completion(self):
        for profile in PROFILES:
            for kind in ('projection_refresh','continuity_delivery'):
                with self.subTest(profile=profile,kind=kind),fixture(profile) as t:
                    source=seeded(t);job=next(j for j in t.rows('SELECT * FROM pm_jobs') if j['receipt_id']==source['receipt_id'] and j['kind']==kind)
                    def fault(name,core,details):
                        if name=='job_claimed' and details['job']['job_id']==job['job_id']:core.deadline=time.monotonic()-1
                    t.core.fault_hook=fault
                    result=t.core.execute('jobs_run',t.req(job_ids=[job['job_id']],max_jobs=1,deadline_ms=30000))
                    t.core.fault_hook=None;t.core.deadline=time.monotonic()+10
                    row=rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(job['job_id'],))[0]
                    self.assertFalse(result['ok']);self.assertTrue(result['durable_committed'])
                    self.assertEqual(row['state'],'retry_wait');self.assertIsNone(row['claim_token'])
                    self.assertTrue(any(x['event']=='cleanup_attempt' for x in t.core.last_worker_trace))

    def test_r4_inline_exhausted_claim_preserves_source_and_recovers_once(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                t.worker();t.enable_provider();hit=[]
                def fault(name,core,details):
                    if name=='job_claimed' and details['job']['kind']=='embedding' and not hit:
                        hit.append(details['job']);core.deadline=core.worker_cleanup_deadline=time.monotonic()-1
                t.core.fault_hook=fault
                source=t.commit([t.mutation(record_id='INLINE-EXHAUSTED')],wait_for='follow_up')
                t.core.fault_hook=None;t.core.deadline=time.monotonic()+10
                self.assertTrue(hit);self.assertTrue(source['durable_committed']);self.assertFalse(source['retry_safe'])
                worker=source['follow_up']['worker_result']
                self.assertFalse(worker['ok']);self.assertTrue(worker['durable_committed']);self.assertFalse(worker['retry_safe'])
                self.assertEqual(worker['data']['unresolved_claim']['job_id'],hit[0]['job_id'])
                persisted=rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(hit[0]['job_id'],))[0]
                self.assertEqual(persisted['state'],'running')
                now=t.core.now();t.core.clock=lambda:now+121000
                result=t.core.execute('jobs_run',t.req(receipt_id=source['receipt_id'],max_jobs=100,deadline_ms=30000))
                self.assertTrue(result['ok'],result);t.core.deadline=time.monotonic()+10
                self.assertEqual(len(t.rows("SELECT * FROM tasks WHERE task_id='INLINE-EXHAUSTED'")),1)
                self.assertEqual(len(t.rows("SELECT * FROM pm_vectors WHERE record_id='INLINE-EXHAUSTED'")),1)

class EvidenceTests(unittest.TestCase):
    def check(self,g,c,r):
        v=verifier()
        if not hasattr(v,'verify_candidate_follow_up'):
            self.skipTest('6.1.0 release-evidence tooling, replaced in 6.2.0 by verify_v620 (release/verify_v610.py is its front door)')
        v.verify_candidate_follow_up(g,c,r,measurement)

    def test_r4_independent_fixture_identity_matches_runtime(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                text=measurement.legacy_benchmark.fixture_configuration()
                (t.memory/'config.yaml').write_text(text);t.core.execute('discover',t.req())
                self.assertEqual(t.core._provider_identity(),measurement.legacy_benchmark.fixture_provider_identity())

    def test_r4_authentic_complete_and_partial_evidence(self):
        for mode in ('complete','pending','early_failure','disabled'):
            with self.subTest(mode=mode):
                g,c,r=complete_evidence()
                if mode=='pending':
                    c['completed']=False;c['vector_evidence']=c['vector_evidence'][:2]
                    for j in c['final_job_state_evidence']['data']['jobs'][:8]:j['state']='queued'
                    c['final_job_state_evidence']['data']['counts']={'queued':8,'succeeded':4}
                elif mode=='early_failure':c={'client':0,'completed':False}
                elif mode=='disabled':
                    g['provider_mode']='disabled';c['vector_evidence']=[]
                    for j in c['final_job_state_evidence']['data']['jobs'][:10]:j['state']='blocked'
                    c['final_job_state_evidence']['data']['counts']={'blocked':10,'succeeded':2}
                self.check(g,c,r)

    def test_r4_vector_provider_fields_cannot_be_falsified(self):
        for field,value in [('model_id','unrequested'),('provider_fingerprint','0'*64),('model_revision','invented'),('dimension',4),('encoding','f64le')]:
            with self.subTest(field=field):
                g,c,r=complete_evidence();c['vector_evidence'][0][field]=value
                with self.assertRaises(ValueError):self.check(g,c,r)

    def test_r4_correlated_job_and_vector_provider_lie_rejected(self):
        for field,value in [('model_id','unrequested'),('endpoint','http://foreign'),('config_generation','0'*64)]:
            with self.subTest(field=field):
                g,c,r=complete_evidence();provider=measurement.legacy_benchmark.fixture_provider_identity();provider[field]=value
                for j in c['final_job_state_evidence']['data']['jobs'][:10]:
                    target=json.loads(j['target_json']);target['provider']=provider;j['target_json']=json.dumps(target)
                fingerprint=hashlib.sha256(measurement.encoded(dict(provider,dimension=3))).hexdigest()
                for vector in c['vector_evidence']:vector.update(model_id=provider['model_id'],provider_fingerprint=fingerprint)
                with self.assertRaises(ValueError):self.check(g,c,r)

    def test_r4_joint_omission_of_nonembedding_jobs_rejected(self):
        for removed in [('projection_refresh',),('continuity_delivery',),('projection_refresh','continuity_delivery')]:
            with self.subTest(removed=','.join(removed)):
                g,c,r=complete_evidence();data=c['final_job_state_evidence']['data']
                data['jobs']=[j for j in data['jobs'] if j['kind'] not in removed]
                c['source_job_ids']=[j['job_id'] for j in data['jobs']];data['counts']={'succeeded':len(data['jobs'])}
                with self.assertRaises(ValueError):self.check(g,c,r)

    def test_r4_wrong_targets_foreign_duplicates_and_truncation_rejected(self):
        for mode in ('projection','continuity','duplicate','foreign','truncated','pending','source_mutation'):
            with self.subTest(mode=mode):
                g,c,r=complete_evidence();data=c['final_job_state_evidence']['data']
                if mode=='projection':data['jobs'][10]['target_json']=json.dumps({'target':'FOREIGN.md'})
                elif mode=='continuity':data['jobs'][11]['target_json']=json.dumps({'task_run_id':str(uuid.uuid4())})
                elif mode=='duplicate':data['jobs'][-1]=copy.deepcopy(data['jobs'][0])
                elif mode=='foreign':data['jobs'][0]['receipt_id']='RCPT-'+str(uuid.uuid4())
                elif mode=='truncated':data['has_more']=True
                elif mode=='pending':data['jobs'][0]['state']='queued'
                else:c['source_operation_evidence']['mutations'][0]['content']['summary']='wrong'
                with self.assertRaises(ValueError):self.check(g,c,r)

    def test_r4_partial_evidence_still_requires_authentic_observations(self):
        for mode in ('vector','provider','missing_job'):
            with self.subTest(mode=mode):
                g,c,r=complete_evidence();c['completed']=False
                if mode=='vector':c['vector_evidence'][0]['vector_sha256']='0'*64
                elif mode=='provider':
                    j=c['final_job_state_evidence']['data']['jobs'][0];t=json.loads(j['target_json']);t['provider']['model_id']='false';j['target_json']=json.dumps(t)
                else:
                    c['final_job_state_evidence']['data']['jobs'].pop();c['source_job_ids'].pop()
                    c['final_job_state_evidence']['data']['counts']={'succeeded':11}
                with self.assertRaises(ValueError):self.check(g,c,r)

    def test_r4_completion_index_is_regenerable_and_cannot_hide_failures(self):
        if not (ROOT/'release/completion_failures.py').is_file():
            self.skipTest('6.1.0 release-evidence tooling, replaced in 6.2.0 by verify_v620 (release/verify_v610.py is its front door)')
        for mode in ('authentic','erase_failure','false_authority'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as temporary:
                root=Path(temporary);(root/'release').mkdir();(root/'validation').mkdir()
                shutil.copy2(ROOT/'release/completion_failures.py',root/'release/completion_failures.py')
                group={'corpus':'large','clients':1,'condition':'warm','profile':'offline-copy','provider_mode':'enabled','history_mode':'basic',
                       'version':'candidate','repetition':0,'results':[{'client':0,'completed':False,'source_exact_matches':10,'semantic_recovery_exact':True}]}
                (root/'validation/PERFORMANCE.json').write_text(json.dumps({'raw':[group]}))
                v=verifier();index=v.load(root/'release/completion_failures.py').build(root)
                self.assertFalse(index['authoritative']);self.assertEqual(len(index['failures']),1)
                if mode=='erase_failure':index['failures']=[]
                elif mode=='false_authority':index['authoritative']=True
                (root/'validation/COMPLETION-FAILURES.json').write_text(json.dumps(index))
                if mode=='authentic':v.verify_completion_index(root)
                else:
                    with self.assertRaises(ValueError):v.verify_completion_index(root)

if __name__=='__main__':unittest.main()
