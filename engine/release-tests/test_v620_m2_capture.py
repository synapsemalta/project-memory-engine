# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Fresh M2 slice: real disposable stores, injected faults labelled in results.

These tests do not claim native hooks, external effect execution or full recovery.
"""
from test_v620_m1 import M1Fixture, SCRIPTS
from test_v610_migration import StoreFixture
import contextlib
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest import mock

PROFILES=('local-direct','offline-copy')

class CaptureTests(M1Fixture):
 def req(self,f,**kw):
  return {'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,'task_run_id':f.identity['task_run_id'],**kw}
 def status(self,f,rid=None):
  return f.core.execute('request_status',self.req(f,**({'active_request_id':rid} if rid else {})))
 def observe(self,f,**kw):
  req=self.notice(f,observation={'task_run_id':f.identity['task_run_id']},**kw)
  r=f.core.execute('request_notice',req);self.assertTrue(r['ok'],r);return req,r
 def body(self,f,rid=None,workflow='weekly-batch-2026-09-21'):
  return {'request_format':1,'active_request_id':rid or 'REQ-'+str(uuid.uuid4()),'workflow_id':workflow,
    'objective':'Prepare the weekly batch for 21–27 September 2026; do not publish.',
    'date_scope':{'start':'2026-09-21','end':'2026-09-27','end_inclusive':True,'timezone':'Europe/Malta',
     'source_wording':'21–27 September','resolution':'explicit_fixture'},
    'scope':{'task_id':'TASK-A','worktree_id':'WT-main','branch_ref':None},
    'required_outputs':['catalogue','batch-manifest','draft-batch'],
    'completion_conditions':[{'condition_id':'batch-range','validator':'manifest_fields_equal','output_id':'batch-manifest',
     'expected':{'batch_id':workflow,'start':'2026-09-21','end':'2026-09-27','state':'prepared'}},
     {'condition_id':'drafts-present','validator':'artifact_verified','output_id':'draft-batch'}]}
 def capture_request(self,f,mode='new',rid=None,body=None,**kw):
  s=self.status(f);self.assertIn('pending_event_ids',s['data'],s);d=s['data']
  r=self.req(f,operation_id=str(uuid.uuid4()),context_generation=f.identity['context_generation'],mode=mode,
      expected_input_revision=d['input_revision'],expected_binding_revision=d['binding_revision'],
      pending_event_ids=d['pending_event_ids'],pending_set_sha256=d['pending_set_sha256'],
      capture_provenance={'mode':'agent_interpretation','source_ref':'portable:current-message'})
  if mode in ('new','additional','replace','revise'):r['structured_request']=body or self.body(f,rid)
  else:r['reason']='Explicit user steering of the captured objective.'
  if mode in ('replace','revise','pause','resume','cancel'):
   current=next(x for x in d['requests'] if x['ref']['id']==rid);r['active_request_ref']=current['ref']
  if mode in ('additional','replace'):r['select_new']=False
  r.update(kw);return r
 def capture(self,f,**kw):
  self.observe(f);r=self.capture_request(f,**kw);out=f.core.execute('request_capture',r);self.assertTrue(out['ok'],out);return r,out
 def source_rows(self,f):return self.query(f,"SELECT * FROM pm_versions WHERE record_id LIKE 'REQ-%' ORDER BY record_id,version")
 def control_rows(self,f):return self.query(f,"SELECT * FROM pm_commits WHERE operation_type IN ('request_capture','request_select') ORDER BY receipt_id")
 def result(self,response):return response['data']['persisted_operation_result']
 def mutate_db(self,f,sql,args=()):
  # Explicit test fault injection through supported protocol-2 guarded storage,
  # not a product mutation endpoint or permission for normal clients.
  c=f.core;old={k:getattr(c,k,None) for k in ('_supported_durable_schema','_writer_protocol')}
  c._supported_durable_schema=8;c._writer_protocol=2;c.deadline=__import__('time').monotonic()+30
  try:
   with c.connection(write=True,maintenance=True) as conn:conn.pm_authorized=True;conn.execute(sql,args)
  finally:
   for k,v in old.items():
    if v is None:c.__dict__.pop(k,None)
    else:setattr(c,k,v)

 def test_capture_exact_dates_durable_body_and_summary_only_index(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);req,r=self.capture(f);rid=req['structured_request']['active_request_id']
    self.assertTrue(r['durable_committed']);self.assertFalse(r['data']['mutation_ready']);self.assertFalse(r['data']['request_recovery_available'])
    payload=json.loads(self.source_rows(f)[0]['payload_json']);body=payload['content']['request']
    for key,val in req['structured_request'].items():self.assertEqual(body[key],val)
    self.assertEqual(body['intent_revision'],1);self.assertEqual(body['lifecycle'],'active')
    self.assertEqual(payload['provenance']['capture']['mode'],'agent_interpretation');self.assertFalse(payload['provenance']['external_action_authorized'])
    fts=self.query(f,'SELECT * FROM mem_fts WHERE ref_id=?',(rid,));self.assertEqual(len(fts),1);self.assertNotIn('completion_conditions',fts[0]['details'])
    jobs=self.query(f,'SELECT kind,state FROM pm_jobs WHERE receipt_id=?',(r['receipt_id'],));self.assertEqual(jobs,[{'kind':'projection_refresh','state':'queued'}])
    self.assertEqual(self.query(f,'SELECT state FROM pm_input_events')[0]['state'],'captured')
    status=self.status(f);self.assertTrue(status['ok'],status);self.assertEqual(status['data']['requests'][0]['request'],body)

 def test_replay_exact_receipt_after_new_input_and_generation_keeps_history(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);req,first=self.capture(f);before=self.sqlstate(f)
    replay=f.core.execute('request_capture',dict(req,request_id=str(uuid.uuid4())))
    self.assertTrue(replay['ok'],replay);self.assertTrue(replay['replayed']);self.assertEqual(self.sqlstate(f),before)
    receipt=self.control_rows(f)[0];self.assertEqual(replay['data']['persisted_receipt'],receipt)
    self.observe(f);self.mutate_db(f,'UPDATE pm_task_runs SET context_generation=context_generation+1 WHERE task_run_id=?',(f.identity['task_run_id'],))
    newer=self.sqlstate(f);again=f.core.execute('request_capture',dict(req,request_id=str(uuid.uuid4())))
    self.assertTrue(again['replayed']);self.assertEqual(again['data']['persisted_operation_result'],self.result(first));self.assertEqual(newer,self.sqlstate(f))
    self.assertEqual(self.status(f)['error']['code'],'REQUEST_CAPTURE_PENDING')

 def test_operation_conflict_refuses_without_new_effects(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);req,_=self.capture(f);before=self.sqlstate(f);bad=copy.deepcopy(req);bad['structured_request']['objective']='Different meaning.'
    r=f.core.execute('request_capture',bad);self.assertEqual(r['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))

 def test_pending_set_cas_refuses_omitted_or_newer_input(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);self.observe(f);req=self.capture_request(f);self.observe(f);before=self.sqlstate(f)
    r=f.core.execute('request_capture',req);self.assertFalse(r['ok']);self.assertEqual(self.source_rows(f),[]);self.assertEqual(before,self.sqlstate(f))
    self.assertEqual(len(self.status(f)['data']['pending_event_ids']),2)

 def test_multiple_inputs_same_turn_never_dedup_and_keep_the_recorded_order(self):
  # 6.6.8 (F55/F60): several waiting messages are captured together, in the order the
  # hooks recorded (each names the one before it). Never refused on order alone.
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);events=[]
    for _ in range(2):
     n=self.notice(f,observation={'task_run_id':f.identity['task_run_id'],'turn_id':'turn-one'});out=f.core.execute('request_notice',n)
     self.assertTrue(out['ok'],out);events.append(out['data']['event_id'])
    self.assertEqual(self.query(f,'SELECT predecessor_event_id FROM pm_input_events WHERE event_id=?',(events[1],))[0]['predecessor_event_id'],events[0])
    req=self.capture_request(f);self.assertEqual(req['pending_event_ids'],events)
    r=f.core.execute('request_capture',req);self.assertTrue(r['ok'],r);result=self.result(r)
    self.assertEqual((result['order_basis'],result['order_flagged']),('recorded_chain',False))
    self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE state='captured'")),2)

 def test_a_persons_explicit_order_decides_and_is_flagged_when_it_disagrees(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile)
    for _ in range(2):
     n=self.notice(f,observation={'task_run_id':f.identity['task_run_id'],'turn_id':'turn-one'});self.assertTrue(f.core.execute('request_notice',n)['ok'])
    req=self.capture_request(f)
    req['capture_provenance']={'mode':'portable_user_confirmation','source_ref':'user:ordering-confirmed','confirmed':True,'ordered_event_ids':list(reversed(req['pending_event_ids']))}
    r=f.core.execute('request_capture',req);self.assertTrue(r['ok'],r);result=self.result(r)
    self.assertEqual((result['order_basis'],result['order_flagged']),('person_confirmed',True))
    self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE state='captured'")),2)

 def test_additional_select_replace_preserve_other_objectives(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);a,_=self.capture(f);aid=a['structured_request']['active_request_id']
    b,_=self.capture(f,mode='additional',body=self.body(f,workflow='second-week'));bid=b['structured_request']['active_request_id']
    s=self.status(f)['data'];self.assertEqual(len(s['requests']),2);self.assertEqual(s['selected_request_id'],aid)
    target=next(x['ref'] for x in s['requests'] if x['ref']['id']==bid)
    select=self.req(f,operation_id=str(uuid.uuid4()),context_generation=0,active_request_ref=target,selected=True,
      expected_input_revision=s['input_revision'],expected_binding_revision=s['binding_revision'])
    r=f.core.execute('request_select',select);self.assertTrue(r['ok'],r);self.assertTrue(f.core.execute('request_select',select)['replayed'])
    self.assertEqual(self.status(f)['data']['selected_request_id'],bid)
    c,_=self.capture(f,mode='replace',rid=bid,body=self.body(f,workflow='replacement'),select_new=True)
    states={x['ref']['id']:x['lifecycle'] for x in self.status(f)['data']['requests']}
    self.assertEqual(states[aid],'active');self.assertEqual(states[bid],'superseded');self.assertEqual(len(states),3)

 def test_revise_dates_and_pause_resume_cancel_versions_no_completion(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);req,_=self.capture(f);rid=req['structured_request']['active_request_id'];version=1
    self.observe(f);body=self.body(f,rid);body['date_scope']['end']='2026-09-28'
    revised=self.capture_request(f,mode='revise',rid=rid,body=body);self.assertTrue(f.core.execute('request_capture',revised)['ok']);version+=1
    for mode,status in [('pause','paused'),('resume','active'),('cancel','cancelled')]:
     self.capture(f,mode=mode,rid=rid);version+=1
     current=self.status(f)['data']['requests'][0];self.assertEqual(current['lifecycle'],status);self.assertEqual(current['ref']['record_version'],version);self.assertEqual(current['ref']['intent_revision'],version)
    self.assertIsNone(self.status(f)['data']['selected_request_id'])
    self.observe(f);resume=self.capture_request(f,mode='resume',rid=rid);self.assertEqual(f.core.execute('request_capture',resume)['error']['code'],'REQUEST_CANCELLED')
    self.assertEqual(len(self.source_rows(f)),version)

 def test_workflow_change_requires_new_identity_and_explicit_replace(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);a,_=self.capture(f);rid=a['structured_request']['active_request_id'];self.observe(f)
    req=self.capture_request(f,mode='revise',rid=rid,body=self.body(f,rid,workflow='different-workflow'))
    before=self.sqlstate(f);r=f.core.execute('request_capture',req);self.assertEqual(r['error']['code'],'REQUEST_CLARIFICATION_REQUIRED');self.assertEqual(self.sqlstate(f),before)

 def test_no_change_classifies_without_new_intent_or_history_rewrite(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);self.capture(f);before=self.source_rows(f);self.capture(f,mode='no_request_change')
    self.assertEqual(before,self.source_rows(f));s=self.status(f);self.assertEqual(s['data']['pending_event_ids'],[])
    self.assertEqual(s['data']['requests'][0]['ref']['intent_revision'],1)

 def test_scope_owner_epoch_and_generation_refuse(self):
  for profile in PROFILES:
   for field,bad in [('host_session_key','test:other'),('store_epoch',str(uuid.uuid4())),('context_generation',1),('expected_input_revision',999),('expected_binding_revision',999)]:
    with self.subTest(profile=profile,field=field):
     f=self.fixture(profile);self.observe(f);req=self.capture_request(f);req[field]=bad;before=self.sqlstate(f)
     r=f.core.execute('request_capture',req);self.assertFalse(r['ok'],r);self.assertEqual(before,self.sqlstate(f))

 def test_unbound_notice_and_sidecar_only_input_fail_closed(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);notice=self.notice(f);out=f.core.execute('request_notice',notice);self.assertTrue(out['ok'])
    req=self.capture_request(f);r=f.core.execute('request_capture',req);self.assertEqual(r['error']['code'],'REQUEST_BINDING_REQUIRED')
    bind=self.req(f,operation_id=str(uuid.uuid4()),event_id=out['data']['event_id'],expected_envelope_sha256=out['data']['envelope_sha256'],confirmed=True)
    self.assertTrue(f.core.execute('notice_bind',bind)['ok']);req=self.capture_request(f);self.assertTrue(f.core.execute('request_capture',req)['ok'])
    def fail(name,c,d):
     if name=='m1_notice_persisted':raise OSError('injected before database import')
    f.core.fault_hook=fail;out=f.core.execute('request_notice',self.notice(f,observation={'task_run_id':f.identity['task_run_id']}));self.assertFalse(out['ok']);f.core.fault_hook=None
    r=self.status(f);self.assertEqual(r['error']['code'],'REQUEST_CAPTURE_PENDING');self.assertFalse(r['data']['mutation_ready'])

 def test_privacy_limits_unknown_fields_dates_and_conditions_reject(self):
  cases=['secret','oversize','ambiguous-date','empty-conditions','unknown-output','precompleted','raw-prompt']
  for case in cases:
   with self.subTest(case=case):
    f=self.fixture();self.observe(f);body=self.body(f)
    if case=='secret':body['objective']='Use token:00000000-0000-4000-8000-000000000000'
    if case=='oversize':body['objective']='x'*2001
    if case=='ambiguous-date':body['date_scope']['start']='September 21'
    if case=='empty-conditions':body['completion_conditions']=[]
    if case=='unknown-output':body['completion_conditions'][0]['output_id']='absent'
    if case=='precompleted':body['progress']={'completed_stages':['catalogue'],'remaining_stages':[],'next_action':'done','evidence_refs':[],'action_ids':[]}
    if case=='raw-prompt':body['raw_prompt']='Do something'
    req=self.capture_request(f,body=body);before=self.sqlstate(f);r=f.core.execute('request_capture',req)
    self.assertFalse(r['ok'],r);self.assertEqual(before,self.sqlstate(f));self.assertEqual(self.source_rows(f),[])

 def test_response_overflow_refuses_without_clipping_or_commit(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);self.observe(f);req=self.capture_request(f,budget={'max_bytes':2048});before=self.sqlstate(f)
    r=f.core.execute('request_capture',req);self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'CONTEXT_INCOMPLETE');self.assertEqual(before,self.sqlstate(f))

 def test_atomic_faults_leave_notice_pending_and_no_partial_request(self):
  for profile in PROFILES:
   for point in ('m2_capture_source_written','m2_capture_events_classified','m2_capture_before_commit'):
    with self.subTest(profile=profile,point=point):
     f=self.fixture(profile);self.observe(f);req=self.capture_request(f);before=self.sqlstate(f)
     def fail(name,c,d):
      if name==point:raise OSError('injected request transaction fault')
     f.core.fault_hook=fail;r=f.core.execute('request_capture',req);f.core.fault_hook=None
     self.assertFalse(r['ok']);self.assertFalse(r['durable_committed']);self.assertEqual(before,self.sqlstate(f))
     self.assertTrue(f.core.execute('request_capture',req)['ok'])

 def test_known_postcommit_failure_keeps_exact_receipt_and_revision_once(self):
  for profile in PROFILES:
   for point in ('after_commit','m2_capture_after_commit'):
    with self.subTest(profile=profile,point=point):
     f=self.fixture(profile);self.observe(f);req=self.capture_request(f)
     seen=[]
     def fail(name,c,d):
      # 6.6.5: the capture's own commit. On Windows an earlier commit in the same call
      # also reaches 'after_commit'; a fault there truthfully reports nothing captured.
      if name=='m2_capture_before_commit':seen.append(name)
      if name==point and (point!='after_commit' or seen):raise OSError('injected observer after known commit')
     f.core.fault_hook=fail;r=f.core.execute('request_capture',req);f.core.fault_hook=None
     # 6.6.5: name the case and the stored control rows first (Windows evidence).
     case=(profile,point,'control_rows',len(self.control_rows(f)),r.get('status'),r.get('commit_state'))
     self.assertFalse(r['ok'],case);self.assertTrue(r['durable_committed'],(case,r));self.assertEqual(r['data']['persisted_receipt'],self.control_rows(f)[0],case)
     before=self.sqlstate(f);again=f.core.execute('request_capture',req);self.assertTrue(again['ok']);self.assertTrue(again['replayed']);self.assertEqual(before,self.sqlstate(f))

 def test_unknown_copy_publication_landed_or_not_identical_recovery(self):
  for landed in (False,True):
   with self.subTest(landed=landed):
    f=self.fixture('offline-copy');self.observe(f);req=self.capture_request(f)
    # 6.6.5: the stage publishes with an atomic replace; fail the capture's own
    # publication just before it (not landed) or just after it (landed).
    point='offline_after_replace' if landed else 'offline_before_replace';seen=[]
    def fail(name,c,d):
     if name=='m2_capture_before_commit':seen.append(name)
     if name==point and seen==['m2_capture_before_commit']:
      seen.append(name);raise OSError('injected unknown offline replacement')
    f.core.fault_hook=fail;r=f.core.execute('request_capture',req);f.core.fault_hook=None
    self.assertEqual(seen,['m2_capture_before_commit',point])
    self.assertEqual(r['commit_state'],'unknown',r);self.assertIsNone(r['durable_committed']);self.assertNotIn('persisted_receipt',r['data'])
    self.assertEqual(len(self.source_rows(f)),1 if landed else 0)
    again=f.core.execute('request_capture',req);self.assertTrue(again['ok'],again);self.assertEqual(len(self.source_rows(f)),1)
    self.assertEqual(len(self.control_rows(f)),1)

 def test_authenticated_replay_observer_uncertainty_retains_historical_effect(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);req,first=self.capture(f);before=self.sqlstate(f)
    def fail(name,c,d):
     if name=='m2_historical_receipt_authenticated':raise f.module.PMError('COMMIT_UNKNOWN','injected empty replay observer uncertainty',commit_state='unknown')
    f.core.fault_hook=fail;r=f.core.execute('request_capture',req);f.core.fault_hook=None
    self.assertTrue(r['durable_committed']);self.assertTrue(r['data']['historical_commit_known']);self.assertEqual(r['data']['current_transaction_outcome'],'unknown')
    self.assertEqual(self.result(r),self.result(first));self.assertEqual(before,self.sqlstate(f));self.assertFalse(r['retry_safe']);self.assertTrue(r['same_request_retry_safe'])

 def test_pending_notice_does_not_allow_foreground_selection(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);self.capture(f);s=self.status(f)['data'];ref=s['requests'][0]['ref'];self.observe(f)
    req=self.req(f,operation_id=str(uuid.uuid4()),context_generation=0,active_request_ref=ref,selected=False,
      expected_input_revision=s['input_revision'],expected_binding_revision=s['binding_revision'])
    self.assertEqual(f.core.execute('request_select',req)['error']['code'],'REQUEST_CAPTURE_PENDING')

 def test_capture_does_not_enable_other_api_paths_or_external_effects(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);req,r=self.capture(f);before=self.sqlstate(f)
    for op in ('commit_memory','request_plan_action','request_progress','request_complete','resume_task','prepare_context','checkpoint_task','task_open','task_close','context_reset','jobs_run','maintenance','restore_project'):
     out=f.core.execute(op,self.req(f,operation_id=str(uuid.uuid4()),context_generation=0));self.assertFalse(out['ok'],(op,out))
     # This legacy fixture has incomplete scope and omits the new 05C fields.
     # Implemented controls refuse these inputs without granting authority.
     expected={'resume_task':'SCOPE_MISMATCH','prepare_context':'REQUEST_BINDING_REQUIRED',
       'context_reset':'VALIDATION_ERROR','request_complete':'VALIDATION_ERROR',
       # 8.0.0: a checkpoint may leave its request reference to the engine, so an empty call is refused for
       # its missing payload instead.
       'checkpoint_task':'VALIDATION_ERROR','task_close':'SCOPE_MISMATCH',
       'jobs_run':'REQUEST_BINDING_REQUIRED','maintenance':'REQUEST_BINDING_REQUIRED',
       'restore_project':'CONFIRMATION_REQUIRED'}.get(op,'MILESTONE_UNAVAILABLE')
     self.assertEqual(out['error']['code'],expected)
     if op in {'prepare_context','context_reset'}:
      self.assertIs(out['data']['mutation_ready'],False);self.assertIs(out['data']['recovery_complete'],False)
      self.assertIs(out['data']['effect_executed'],False);self.assertIs(out['data']['external_action_authorized'],False)
     if op=='resume_task':
      self.assertIs(out['data']['mutation_ready'],False);self.assertIs(out['data']['recovery_complete'],False)
      # 6.6.5: a refusal never claims recovered intent (it need not carry the field).
      self.assertIsNot(out['data'].get('intent_recovered'),True)
    self.assertEqual(before,self.sqlstate(f))
    old=f.core.execute('task_open',f.req(operation_id=str(uuid.uuid4()),task_id='B',worktree_id='WT-main',objective='unbound'))
    self.assertFalse(old['ok']);self.assertEqual(before,self.sqlstate(f))

 def test_external_process_replay_preserves_actual_source_without_sdk_claim(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);self.observe(f);req=self.capture_request(f);result=self.invoke_child(f,'request_capture',req)
    self.assertTrue(result['ok'],result);again=self.invoke_child(f,'request_capture',req)
    self.assertTrue(again['replayed']);self.assertEqual(len(self.source_rows(f)),1)

 def test_actual_cli_accepts_capture_and_refuses_completion(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);self.observe(f);req=self.capture_request(f);file=f.root/'api2.json';file.write_text(json.dumps(req))
    cmd=[sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(f.db),'request_capture','--request-json',str(file), '--direct-io' if profile=='local-direct' else '--no-direct-io']
    p=subprocess.run(cmd,text=True,capture_output=True,timeout=30);self.assertEqual(p.returncode,0,p.stdout+p.stderr);self.assertTrue(json.loads(p.stdout)['durable_committed'])
    cmd[4]='request_complete';p=subprocess.run(cmd,text=True,capture_output=True,timeout=30);self.assertNotEqual(p.returncode,0);self.assertFalse(json.loads(p.stdout)['ok'])

 def test_real_process_exit_after_commit_replays_no_duplicate(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);self.observe(f);req=self.capture_request(f)
    script="import sys,json,os;sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V;c=V.Core(L,sys.argv[2],direct_io=sys.argv[3]=='local-direct');c.fault_hook=lambda n,c,d:os._exit(79) if n=='m2_capture_after_commit' else None;c.execute('request_capture',json.loads(sys.argv[4]))"
    p=subprocess.run([sys.executable,'-B','-c',script,str(SCRIPTS),str(f.db),profile,json.dumps(req)],capture_output=True,timeout=30)
    self.assertEqual(p.returncode,79);r=f.core.execute('request_capture',req);self.assertTrue(r['replayed']);self.assertEqual(len(self.source_rows(f)),1)

 def test_old_scheduling_receipt_cannot_complete_captured_weekly_request(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);old_receipts=self.query(f,'SELECT * FROM pm_commits');req,r=self.capture(f)
    before=self.sqlstate(f);bad=self.req(f,operation_id=str(uuid.uuid4()),receipt_id=old_receipts[0]['receipt_id'])
    out=f.core.execute('request_complete',bad);self.assertFalse(out['ok']);self.assertEqual(before,self.sqlstate(f))
    s=self.status(f)['data']['requests'][0]['request'];self.assertEqual(s['date_scope']['start'],'2026-09-21');self.assertEqual(s['date_scope']['end'],'2026-09-27');self.assertEqual(s['lifecycle'],'active')
    self.assertFalse(out['data']['request_recovery_available'])

if __name__=='__main__':unittest.main(verbosity=2)
