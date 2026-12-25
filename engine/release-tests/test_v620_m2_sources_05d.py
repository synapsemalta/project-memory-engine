# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""05D historical source inspection; no API-2 source writer or adoption claim.

Positive source receipts are written by authenticated, unchanged R7 modules in a
separate process before migration. SQL edits below are explicitly negative
corruption/race controls, never fabricated positive API-2 source history.
"""
from test_v620_m1 import M1Fixture
from test_v620_m2_context_05c import Context05CTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions import PROFILES
from test_v610_migration import StoreFixture
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
import uuid
from unittest import mock


R7_WRITER = r'''
import json,sys,uuid
sys.path.insert(0,sys.argv[1])
import memory_db as L
import memory_v61 as V
options=json.loads(sys.argv[4]);c=V.Core(L,sys.argv[2],direct_io=sys.argv[3]=='local-direct')
identity={'host_session_key':'test:chat-A','agent_id':'root'}
def call(op,**kw):
 r=c.execute(op,{'api_version':1,'request_id':str(uuid.uuid4()),**identity,**kw})
 assert r['ok'],r
 return r
r=call('migrate_project',operation_id=str(uuid.uuid4()),confirmed=True,quiesced=True)
identity.update(project_id=r['project_id'],store_epoch=r['store_epoch'])
scope={'project_id':identity['project_id'],'level':'task','task_id':'TASK-A','worktree_id':'WT-main','branch_ref':None}
r=call('task_open',operation_id=str(uuid.uuid4()),task_id='TASK-A',worktree_id='WT-main',objective='Historical weekly source fixture',scope=scope)
identity.update(task_run_id=r['data']['task_run_id'],context_generation=r['data']['context_generation'])
if options['provider']:
 c.provider=lambda texts,identity,timeout:[[1.0,0.0,0.5] for _ in texts]
receipts=[]
for version in range(1,options['versions']+1):
 context=call('prepare_context',query='Historical weekly source',intent='exact',budget={'max_bytes':65536})
 content={'summary':options['summary']+' version '+str(version),'next_action':'Review remaining draft work'}
 r=call('commit_memory',operation_id=str(uuid.uuid4()),context_id=context['data']['context_id'],mutations=[{'action':'create' if version==1 else 'update','kind':'task','id':'SAVED-BATCH','expected_version':version-1,'content':content}],wait_for='saved')
 receipts.append(r)
 if options['drain']:
  call('jobs_run',receipt_id=r['receipt_id'],max_jobs=100,deadline_ms=10000)
print(json.dumps({'identity':identity,'receipts':receipts,'writer':'unchanged_R7_separate_process'}))
'''


class Source05DTests(M1Fixture):
    for _name, _fn in vars(Context05CTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def historical(self, profile='local-direct', *, provider=False, drain=False,
                   versions=1, summary=None):
        if not os.environ.get('PM620_R7_SCRIPTS'):
            # 7.0.2: any genuine earlier API-1 writer serves (R7 when written; our runs give 6.5.8's scripts).
            self.skipTest('needs a genuine earlier engine as the historical writer: set PM620_R7_SCRIPTS')
        scripts = Path(os.environ['PM620_R7_SCRIPTS'])
        self.assertTrue((scripts/'memory_v61.py').is_file())
        f = StoreFixture(); f.setUp(); self.addCleanup(f.doCleanups)
        f.core.explicit_direct = profile == 'local-direct'
        if provider:
            (f.memory/'config.yaml').write_text('embeddings:\n  mode: auto\n')
        options = {'provider':provider,'drain':drain,'versions':versions,
                   'summary':summary or 'weekly-batch-2026-09-21: prepared 21–27 September 2026'}
        before_scripts = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in scripts.glob('*.py')}
        p = subprocess.run([sys.executable,'-B','-c',R7_WRITER,str(scripts),str(f.db),profile,json.dumps(options)],
            capture_output=True,text=True,timeout=40)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        witness=json.loads(p.stdout)
        self.assertEqual(before_scripts,{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in scripts.glob('*.py')})
        f.identity=witness['identity'];f.historical_receipts=witness['receipts'];f.source_receipt=f.historical_receipts[0]['receipt_id']
        f.identity2={k:f.identity[k] for k in ('project_id','store_epoch','host_session_key','agent_id')}
        migration={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
                   'confirmed':True,'quiesced':True,'deadline_ms':30000}
        migrated=f.core.execute('migrate_project',migration);self.assertTrue(migrated['ok'],migrated)
        c=CaptureTests();capture,result=c.capture(f);f.active_request_id=capture['structured_request']['active_request_id']
        self.assertEqual(f.identity['task_run_id'],witness['identity']['task_run_id'])
        self.record_source('genuine-historical-fixture',f,writer_source_sha256=before_scripts,
                           writer_script_sha256=hashlib.sha256(R7_WRITER.encode()).hexdigest(),witness=witness)
        return f

    def record_source(self, case, f, **data):
        path=os.environ.get('PM_M2_SOURCES_05D_OBSERVATIONS')
        if path:
            with open(path,'a') as stream:
                stream.write(json.dumps({'case':case,'profile':f.core.profile(),**data})+'\n')

    def fault_sql(self,f,sql,args=()):
        CaptureTests().mutate_db(f,sql,args)

    def inspect(self,f,ids=None,*,request=None,child=False,code='REQUEST_RECOVERY_INCOMPLETE'):
        q=request or self.resume_request(f,source_receipt_ids=ids if ids is not None else [f.source_receipt])
        before=self.sqlstate(f)
        with mock.patch.object(f.core,'_provider_embed',side_effect=AssertionError('recovery cannot call provider')):
            out=self.invoke_child(f,'resume_task',q) if child else f.core.execute('resume_task',q)
        if code=='REQUEST_RECOVERY_INCOMPLETE' and out['data'].get('current_input_confirmed') is True:
            self.assertTrue(out['ok'],out)
        else:
            self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],code,out)
        self.assertEqual(self.sqlstate(f),before,out)
        for k in ('mutation_ready','recovery_complete','effect_executed','external_action_authorized'):
            self.assertIs(out['data'].get(k),False,out)
        self.assertEqual(out['data'].get('completion_state'),'unverified',out)
        self.assertIs(out['durable_committed'],False,out)
        self.assertIs(out['continuity_committed'],False,out)
        self.assertEqual(out['commit_state'],'not_committed',out)
        self.assertIsNone(out.get('receipt_id'),out)
        self.record_source('read-only-inspection',f,response=out,sql_unchanged=True)
        return out

    def observation(self,out,rid=None):
        values=out['data'].get('source_observations');self.assertIsInstance(values,list,out)
        self.assertTrue(values,out)
        item=next((x for x in values if rid is None or x['receipt_id']==rid),None)
        self.assertIsNotNone(item,out)
        for key,value in [('historical_operation_only',True),('applies_to_active_request',False),('may_resend',False)]:
            self.assertIs(item.get(key),value,item)
        return item

    def good(self,out,rid=None):
        o=self.observation(out,rid)
        self.assertIs(o.get('receipt_authenticated'),True,o)
        self.assertEqual(o.get('historical_commit_state'),'committed',o)
        self.assertIs(o.get('source_records_complete'),True,o)
        self.assertIs(o['jobs']['inventory_complete'],True,o)
        self.assertIs(o['jobs']['stored_states_only'],True,o)
        self.assertIs(o['jobs']['derived_effects_verified'],False,o)
        self.assertIs(o['jobs']['follow_up_complete'],False,o)
        self.assertIs(o['jobs']['provider_identity_verified'],False,o)
        return o

    def incomplete(self,out,rid=None):
        o=self.observation(out,rid)
        self.assertFalse(o.get('receipt_authenticated') and o.get('source_records_complete') and o.get('jobs',{}).get('inventory_complete'),o)
        return o

    def receipt_row(self,f):
        return self.query(f,'SELECT * FROM pm_commits WHERE receipt_id=?',(f.source_receipt,))[0]

    def change_result(self,f,change):
        row=self.receipt_row(f);data=json.loads(row['result_json']);change(data)
        self.fault_sql(f,'UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(f.module.canonical(data),f.source_receipt))

    def test_actual_r7_source_receipt_is_historical_only_and_exactly_observed(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.historical(profile);o=self.good(self.inspect(f))
                expected=f.historical_receipts[0]['data']['records'][0]
                observed=o['source_records'][0]
                for k in ('kind','id','version','payload_sha256'):self.assertEqual(observed[k],expected[k])
                self.assertTrue(observed['current_head_match'])
                self.assertEqual(o['jobs']['expected_count'],3);self.assertEqual(o['jobs']['observed_count'],3)
                self.assertEqual(o['jobs']['state_counts'],{'blocked':1,'queued':2})

    def test_fresh_process_recovers_source_with_exact_current_week_not_old_summary(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.historical(profile,summary='Historical OLD-WEEK September14–20 already scheduled')
                out=self.inspect(f,child=True);self.good(out)
                req=out['data']['selected_request']['request']
                self.assertEqual(req['date_scope']['start'],'2026-09-21');self.assertEqual(req['date_scope']['end'],'2026-09-27')
                self.assertEqual(req['workflow_id'],'weekly-batch-2026-09-21')

    def test_matching_week_and_workflow_never_prove_current_output(self):
        f=self.historical();self.adapter(f)
        out=self.inspect(f);self.good(out)
        self.assertTrue(out['data']['current_input_confirmed'])
        self.assertFalse(out['data']['fresh_evidence_complete'])
        self.assertEqual(self.current(f)['request']['lifecycle'],'active')
        self.assertEqual(self.query(f,'SELECT * FROM pm_request_actions'),[])

    def test_repeated_inspection_does_not_duplicate_sources_jobs_or_receipts(self):
        f=self.historical();self.adapter(f);before=self.sqlstate(f)
        for _ in range(3):self.good(self.inspect(f))
        self.assertEqual(before,self.sqlstate(f))

    def test_historical_exact_version_is_preserved_when_current_head_is_newer(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.historical(profile,versions=2)
                out=self.inspect(f,[x['receipt_id'] for x in f.historical_receipts])
                older=self.good(out,f.historical_receipts[0]['receipt_id']);newer=self.good(out,f.historical_receipts[1]['receipt_id'])
                self.assertFalse(older['source_records'][0]['current_head_match'])
                self.assertTrue(newer['source_records'][0]['current_head_match'])
                self.assertEqual(older['source_records'][0]['version'],1);self.assertEqual(newer['source_records'][0]['version'],2)

    def test_genuine_completed_jobs_are_stored_states_not_fresh_effect_proof(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.historical(profile,provider=True,drain=True);o=self.good(self.inspect(f))
                self.assertEqual(o['jobs']['state_counts'],{'succeeded':3})
                self.assertEqual(len(self.query(f,'SELECT * FROM pm_vectors')),1)
                self.assertFalse(o['jobs']['derived_effects_verified']);self.assertFalse(o['jobs']['follow_up_complete'])

    def test_missing_receipt_is_unknown_without_source_or_job_leak(self):
        f=self.historical();missing='RCPT-'+str(uuid.uuid4());o=self.incomplete(self.inspect(f,[missing]))
        self.assertFalse(o['receipt_authenticated']);self.assertEqual(o['historical_commit_state'],'unknown')
        self.assertNotIn('SAVED-BATCH',json.dumps(o));self.assertNotIn('persisted_receipt',o)

    def test_foreign_owner_task_epoch_receipts_do_not_leak(self):
        for column,value in [('owner_key','foreign-owner'),('task_run_id',str(uuid.uuid4())),('store_epoch',str(uuid.uuid4()))]:
            with self.subTest(column=column):
                f=self.historical();self.fault_sql(f,'UPDATE pm_commits SET '+column+'=? WHERE receipt_id=?',(value,f.source_receipt))
                o=self.incomplete(self.inspect(f));self.assertFalse(o['receipt_authenticated'])
                self.assertNotIn('SAVED-BATCH',json.dumps(o));self.assertNotIn('persisted_receipt',o)

    def test_control_receipt_cannot_be_treated_as_source_save(self):
        f=self.historical();rid=self.query(f,"SELECT receipt_id FROM pm_commits WHERE operation_type='request_capture'")[0]['receipt_id']
        o=self.incomplete(self.inspect(f,[rid]));self.assertFalse(o['source_records_complete'])

    def test_receipt_result_wrong_version_or_hash_cannot_claim_exact_source(self):
        for key,value in [('version',2),('version',True),('payload_sha256','0'*64),('id','foreign-record')]:
            with self.subTest(key=key,value=value):
                f=self.historical();self.change_result(f,lambda d:d['data']['records'][0].update({key:value}))
                self.incomplete(self.inspect(f))

    def test_source_payload_tampering_and_joint_hash_rewrite_are_refused(self):
        for correlated in (False,True):
            with self.subTest(correlated=correlated):
                f=self.historical();row=self.query(f,"SELECT * FROM pm_versions WHERE record_id='SAVED-BATCH'")[0]
                payload=json.loads(row['payload_json']);payload['content']['summary']='Wrong dates and workflow'
                self.fault_sql(f,"UPDATE pm_versions SET payload_json=? WHERE record_id='SAVED-BATCH'",(f.module.canonical(payload),))
                if correlated:self.fault_sql(f,"UPDATE pm_versions SET payload_sha256=? WHERE record_id='SAVED-BATCH'",(f.module.digest(payload),))
                self.incomplete(self.inspect(f))

    def test_missing_source_version_and_wrong_operation_identity_are_refused(self):
        for variant in ('missing','operation'):
            with self.subTest(variant=variant):
                f=self.historical()
                if variant=='missing':self.fault_sql(f,"DELETE FROM pm_versions WHERE record_id='SAVED-BATCH'")
                else:self.fault_sql(f,"UPDATE pm_versions SET operation_id=? WHERE record_id='SAVED-BATCH'",(str(uuid.uuid4()),))
                self.incomplete(self.inspect(f))

    def test_event_missing_wrong_record_or_version_is_refused(self):
        for variant in ('missing','record','version'):
            with self.subTest(variant=variant):
                f=self.historical()
                if variant=='missing':self.fault_sql(f,'DELETE FROM pm_changes WHERE receipt_id=?',(f.source_receipt,))
                else:self.fault_sql(f,'UPDATE pm_changes SET '+('record_id' if variant=='record' else 'record_version')+'=? WHERE receipt_id=?',('foreign' if variant=='record' else 9,f.source_receipt))
                self.incomplete(self.inspect(f))

    def test_jointly_omitted_projection_continuity_jobs_are_detected(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.historical(profile);keep=[r['job_id'] for r in self.query(f,"SELECT * FROM pm_jobs WHERE receipt_id=? AND kind='embedding'",(f.source_receipt,))]
                self.fault_sql(f,"DELETE FROM pm_jobs WHERE receipt_id=? AND kind IN ('projection_refresh','continuity_delivery')",(f.source_receipt,))
                self.change_result(f,lambda d:d['follow_up'].update(job_ids=keep))
                o=self.incomplete(self.inspect(f));self.assertEqual(o['historical_commit_state'],'committed')
                self.assertFalse(o['jobs']['inventory_complete'])

    def test_missing_embedding_job_and_agreeing_receipt_inventory_are_detected(self):
        f=self.historical();keep=[r['job_id'] for r in self.query(f,"SELECT * FROM pm_jobs WHERE receipt_id=? AND kind!='embedding'",(f.source_receipt,))]
        self.fault_sql(f,"DELETE FROM pm_jobs WHERE receipt_id=? AND kind='embedding'",(f.source_receipt,))
        self.change_result(f,lambda d:d['follow_up'].update(job_ids=keep))
        self.incomplete(self.inspect(f))

    def test_embedding_target_version_input_hash_and_kind_are_bound(self):
        for field,value in [('version',9),('input_sha256','0'*64),('kind','artifact'),('id','foreign-record')]:
            with self.subTest(field=field):
                f=self.historical();job=self.query(f,"SELECT * FROM pm_jobs WHERE receipt_id=? AND kind='embedding'",(f.source_receipt,))[0]
                target=json.loads(job['target_json']);target[field]=value
                self.fault_sql(f,'UPDATE pm_jobs SET target_json=? WHERE job_id=?',(f.module.canonical(target),job['job_id']))
                self.incomplete(self.inspect(f))

    def test_embedding_text_and_projection_delivery_payload_mismatches_refuse(self):
        for kind in ('embedding','projection_refresh','continuity_delivery'):
            with self.subTest(kind=kind):
                f=self.historical();job=self.query(f,'SELECT * FROM pm_jobs WHERE receipt_id=? AND kind=?',(f.source_receipt,kind))[0]
                self.fault_sql(f,'UPDATE pm_jobs SET payload_json=? WHERE job_id=?',(f.module.canonical({'invalid':'wrong payload'}),job['job_id']))
                self.incomplete(self.inspect(f))

    def test_provider_record_is_never_claimed_independently_verified(self):
        f=self.historical(provider=True,drain=True);job=self.query(f,"SELECT * FROM pm_jobs WHERE receipt_id=? AND kind='embedding'",(f.source_receipt,))[0]
        target=json.loads(job['target_json']);target['provider']['model']='invented-recorded-model'
        # Correlated test corruption keeps the job's own dedupe internally consistent.
        # No independently pinned historical provider identity exists in R7.
        dedupe=f.module.digest({'kind':job['kind'],'target':target,'payload':json.loads(job['payload_json']),'receipt':f.source_receipt})
        self.fault_sql(f,'UPDATE pm_jobs SET target_json=?,dedupe_key=? WHERE job_id=?',(f.module.canonical(target),dedupe,job['job_id']))
        out=self.inspect(f);o=self.good(out)
        self.assertIs(o['jobs']['provider_identity_verified'],False)
        self.assertIs(o['jobs']['derived_effects_verified'],False)
        self.assertIs(o['jobs']['follow_up_complete'],False)

    def test_job_states_remain_pending_truth_and_never_completion(self):
        for state in ('queued','running','retry_wait','blocked','failed','obsolete','succeeded'):
            with self.subTest(state=state):
                f=self.historical();self.fault_sql(f,'UPDATE pm_jobs SET state=? WHERE receipt_id=?',(state,f.source_receipt))
                o=self.good(self.inspect(f));self.assertEqual(o['jobs']['state_counts'],{state:3})
                self.assertFalse(o['jobs']['follow_up_complete'])

    def test_absent_reserved_source_operation_stays_unresolved_without_resend(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='source_operation');before=self.sqlstate(f)
                out=self.inspect(f,[])
                items=out['data'].get('source_reservation_observations');self.assertIsInstance(items,list,out)
                item=next(x for x in items if x['action_id']==plan['action']['action_id'])
                self.assertEqual(item['original_operation_id'],plan['action']['original_operation_id'])
                self.assertEqual(item['status'],'receipt_not_observed');self.assertFalse(item['may_resend'])
                self.assertFalse(item['applies_to_active_request']);self.assertEqual(before,self.sqlstate(f))

    def test_already_committed_historical_uuid_cannot_be_reserved_as_current(self):
        f=self.historical();operation=self.receipt_row(f)['operation_id']
        q=self.plan_req(f,typ='source_operation',original_operation_id=operation);before=self.sqlstate(f)
        out=f.core.execute('request_plan_action',q);self.assertFalse(out['ok'],out)
        self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))

    def test_receipt_hints_are_narrow_unique_and_bounded(self):
        f=self.historical()
        for hints in (None,True,{},['bad'],[f.source_receipt,f.source_receipt],['RCPT-'+str(uuid.uuid4()) for _ in range(9)]):
            with self.subTest(hints=hints):
                self.inspect(f,request=self.resume_request(f,source_receipt_ids=hints),code='VALIDATION_ERROR')

    def test_pending_new_input_blocks_receipt_observation(self):
        f=self.historical();CaptureTests().observe(f)
        out=self.inspect(f,code='REQUEST_CAPTURE_PENDING')
        self.assertNotIn('SAVED-BATCH',json.dumps(out['data']))
        self.assertFalse(out['data'].get('source_observations'))

    def test_context_registration_includes_historical_evidence_without_authority(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.historical(profile);self.adapter(f)
                out=self.prepared(f,source_receipt_ids=[f.source_receipt]);d=out['data']
                source=d.get('source_observations',d.get('fresh_evidence',{}).get('source_observations'))
                self.assertIsInstance(source,list,out);self.assertEqual(source[0]['receipt_id'],f.source_receipt)
                self.assertFalse(source[0]['applies_to_active_request'])
                self.assertEqual(d['mutation_context_id'],d['context_id']);self.assertTrue(d['mutation_ready'])
                self.assertFalse(source[0]['may_resend']);self.assertFalse(d['fresh_evidence']['fresh_evidence_complete'])

    def test_source_change_during_resume_is_not_accepted_as_same_snapshot(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.historical(profile);calls=[]
                def attest(challenge):
                    calls.append(challenge)
                    if len(calls)==2:self.fault_sql(f,"UPDATE pm_versions SET payload_sha256=? WHERE record_id='SAVED-BATCH'",('0'*64,))
                    return {'challenge_sha256':f.module.digest(challenge),'current_input_confirmed':True,'coverage_revision':'source-race-fixture'}
                self.adapter(f,attest)
                out=f.core.execute('resume_task',self.resume_request(f,source_receipt_ids=[f.source_receipt]))
                self.assertFalse(out['ok']);self.assertFalse(out['data']['mutation_ready'])
                self.assertFalse(out['data'].get('source_observations_complete',False))
                for o in out['data'].get('source_observations',[]):
                    self.assertFalse(o.get('source_records_complete') and o.get('jobs',{}).get('inventory_complete'),o)

    def test_job_change_before_context_registration_refuses_stale_baseline(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.historical(profile);self.adapter(f);fired=[]
                def fault(name,core,details):
                    if name=='m2_context_confirmation_prepared' and not fired:
                        fired.append(True);self.fault_sql(f,"DELETE FROM pm_jobs WHERE receipt_id=? AND kind='projection_refresh'",(f.source_receipt,))
                f.core.fault_hook=fault
                out=self.refused_prepare(f,self.prepare_request(f,source_receipt_ids=[f.source_receipt]))
                self.assertTrue(fired);self.assertIsNone(out['data'].get('context_id'))

    def test_small_budget_does_not_hide_requested_source_uncertainty(self):
        # 7.0.2: since 6.7.4 (smart budget) a resume past its ask comes in full, up to 262,144 bytes, and says so in
        # data.budget_note; before, it was refused as CONTEXT_INCOMPLETE. The source uncertainty stays visible.
        f=self.historical();out=self.inspect(f,request=self.resume_request(f,source_receipt_ids=[f.source_receipt],budget={'max_bytes':2048}))
        note=out['data']['budget_note'];self.assertIs(note['past_requested_budget'],True,out)
        self.assertLessEqual(len(f.module.canonical(out).encode()),note['granted_max_bytes'])
        self.assertFalse(out['data'].get('source_observations_complete',False))

    def test_no_hint_does_not_scan_other_receipts_or_grant_source_authority(self):
        f=self.historical();out=self.inspect(f,request=self.resume_request(f))
        self.assertEqual(out['data'].get('source_observations'),[])
        self.assertNotIn('SAVED-BATCH',json.dumps(out['data'].get('source_observations')))

    def test_job_epoch_duplicate_target_and_impossible_integer_are_refused(self):
        for variant in ('epoch','duplicate-target','attempt-bool','oversized-generation'):
            with self.subTest(variant=variant):
                f=self.historical();job=self.query(f,"SELECT * FROM pm_jobs WHERE receipt_id=? AND kind='embedding'",(f.source_receipt,))[0]
                if variant=='epoch':self.fault_sql(f,'UPDATE pm_jobs SET store_epoch=? WHERE job_id=?',(str(uuid.uuid4()),job['job_id']))
                elif variant=='oversized-generation':self.fault_sql(f,'UPDATE pm_jobs SET claim_generation=9007199254740993 WHERE job_id=?',(job['job_id'],))
                elif variant=='attempt-bool':self.fault_sql(f,"UPDATE pm_jobs SET attempts='true' WHERE job_id=?",(job['job_id'],))
                else:
                    projection=self.query(f,"SELECT * FROM pm_jobs WHERE receipt_id=? AND kind='projection_refresh'",(f.source_receipt,))[0]
                    self.fault_sql(f,'UPDATE pm_jobs SET kind=?,target_json=?,payload_json=?,input_sha256=?,dedupe_key=? WHERE job_id=?',
                        (job['kind'],job['target_json'],job['payload_json'],job['input_sha256'],job['dedupe_key']+'-bad',projection['job_id']))
                self.incomplete(self.inspect(f))

    def test_receipt_and_source_context_scope_mismatch_refuses_authentication(self):
        for variant in ('validation-scope','context-scope','required-manifest','required-set-hash'):
            with self.subTest(variant=variant):
                f=self.historical();row=self.receipt_row(f)
                if variant=='validation-scope':
                    value=json.loads(row['validation_manifest_json']);value['scope']['task_id']='FOREIGN'
                    self.fault_sql(f,'UPDATE pm_commits SET validation_manifest_json=? WHERE receipt_id=?',(f.module.canonical(value),f.source_receipt))
                elif variant=='context-scope':
                    self.fault_sql(f,'UPDATE pm_contexts SET scope_sha256=? WHERE context_id=?',('0'*64,row['context_id']))
                elif variant=='required-set-hash':
                    self.fault_sql(f,'UPDATE pm_contexts SET required_set_hash=? WHERE context_id=?',('0'*64,row['context_id']))
                else:
                    self.fault_sql(f,'UPDATE pm_contexts SET required_manifest_json=? WHERE context_id=?',('[{"kind":"constraint","id":"invented","version":1}]',row['context_id']))
                self.incomplete(self.inspect(f))

    def test_invalid_stored_json_and_oversized_cells_refuse_without_repair(self):
        for value in ('{"records":[],"records":[]}', '[true]', '{"unsafe":NaN}', '[],"extra":{}', ' '*1048577):
            with self.subTest(size=len(value)):
                f=self.historical();self.fault_sql(f,'UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(value,f.source_receipt))
                self.incomplete(self.inspect(f))

    def test_each_invocation_freshly_observes_job_changes_without_running_worker(self):
        f=self.historical();first=self.good(self.inspect(f));self.assertEqual(first['jobs']['state_counts'],{'blocked':1,'queued':2})
        self.fault_sql(f,"UPDATE pm_jobs SET state='retry_wait' WHERE receipt_id=? AND kind='projection_refresh'",(f.source_receipt,))
        second=self.good(self.inspect(f));self.assertEqual(second['jobs']['state_counts'],{'blocked':1,'queued':1,'retry_wait':1})
        self.assertFalse(second['jobs']['follow_up_complete'])

    def test_unknown_authority_fields_cannot_turn_hints_into_current_proof(self):
        f=self.historical()
        for key in ('source_request_verified','source_write_authorized','adopt_receipts','completion_proved'):
            with self.subTest(key=key):
                before=self.sqlstate(f)
                out=f.core.execute('resume_task',self.resume_request(f,source_receipt_ids=[f.source_receipt],**{key:True}))
                self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'VALIDATION_ERROR')
                self.assertFalse(out['data']['mutation_ready']);self.assertFalse(out['durable_committed'])
                self.assertIsNot(out['data'].get('recovery_complete'),True);self.assertEqual(before,self.sqlstate(f))

    def test_current_configuration_change_cannot_relabel_historical_provider_proof(self):
        f=self.historical(provider=True,drain=True)
        path=f.memory/'config.yaml';path.write_text(path.read_text().replace('mode: auto','mode: off'))
        out=self.inspect(f);o=self.good(out)
        self.assertFalse(o['jobs']['provider_identity_verified']);self.assertFalse(o['jobs']['derived_effects_verified'])
        self.assertEqual(o['jobs']['state_counts'],{'succeeded':3})

    def test_otherwise_valid_stored_receipt_rejects_trailing_json_fragment(self):
        for column in ('result_json','validation_manifest_json'):
            with self.subTest(column=column):
                f=self.historical();self.good(self.inspect(f));row=self.receipt_row(f)
                self.fault_sql(f,'UPDATE pm_commits SET '+column+'=? WHERE receipt_id=?',
                    (row[column]+',"extra":{}',f.source_receipt))
                self.incomplete(self.inspect(f))

    def test_original_context_dependency_and_policy_identity_are_authenticated(self):
        for column,value in [('dependency_manifest_json','[{"kind":"task","id":"invented","version":1}]'),
                             ('policy_config_hash','0'*64),('store_epoch',str(uuid.uuid4()))]:
            with self.subTest(column=column):
                f=self.historical();self.good(self.inspect(f));row=self.receipt_row(f)
                self.fault_sql(f,'UPDATE pm_contexts SET '+column+'=? WHERE context_id=?',(value,row['context_id']))
                self.incomplete(self.inspect(f))

    def test_exact_source_author_provenance_head_and_event_mirrors_refuse_corruption(self):
        for variant in ('author','provenance','head-status','event-action'):
            with self.subTest(variant=variant):
                f=self.historical();self.good(self.inspect(f))
                if variant=='author':
                    self.fault_sql(f,"UPDATE pm_versions SET author_json=? WHERE record_id='SAVED-BATCH'",('{"host_session_key":"foreign","agent_id":"root"}',))
                elif variant=='provenance':
                    self.fault_sql(f,"UPDATE pm_versions SET provenance_json=? WHERE record_id='SAVED-BATCH'",('{"origin":"invented"}',))
                elif variant=='head-status':
                    self.fault_sql(f,"UPDATE pm_records SET status='completed' WHERE record_id='SAVED-BATCH'")
                else:self.fault_sql(f,"UPDATE pm_changes SET action='deleted' WHERE receipt_id=?",(f.source_receipt,))
                self.incomplete(self.inspect(f))
