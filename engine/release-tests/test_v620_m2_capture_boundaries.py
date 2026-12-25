# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Additional bounded M2 tests. No full host/recovery or performance qualification."""
from test_v620_m1 import M1Fixture, SCRIPTS
import test_v620_m2_capture as capture_module
PROFILES=capture_module.PROFILES
import contextlib,copy,json,os,sqlite3,subprocess,sys,uuid
from unittest import mock

class CaptureBoundaries(M1Fixture):
 req=capture_module.CaptureTests.req;status=capture_module.CaptureTests.status;observe=capture_module.CaptureTests.observe
 body=capture_module.CaptureTests.body;capture_request=capture_module.CaptureTests.capture_request;capture=capture_module.CaptureTests.capture
 source_rows=capture_module.CaptureTests.source_rows;control_rows=capture_module.CaptureTests.control_rows;result=capture_module.CaptureTests.result;mutate_db=capture_module.CaptureTests.mutate_db

 def test_unrelated_owner_pending_corruption_does_not_gate_capture(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile,migrate=False);a=dict(f.identity)
    f.identity={**a,'host_session_key':'test:chat-B'};f.identity.pop('task_run_id');f.identity.pop('context_generation');f.open_task('TASK-B');b=dict(f.identity)
    f.identity=a;self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])
    self.capture(f)
    f.identity=b;f.identity2={k:b[k] for k in ('project_id','store_epoch','host_session_key','agent_id')}
    _,noticed=self.observe(f);event=noticed['data']['event_id'];m,foundation=self.foundation(f);foundation.request=f.identity2
    path=foundation._notice_paths(event)[1];path.write_text('{}')
    before_b=self.query(f,'SELECT input_revision FROM pm_task_runs WHERE task_run_id=?',(b['task_run_id'],))
    f.identity=a;f.identity2={k:a[k] for k in ('project_id','store_epoch','host_session_key','agent_id')}
    self.capture(f,mode='no_request_change');self.assertTrue(self.status(f)['ok'])
    self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs WHERE task_run_id=?',(b['task_run_id'],)),before_b)
    f.identity=b;f.identity2={k:b[k] for k in ('project_id','store_epoch','host_session_key','agent_id')}
    self.assertFalse(self.status(f)['ok'])

 def test_competing_capture_cas_keeps_exact_first_operation(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);self.observe(f);a=self.capture_request(f);b=copy.deepcopy(a)
    b['operation_id']=str(uuid.uuid4());b['structured_request']['active_request_id']='REQ-'+str(uuid.uuid4())
    first=f.core.execute('request_capture',a);self.assertTrue(first['ok']);before=self.sqlstate(f)
    second=f.core.execute('request_capture',b);self.assertFalse(second['ok']);self.assertEqual(self.sqlstate(f),before)
    self.assertEqual(len(self.source_rows(f)),1);self.assertEqual(self.control_rows(f)[0]['receipt_id'],first['receipt_id'])

 def test_simultaneous_process_capture_replays_one_receipt(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);self.observe(f);req=self.capture_request(f,deadline_ms=30000)
    code="import sys,json;sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V;print('ready',flush=True);input();print(json.dumps(V.Core(L,sys.argv[2],direct_io=sys.argv[3]=='local-direct').execute('request_capture',json.loads(sys.argv[4]))),flush=True)"
    args=[sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),profile,json.dumps(req)]
    children=[subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for _ in range(2)]
    try:
     for child in children:self.assertEqual(child.stdout.readline().strip(),'ready')
     for child in children:child.stdin.write('\n');child.stdin.flush()
     results=[]
     for child in children:
      out,err=child.communicate(timeout=35);self.assertEqual(child.returncode,0,err);results.append(json.loads(out))
     self.assertTrue(all(x['ok'] for x in results),results);self.assertEqual(len({x['receipt_id'] for x in results}),1)
     self.assertEqual(sum(bool(x.get('replayed')) for x in results),1)
     self.assertEqual(len(self.source_rows(f)),1);self.assertEqual(len(self.control_rows(f)),1)
    finally:
     for child in children:
      if child.poll() is None:child.kill();child.wait()

 def test_existing_fence_clock_and_worktree_checks_are_preserved(self):
  for profile in PROFILES:
   for fault in ('fence','clock','worktree'):
    with self.subTest(profile=profile,fault=fault):
     f=self.fixture(profile,migrate=False);claim=None
     if fault=='fence':
      claim=f.mutate('task_claim',task_id='TASK-A',lease_seconds=120);self.assertTrue(claim['ok'])
     self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok']);self.observe(f);req=self.capture_request(f)
     if fault=='clock':f.core.clock=lambda:1
     if fault=='worktree':self.mutate_db(f,"UPDATE pm_worktrees SET observed_commit='changed-after-binding' WHERE worktree_id='WT-main'")
     before=self.sqlstate(f);r=f.core.execute('request_capture',req);self.assertFalse(r['ok']);self.assertEqual(before,self.sqlstate(f))
     if fault=='fence':
      req['task_fence']=claim['data']['fence'];self.assertTrue(f.core.execute('request_capture',req)['ok'])

 def test_status_overflow_preserves_incomplete_not_clipped_intent(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);body=self.body(f);body['objective']='Planning '*200
    self.capture(f,body=body,budget={'max_bytes':65536})
    r=f.core.execute('request_status',self.req(f,budget={'max_bytes':2048}))
    # 7.0.2: since 6.7.4 (smart budget) a status past its ask comes in full, up to 65,536 bytes, and says so in
    # data.budget_note; before, it was refused as CONTEXT_INCOMPLETE. Either way the intent is never clipped.
    note=r['data']['budget_note'];self.assertIs(note['past_requested_budget'],True,r);self.assertEqual(note['requested_max_bytes'],2048)
    self.assertLessEqual(len(json.dumps(r,separators=(',',':'),ensure_ascii=False).encode()),note['granted_max_bytes'])
    self.assertFalse(r['data']['mutation_ready']);self.assertEqual(r['data']['requests'][0]['request']['objective'],body['objective'])
    full=self.status(f);self.assertEqual(full['data']['requests'][0]['request']['objective'],body['objective'])

 def test_secret_key_in_expected_manifest_is_rejected_not_relabelled(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);self.observe(f);body=self.body(f);body['completion_conditions'][0]['expected']['password']='synthetic-password-value'
    req=self.capture_request(f,body=body);before=self.sqlstate(f);r=f.core.execute('request_capture',req)
    self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'UNSAFE_REQUEST_CONTENT');self.assertEqual(self.sqlstate(f),before)

 def test_named_request_and_selection_do_not_hide_pending_or_auto_resume(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);req,_=self.capture(f);rid=req['structured_request']['active_request_id'];self.capture(f,mode='pause',rid=rid)
    s=self.status(f)['data'];r=f.core.execute('request_select',self.req(f,operation_id=str(uuid.uuid4()),context_generation=0,
      expected_input_revision=s['input_revision'],expected_binding_revision=s['binding_revision'],active_request_ref=s['requests'][0]['ref'],selected=True))
    self.assertTrue(r['ok']);self.assertEqual(self.status(f)['data']['requests'][0]['lifecycle'],'paused')
    self.observe(f);status=self.status(f,rid);self.assertFalse(status['ok']);self.assertFalse(status['data']['selected_request_is_current'])
    self.assertFalse(status['data']['request_recovery_available'])

 def test_preexisting_catalogue_manifest_and_checkpoints_are_not_modified(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);catalogue=f.root/'catalogue.json';manifest=f.root/'batch.json'
    catalogue.write_text('{"items":["A","B"]}');manifest.write_text('{"batch":"weekly","state":"draft"}')
    checkpoints=self.query(f,'SELECT * FROM checkpoints',plane='continuity');prior=(catalogue.read_bytes(),manifest.read_bytes())
    req,_=self.capture(f);self.assertEqual((catalogue.read_bytes(),manifest.read_bytes()),prior)
    self.assertEqual(self.query(f,'SELECT * FROM checkpoints',plane='continuity'),checkpoints)
    self.assertEqual(self.status(f)['data']['completion_state'],'unverified')
