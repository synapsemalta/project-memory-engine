# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Checkpoint 04 actions/progress on fresh API-2 bootstrap. Faults are simulated.
No live providers or external effects; the independent witness registry is a test
embedding-application capability, not a model supplied or native attestation.
"""
from test_v620_m1 import M1Fixture, SCRIPTS
from test_v620_m2_bootstrap import BootstrapTests
from test_v620_m2_capture import CaptureTests
import contextlib, copy, hashlib, json, os, sqlite3, subprocess, sys, tempfile, time, unittest, uuid
from pathlib import Path
from unittest import mock

PROFILES=('local-direct','offline-copy')

class ActionProgressTests(M1Fixture):
 def fresh_captured(self,profile='local-direct'):
  b=BootstrapTests();self.addCleanup(b.doCleanups);f=b.fresh(profile)
  # Notice arrives before task creation; binding stays explicit.
  nr=f.core.execute('request_notice',self.notice(f));self.assertTrue(nr['ok'],nr)
  _,opened=b.opened(f)
  bound=f.core.execute('notice_bind',{'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
    'event_id':nr['data']['event_id'],'expected_envelope_sha256':nr['data']['envelope_sha256'],'task_run_id':f.identity['task_run_id'],'confirmed':True})
  self.assertTrue(bound['ok'],bound)
  cap=CaptureTests();capture=cap.capture_request(f);out=f.core.execute('request_capture',capture);self.assertTrue(out['ok'],out)
  f.active_request_id=capture['structured_request']['active_request_id'];return f
 def status(self,f,rid=None):return CaptureTests().status(f,rid)
 def current(self,f,rid=None):
  s=self.status(f,rid);self.assertIn('requests',s['data'],s)
  return next(x for x in s['data']['requests'] if x['ref']['id']==(rid or f.active_request_id))
 def request(self,f,**kw):
  return {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
   'task_run_id':f.identity['task_run_id'],'context_generation':f.identity['context_generation'],
   'active_request_ref':copy.deepcopy(self.current(f)['ref']),'budget':{'max_bytes':65536},'deadline_ms':10000,**kw}
 def plan_req(self,f,typ='artifact',output='batch-manifest',aid=None,**kw):
  b=self.current(f)['request'];conditions=[x for x in b['completion_conditions'] if x.get('output_id')==output]
  preds={k:v for x in conditions if x.get('validator')=='manifest_fields_equal' for k,v in x['expected'].items()}
  action={'action_id':aid or 'ACT-'+str(uuid.uuid4()),'action_type':typ,'output_refs':[output],
   'condition_refs':[x['condition_id'] for x in conditions],
   'original_operation_id':None if typ=='external_operation' else str(uuid.uuid4()),
   'external_key':'effect:'+str(uuid.uuid4()) if typ=='external_operation' else None,
   'may_external_effect':typ=='external_operation','expected':{'workflow_id':b['workflow_id'],'date_scope':copy.deepcopy(b['date_scope']),
    'scope':copy.deepcopy(b['scope']),'outputs':{output:preds}}}
  action.update(kw);return self.request(f,action=action,action_sha256=f.module.digest(action))
 def reserve(self,f,**kw):
  req=self.plan_req(f,**kw);out=f.core.execute('request_plan_action',req);self.assertTrue(out['ok'],out);return req,out
 def row(self,f,aid):return self.query(f,'SELECT * FROM pm_request_actions WHERE action_id=?',(aid,))[0]
 def observe_req(self,f,aid,*,state='unknown',evidence=None,complete=(),reason='Exact synthetic observation; no dispatch.'):
  b=self.current(f)['request'];return self.request(f,progress={'completed_stages':list(complete),
   'remaining_stages':[x for x in b['required_outputs'] if x not in complete],'next_action':'Continue remaining work; final completion is unavailable.'},
   action_observations=[{'action_id':aid,'expected_observation_revision':self.row(f,aid)['observation_revision'],
    'state':state,'reason':reason,'evidence':evidence or []}])
 def metadata(self,f,plan,oid='batch-manifest'):
  row=self.row(f,plan['action']['action_id']);r=json.loads(row['evidence_json'])['reservation']
  return {'project_id':f.identity2['project_id'],'store_epoch':f.identity2['store_epoch'],'task_run_id':f.identity['task_run_id'],
   'owner_key':r['owner_key'],'active_request_id':f.active_request_id,
   'intent_revision':r['creating_intent_revision'],'action_id':plan['action']['action_id'],'original_operation_id':plan['action']['original_operation_id'],
   'workflow_id':plan['action']['expected']['workflow_id'],'output_id':oid,
   'date_scope':plan['action']['expected']['date_scope'],'scope':plan['action']['expected']['scope']}
 def artifact(self,f,plan,path='batch.json',**meta_changes):
  obj={'memory_action':self.metadata(f,plan),'content':copy.deepcopy(plan['action']['expected']['outputs']['batch-manifest'])}
  obj['memory_action'].update(meta_changes)
  p=f.core.project_root/path;p.write_text(json.dumps(obj));raw=p.read_bytes()
  return p,{'type':'artifact','output_id':'batch-manifest','path':path,'sha256':hashlib.sha256(raw).hexdigest()}
 def external(self,f,plan,outcome='verified'):
  wid='OBS-'+str(uuid.uuid4());w={'witness_id':wid,'binding':self.metadata(f,plan),
   'external_key':plan['action']['external_key'],'outcome':outcome,'outputs':copy.deepcopy(plan['action']['expected']['outputs']['batch-manifest']),
   'result_sha256':hashlib.sha256(b'independently observed synthetic result').hexdigest()}
  f.core.action_evidence_registry={'test.synthetic':{'source_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),'witnesses':{wid:w}}}
  return {'type':'external_witness','output_id':'batch-manifest','verifier_id':'test.synthetic','witness_id':wid,'witness_sha256':f.module.digest(w)}
 def assert_receipt(self,f,r):
  self.assertIsNotNone(r['receipt_id'],r);row=self.query(f,'SELECT * FROM pm_commits WHERE receipt_id=?',(r['receipt_id'],))[0]
  self.assertEqual(row,r['data']['persisted_receipt']);self.assertEqual(json.loads(row['result_json']),r['data']['persisted_operation_result'])
  self.assertTrue(r['durable_committed']);self.assertFalse(r['retry_safe']);self.assertTrue(r['same_request_retry_safe']);return row
 def record(self,name,**data):
  p=os.environ.get('PM_M2_ACTION_OBSERVATIONS')
  if p:
   with open(p,'a') as out:out.write(json.dumps({'case':name,**data},default=str)+'\n')
 def steer(self,f,mode='cancel',**kw):
  c=CaptureTests();c.observe(f);r=c.capture_request(f,mode=mode,rid=f.active_request_id,**kw);out=f.core.execute('request_capture',r)
  self.assertTrue(out['ok'],out);return r,out

 def test_fresh_bootstrap_reservation_artifact_progress_status_no_completion(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);before=self.current(f);req,r=self.reserve(f);self.assert_receipt(f,r)
    self.assertEqual(self.current(f)['ref'],before['ref']);p,e=self.artifact(f,req)
    proof=self.observe_req(f,req['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest'])
    out=f.core.execute('request_progress',proof);self.assertTrue(out['ok'],out);self.assert_receipt(f,out)
    now=self.current(f);self.assertEqual(now['ref']['record_version'],before['ref']['record_version']+1)
    self.assertEqual(now['ref']['intent_revision'],before['ref']['intent_revision']);self.assertEqual(now['request']['lifecycle'],'active')
    self.assertEqual(now['request']['progress']['completed_stages'],['batch-manifest']);self.assertEqual(now['actions'][0]['state'],'verified')
    self.assertFalse(out['data']['mutation_ready']);self.assertFalse(out['data']['effect_executed']);self.assertFalse(out['data']['source_action_atomic_integration'])
    self.assertEqual(self.query(f,'SELECT state FROM pm_jobs WHERE receipt_id=?',(out['receipt_id'],)),[{'state':'queued'}])
    self.record('fresh-progress',profile=profile,reservation=r,progress=out,status=self.status(f),persisted=self.row(f,req['action']['action_id']))

 def test_reservation_replay_and_same_slot_keep_original_receipt_without_effects(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);req,out=self.reserve(f);before=self.sqlstate(f)
    for request in (dict(req,request_id=str(uuid.uuid4())),dict(req,operation_id=str(uuid.uuid4()),request_id=str(uuid.uuid4()))):
     r=f.core.execute('request_plan_action',request);self.assertTrue(r['ok'],r);self.assert_receipt(f,r)
     self.assertEqual(r['receipt_id'],out['receipt_id']);self.assertEqual(r['data']['persisted_operation_result'],out['data']['persisted_operation_result'])
     self.assertEqual(r['data']['original_operation_id'],req['operation_id']);self.assertTrue(r['replayed']);self.assertEqual(before,self.sqlstate(f))
    self.assertEqual(self.row(f,req['action']['action_id'])['observation_revision'],0)

 def test_reservation_conflict_slot_effect_key_and_control_operation(self):
  for profile in PROFILES:
   for conflict in ('slot','effect','operation','digest','control-uses-effect'):
    with self.subTest(profile=profile,conflict=conflict):
     f=self.fresh_captured(profile);req,r=self.reserve(f);bad=copy.deepcopy(req);bad['request_id']=str(uuid.uuid4())
     if conflict=='slot':bad['operation_id']=str(uuid.uuid4());bad['action']['original_operation_id']=str(uuid.uuid4())
     elif conflict=='effect':bad['operation_id']=str(uuid.uuid4());bad['action']['action_id']='ACT-'+str(uuid.uuid4())
     elif conflict=='operation':bad['action']['original_operation_id']=str(uuid.uuid4())
     elif conflict=='digest':bad['action_sha256']='0'*64
     else:bad['operation_id']=req['action']['original_operation_id'];bad['action']['action_id']='ACT-'+str(uuid.uuid4());bad['action']['original_operation_id']=str(uuid.uuid4())
     if conflict!='digest':bad['action_sha256']=f.module.digest(bad['action'])
     before=self.sqlstate(f);out=f.core.execute('request_plan_action',bad);self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

 def test_external_effect_key_cannot_be_reused_in_another_action_or_request(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);req,_=self.reserve(f,typ='external_operation');old_key=req['action']['external_key']
    bad=self.plan_req(f,typ='external_operation',external_key=old_key);before=self.sqlstate(f)
    out=f.core.execute('request_plan_action',bad);self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))
    c=CaptureTests();c.observe(f);cr=c.capture_request(f,mode='additional',select_new=True);out=f.core.execute('request_capture',cr);self.assertTrue(out['ok'],out)
    f.active_request_id=cr['structured_request']['active_request_id'];bad=self.plan_req(f,typ='external_operation',external_key=old_key)
    self.assertEqual(f.core.execute('request_plan_action',bad)['error']['code'],'IDEMPOTENCY_KEY_REUSE')

 def test_action_expected_dates_workflow_scope_outputs_and_conditions_are_not_weakened(self):
  for profile in PROFILES:
   for key in ('date_scope','workflow_id','scope','outputs','conditions'):
    with self.subTest(profile=profile,key=key):
     f=self.fresh_captured(profile);r=self.plan_req(f)
     if key=='date_scope':r['action']['expected'][key]['start']='2026-09-14'
     elif key=='workflow_id':r['action']['expected'][key]='old-week'
     elif key=='scope':r['action']['expected'][key]['task_id']='other'
     elif key=='outputs':r['action']['expected'][key]['batch-manifest']['state']='scheduled'
     else:r['action']['condition_refs']=[]
     r['action_sha256']=f.module.digest(r['action']);before=self.sqlstate(f);out=f.core.execute('request_plan_action',r)
     self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

 def test_unknown_external_then_independent_reconciliation_no_dispatch_or_new_effect(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);r,_=self.reserve(f,typ='external_operation');aid=r['action']['action_id']
    with mock.patch.object(f.core,'provider',side_effect=AssertionError('no provider call')):
     unknown=f.core.execute('request_progress',self.observe_req(f,aid));self.assertTrue(unknown['ok'],unknown)
     self.assertEqual(self.row(f,aid)['state'],'unknown');key=self.row(f,aid)['external_key'];creating=self.row(f,aid)['intent_revision']
     e=self.external(f,r);obs=self.observe_req(f,aid,state='verified',evidence=[e],complete=['batch-manifest']);out=f.core.execute('request_progress',obs)
     self.assertTrue(out['ok'],out);self.assert_receipt(f,out);self.assertFalse(out['data']['external_action_authorized'])
     row=self.row(f,aid);self.assertEqual(row['external_key'],key);self.assertEqual(row['intent_revision'],creating);self.assertEqual(row['observation_revision'],2)
     before=self.sqlstate(f);again=f.core.execute('request_progress',obs);self.assertTrue(again['ok'],again);self.assertEqual(before,self.sqlstate(f));self.assertEqual(out['receipt_id'],again['receipt_id'])
     self.record('external-reconcile',profile=profile,unknown=unknown,result=out,action=row)

 def test_missing_forged_or_wrong_key_external_witness_preserves_unknown(self):
  for profile in PROFILES:
   for variant in ('missing','hash','key','date','caller-body'):
    with self.subTest(profile=profile,variant=variant):
     f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='external_operation');aid=plan['action']['action_id']
     self.assertTrue(f.core.execute('request_progress',self.observe_req(f,aid))['ok']);e=self.external(f,plan)
     registry=f.core.action_evidence_registry;w=registry['test.synthetic']['witnesses'][e['witness_id']]
     if variant=='missing':f.core.action_evidence_registry={}
     elif variant=='hash':e['witness_sha256']='0'*64
     elif variant=='key':w['external_key']='effect:other';e['witness_sha256']=f.module.digest(w)
     elif variant=='date':w['binding']['date_scope']['start']='2026-09-14';e['witness_sha256']=f.module.digest(w)
     else:e['witness_body']=w
     req=self.observe_req(f,aid,state='verified',evidence=[e],complete=['batch-manifest']);before=self.sqlstate(f);out=f.core.execute('request_progress',req)
     self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f));self.assertEqual(self.row(f,aid)['state'],'unknown')

 def test_artifact_wrong_owner_request_workflow_date_operation_and_contents_refuse(self):
  for profile in PROFILES:
   for key in ('owner_key','active_request_id','workflow_id','date_scope','original_operation_id','content'):
    with self.subTest(profile=profile,key=key):
     f=self.fresh_captured(profile);plan,_=self.reserve(f);p,e=self.artifact(f,plan);value=json.loads(p.read_text())
     if key=='content':value['content']['start']='2026-09-14'
     elif key=='date_scope':value['memory_action'][key]['start']='2026-09-14'
     else:value['memory_action'][key]='0'*64 if key=='owner_key' else 'wrong'
     p.write_text(json.dumps(value));e['sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
     before=self.sqlstate(f);out=f.core.execute('request_progress',self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest']))
     self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

 def test_old_foreign_invented_and_wrong_date_receipts_are_explicitly_unavailable(self):
  for profile in PROFILES:
   for variant in ('bootstrap','capture','invented','foreign','old-date'):
    with self.subTest(profile=profile,variant=variant):
     f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='source_operation');aid=plan['action']['action_id']
     receipt=self.query(f,'SELECT * FROM pm_commits ORDER BY committed_at_ms')[0]['receipt_id']
     e={'type':'source_receipt','receipt_id':receipt if variant!='invented' else 'RCPT-'+str(uuid.uuid4()),'output_id':'batch-manifest',
        'date':'2026-09-14' if variant=='old-date' else '2026-09-21','owner':'other' if variant=='foreign' else 'same'}
     before=self.sqlstate(f);out=f.core.execute('request_progress',self.observe_req(f,aid,state='committed',evidence=[e]))
     self.assertEqual(out['error']['code'],'VALIDATION_ERROR',out);self.assertEqual(before,self.sqlstate(f))

 def test_progress_is_immutable_record_cas_not_new_intent_and_replays_exactly(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);plan,_=self.reserve(f);aid=plan['action']['action_id'];before=self.current(f)['ref']
    req=self.observe_req(f,aid);out=f.core.execute('request_progress',req);self.assertTrue(out['ok'],out)
    current=self.current(f)['ref'];self.assertEqual(current['record_version'],before['record_version']+1)
    for k in ('intent_revision','input_revision','binding_revision'):self.assertEqual(current[k],before[k])
    stored=self.sqlstate(f);again=f.core.execute('request_progress',{**req,'request_id':str(uuid.uuid4())});self.assertTrue(again['ok'],again);self.assertEqual(stored,self.sqlstate(f))
    bad={**req,'operation_id':str(uuid.uuid4())};out=f.core.execute('request_progress',bad);self.assertEqual(out['error']['code'],'STALE_REQUEST')
    newer=self.observe_req(f,aid);out=f.core.execute('request_progress',newer);self.assertTrue(out['ok'],out);self.assertEqual(self.current(f)['ref']['record_version'],current['record_version']+1)
    rows=self.query(f,'SELECT * FROM pm_versions WHERE record_id=? ORDER BY version',(f.active_request_id,));self.assertEqual(len(rows),3)
    self.assertEqual(json.loads(rows[1]['payload_json'])['content']['request']['intent_revision'],1)

 def test_pending_new_input_and_cancel_replace_pause_block_new_controls_not_history(self):
  for profile in PROFILES:
   for mode in ('pending','pause','cancel','replace'):
    with self.subTest(profile=profile,mode=mode):
     f=self.fresh_captured(profile);plan,old=self.reserve(f);req=self.observe_req(f,plan['action']['action_id'])
     if mode=='pending':CaptureTests().observe(f)
     else:self.steer(f,mode=mode,**({'select_new':True,'body':CaptureTests().body(f)} if mode=='replace' else {}))
     before=self.sqlstate(f);out=f.core.execute('request_progress',req);self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))
     hist=f.core.execute('request_plan_action',plan);self.assertTrue(hist['ok'],hist);self.assert_receipt(f,hist)
     self.assertFalse(hist['data']['applies_to_active_request']);self.assertTrue(hist['data']['historical_operation_only']);self.assertEqual(before,self.sqlstate(f))

 def test_wrong_record_intent_input_binding_generation_owner_task_epoch_refuse(self):
  for profile in PROFILES:
   for key in ('record_version','intent_revision','input_revision','binding_revision','context_generation','agent_id','task_run_id','store_epoch'):
    with self.subTest(profile=profile,key=key):
     f=self.fresh_captured(profile);plan,_=self.reserve(f);req=self.observe_req(f,plan['action']['action_id'])
     if key in req['active_request_ref']:req['active_request_ref'][key]+=1
     elif key=='context_generation':req[key]+=1
     else:req[key]='wrong-identity'
     before=self.sqlstate(f);out=f.core.execute('request_progress',req);self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

 def test_stale_observation_revision_and_old_creating_intent_refuse(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);plan,_=self.reserve(f);aid=plan['action']['action_id'];r=self.observe_req(f,aid)
    self.assertTrue(f.core.execute('request_progress',r)['ok']);r['operation_id']=str(uuid.uuid4());r['active_request_ref']=self.current(f)['ref']
    self.assertEqual(f.core.execute('request_progress',r)['error']['code'],'STALE_ACTION')
    body=CaptureTests().body(f,rid=f.active_request_id);body['objective']='Same workflow, explicit correction.'
    self.steer(f,'revise',body=body);r=self.observe_req(f,aid);before=self.sqlstate(f)
    out=f.core.execute('request_progress',r);self.assertEqual(out['error']['code'],'STALE_REQUEST');self.assertEqual(before,self.sqlstate(f))

 def test_artifact_changed_between_preparation_and_acceptance_rolls_back(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);plan,_=self.reserve(f);p,e=self.artifact(f,plan);req=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest']);before=self.sqlstate(f)
    def race(n,c,d):
     if n=='m2_action_evidence_prepared':p.write_text(p.read_text()+' ')
    f.core.fault_hook=race;out=f.core.execute('request_progress',req);f.core.fault_hook=None
    self.assertEqual(out['error']['code'],'STALE_EVIDENCE',out);self.assertEqual(before,self.sqlstate(f))

 def test_new_notice_during_preparation_prevents_progress(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);plan,_=self.reserve(f);p,e=self.artifact(f,plan);req=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e])
    original_action=self.row(f,plan['action']['action_id']);versions=self.query(f,'SELECT * FROM pm_versions WHERE record_id=?',(f.active_request_id,))
    def race(n,c,d):
     if n=='m2_action_evidence_prepared':
      notice=self.notice(f,observation={'task_run_id':f.identity['task_run_id']});self.assertTrue(self.invoke_child(f,'request_notice',notice)['ok'])
    f.core.fault_hook=race;out=f.core.execute('request_progress',req);f.core.fault_hook=None
    self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING');self.assertEqual(self.row(f,plan['action']['action_id']),original_action)
    self.assertEqual(self.query(f,'SELECT * FROM pm_versions WHERE record_id=?',(f.active_request_id,)),versions)

 def test_artifact_read_occurs_without_database_or_owner_ownership(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);plan,_=self.reserve(f);p,e=self.artifact(f,plan);req=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e]);seen=[]
    def barrier(n,c,d):
     if n=='m2_action_evidence_prepared':
      # A separately spawned client can read this same owner's request and commit
      # an unrelated owner's metadata notice before returning from the barrier.
      q={**CaptureTests().req(f),'budget':{'max_bytes':65536}};self.assertTrue(self.invoke_child(f,'request_status',q)['ok'])
      notice=self.notice(f);notice['host_session_key']='portable:independent';self.assertTrue(self.invoke_child(f,'request_notice',notice)['ok']);seen.append(1)
    f.core.fault_hook=barrier;out=f.core.execute('request_progress',req);f.core.fault_hook=None
    self.assertTrue(out['ok'],out);self.assertEqual(seen,[1])

 def test_external_registry_change_before_acceptance_refuses(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='external_operation');e=self.external(f,plan)
    req=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e]);before=self.sqlstate(f)
    def race(n,c,d):
     if n=='m2_action_evidence_prepared':c.action_evidence_registry={}
    f.core.fault_hook=race;out=f.core.execute('request_progress',req);f.core.fault_hook=None
    self.assertEqual(out['error']['code'],'STALE_EVIDENCE');self.assertEqual(before,self.sqlstate(f))

 def test_explicit_reuse_preserves_original_identity_and_rechecks_new_conditions(self):
  for profile in PROFILES:
   for wrong_date in (False,True):
    with self.subTest(profile=profile,wrong_date=wrong_date):
     f=self.fresh_captured(profile);old_plan,_=self.reserve(f);p,e=self.artifact(f,old_plan);aid=old_plan['action']['action_id']
     self.assertTrue(f.core.execute('request_progress',self.observe_req(f,aid,state='verified',evidence=[e],complete=['batch-manifest']))['ok'])
     old=self.row(f,aid);old_request=f.active_request_id
     c=CaptureTests();c.observe(f);body=c.body(f)
     if wrong_date:
      body['date_scope']['start']='2026-09-22';body['completion_conditions'][0]['expected']['start']='2026-09-22'
     cr=c.capture_request(f,mode='additional',body=body,select_new=True);r=f.core.execute('request_capture',cr);self.assertTrue(r['ok'],r);f.active_request_id=body['active_request_id']
     plan,_=self.reserve(f);reuse={**e,'reuse_from':{'active_request_id':old_request,'intent_revision':old['intent_revision'],'action_id':aid,'payload_sha256':old['payload_sha256']}}
     req=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[reuse],complete=['batch-manifest'])
     before=self.sqlstate(f);out=f.core.execute('request_progress',req)
     if wrong_date:self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))
     else:self.assertTrue(out['ok'],out)
     self.assertEqual(self.row(f,aid),old)

 def test_no_implicit_reuse_or_filename_only_success(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);old,_=self.reserve(f);p,e=self.artifact(f,old);new,_=self.reserve(f)
    r=f.core.execute('request_progress',self.observe_req(f,new['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest']))
    self.assertFalse(r['ok']);self.assertEqual(self.row(f,new['action']['action_id'])['state'],'planned')
    e['sha256']='0'*64;self.assertFalse(f.core.execute('request_progress',self.observe_req(f,old['action']['action_id'],state='verified',evidence=[e]))['ok'])

 def test_progress_preserves_other_request_versions_and_knowledge_contexts(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);other=f.active_request_id;c=CaptureTests();c.observe(f);r=c.capture_request(f,mode='additional',select_new=True)
    self.assertTrue(f.core.execute('request_capture',r)['ok']);f.active_request_id=r['structured_request']['active_request_id']
    prior=self.query(f,'SELECT * FROM pm_versions WHERE record_id=?',(other,));contexts=self.query(f,'SELECT * FROM pm_contexts');bindings=self.query(f,'SELECT * FROM pm_request_bindings')
    plan,_=self.reserve(f);self.assertTrue(f.core.execute('request_progress',self.observe_req(f,plan['action']['action_id']))['ok'])
    self.assertEqual(prior,self.query(f,'SELECT * FROM pm_versions WHERE record_id=?',(other,)));self.assertEqual(contexts,self.query(f,'SELECT * FROM pm_contexts'));self.assertEqual(bindings,self.query(f,'SELECT * FROM pm_request_bindings'))

 def test_before_commit_rolls_back_reservation_and_progress_atomically(self):
  for profile in PROFILES:
   for op,point in [('request_plan_action','m2_action_reserved'),('request_progress','m2_action_observation_written'),('request_progress','m2_progress_written'),('request_progress','m2_action_before_commit')]:
    with self.subTest(profile=profile,op=op,point=point):
     f=self.fresh_captured(profile)
     if op=='request_plan_action':req=self.plan_req(f)
     else:plan,_=self.reserve(f);req=self.observe_req(f,plan['action']['action_id'])
     before=self.sqlstate(f)
     def fault(n,c,d):
      if n==point:raise OSError('injected precommit refusal')
     f.core.fault_hook=fault;out=f.core.execute(op,req);f.core.fault_hook=None
     self.assertFalse(out['ok']);self.assertFalse(out['durable_committed']);self.assertIsNone(out.get('receipt_id'));self.assertEqual(before,self.sqlstate(f))

 def test_known_postcommit_failure_and_exact_replay_preserve_stored_result(self):
  for profile in PROFILES:
   for op in ('request_plan_action','request_progress'):
    for point in ('after_commit','m2_action_after_commit'):
     with self.subTest(profile=profile,op=op,point=point):
      f=self.fresh_captured(profile)
      if op=='request_plan_action':req=self.plan_req(f)
      else:plan,_=self.reserve(f);req=self.observe_req(f,plan['action']['action_id'])
      def fault(n,c,d):
       if n==point:raise OSError('injected known committed observer failure')
      f.core.fault_hook=fault;out=f.core.execute(op,req);f.core.fault_hook=None
      self.assertFalse(out['ok']);self.assert_receipt(f,out);before=self.sqlstate(f)
      replay=f.core.execute(op,req);self.assertTrue(replay['ok'],replay);self.assert_receipt(f,replay);self.assertEqual(out['receipt_id'],replay['receipt_id']);self.assertEqual(before,self.sqlstate(f))
      self.record('known-outcome',profile=profile,op=op,point=point,initial=out,replay=replay)

 def test_unknown_landed_unlanded_publication_preserves_identity_and_recovers(self):
  for profile in PROFILES:
   for landed in (False,True):
    for op in ('request_plan_action','request_progress'):
     with self.subTest(profile=profile,landed=landed,op=op):
      f=self.fresh_captured(profile)
      if op=='request_plan_action':req=self.plan_req(f)
      else:plan,_=self.reserve(f);req=self.observe_req(f,plan['action']['action_id'])
      rawconn=f.core.connection
      @contextlib.contextmanager
      def uncertain(**kwargs):
       if not kwargs.get('write'): 
        with rawconn(**kwargs) as conn:yield conn
        return
       if landed:
        with rawconn(**kwargs) as conn:yield conn
        raise f.module.PMError('COMMIT_UNKNOWN','injected landed publication uncertainty',commit_state='unknown')
       with rawconn(**kwargs) as conn:
        yield conn
        raise f.module.PMError('COMMIT_UNKNOWN','injected unlanded uncertainty',commit_state='unknown')
      with mock.patch.object(f.core,'connection',uncertain):out=f.core.execute(op,req)
      self.assertFalse(out['ok']);self.assertEqual(out['commit_state'],'unknown',out);self.assertIsNone(out['durable_committed']);self.assertIsNone(out.get('receipt_id'))
      replay=f.core.execute(op,req);self.assertTrue(replay['ok'],replay);self.assert_receipt(f,replay)
      self.assertEqual(self.query(f,'SELECT count(*) n FROM pm_commits WHERE operation_id=?',(req['operation_id'],))[0]['n'],1)
      self.record('uncertain-outcome',profile=profile,op=op,landed=landed,initial=out,replay=replay)

 def test_historical_receipt_is_known_even_when_empty_replay_transaction_is_unknown(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);req,old=self.reserve(f);raw=f.core.connection;once=[]
    @contextlib.contextmanager
    def uncertain(**kwargs):
     with raw(**kwargs) as conn:yield conn
     if not kwargs.get('write') and not once and getattr(getattr(getattr(f.core,'_m2_foundation',None),'request_control',None),'receipt',None) is not None:once.append(1);raise f.module.PMError('COMMIT_UNKNOWN','injected read-finalization uncertainty after authenticated receipt',commit_state='unknown')
    with mock.patch.object(f.core,'connection',uncertain):out=f.core.execute('request_plan_action',req)
    self.assertFalse(out['ok']);self.assert_receipt(f,out);self.assertEqual(old['receipt_id'],out['receipt_id']);self.assertEqual(out['data']['current_transaction_outcome'],'unknown')

 def test_replay_does_not_reopen_removed_artifact_or_adopt_later_intent(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);plan,_=self.reserve(f);p,e=self.artifact(f,plan);req=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[e],complete=['batch-manifest'])
    out=f.core.execute('request_progress',req);self.assertTrue(out['ok'],out);p.unlink();CaptureTests().observe(f);before=self.sqlstate(f)
    replay=f.core.execute('request_progress',req);self.assertTrue(replay['ok'],replay);self.assert_receipt(f,replay);self.assertFalse(replay['data']['applies_to_active_request']);self.assertEqual(before,self.sqlstate(f))

 def test_injected_ftseventjob_failure_leaves_no_partial_progress(self):
  for profile in PROFILES:
   for point in ('_keyword','_enqueue','_event'):
    with self.subTest(profile=profile,point=point):
     f=self.fresh_captured(profile);plan,_=self.reserve(f);req=self.observe_req(f,plan['action']['action_id']);before=self.sqlstate(f)
     with mock.patch.object(f.core,point,side_effect=OSError('injected atomic component failure')):out=f.core.execute('request_progress',req)
     self.assertFalse(out['ok']);self.assertEqual(before,self.sqlstate(f))

 def test_deadline_clock_and_fence_checks_refuse_without_new_authority(self):
  for profile in PROFILES:
   for variant in ('deadline','clock','foreign-fence'):
    with self.subTest(profile=profile,variant=variant):
     f=self.fresh_captured(profile);plan,_=self.reserve(f);req=self.observe_req(f,plan['action']['action_id'])
     if variant=='clock':f.core.clock=lambda:1
     elif variant=='foreign-fence':
      CaptureTests().mutate_db(f,'INSERT INTO pm_leases(task_id,owner_task_run_id,fence,expires_at_ms,updated_at_ms) VALUES(?,?,?,?,?)',('TASK-A',f.identity['task_run_id'],3,int(time.time()*1000)+90000,int(time.time()*1000)))
      req['task_fence']=2
     before=self.sqlstate(f)
     if variant=='deadline':
      def fault(n,c,d):
       if n=='m2_action_evidence_prepared':c.deadline=time.monotonic()-1
      f.core.fault_hook=fault
     out=f.core.execute('request_progress',req);f.core.fault_hook=None
     self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

 def test_unfinished_routes_remain_blocked_and_no_generic_completion_flags(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);plan,_=self.reserve(f);req=self.observe_req(f,plan['action']['action_id']);before=self.sqlstate(f)
    for op in ('commit_memory','request_complete','resume_task','prepare_context','checkpoint_task','task_claim','task_close','context_reset','jobs_run','maintenance','restore_project'):
     out=f.core.execute(op,self.request(f));self.assertFalse(out['ok'],(op,out));self.assertFalse(out['data']['mutation_ready'])
    req['progress']['completed']=True;self.assertFalse(f.core.execute('request_progress',req)['ok']);self.assertEqual(before,self.sqlstate(f))
    old=f.req(operation_id=str(uuid.uuid4()));self.assertFalse(f.core.execute('request_progress',old)['ok'])

 def test_privacy_unsafe_ids_paths_and_oversize_conditions_fail_before_write(self):
  for profile in PROFILES:
   for field in ('external_key','predicate','next_action','path'):
    with self.subTest(profile=profile,field=field):
     f=self.fresh_captured(profile)
     if field in ('external_key','predicate'):
      req=self.plan_req(f,typ='external_operation');op='request_plan_action'
      if field=='external_key':req['action'][field]='token:00000000-0000-4000-8000-000000000000'
      else:req['action']['expected']['outputs']['batch-manifest']['password']='synthetic-secret'
      req['action_sha256']=f.module.digest(req['action'])
     else:
      plan,_=self.reserve(f);req=self.observe_req(f,plan['action']['action_id']);op='request_progress'
      if field=='next_action':req['progress']['next_action']='token:00000000-0000-4000-8000-000000000000'
      else:req['action_observations'][0].update(state='verified',evidence=[{'type':'artifact','output_id':'batch-manifest','path':'../escape.json','sha256':'0'*64}])
     before=self.sqlstate(f);out=f.core.execute(op,req);self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

 def test_budget_limits_never_silently_truncate_request_or_receipt(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);req=self.plan_req(f);req['budget']={'max_bytes':2048};before=self.sqlstate(f)
    out=f.core.execute('request_plan_action',req);self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f));self.assertEqual(out['error']['code'],'CONTEXT_INCOMPLETE')
    req['budget']={'max_bytes':65536};out=f.core.execute('request_plan_action',req);self.assertTrue(out['ok'],out)
    replay=f.core.execute('request_plan_action',{**req,'budget':{'max_bytes':2048}});self.assertFalse(replay['ok']);self.assertTrue(replay['durable_committed']);self.assertEqual(replay['receipt_id'],out['receipt_id'])

 def concurrently(self,f,operation,requests):
  code="""import sys,json
sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V
r=json.loads(sys.stdin.readline());print('READY',flush=True);sys.stdin.readline()
c=V.Core(L,sys.argv[2],direct_io=sys.argv[3]=='local-direct');print(json.dumps(c.execute(sys.argv[4],r)),flush=True)
"""
  children=[]
  try:
   for req in requests:
    p=subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),f.core.profile(),operation],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    p.stdin.write(json.dumps(req)+'\n');p.stdin.flush();children.append(p)
   for p in children:self.assertEqual(p.stdout.readline().strip(),'READY')
   for p in children:p.stdin.write('GO\n');p.stdin.flush()
   results=[]
   for p in children:
    out,err=p.communicate(timeout=25);self.assertEqual(p.returncode,0,err);results.append(json.loads(out))
   self.record('concurrent',profile=f.core.profile(),operation=operation,pids=[p.pid for p in children],results=results)
   return results
  finally:
   for p in children:
    if p.poll() is None:p.kill();p.wait()

 def test_independent_process_identical_reservations_have_single_durable_receipt(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);r=self.plan_req(f);out=self.concurrently(f,'request_plan_action',[r,{**r,'request_id':str(uuid.uuid4())}])
    self.assertTrue(all(x['ok'] for x in out),out);self.assertEqual(out[0]['receipt_id'],out[1]['receipt_id'])
    self.assertEqual(len(self.query(f,'SELECT * FROM pm_request_actions')),1)
    self.assertEqual(self.query(f,'SELECT count(*) n FROM pm_commits WHERE operation_type=?',('request_plan_action',))[0]['n'],1)

 def test_independent_process_conflicting_reservations_accept_exactly_one(self):
  for profile in PROFILES:
   for kind in ('same-operation','same-slot','same-effect'):
    with self.subTest(profile=profile,kind=kind):
     f=self.fresh_captured(profile);a=self.plan_req(f);b=copy.deepcopy(a);b['request_id']=str(uuid.uuid4())
     if kind!='same-operation':b['operation_id']=str(uuid.uuid4())
     if kind=='same-effect':b['action']['action_id']='ACT-'+str(uuid.uuid4())
     else:b['action']['original_operation_id']=str(uuid.uuid4())
     b['action_sha256']=f.module.digest(b['action']);rs=self.concurrently(f,'request_plan_action',[a,b])
     self.assertEqual(sum(x['ok'] for x in rs),1,rs);self.assertEqual(len(self.query(f,'SELECT * FROM pm_request_actions')),1)
     self.assertEqual(next(x for x in rs if not x['ok'])['error']['code'],'IDEMPOTENCY_KEY_REUSE')

 def test_independent_process_progress_retries_and_competing_cas(self):
  for profile in PROFILES:
   for same_operation in (True,False):
    with self.subTest(profile=profile,same_operation=same_operation):
     f=self.fresh_captured(profile);plan,_=self.reserve(f);a=self.observe_req(f,plan['action']['action_id']);b=copy.deepcopy(a);b['request_id']=str(uuid.uuid4())
     if not same_operation:b['operation_id']=str(uuid.uuid4())
     rs=self.concurrently(f,'request_progress',[a,b]);self.assertEqual(sum(x['ok'] for x in rs),2 if same_operation else 1,rs)
     self.assertEqual(self.row(f,plan['action']['action_id'])['observation_revision'],1)
     self.assertEqual(self.current(f)['ref']['record_version'],2)
     if same_operation:self.assertEqual(rs[0]['receipt_id'],rs[1]['receipt_id'])

 def test_typed_cli_reservation_progress_and_fail_closed_legacy(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);req=self.plan_req(f)
    flags=['--direct-io'] if profile=='local-direct' else ['--no-direct-io']
    for op,request in [('request_plan_action',req),('request_progress',None)]:
     request=request or self.observe_req(f,req['action']['action_id'])
     argv=[sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(f.db),op,'--request-json','-',*flags]
     p=subprocess.run(argv,input=json.dumps(request),capture_output=True,text=True,timeout=25)
     self.record('cli-attempt',profile=profile,command=argv,request=request,returncode=p.returncode,stdout=p.stdout,stderr=p.stderr)
     self.assertEqual(p.returncode,0,p.stderr);out=json.loads(p.stdout);self.assertTrue(out['ok'],out)
     replay=f.core.execute(op,request);self.assertTrue(replay['replayed']);self.assertEqual(replay['receipt_id'],out['receipt_id'])
    legacy=[sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(f.db),'upsert_task','--id','UNBOUND','--summary','Must not write',*flags]
    p=subprocess.run(legacy,capture_output=True,text=True,timeout=25)
    self.assertNotEqual(p.returncode,0);self.assertFalse(self.query(f,"SELECT * FROM tasks WHERE task_id='UNBOUND'"))

 def test_multiple_observations_fail_atomically_if_second_witness_wrong(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);a,_=self.reserve(f);b,_=self.reserve(f);p,ea=self.artifact(f,a,'first.json');p,eb=self.artifact(f,b,'second.json')
    obj=json.loads(p.read_text());obj['content']['state']='wrong';p.write_text(json.dumps(obj));eb['sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
    req=self.observe_req(f,a['action']['action_id'],state='verified',evidence=[ea]);req['action_observations']+=self.observe_req(f,b['action']['action_id'],state='verified',evidence=[eb])['action_observations']
    before=self.sqlstate(f);out=f.core.execute('request_progress',req);self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

 def test_all_outputs_observed_still_not_request_completion_or_final_inventory(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);b=self.current(f)['request'];r=self.plan_req(f)
    a=r['action'];a['output_refs']=list(b['required_outputs']);a['condition_refs']=[c['condition_id'] for c in b['completion_conditions']]
    a['expected']['outputs'].update(catalogue={'captured':True},**{'draft-batch':{'drafts':3}});r['action_sha256']=f.module.digest(a)
    out=f.core.execute('request_plan_action',r);self.assertTrue(out['ok'],out);proof=[]
    for oid in a['output_refs']:
     p=f.core.project_root/(oid+'.json');p.write_text(json.dumps({'memory_action':self.metadata(f,r,oid),'content':a['expected']['outputs'][oid]}))
     proof.append({'type':'artifact','output_id':oid,'path':p.name,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()})
    req=self.observe_req(f,a['action_id'],state='verified',evidence=proof,complete=a['output_refs']);out=f.core.execute('request_progress',req);self.assertTrue(out['ok'],out)
    self.assertEqual(self.current(f)['request']['progress']['remaining_stages'],[]);self.assertEqual(self.current(f)['request']['lifecycle'],'active')
    self.assertEqual(out['data']['completion_state'],'unverified');self.assertFalse(out['data']['mutation_ready'])
    self.assertEqual(self.query(f,'SELECT state FROM pm_jobs WHERE receipt_id=?',(out['receipt_id'],)),[{'state':'queued'}])

 def test_changed_current_action_mirror_is_rejected_against_immutable_history(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);r,_=self.reserve(f);aid=r['action']['action_id'];self.assertTrue(f.core.execute('request_progress',self.observe_req(f,aid))['ok'])
    CaptureTests().mutate_db(f,"UPDATE pm_request_actions SET state='verified' WHERE action_id=?",(aid,))
    out=self.status(f);self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'RECOVERY_REQUIRED')

 def test_real_process_exit_before_commit_and_after_commit_recover_same_operation(self):
  for profile in PROFILES:
   for point in ('m2_action_before_commit','m2_action_after_commit'):
    with self.subTest(profile=profile,point=point):
     f=self.fresh_captured(profile);r=self.plan_req(f)
     code="""import sys,json,os
sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V
c=V.Core(L,sys.argv[2],direct_io=sys.argv[3]=='local-direct',fault_hook=lambda n,c,d:os._exit(87) if n==sys.argv[4] else None)
c.execute('request_plan_action',json.loads(sys.argv[5]))
"""
     p=subprocess.run([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),profile,point,json.dumps(r)],capture_output=True,text=True,timeout=25)
     self.assertEqual(p.returncode,87);observed=self.query(f,'SELECT * FROM pm_request_actions');self.assertEqual(len(observed),1 if point.endswith('after_commit') else 0)
     out=f.core.execute('request_plan_action',r);self.assertTrue(out['ok'],out);self.assert_receipt(f,out);self.assertEqual(len(self.query(f,'SELECT * FROM pm_request_actions')),1)
     self.record('process-exit',profile=profile,point=point,pid_returncode=p.returncode,recovered=out)

 def test_original_reservation_receipt_authenticates_rehashed_action_mirror(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);a,_=self.reserve(f);row=self.row(f,a['action']['action_id']);d=json.loads(row['evidence_json'])
    d['reservation']['action']['expected']['outputs']['batch-manifest']['forged']='changed'
    CaptureTests().mutate_db(f,'UPDATE pm_request_actions SET evidence_json=?,payload_sha256=? WHERE action_id=?',
     (f.module.canonical(d),f.module.digest(d['reservation']),a['action']['action_id']))
    # Explicit fixture corruption through the inherited test helper, not a public write path.
    s=self.status(f);self.assertFalse(s['ok']);self.assertEqual(s['error']['code'],'RECOVERY_REQUIRED',s)

 def test_artifact_symlink_missing_wrong_hash_and_raw_content_are_not_proof(self):
  for profile in PROFILES:
   for variant in ('symlink','missing','hash','raw-content'):
    with self.subTest(profile=profile,variant=variant):
     f=self.fresh_captured(profile);a,_=self.reserve(f);p,e=self.artifact(f,a);aid=a['action']['action_id']
     if variant=='symlink':
      dest=p.with_name('actual.json');p.rename(dest);p.symlink_to(dest)
     if variant=='missing':p.unlink()
     if variant=='hash':e['sha256']='0'*64
     if variant=='raw-content':
      p.write_text(json.dumps({'content':{'state':'ready'}}));e['sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
     before=self.sqlstate(f);r=f.core.execute('request_progress',self.observe_req(f,aid,state='verified',evidence=[e]));self.assertFalse(r['ok'],r);self.assertEqual(before,self.sqlstate(f))

 def test_source_intention_can_be_reserved_but_receipt_adoption_and_effect_dispatch_stay_blocked(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh_captured(profile);before_sources=self.query(f,'SELECT * FROM tasks');a,r=self.reserve(f,typ='source_operation')
    self.assertEqual(before_sources,self.query(f,'SELECT * FROM tasks'));self.assertFalse(r['data']['effect_executed'])
    self.assertFalse(r['data']['source_action_atomic_integration'])
    before=self.sqlstate(f);request=self.observe_req(f,a['action']['action_id'],state='committed',evidence=[{'type':'source_receipt','output_id':'batch-manifest','receipt_id':r['receipt_id']}])
    out=f.core.execute('request_progress',request);self.assertEqual(out['error']['code'],'VALIDATION_ERROR');self.assertEqual(before,self.sqlstate(f))
