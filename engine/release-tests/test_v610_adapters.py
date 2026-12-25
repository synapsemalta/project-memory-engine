# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Exercise actual JSON CLI, registered facade bodies and native event adapters."""
from test_v610_context import ContextFixture
from test_v610_core import load,SCRIPTS
import test_v610_workers as worker_fixtures
import json
import os
from pathlib import Path
import subprocess
import sys
import types
import unittest
import uuid
from unittest import mock

class StubServer:
 def __init__(self,**kwargs):self.tools={}
 def tool(self,**kwargs):
  def register(function):
   from support_mcp_702 import synchronous
   self.tools[kwargs['name']]=synchronous(function);return function
  return register

class AdapterTests(ContextFixture):
 cp=worker_fixtures.WorkerTests.cp
 def facade(self):
  sdk=types.ModuleType('mcp.server');sdk.MCPServer=StubServer
  from support_mcp_702 import stub_types
  with mock.patch.dict(sys.modules,{'memory_db':self.legacy,'mcp':types.ModuleType('mcp'),'mcp.server':sdk,'mcp.types':stub_types()}):
   facade=load('facade61',SCRIPTS.parents[2]/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py');server=facade.build_server()
  facade.ALLOWED_ROOTS[:]=[str(self.root)];facade.DIRECT_IO=True
  return facade,server
 def cli(self,operation,request,flags=()):
  result=subprocess.run([sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(self.db),operation,'--request-json','-','--json',*flags],input=json.dumps(request),capture_output=True,text=True,timeout=15)
  lines=result.stdout.strip().splitlines();self.assertEqual(len(lines),1,result.stdout+result.stderr)
  return result,json.loads(lines[0])
 def test_cli_single_json_response_matches_facade_semantics(self):
  request=self.req(query='fixture',budget={'max_bytes':16000});process,a=self.cli('prepare_context',request);self.assertEqual(process.returncode,0,a)
  facade,server=self.facade();b=server.tools['memory_prepare_context'](request=request,project_root=str(self.root));self.assertTrue(b['ok'],b)
  self.assertEqual(a['data']['required_set_hash'],b['data']['required_set_hash']);self.assertEqual(a['data']['required'],b['data']['required']);self.assertEqual(a['api_version'],b['api_version'])
  self.assertNotIn('stdout',b);self.assertLessEqual(len(self.module.canonical(b).encode()),16000)
 def test_registered_mutation_postflight_preserves_known_receipt(self):
  facade,server=self.facade();context=server.tools['memory_prepare_context'](self.req(query='fixture'))['data']['context_id']
  actual=self.legacy._v61_adapter().core_module(self.legacy)
  def fail(core,response):raise OSError('registered postflight fault')
  request=self.req(operation_id=str(uuid.uuid4()),context_id=context,mutations=[self.mutation(record_id='A')],wait_for='follow_up')
  with mock.patch.object(actual.Core,'_wait_for_jobs',fail):result=server.tools['memory_commit'](request)
  self.assertTrue(result['ok'],result);self.assertTrue(result['durable_committed']);self.assertFalse(result['retry_safe']);self.assertIsNotNone(result['receipt_id'])
 def test_unsupported_legacy_write_is_refused_before_source_change(self):
  before=self.rows('SELECT * FROM tasks')
  args=self.legacy.build_parser().parse_args(['--direct-io',str(self.db),'upsert_task','--id','bad','--status','active','--summary','No ticket'])
  result=self.legacy.execute_command(args);self.assertFalse(result['ok']);self.assertFalse(result['durable_committed']);self.assertEqual(before,self.rows('SELECT * FROM tasks'))
 def test_cli_duplicate_key_and_nonfinite_payload_are_structured_errors(self):
  for value in ('{"api_version":1,"api_version":1}','{"api_version":1,"x":NaN}'):
   result=subprocess.run([sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(self.db),'commit_memory','--request-json','-','--json'],input=value,capture_output=True,text=True,timeout=15)
   body=json.loads(result.stdout);self.assertFalse(body['ok']);self.assertFalse(body['durable_committed']);self.assertEqual(body['error']['code'],'VALIDATION_ERROR')
 def test_cli_false_override_and_facade_allowlist_fail_closed(self):
  result,r=self.cli('discover',self.request(),('--no-direct-io',));self.assertEqual(r['error']['code'],'UNSAFE_COPY_MODE');self.assertEqual(result.returncode,2)
  facade,server=self.facade()
  with self.assertRaises(facade.AccessDenied):server.tools['memory_discover'](self.request(),project_root=str(self.root.parent))
 def test_native_hook_prepost_pair_and_duplicate_keep_one_generation(self):
  self.prepare()
  pre=self.core.execute('hook_event',self.req(operation_id=str(uuid.uuid4()),event_name='PreCompact',event_id='pre-event',trigger='auto'));self.assertTrue(pre['ok'],pre);self.identity['context_generation']=1
  duplicate=self.core.execute('hook_event',self.req(operation_id=str(uuid.uuid4()),event_name='PreCompact',event_id='pre-event',trigger='auto'));self.assertTrue(duplicate['ok'],duplicate)
  post=self.core.execute('hook_event',self.req(operation_id=str(uuid.uuid4()),event_name='PostCompact',event_id='post-event',trigger='auto'));self.assertTrue(post['ok'],post)
  self.assertEqual(self.rows('SELECT context_generation FROM pm_task_runs')[0]['context_generation'],1)
 def test_hook_adapter_routes_v7_and_never_copies_tool_output(self):
  self.prepare();hook=load('hook61',SCRIPTS/'memory_v61_hook.py')
  event={'hook_event_name':'PostToolUse','session_id':'chat-A','agent_id':'root','task_run_id':self.identity['task_run_id'],'tool_output':'SECRET_UNTRUSTED_DONT_STORE'}
  handled,result=hook.handle(str(self.root),str(self.db),str(SCRIPTS/'memory_db.py'),event,'test');self.assertTrue(handled)
  corpus=str(self.rows('SELECT * FROM continuity_meta','continuity'));self.assertNotIn('SECRET_UNTRUSTED_DONT_STORE',corpus)
 def test_uuid_that_looks_like_phone_survives_id_and_scope_redaction(self):
  # 6.6.0: card redaction checks Luhn digits, so the old UUID is no longer blanked as text.
  # This UUID still embeds a valid card number; IDs and scopes must survive either way.
  tricky='41111111-1111-1111-a000-000000000000';self.assertNotEqual(self.legacy.redact_text(tricky),tricky)
  result=self.commit([self.mutation(record_id=tricky)]);self.assertTrue(result['ok'],result);self.assertEqual(self.rows('SELECT task_id FROM tasks')[0]['task_id'],tricky)
  self.prepare();payload=self.cp();payload['source_refs']=[{'kind':'task','id':tricky,'version':1}]
  saved=self.mutate('checkpoint_task',payload=payload);self.assertTrue(saved['ok'],saved)
  checkpoint=json.loads(self.rows('SELECT payload_json FROM checkpoints','continuity')[0]['payload_json']);self.assertEqual(checkpoint['source_refs'][0]['id'],tricky)
 def test_transport_serialization_failure_keeps_plane_and_retry_fields(self):
  request=self.req(operation_id=str(uuid.uuid4()),context_id=self.prepare()['data']['context_id'],mutations=[self.mutation(record_id='A')]);result=self.core.execute('commit_memory',request)
  result['data']['invalid_object']=object();adapter=self.legacy._v61_adapter();wire=json.loads(adapter.serialize(self.module,result))
  self.assertTrue(wire['durable_committed']);self.assertFalse(wire['retry_safe']);self.assertEqual(wire['receipt_id'],result['receipt_id'])

if __name__=='__main__':unittest.main(verbosity=2)
