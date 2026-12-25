# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Isolated command/front-door lifecycle tests, never native host certification."""
import copy
import json
import os
import subprocess
import sys
import time
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v650_watch_state as scheduler_cases
import test_v621_native_binding as binding_cases
from memory_v65_adapter_codex import normalise_hook


class LifecycleTests(M1Fixture):
    def setup_lifecycle(self):
        helper=scheduler_cases.S3WatchTests();self.addCleanup(helper.doCleanups)
        f,b=helper.setup_scheduler();self.assertTrue(binding_cases.BindingTests().bind(f)[1]['ok'])
        f.hook=f.module.load_module('episode_command_fixture','memory_v61_hook.py')
        return f,b

    def generation(self,f):
        return self.query(f,'SELECT context_generation FROM pm_task_runs WHERE task_run_id=?',
            (f.identity['task_run_id'],))[0]['context_generation']

    def rows(self,f):return self.query(f,'SELECT * FROM pm65_compaction_episodes ORDER BY seq',plane='continuity')

    def command(self,f,name,event_id=None,**extra):
        event={'session_id':'m1-fixture-chat','hook_event_name':name,'agent_id':'root',
            'cwd':str(f.db.parent.parent),'event_id':event_id or str(uuid.uuid4()),
            'turn_id':'one-turn','transcript_path':str(f.transcript)}
        if name=='PostToolUse':event.update(tool_name='Bash',tool_response='fixture output')
        event.update(extra)
        with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}):
            handled,out=f.hook.handle(str(f.db.parent.parent),str(f.db),str(SCRIPTS/'memory_db.py'),event,'codex')
        self.assertTrue(handled,out)
        return out

    def ok(self,f,name,event_id=None,**extra):
        out=self.command(f,name,event_id,**extra)
        self.assertTrue(out['operation_result']['ok'],out)
        self.assertFalse(out['native_host_qualified'])
        return out

    def marker(self,f):
        with f.transcript.open('a') as stream:stream.write(json.dumps({'type':'compacted','payload':{}})+'\n')

    def portable(self,f,name):
        event={'session_id':'m1-fixture-chat','hook_event_name':name,'turn_id':'one-turn',
            'transcript_path':str(f.transcript)}
        if name=='PostToolUse':event.update(tool_name='Bash',tool_response='fixture')
        return {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
            **f.identity2,'task_run_id':f.identity['task_run_id'],'context_generation':self.generation(f),
            'event_name':name,'event_id':str(uuid.uuid4()),'v65_event':normalise_hook(event),'deadline_ms':10000}

    def test_K1_command_front_door_two_compactions_same_turn_with_duplicates(self):
        f,b=self.setup_lifecycle();b.sample(f,100000);self.ok(f,'PostToolUse')
        self.ok(f,'PreCompact','pre-one');self.assertEqual(self.generation(f),0)
        self.ok(f,'PreCompact','pre-one')
        self.marker(f);b.sample(f,10000);one=self.ok(f,'PostCompact','post-one')
        self.assertEqual(self.generation(f),1);self.assertEqual(len(one['operation_result']['data']['resets']),1)
        self.ok(f,'PostCompact','post-one');self.ok(f,'SessionStart','compact-one',source='compact')
        self.ok(f,'PreCompact','late-pre-one');self.assertEqual(self.generation(f),1)
        b.sample(f,110000);self.ok(f,'PostToolUse')
        self.ok(f,'PreCompact','pre-two');self.marker(f);b.sample(f,11000)
        self.ok(f,'PostCompact','post-two');self.ok(f,'SessionStart','compact-two',source='compact')
        self.assertEqual(self.generation(f),2)
        rows=self.rows(f);self.assertEqual([r['seq'] for r in rows],[1,2])
        self.assertTrue(all(r['reset_receipt_id'] for r in rows))
        self.assertNotEqual(rows[0]['reset_operation_id'],rows[1]['reset_operation_id'])
        self.assertEqual([r['state'] for r in rows],['recovering','recovering'])

    def test_K11_two_compactions_without_meter_or_marker_use_tool_or_stop_activity(self):
        for separator in ('PostToolUse','Stop'):
            with self.subTest(separator=separator):
                f,b=self.setup_lifecycle()
                missing={'transcript_path':str(f.root/'unavailable-transcript.jsonl')}
                self.ok(f,'PreCompact','unobserved-pre-one',**missing)
                one=self.ok(f,'PostCompact','unobserved-post-one',**missing)
                self.assertEqual(self.generation(f),1)
                self.assertTrue(one['operation_result']['data']['episode']['inferred'])
                self.ok(f,'PostCompact','unobserved-post-one',**missing)
                self.ok(f,separator,'activity-between-compactions',**missing)
                self.ok(f,'PreCompact','unobserved-pre-two',**missing)
                two=self.ok(f,'PostCompact','unobserved-post-two',**missing)
                self.ok(f,'PostCompact','unobserved-post-two',**missing)
                self.assertTrue(two['operation_result']['data']['episode']['inferred'])
                self.assertEqual(self.generation(f),2)
                rows=self.rows(f)
                self.assertEqual([r['seq'] for r in rows],[1,2])
                self.assertEqual(len({r['reset_receipt_id'] for r in rows}),2)
                self.assertTrue(all(r['reset_receipt_id'] for r in rows))

    def test_pre_without_completion_aborts_on_fresh_continued_work(self):
        f,b=self.setup_lifecycle();b.sample(f,100000)
        self.ok(f,'PreCompact');self.assertEqual(self.generation(f),0)
        b.sample(f,101000);out=self.ok(f,'PostToolUse')
        self.assertEqual(self.rows(f)[0]['state'],'not_completed')
        self.assertIsNone(self.rows(f)[0]['reset_receipt_id']);self.assertEqual(self.generation(f),0)
        self.assertNotIn('RECOVERY REQUIRED',out.get('message') or '')

    def test_marker_only_completion_is_observed_on_command_tool_hook(self):
        f,b=self.setup_lifecycle();b.sample(f,100000);self.ok(f,'PostToolUse')
        self.marker(f);b.sample(f,10000);out=self.ok(f,'PostToolUse')
        self.assertEqual(self.generation(f),1)
        self.assertTrue(out['operation_result']['data']['recovery_due'])
        self.assertFalse(out['continue_turn'])

    def test_native_prompt_notice_survives_episode_processing_and_exact_retry(self):
        f,b=self.setup_lifecycle();self.ok(f,'PostToolUse')
        out=self.ok(f,'UserPromptSubmit','prompt-event',message_id='exact-message',
            prompt='private fixture instruction')
        self.assertTrue(out['notice_result']['notice_persisted'])
        self.assertTrue(out['operation_result']['notice_persisted'])
        event_id=out['notice_result']['data']['event_id']
        state=self.sqlstate(f)
        replay=self.ok(f,'UserPromptSubmit','prompt-event',message_id='exact-message',
            prompt='private fixture instruction')
        self.assertEqual(replay['notice_result']['data']['event_id'],event_id)
        self.assertEqual(state,self.sqlstate(f))
        self.assertIn('CAPTURE REQUIRED',out['message'])
        self.assertNotIn('private fixture instruction',json.dumps(out))
        self.assertNotIn('private fixture instruction',json.dumps(self.sqlstate(f)))
        self.assertEqual(self.generation(f),0)

    def test_reset_crash_retries_same_reserved_receipt_without_second_generation(self):
        f,b=self.setup_lifecycle();b.sample(f,100000)
        pre=self.portable(f,'PreCompact');self.assertTrue(f.core.execute('hook_event',pre)['ok'])
        self.marker(f);b.sample(f,10000);post=self.portable(f,'PostCompact')
        def crash(name,core,details):
            if name=='pm65_episode_reset_committed':raise SystemExit('fixture crash before ledger acknowledgement')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):f.core.execute('hook_event',post)
        finally:f.core.fault_hook=None
        self.assertEqual(self.generation(f),1)
        self.assertIsNone(self.rows(f)[0]['reset_receipt_id'])
        replay=f.core.execute('hook_event',post);self.assertTrue(replay['ok'],replay)
        self.assertEqual(self.generation(f),1);self.assertTrue(self.rows(f)[0]['reset_receipt_id'])
        self.assertTrue(replay['data']['resets'][0]['replayed'])
        self.assertFalse(replay['data']['reset_pending'])

    def test_legacy_host_generation_sets_explicit_sequence_floor(self):
        f,b=self.setup_lifecycle()
        request={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
            **f.identity2,'task_run_id':f.identity['task_run_id'],'context_generation':0,
            'previous_context_generation':0,'observed_host_generation':7,'reason':'compaction'}
        result=f.core.execute('context_reset',request);self.assertTrue(result['ok'],result)
        self.ok(f,'PreCompact');self.ok(f,'PostCompact')
        self.assertEqual(self.rows(f)[0]['seq'],8);self.assertEqual(self.generation(f),2)

    def test_startup_restart_is_distinct_and_same_event_replays(self):
        f,b=self.setup_lifecycle()
        self.ok(f,'SessionStart','startup-one',source='startup')
        self.assertEqual(self.generation(f),1)
        self.ok(f,'SessionStart','startup-one',source='startup')
        self.assertEqual(self.generation(f),1);self.assertEqual(len(self.rows(f)),1)
        row=self.rows(f)[0];episode=json.loads(row['episode_json'])
        self.assertEqual(episode['opened_by'],'SessionStartRestart')
        self.assertEqual(json.loads(row['reset_request_json'])['reason'],'host_restart')

    def test_unknown_session_source_refuses_without_guess_or_state_write(self):
        f,b=self.setup_lifecycle();before=self.sqlstate(f)
        for source in (None,'unknown-source'):
            out=self.command(f,'SessionStart',**({'source':source} if source else {}))
            self.assertFalse(out['operation_result']['ok'],out)
            self.assertEqual(out['operation_result']['error']['code'],'CAPABILITY_UNAVAILABLE')
        self.assertEqual(before,self.sqlstate(f))

    def test_foreign_identity_and_changed_event_body_are_refused(self):
        f,b=self.setup_lifecycle();request=self.portable(f,'PreCompact')
        first=f.core.execute('hook_event',request);self.assertTrue(first['ok'],first)
        before=self.sqlstate(f)
        foreign=copy.deepcopy(request);foreign['host_session_key']='codex:other'
        self.assertFalse(f.core.execute('hook_event',foreign)['ok'])
        changed=copy.deepcopy(request);changed['v65_event']['turn_id']='other-turn'
        result=f.core.execute('hook_event',changed);self.assertFalse(result['ok'],result)
        self.assertEqual(result['error']['code'],'INPUT_IDENTITY_CONFLICT')
        self.assertEqual(before,self.sqlstate(f))

    def test_prompt_notice_survives_lifecycle_failure_without_capture(self):
        f,b=self.setup_lifecycle()
        with mock.patch('memory_v65_lifecycle.process',side_effect=ValueError('fixture lifecycle failure')):
            out=self.command(f,'UserPromptSubmit',message_id='failure-message',prompt='private fixture text')
        self.assertFalse(out['operation_result']['ok'])
        self.assertTrue(out['notice_result']['notice_persisted'])
        status=self.api(f,'request_status',task_run_id=f.identity['task_run_id'],budget={'max_bytes':16384})
        self.assertEqual(status['error']['code'],'REQUEST_CAPTURE_PENDING')
        self.assertEqual(status['data']['pending_event_ids'],[out['notice_result']['data']['event_id']])
        self.assertNotIn('private fixture text',json.dumps(self.sqlstate(f)))

    def test_two_processes_confirm_one_episode_and_share_one_reset_receipt(self):
        f,b=self.setup_lifecycle();b.sample(f,100000);self.ok(f,'PreCompact')
        self.marker(f);b.sample(f,10000);request=self.portable(f,'PostCompact')
        code='''import json,sys,time\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nimport memory_db as L\nimport memory_v61 as V\nrequest=json.loads(sys.stdin.readline())\nPath(sys.argv[4]).write_text("ready")\nuntil=time.monotonic()+10\nwhile not Path(sys.argv[3]).exists():\n if time.monotonic()>until:raise RuntimeError("fixture barrier timeout")\n time.sleep(.01)\nprint(json.dumps(V.Core(L,sys.argv[2],direct_io=True).execute("hook_event",request)))\n'''
        go=f.root/'episode-go';processes=[]
        for i in range(2):
            ready=f.root/('episode-ready-'+str(i))
            child=subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),str(go),str(ready)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1'})
            self.addCleanup(lambda p=child:p.kill() if p.poll() is None else None)
            child.stdin.write(json.dumps(request)+'\n');child.stdin.flush();processes.append((child,ready))
        until=time.monotonic()+10
        while not all(p.exists() for _,p in processes):
            self.assertLess(time.monotonic(),until,'fixture processes did not start');time.sleep(.01)
        go.write_text('go')
        for child,_ in processes:
            stdout,stderr=child.communicate(timeout=20)
            self.assertEqual(child.returncode,0,stderr);result=json.loads(stdout)
            self.assertTrue(result['ok'],result)
        self.assertEqual(self.generation(f),1);rows=self.rows(f);self.assertEqual(len(rows),1)
        receipts=self.query(f,"SELECT receipt_id FROM pm_commits WHERE operation_id=?",(rows[0]['reset_operation_id'],))
        self.assertEqual(receipts,[{'receipt_id':rows[0]['reset_receipt_id']}])


if __name__=='__main__':unittest.main()
