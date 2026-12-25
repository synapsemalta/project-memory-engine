# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Actual CLI and registered adapter calls; hook/SDK delivery is a deterministic fixture.

No simulated event or SDK shim in this module is evidence of a native host test.
"""
from test_v620_m1 import M1Fixture, SCRIPTS
import test_v620_m2_capture as capture
from test_v610_core import load
import argparse, contextlib, copy, io, json, os, subprocess, sys, types, unittest, uuid
from pathlib import Path
from unittest import mock

PROFILES=('local-direct','offline-copy')
ROOT=SCRIPTS.parents[2]

class AdapterCompleteTests(M1Fixture):
 def adapter(self,f):return load('adapter_complete',SCRIPTS/'memory_v61_adapter.py')
 def event(self,f,**kw):
  # 7.0.2: a hook is routed by the folder it runs in (cwd), which every host sends; since 6.2.1
  # (memory_v621_binding) an event without it is bound to no task.
  return {'hook_event_name':'UserPromptSubmit','session_id':'chat-A','agent_id':'root',
          'task_run_id':f.identity['task_run_id'],'turn_id':'message-'+str(uuid.uuid4()),'cwd':str(f.root),
          'prompt':'Private raw text must never be retained in project memory.',**kw}
 def hook(self,f,event):
  module=load('hook_complete',SCRIPTS/'memory_v61_hook.py')
  with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1' if f.core.profile()=='local-direct' else '0'}):
   return module.handle(str(f.root),str(f.db),str(SCRIPTS/'memory_db.py'),event,'test')
 def server(self,f):
  module=load('server_complete',ROOT/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py')
  module.mdb=f.legacy;module.ALLOWED_ROOTS=[str(f.root)];module.DIRECT_IO=f.core.profile()=='local-direct';return module
 def registry(self,server,compact=False):
  calls={}
  def register(**kw):
   def bind(fn):
    from support_mcp_702 import synchronous
    calls[kw['name']]=synchronous(fn);return fn
   return bind
  server._register_v61_tools(register,compact=compact);return calls
 def bind_hooks(self,f):
  # 7.0.2: since 6.2.1 a hook reaches a task only through the chat's explicit hook binding (task_bind; hosts get
  # one from automatic binding). The event's own task_run_id is a hint, never a binding.
  tree=self.query(f,"SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
  q={**f.identity2,'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
     'task_run_id':f.identity['task_run_id'],'context_generation':f.identity['context_generation'],
     'worktree_id':'WT-main','expected_worktree_sha256':f.core._worktree_fingerprint(tree),'expected_binding_revision':0}
  out=f.core.execute('task_bind',q);self.assertTrue(out['ok'],out)
 def child(self,f,op,req):
  proc=subprocess.run([sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(f.db),op,'--request-json','-',
    '--direct-io' if f.core.profile()=='local-direct' else '--no-direct-io'],input=json.dumps(req),capture_output=True,text=True,timeout=30)
  return proc,json.loads(proc.stdout)

 def test_hook_prompt_persists_metadata_before_return_and_blocks_old_request(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);cap=capture.CaptureTests();cap.capture(f)
    event=self.event(f);handled,out=self.hook(f,event)
    self.assertTrue(handled);self.assertTrue(out['notice_result']['notice_persisted'],out)
    self.assertFalse(out['native_host_qualified']);self.assertEqual(out['capture_coverage'],'uncertain')
    state=cap.status(f);self.assertFalse(state['ok']);self.assertEqual(state['error']['code'],'REQUEST_CAPTURE_PENDING')
    raw='\n'.join(p.read_text() for p in (f.memory/'runtime/processed/intents').rglob('*.json')) if (f.memory/'runtime/processed/intents').exists() else ''
    for row in self.query(f,'SELECT * FROM pm_input_events'):raw+=row['metadata_json']
    self.assertNotIn(event['prompt'],raw);self.assertNotIn('transcript',raw)

 def test_hook_same_real_message_identity_replays_one_notice(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    # 7.0.2: since 6.7.0 (F59) a turn id is not a message identity (one turn can carry several messages);
    # the host's own message id is.
    f=self.fixture(profile);event=self.event(f,message_id='msg-'+str(uuid.uuid4()));_,a=self.hook(f,event);_,b=self.hook(f,event)
    self.assertTrue(a['notice_result']['ok'],a);self.assertTrue(b['notice_result']['ok'],b)
    self.assertEqual(a['notice_result']['data']['event_id'],b['notice_result']['data']['event_id'])
    self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),1)

 def test_hook_identical_text_without_message_identity_creates_distinct_pending_events(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);event=self.event(f);event.pop('turn_id');_,a=self.hook(f,event);_,b=self.hook(f,event)
    self.assertTrue(a['notice_result']['ok'],a);self.assertTrue(b['notice_result']['ok'],b)
    self.assertNotEqual(a['notice_result']['data']['event_id'],b['notice_result']['data']['event_id'])
    self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),2)

 def test_hook_missing_task_persists_owner_notice_without_choosing_latest(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);event=self.event(f);event.pop('task_run_id')
    with mock.patch.dict(os.environ,{},clear=False):
     old=os.environ.pop('PROJECT_MEMORY_TASK_RUN_ID',None)
     try:_,out=self.hook(f,event)
     finally:
      if old is not None:os.environ['PROJECT_MEMORY_TASK_RUN_ID']=old
    self.assertTrue(out['notice_result']['ok'],out)
    row=self.query(f,'SELECT * FROM pm_input_events')[0];self.assertIsNone(row['task_run_id'])
    self.assertIn(f.identity['task_run_id'],json.loads(row['affected_runs_json']))

 def test_public_json_cannot_claim_native_ingress(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);req=self.notice(f);req['ingress']={'host':'codex','stable_per_message':True}
    before=self.sqlstate(f);out=f.core.execute('request_notice',req)
    self.assertEqual(out['error']['code'],'VALIDATION_ERROR');self.assertEqual(before,self.sqlstate(f))

 def test_hook_foreign_task_cannot_bind_or_suppress_original_owner(self):
  # 7.0.2: today's rule (test_v650_auto_binding: a foreign task hint preserves only arrival). Another chat naming
  # this task is refused binding and keeps only its own message's arrival, unbound and pending; the owner's task
  # and bindings are untouched. Before, the notice itself was refused.
  f=self.fixture();event=self.event(f,session_id='foreign')
  tasks=self.query(f,'SELECT * FROM pm_task_runs');bindings=self.query(f,'SELECT * FROM pm_request_bindings')
  _,out=self.hook(f,event);self.assertTrue(out['binding_error'],out);self.assertTrue(out['notice_result']['notice_persisted'])
  self.assertEqual(tasks,self.query(f,'SELECT * FROM pm_task_runs'));self.assertEqual(bindings,self.query(f,'SELECT * FROM pm_request_bindings'))
  rows=self.query(f,'SELECT * FROM pm_input_events')
  self.assertTrue(rows and all(r['task_run_id'] is None and r['host_session_key']=='test:foreign' for r in rows),rows)

 def test_cli_capture_replay_preserves_exact_receipt_and_dates(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);cap=capture.CaptureTests();cap.observe(f);req=cap.capture_request(f)
    proc,out=self.child(f,'request_capture',req);self.assertEqual(proc.returncode,0,(proc.stderr,out))
    self.assertTrue(out['durable_committed']);self.assertEqual(out['api_version'],2)
    again,replay=self.child(f,'request_capture',dict(req,request_id=str(uuid.uuid4())))
    self.assertEqual(again.returncode,0,replay);self.assertEqual(replay['receipt_id'],out['receipt_id'])
    self.assertEqual(replay['data']['persisted_operation_result'],out['data']['persisted_operation_result'])
    self.assertEqual(replay['data']['persisted_receipt'],out['data']['persisted_receipt'])

 def test_cli_duplicate_fields_are_rejected_before_any_effect(self):
  f=self.fixture();before=self.sqlstate(f)
  proc=subprocess.run([sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(f.db),'request_notice','--request-json','-','--direct-io'],input='{"api_version":2,"api_version":2}',capture_output=True,text=True,timeout=30)
  self.assertNotEqual(proc.returncode,0);self.assertFalse(json.loads(proc.stdout)['ok']);self.assertEqual(before,self.sqlstate(f))

 def test_registered_mcp_request_routes_and_generic_route_use_same_receipt(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);server=self.server(f);calls=self.registry(server)
    for name in ('request_capture','request_select','request_plan_action','request_progress','request_complete','request_status'):
     self.assertIn('memory_'+name,calls)
    cap=capture.CaptureTests();cap.observe(f);req=cap.capture_request(f)
    a=calls['memory_request_capture'](req,str(f.root));self.assertTrue(a['ok'],a)
    b=calls['memory_call']('request_capture',dict(req,request_id=str(uuid.uuid4())),str(f.root))
    self.assertEqual(a['receipt_id'],b['receipt_id']);self.assertEqual(a['data']['persisted_receipt'],b['data']['persisted_receipt'])

 def test_registered_mcp_allowlist_refuses_before_storage(self):
  f=self.fixture();server=self.server(f);calls=self.registry(server);before=self.sqlstate(f)
  with self.assertRaises(server.AccessDenied):calls['memory_request_status']({},str(f.root.parent))
  self.assertEqual(before,self.sqlstate(f))

 def test_compact_serialization_preserves_known_outcomes_on_optional_failure(self):
  f=self.fixture();cap=capture.CaptureTests();_,out=cap.capture(f);broken=copy.deepcopy(out);broken['data']['optional']=object()
  adapter=self.adapter(f);encoded=json.loads(adapter.serialize(f.module,broken))
  self.assertFalse(encoded['ok']);self.assertTrue(encoded['durable_committed']);self.assertFalse(encoded['retry_safe'])
  self.assertEqual(encoded['receipt_id'],out['receipt_id']);self.assertEqual(encoded['data']['persisted_receipt'],out['data']['persisted_receipt'])
  self.assertEqual(encoded['data']['persisted_operation_result'],out['data']['persisted_operation_result'])
  self.assertFalse(encoded['data']['mutation_ready']);self.assertEqual(adapter.exit_code(encoded),6)

 def test_compact_serialization_keeps_unknown_outcome_unknown(self):
  f=self.fixture();adapter=self.adapter(f)
  result={'api_version':2,'ok':False,'commit_state':'unknown','durable_committed':None,'continuity_committed':False,
   'operation_id':str(uuid.uuid4()),'retry_safe':False,'same_request_retry_safe':True,'data':{'optional':object()}}
  encoded=json.loads(adapter.serialize(f.module,result));self.assertIsNone(encoded['durable_committed'])
  self.assertEqual(encoded['commit_state'],'unknown');self.assertEqual(adapter.exit_code(encoded),9)
  self.assertEqual(encoded['operation_id'],result['operation_id'])

 def test_raw_legacy_source_command_refuses_schema8_without_sql_change(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);before=self.sqlstate(f);adapter=self.adapter(f)
    args=argparse.Namespace(db_path=str(f.db),command='add_step',direct_io=profile=='local-direct')
    out=adapter.legacy_dispatch(f.legacy,args);self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'LEGACY_INTENT_UNBOUND')
    self.assertFalse(out['durable_committed']);self.assertEqual(before,self.sqlstate(f))

 def test_api1_write_refuses_schema8_without_request_guard_bypass(self):
  f=self.fixture();before=self.sqlstate(f)
  out=f.core.execute('commit_memory',{'api_version':1,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity,'mutations':[]})
  self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'UNSUPPORTED_VERSION');self.assertEqual(before,self.sqlstate(f))

 def test_legacy_registered_route_returns_full_api2_envelope(self):
  f=self.fixture();server=self.server(f);result={'api_version':2,'ok':False,'commit_state':'committed','durable_committed':True,
   'receipt_id':'RCPT-fixture','data':{'persisted_operation_result':{'historical_operation_only':True}},'error':{'code':'STALE_REQUEST'}}
  with mock.patch.object(server.mdb,'execute_command',return_value=result):
   self.assertEqual(server.invoke(str(f.root),'add_step'),result)

 def current_fixture(self,profile='local-direct'):
  import test_v620_m2_context_05c as context_fixture
  helper=context_fixture.Context05CTests();self.addCleanup(helper.doCleanups)
  f=helper.fresh_captured(profile);return helper,f

 def test_registered_trusted_mcp_capability_prepares_usable_context(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    helper,f=self.current_fixture(profile);helper.adapter(f);server=self.server(f)
    server.register_adapter_capabilities(recovery_input_attestor=f.core.recovery_input_attestor)
    out=self.registry(server)['memory_prepare_context'](helper.prepare_request(f),str(f.root))
    self.assertTrue(out['ok'],out);self.assertTrue(out['data']['mutation_ready']);self.assertTrue(out['data']['required_complete'])
    self.assertFalse(out['data']['external_action_authorized'])

 def test_generic_mcp_json_cannot_supply_confirmation_callback(self):
  helper,f=self.current_fixture();server=self.server(f);request=helper.prepare_request(f)
  request['adapter_capabilities']={'recovery_input_attestor':{'confirmed':True}}
  before=self.sqlstate(f);out=self.registry(server)['memory_prepare_context'](request,str(f.root))
  self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'VALIDATION_ERROR');self.assertEqual(before,self.sqlstate(f))

 def test_unregistered_mcp_does_not_grant_context_authority(self):
  helper,f=self.current_fixture();server=self.server(f)
  out=self.registry(server)['memory_prepare_context'](helper.prepare_request(f),str(f.root))
  self.assertFalse(out['ok']);self.assertFalse(out['data']['mutation_ready'])
  self.assertEqual(out['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')

 def test_cli_portable_confirmation_rejects_pipe_as_human_attestation(self):
  f=self.fixture();proc=subprocess.run([sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(f.db),
   'prepare_context','--request-json','-','--confirm-current-input','fixture'],input=json.dumps({'api_version':2,
    'request_id':str(uuid.uuid4()),**f.identity}),capture_output=True,text=True,timeout=30)
  out=json.loads(proc.stdout);self.assertNotEqual(proc.returncode,0);self.assertFalse(out['ok'])
  self.assertIn('interactive terminal',out['error']['message']);self.assertEqual(out['api_version'],2)

 def test_interactive_confirmation_rechecks_exact_request_and_scope(self):
  f=self.fixture();adapter=self.adapter(f)
  challenge={'phase':'initial','remaining_ms':4000,'selected_request_ref':{'id':'REQ-'+str(uuid.uuid4())},
   'saved_request':{'objective':'Prepare 21-27 September','date_scope':{'start':'2026-09-21','end':'2026-09-27'}},
   'invocation_nonce':str(uuid.uuid4()),'input_revision':1}
  with mock.patch.object(sys.stdin,'isatty',return_value=True),mock.patch.object(sys.stderr,'isatty',return_value=True),       mock.patch('builtins.input',return_value='CONFIRM '+challenge['selected_request_ref']['id']) as answer,contextlib.redirect_stderr(io.StringIO()) as error:
   # Explicit deterministic terminal fixture, not a real user/host qualification.
   with mock.patch.object(sys.stderr,'isatty',return_value=True):reg=adapter.portable_confirmation(f.module,'test-fixture')
   first=reg['attest'](challenge);last=reg['attest']({**challenge,'phase':'final','remaining_ms':2000})
   self.assertEqual(first['coverage_revision'],last['coverage_revision']);self.assertEqual(answer.call_count,1)
   with self.assertRaises(f.module.PMError):reg['attest']({**challenge,'phase':'final','input_revision':2})

 def test_hook_outage_persists_notice_without_false_database_commit(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile);module=load('hook_outage',SCRIPTS/'memory_v61_hook.py')
    with mock.patch.object(f.core,'connection',side_effect=f.module.PMError('STORAGE_BUSY','injected unavailable database')):
     _,out=module._handle_v62(f.core,f.module,self.event(f),'test',{'pm_project_id':f.identity2['project_id'],'pm_store_epoch':f.identity2['store_epoch']})
    response=out['notice_result'];self.assertTrue(response['notice_persisted']);self.assertFalse(response['durable_committed'])
    self.assertFalse(response['ok']);self.assertEqual(response['error']['code'],'STORAGE_BUSY')
    self.assertEqual(len(list((f.memory/'runtime/pending/intents/owners').rglob('EVT-*.json'))),1)

 def test_hook_compaction_resets_generation_and_preserves_pending_capture(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    helper,f=self.current_fixture(profile);self.bind_hooks(f)
    # This fixture was opened under the helper's explicit owner identity.
    host,session=f.identity2['host_session_key'].split(':',1)
    module=load('hook_reset',SCRIPTS/'memory_v61_hook.py');event=self.event(f,session_id=session,
     hook_event_name='PreCompact',compaction_generation=1)
    with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1' if profile=='local-direct' else '0'}):
     _,out=module.handle(str(f.root),str(f.db),str(SCRIPTS/'memory_db.py'),event,host)
    self.assertTrue(out['operation_result']['ok'],out)
    task=self.query(f,'SELECT * FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]
    self.assertEqual(task['context_generation'],f.identity['context_generation']+1);self.assertEqual(task['baseline_required'],1)
    self.assertFalse(out['native_host_qualified'])

 def test_registered_mcp_source_commit_and_exact_replay(self):
  import test_v620_m2_source_commit as sources
  helper=sources.SourceCommitTests();self.addCleanup(helper.doCleanups)
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=helper.ready(profile);server=self.server(f);calls=self.registry(server);q=helper.source_request(f)
    out=calls['memory_commit'](q,str(f.root));self.assertTrue(out['ok'],out);self.assertTrue(out['durable_committed'])
    before=self.sqlstate(f);again=calls['memory_call']('commit_memory',dict(q,request_id=str(uuid.uuid4())),str(f.root))
    self.assertTrue(again['ok'],again);self.assertEqual(out['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))
    self.assertEqual(out['data']['persisted_operation_result'],again['data']['persisted_operation_result'])

 def test_registered_mcp_completion_requires_own_jobs_and_fresh_final_read(self):
  import test_v620_m2_completion as completion
  helper=completion.CompletionTests();self.addCleanup(helper.doCleanups)
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f,_=helper.completion_fixture(profile);server=self.server(f)
    server.register_adapter_capabilities(recovery_input_attestor=f.core.recovery_input_attestor)
    calls=self.registry(server);out=calls['memory_request_complete'](helper.complete_request(f),str(f.root))
    self.assertTrue(out['ok'],out);self.assertEqual(out['data']['completion_state'],'completion_pending')
    helper.drain(f,out['receipt_id']);read=calls['memory_resume_task'](helper.resume_request(f),str(f.root))
    self.assertTrue(read['ok'],read);self.assertEqual(read['data']['completion_state'],'completed');self.assertFalse(read['data']['mutation_ready'])

 def test_checkpoint_shell_front_door_uses_payload3_and_explicit_request(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    helper,f=self.current_fixture(profile);current=helper.current(f)
    task=self.query(f,'SELECT * FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]
    payload={'payload_version':3,'project_id':f.identity2['project_id'],'task_run_id':task['task_run_id'],
     'context_generation':task['context_generation'],'scope':json.loads(task['scope_json']),
     'active_request_ref':current['ref'],'objective':current['request']['objective'],
     'current_subtask':'Prepare exact weekly manifest','exact_next_action':'Finish remaining drafts without publishing',
     'last_completed':'Captured current request','working_files':[],'evidence':[],'user_constraints':['do not publish'],
     'provisional_hypotheses':[],'open_questions':[],'active_task_ids':[],'relevant_decision_ids':[]}
    path=f.root/'payload.json';path.write_text(json.dumps(payload));host,session=f.identity2['host_session_key'].split(':',1)
    env={**os.environ,'MEMORY_DIRECT_IO':'1' if profile=='local-direct' else '0','PROJECT_MEMORY_DB_PATH':str(f.db),
      'PROJECT_MEMORY_TASK_RUN_ID':task['task_run_id'],'PROJECT_MEMORY_CONTEXT_GENERATION':str(task['context_generation']),
      'PROJECT_MEMORY_OPERATION_ID':str(uuid.uuid4()),'PROJECT_MEMORY_PYTHON':sys.executable}
    proc=subprocess.run(['sh',str(SCRIPTS/'checkpoint.sh'),str(path),'manual','--host',host,'--host-session-id',session],
      env=env,capture_output=True,text=True,timeout=30)
    out=json.loads(proc.stdout);self.assertEqual(proc.returncode,0,(out,proc.stderr));self.assertTrue(out['continuity_committed'])
    row=self.query(f,'SELECT * FROM checkpoints WHERE checkpoint_id=?',(out['data']['checkpoint_id'],),plane='continuity')[0]
    saved=json.loads(row['payload_json']);self.assertEqual(saved['payload_version'],3);self.assertEqual(saved['active_request_ref'],current['ref'])

 def test_compact_mcp_wrapper_preserves_json_envelope(self):
  f=self.fixture();server=self.server(f)
  class Text:
   def __init__(self,**kw):self.__dict__.update(kw)
  class Result:
   def __init__(self,**kw):self.__dict__.update(kw)
  fake=types.ModuleType('mcp.types');fake.CallToolResult=Result;fake.TextContent=Text
  fake.ToolAnnotations=Result  # 7.0.2: the compact catalogue also registers the 6.5 read-only metadata probe
  with mock.patch.dict(sys.modules,{'mcp.types':fake}):
   calls=self.registry(server,compact=True);cap=capture.CaptureTests();cap.observe(f);q=cap.capture_request(f)
   result=calls['memory_request_capture'](q,str(f.root));self.assertEqual(len(result.content),1)
   saved=json.loads(result.content[0].text);self.assertTrue(saved['durable_committed']);self.assertEqual(saved['api_version'],2)
   observed=f.core.execute('request_capture',dict(q,request_id=str(uuid.uuid4())))
   self.assertEqual(saved['data']['persisted_receipt'],observed['data']['persisted_receipt'])

class TypedHookTests(M1Fixture):
 def request(self,f,name='PostToolUse',**kw):
  return {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
    'task_run_id':f.identity['task_run_id'],'context_generation':0,'event_name':name,
    'event_id':'delivered-'+str(uuid.uuid4()),'deadline_ms':30000,**kw}
 def captured(self,profile):
  f=self.fixture(profile);capture.CaptureTests().capture(f);return f

 def test_typed_prompt_metadata_pending_and_exact_event_dedupe(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.captured(profile);q=self.request(f,'UserPromptSubmit');a=f.core.execute('hook_event',q)
    b=f.core.execute('hook_event',{**q,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4())})
    self.assertTrue(a['ok'],a);self.assertTrue(a['notice_persisted']);self.assertTrue(b['ok'],b)
    self.assertEqual(a['data']['event_id'],b['data']['event_id']);self.assertFalse(a['data']['native_host_qualified'])
    rows=self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'");self.assertEqual(len(rows),1)
    saved=json.loads(rows[0]['metadata_json']);self.assertNotIn('prompt',saved)
    self.assertFalse(capture.CaptureTests().status(f)['ok'])

 def test_typed_prompt_outage_preserves_pending_file_before_database_import(self):
  f=self.captured('local-direct');q=self.request(f,'UserPromptSubmit')
  original=type(f.core).connection
  def broken(core,*a,**kw):raise OSError('injected database unavailable')
  with mock.patch.object(type(f.core),'connection',broken):out=f.core.execute('hook_event',q)
  self.assertFalse(out['ok']);self.assertTrue(out['notice_persisted'],out);self.assertFalse(out['notice_imported'])
  self.assertTrue(list((f.memory/'runtime/pending/intents').rglob('EVT-*.json')))
  out=f.core.execute('hook_event',q);self.assertTrue(out['ok'],out);self.assertTrue(out['notice_imported'])

 def test_typed_counter_replay_and_delivery_dedupe_preserve_gap(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.captured(profile);q=self.request(f,count=3);a=f.core.execute('hook_event',q)
    self.assertTrue(a['ok'],a);self.assertEqual(a['data']['tool_gap'],3)
    b=f.core.execute('hook_event',dict(q,request_id=str(uuid.uuid4())))
    self.assertEqual(a['data']['persisted_receipt'],b['data']['persisted_receipt']);self.assertTrue(b['replayed'])
    c=f.core.execute('hook_event',dict(q,operation_id=str(uuid.uuid4()),request_id=str(uuid.uuid4())))
    self.assertTrue(c['ok'],c);self.assertTrue(c['data']['deduplicated_event']);self.assertEqual(c['data']['tool_gap'],3)
    d=f.core.execute('hook_event',self.request(f,count=2));self.assertEqual(d['data']['tool_gap'],5)
    self.assertFalse(d['data']['mutation_ready']);self.assertFalse(d['data']['effect_executed'])

 def test_typed_hook_rejects_conflicting_event_and_reserved_source_uuid(self):
  from test_v620_m2_source_commit import SourceCommitTests
  helper=SourceCommitTests();f=helper.ready('local-direct');self.addCleanup(helper.doCleanups)
  q=self.request(f);self.assertTrue(f.core.execute('hook_event',q)['ok'])
  out=f.core.execute('hook_event',dict(q,count=2,operation_id=str(uuid.uuid4())))
  self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'INPUT_IDENTITY_CONFLICT')
  source=helper.source_request(f)
  out=f.core.execute('hook_event',self.request(f,operation_id=source['operation_id']))
  self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE')

 def test_typed_hook_foreign_task_refuses_without_counter_or_generation_change(self):
  f=self.captured('local-direct');before=self.sqlstate(f)
  for event in ('PostToolUse','SessionStart'):
   out=f.core.execute('hook_event',self.request(f,event,agent_id='foreign-agent'))
   self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'OWNER_MISMATCH')
  self.assertEqual(self.sqlstate(f),before)

 def test_typed_hook_counter_postcommit_error_retains_exact_receipt(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.captured(profile);q=self.request(f)
    def fault(name,core,details):
     if name=='m2_hook_counters_committed':raise OSError('observer lost')
    f.core.fault_hook=fault;a=f.core.execute('hook_event',q);f.core.fault_hook=None
    self.assertFalse(a['ok']);self.assertTrue(a['durable_committed'],a)
    b=f.core.execute('hook_event',dict(q,request_id=str(uuid.uuid4())))
    self.assertTrue(b['ok'],b);self.assertEqual(a['data']['persisted_receipt'],b['data']['persisted_receipt'])

 def test_typed_lifecycle_uses_api2_reset_and_exact_historical_replay(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.captured(profile);q=self.request(f,'PreCompact',observed_host_generation=7)
    a=f.core.execute('hook_event',q);self.assertTrue(a['ok'],a);self.assertTrue(a['durable_committed'])
    self.assertEqual(a['data']['context_generation'],1);self.assertFalse(a['data']['mutation_ready'])
    b=f.core.execute('hook_event',dict(q,request_id=str(uuid.uuid4())))
    self.assertTrue(b['ok'],b);self.assertEqual(a['data']['persisted_receipt'],b['data']['persisted_receipt'])
    c=f.core.execute('hook_event',self.request(f,'PostCompact',context_generation=1,observed_host_generation=7))
    self.assertTrue(c['ok'],c);self.assertEqual(c['data']['context_generation'],1)
    conflict=f.core.execute('hook_event',dict(q,event_id='another-event'))
    self.assertFalse(conflict['ok']);self.assertEqual(conflict['error']['code'],'IDEMPOTENCY_KEY_REUSE')

 def test_typed_lifecycle_postcommit_observer_error_preserves_child_outcome(self):
  f=self.captured('local-direct');q=self.request(f,'SessionStart')
  def fault(name,core,details):
   if name=='m2_context_reset_committed':raise OSError('reset response unavailable')
  f.core.fault_hook=fault;a=f.core.execute('hook_event',q);f.core.fault_hook=None
  self.assertFalse(a['ok']);self.assertTrue(a['durable_committed'],a)
  b=f.core.execute('hook_event',q);self.assertTrue(b['ok'],b)
  self.assertEqual(a['data']['persisted_receipt'],b['data']['persisted_receipt'])

 def test_typed_manual_compaction_preserves_checkpoint_policy(self):
  f=self.captured('local-direct');before=self.sqlstate(f)
  original=f.legacy.continuity_config
  def settings(path):return {**original(path),'enabled':True,'block_manual_compact_without_checkpoint':True}
  with mock.patch.object(f.legacy,'continuity_config',settings):
   out=f.core.execute('hook_event',self.request(f,'PreCompact',trigger='manual'))
  self.assertTrue(out['ok'],out);self.assertTrue(out['data']['manual_block_recommended'])
  self.assertEqual(self.sqlstate(f),before)

 def test_historical_manual_hook_receipt_precedes_changed_checkpoint_policy(self):
  f=self.captured('local-direct');q=self.request(f,'PreCompact',trigger='manual');original=f.legacy.continuity_config
  with mock.patch.object(f.legacy,'continuity_config',lambda path:{**original(path),'block_manual_compact_without_checkpoint':False}):
   first=f.core.execute('hook_event',q)
  self.assertTrue(first['ok'],first)
  with mock.patch.object(f.legacy,'continuity_config',lambda path:{**original(path),'enabled':True,'block_manual_compact_without_checkpoint':True}):
   replay=f.core.execute('hook_event',q)
  self.assertTrue(replay['ok'],replay);self.assertEqual(first['data']['persisted_receipt'],replay['data']['persisted_receipt'])

 def test_native_subagent_and_counter_routes_use_exact_typed_hooks(self):
  helper=AdapterCompleteTests();f=helper.fixture();self.addCleanup(helper.doCleanups)
  capture.CaptureTests().capture(f);helper.bind_hooks(f)
  event=helper.event(f,hook_event_name='SubagentStart');event.pop('prompt')
  _,out=helper.hook(f,event);self.assertTrue(out['operation_result']['ok'],out)
  self.assertEqual(out['operation_result']['data']['context_generation'],1)
  _,out=helper.hook(f,helper.event(f,hook_event_name='PostToolUse'))
  self.assertTrue(out['operation_result']['ok'],out);self.assertEqual(out['operation_result']['data']['tool_gap'],1)

 def test_native_duplicate_lifecycle_after_generation_advance_preserves_original_receipt(self):
  helper=AdapterCompleteTests();f=helper.fixture();self.addCleanup(helper.doCleanups)
  # 7.0.2: a host's repeat of one delivery is recognised by its delivery id (compaction_id here); a turn id
  # never is, as one turn carries many events.
  capture.CaptureTests().capture(f);helper.bind_hooks(f)
  event=helper.event(f,hook_event_name='PreCompact',compaction_generation=3,compaction_id='compact-'+str(uuid.uuid4()))
  _,a=helper.hook(f,event);_,b=helper.hook(f,event)
  self.assertTrue(a['operation_result']['ok'],a);self.assertTrue(b['operation_result']['ok'],b)
  self.assertEqual(a['operation_result']['data']['persisted_receipt'],b['operation_result']['data']['persisted_receipt'])
  self.assertEqual(self.query(f,'SELECT context_generation FROM pm_task_runs')[0]['context_generation'],1)

 def test_typed_child_storage_uses_original_absolute_deadline(self):
  f=self.captured('local-direct');q=self.request(f,'SessionStart');deadline=[]
  original=type(f.core).connection
  @contextlib.contextmanager
  def observed(core,*a,**kw):
   core.remaining();deadline.append(core.deadline)
   with original(core,*a,**kw) as conn:yield conn
  with mock.patch.object(type(f.core),'connection',observed):out=f.core.execute('hook_event',q)
  self.assertTrue(out['ok'],out);self.assertTrue(deadline)
  self.assertTrue(all(d<=f.core.deadline for d in deadline),(deadline,f.core.deadline))

if __name__=='__main__':unittest.main(verbosity=2)
