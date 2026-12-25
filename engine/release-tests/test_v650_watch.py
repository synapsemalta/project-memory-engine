# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""M1 integration in isolated stores with explicit synthetic input callbacks.

These tests prove engine/adapter wiring only. No native host or human approval
is represented by the fixture's synthetic current-input provider.
"""
import copy
from datetime import datetime, timezone
import json
import os
import shutil
import subprocess
from pathlib import Path
import sys
import unittest
import uuid
from unittest import mock
from test_v610_core import SCRIPTS
from test_v620_m1 import M1Fixture
import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_capture as capture_cases
import test_v620_m2_full_recovery as recovery_cases
import test_v621_native_binding as binding_cases
sys.path.insert(0,str(SCRIPTS))
from memory_v65_adapter_codex import normalise_hook


class WatchTests(M1Fixture):
    def ready_watch(self):
        bootstrap = bootstrap_cases.BootstrapTests()
        self.addCleanup(bootstrap.doCleanups)
        f = bootstrap.fresh('local-direct')
        f.identity2['host_session_key'] = 'codex:m1-fixture-chat'
        f.identity.update(f.identity2)
        bootstrap.opened(f, identity_binding={'mode':'host_explicit','host':'codex','source_ref':'test:m1-only'})
        with (f.memory/'config.yaml').open('a') as stream:
            # Pin this historical M1 fixture explicitly. Release packages now
            # default to the full scheduler; child milestone fixtures opt into
            # the particular later feature they exercise.
            stream.write('\ncontinuity:\n  v65_m1_enabled: true\n  v65_m1_test_interval_tokens: 512\n'
                '  v65_scheduler_enabled: false\n  v65_recovery_enabled: false\n'
                '  v65_consolidation_enabled: false\n  v65_claude_enabled: false\n')
        capture = capture_cases.CaptureTests()
        request, result = capture.capture(f)
        f.active_request_id = request['structured_request']['active_request_id']
        helper = recovery_cases.FullRecoveryTests()
        helper.ready(f)
        f.m1_helper = helper
        f.transcript = f.root/'m1-rollout.jsonl'
        f.transcript.write_text(json.dumps({'type':'session_meta','payload':{'id':'m1-fixture-chat'}})+'\n')
        self.sample(f,10000)
        return f

    def sample(self,f,used,window=256000):
        event={'type':'event_msg','timestamp':datetime.now(timezone.utc).isoformat(),
               'payload':{'type':'token_count','info':{'last_token_usage':{
                   'total_tokens':used,'input_tokens':used-10,'output_tokens':10},
                   'model_context_window':window}}}
        with f.transcript.open('a') as stream:
            stream.write(json.dumps(event)+'\n')

    def hook_request(self,f,tool='Bash',response='ok'):
        event={'session_id':'m1-fixture-chat','hook_event_name':'PostToolUse',
               'tool_name':tool,'tool_response':response,'transcript_path':str(f.transcript)}
        return {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
                **f.identity2,'task_run_id':f.identity['task_run_id'],'context_generation':0,
                'event_name':'PostToolUse','event_id':'call-'+str(uuid.uuid4()),
                'v65_event':normalise_hook(event),'deadline_ms':10000}

    def observe(self,f,**kwargs):
        request=self.hook_request(f,**kwargs)
        result=f.core.execute('hook_event',request)
        self.assertTrue(result['ok'],result)
        return request,result['data']

    def due(self,f):
        self.observe(f)
        self.sample(f,11000)
        _,result=self.observe(f)
        self.assertTrue(result['checkpoint_due'],result)
        self.assertIn('PROJECT MEMORY M1 CHECKPOINT REQUEST',result['message'])
        return result['request_created']

    def checkpoint(self,f,created,**changes):
        request=f.m1_helper.checkpoint_request(f)
        request.update(operation_id=created['operation_id'],checkpoint_request_id=created['request_id'])
        request.update(changes)
        return request

    def test_growth_to_exact_save_and_independent_readback(self):
        f=self.ready_watch();created=self.due(f)
        request=self.checkpoint(f,created)
        saved=f.core.execute('checkpoint_task',request)
        self.assertTrue(saved['ok'],saved)
        self.assertTrue(saved['continuity_committed'])
        self.assertEqual(saved['data']['checkpoint_request_id'],created['request_id'])
        _,observed=self.observe(f,tool='mcp__project_memory__memory_checkpoint_task')
        self.assertEqual(observed['last_verified']['checkpoint_id'],saved['data']['checkpoint_id'])
        self.assertEqual(observed['last_verified']['payload_sha256'],saved['data']['payload_sha256'])
        self.assertEqual(observed['last_verified']['observed_tool_events_since_request'],1)
        self.assertFalse(observed['checkpoint_due'])
        rows=self.query(f,'SELECT state FROM pm65_checkpoint_requests',plane='continuity')
        self.assertEqual(rows,[{'state':'verified'}])

    def test_command_hook_uses_exact_binding_and_delivers_checkpoint_instruction(self):
        f=self.ready_watch()
        _,bound=binding_cases.BindingTests().bind(f)
        self.assertTrue(bound['ok'],bound)
        hook=f.module.load_module('test650actualadapter','memory_v61_hook.py')
        def deliver():
            event={'session_id':'m1-fixture-chat','hook_event_name':'PostToolUse',
                   'cwd':str(f.db.parent.parent),'tool_name':'Bash','tool_response':'ok',
                   'tool_use_id':'call-'+str(uuid.uuid4()),'transcript_path':str(f.transcript)}
            with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}):
                handled,result=hook.handle(str(f.db.parent.parent),str(f.db),str(SCRIPTS/'memory_db.py'),event,'codex')
            self.assertTrue(handled)
            self.assertTrue(result['operation_result']['ok'],result)
            self.assertEqual(result['task_run_id'],f.identity['task_run_id'])
            return result
        self.assertIsNone(deliver()['message'])
        self.sample(f,11000)
        result=deliver()
        self.assertIn('PROJECT MEMORY M1 CHECKPOINT REQUEST',result['message'])
        self.assertLessEqual(len(result['message'].encode()),1200)
        self.assertFalse(result['native_host_qualified'])

    def test_outer_command_front_door_emits_context_and_verifies_saved_checkpoint(self):
        # Separate-process CLI coverage closes the gap between handle() fixtures
        # and the executable registered with Codex. It is still synthetic host
        # input and must never be counted as the actual native S2 pass.
        f=self.ready_watch()
        _,bound=binding_cases.BindingTests().bind(f)
        self.assertTrue(bound['ok'],bound)
        shutil.copytree(SCRIPTS,f.memory/'scripts',dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        def deliver(tool='Bash'):
            event={'session_id':'m1-fixture-chat','hook_event_name':'PostToolUse',
                   'cwd':str(f.db.parent.parent),'tool_name':tool,'tool_response':'fixture',
                   'tool_use_id':'call-'+str(uuid.uuid4()),'transcript_path':str(f.transcript)}
            result=subprocess.run([sys.executable,str(f.memory/'scripts/continuity_hook.py'),'--host','codex'],
                input=json.dumps(event),capture_output=True,text=True,timeout=15,cwd=f.db.parent.parent,
                env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1',
                     'PROJECT_MEMORY_TASK_RUN_ID':'','PROJECT_MEMORY_HOOK_DEBUG':'1'})
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(result.stderr,'',result.stderr)
            return json.loads(result.stdout) if result.stdout.strip() else None
        self.assertIsNone(deliver())
        self.sample(f,11000)
        output=deliver()
        self.assertEqual(output['hookSpecificOutput']['hookEventName'],'PostToolUse')
        self.assertIn('PROJECT MEMORY M1 CHECKPOINT REQUEST',output['hookSpecificOutput']['additionalContext'])
        rows=self.query(f,'SELECT request_id,operation_id FROM pm65_checkpoint_requests',plane='continuity')
        self.assertEqual(len(rows),1)
        saved=f.core.execute('checkpoint_task',self.checkpoint(f,rows[0]))
        self.assertTrue(saved['ok'],saved)
        self.assertIsNone(deliver('mcp__project_memory__memory_checkpoint_task'))
        states=self.query(f,'SELECT state,payload_sha256 FROM pm65_checkpoint_requests',plane='continuity')
        self.assertEqual(states,[{'state':'verified','payload_sha256':saved['data']['payload_sha256']}])

    def test_invalid_public_metadata_refuses_without_side_effect(self):
        f=self.ready_watch();before=self.sqlstate(f)
        for field,value in (('contract_version',True),('session_id',None),('tool_name',[])):
            request=self.hook_request(f);request['v65_event'][field]=value
            result=f.core.execute('hook_event',request)
            self.assertFalse(result['ok'],result)
            self.assertEqual(result['error']['code'],'VALIDATION_ERROR')
            self.assertEqual(before,self.sqlstate(f))

    def test_pending_new_input_suppresses_requests_and_old_checkpoint_write(self):
        f=self.ready_watch();created=self.due(f)
        checkpoint=self.checkpoint(f,created)
        capture_cases.CaptureTests().observe(f)
        self.sample(f,50000)
        _,result=self.observe(f)
        self.assertFalse(result['checkpoint_due'])
        self.assertTrue(result['waiting_for_capture'])
        before=self.sqlstate(f)
        saved=f.core.execute('checkpoint_task',checkpoint)
        self.assertFalse(saved['ok'],saved)
        self.assertEqual(before,self.sqlstate(f))

    def test_memory_calls_do_not_trigger_feedback_checkpoints(self):
        f=self.ready_watch();self.observe(f)
        self.sample(f,50000)
        _,result=self.observe(f,tool='mcp__project_memory__memory_resume_task',response='x'*10000)
        self.assertFalse(result['checkpoint_due'])
        self.assertEqual(self.query(f,'SELECT * FROM pm65_checkpoint_requests',plane='continuity'),[])

    def test_m1_proof_requires_numeric_growth_not_output_byte_estimate(self):
        f=self.ready_watch();self.observe(f)
        _,result=self.observe(f,response='x'*50000)
        self.assertGreater(result['growth_upper_bound_tokens'],512)
        self.assertEqual(result['observed_growth_tokens'],0)
        self.assertFalse(result['checkpoint_due'])

    def test_duplicate_delivery_and_one_open_request(self):
        f=self.ready_watch();created=self.due(f)
        request,result=self.observe(f)
        before=self.sqlstate(f)
        repeated=f.core.execute('hook_event',dict(request,request_id=str(uuid.uuid4())))
        self.assertTrue(repeated['ok'],repeated)
        self.assertTrue(repeated['data']['deduplicated_event'])
        self.assertEqual(before,self.sqlstate(f))
        self.sample(f,50000);self.observe(f)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_checkpoint_requests',plane='continuity')),1)

    def test_wrong_operation_and_request_owner_refuse_before_checkpoint_write(self):
        f=self.ready_watch();created=self.due(f)
        before=self.sqlstate(f)
        out=f.core.execute('checkpoint_task',self.checkpoint(f,created,operation_id=str(uuid.uuid4())))
        self.assertFalse(out['ok'],out)
        self.assertEqual(out['error']['code'],'OPERATION_MISMATCH')
        self.assertEqual(before,self.sqlstate(f))

    def test_checkpoint_and_request_link_roll_back_together(self):
        f=self.ready_watch();created=self.due(f);before=self.sqlstate(f)
        def fail(name,core,details):
            if name=='m2_checkpoint_written':
                raise RuntimeError('fixture failure before commit')
        f.core.fault_hook=fail
        out=f.core.execute('checkpoint_task',self.checkpoint(f,created))
        f.core.fault_hook=None
        self.assertFalse(out['ok'])
        self.assertEqual(before,self.sqlstate(f))
        saved=f.core.execute('checkpoint_task',self.checkpoint(f,created))
        self.assertTrue(saved['ok'],saved)

    def test_committed_checkpoint_replay_keeps_one_effect(self):
        f=self.ready_watch();created=self.due(f);request=self.checkpoint(f,created)
        saved=f.core.execute('checkpoint_task',request)
        self.assertTrue(saved['ok'],saved)
        replay=f.core.execute('checkpoint_task',dict(request,request_id=str(uuid.uuid4())))
        self.assertTrue(replay['ok'],replay)
        self.assertEqual(replay['receipt_id'],saved['receipt_id'])
        self.assertEqual(len(self.query(f,'SELECT * FROM checkpoints',plane='continuity')),1)

    def test_status_is_read_only_and_preserves_pending_input(self):
        f=self.ready_watch();self.observe(f)
        capture_cases.CaptureTests().observe(f)
        before=self.sqlstate(f)
        request={'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
                 'task_run_id':f.identity['task_run_id'],'context_generation':0}
        result=f.core.execute('watch_status',request)
        self.assertTrue(result['ok'],result)
        self.assertEqual(before,self.sqlstate(f))
        self.assertFalse(result['data']['mutation_ready'])


if __name__=='__main__':
    unittest.main()
