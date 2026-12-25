# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""S4 empty-shell and identity tests in disposable stores; no native pass."""
import copy
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v620_m2_capture as capture_cases
import test_v620_m2_full_recovery as recovery_cases
import test_v620_m2_bootstrap as bootstrap_cases
sys.path.insert(0,str(SCRIPTS))
from memory_v65_auto_bind import ensure_bound


class AutomaticBindingTests(M1Fixture):
    def fresh(self):
        f=self.fixture('local-direct',open_task=False)
        # The command adapter selects protocol2 before calling these private helpers.
        f.core._supported_durable_schema=8;f.core._supported_continuity_schema=3;f.core._writer_protocol=2
        with (f.memory/'config.yaml').open('a') as stream:stream.write('\ncontinuity:\n  v65_scheduler_enabled: true\n')
        f.hook=f.module.load_module('s4_command_fixture','memory_v61_hook.py')
        return f

    def meta(self,f):
        with f.core.connection(maintenance=True) as conn:return f.module.metadata(conn)

    def owner(self,chat):return {'host_session_key':'codex:'+chat,'agent_id':'root'}

    def event(self,f,chat='chat-a',message='message-one',**extra):
        # 6.6.7 (F6): a real Codex chat always names its (absolute) chat log, often
        # before the file exists; only Codex helper chats arrive without one.
        event={'session_id':chat,'agent_id':'root','cwd':str(f.db.parent.parent),
            'hook_event_name':'UserPromptSubmit','message_id':message,'turn_id':message,
            # Absolute on every system: Windows needs a drive (a hosted test run).
            'transcript_path':os.path.join(os.path.abspath(os.sep),'codex-sessions','rollout-'+chat+'.jsonl'),
            'prompt':'Private first prompt should not become an automatic objective.'}
        event.update(extra)
        return event

    def command(self,f,chat='chat-a',message='message-one',**extra):
        event=self.event(f,chat,message,**extra)
        with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}):
            handled,out=f.hook.handle(str(f.db.parent.parent),str(f.db),str(SCRIPTS/'memory_db.py'),event,'codex')
        self.assertTrue(handled,out)
        return out

    def command_core(self,f,event):
        # Same private command path, retaining the fixture's injected crash hook.
        with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}):
            handled,out=f.hook._handle_v62(f.core,f.module,event,'codex',self.meta(f))
        self.assertTrue(handled,out)
        return out

    def test_B1_first_prompt_opens_exact_empty_shell_and_keeps_notice_pending(self):
        f=self.fresh();before=self.query(f,'SELECT * FROM pm_versions')
        out=self.command(f)
        self.assertTrue(out['operation_result']['ok'],out)
        self.assertTrue(out['automatic_binding']['created'])
        self.assertEqual(out['automatic_binding']['capture_state'],'awaiting_capture')
        rows=self.query(f,'SELECT * FROM pm_task_runs');self.assertEqual(len(rows),1)
        task=rows[0];self.assertEqual(task['objective'],'')
        self.assertEqual(task['host_session_key'],'codex:chat-a');self.assertEqual(task['worktree_id'],'WT-main')
        self.assertEqual(task['input_revision'],1);self.assertTrue(task['baseline_required'])
        self.assertEqual(self.query(f,'SELECT * FROM pm_request_bindings'),[])
        self.assertEqual(self.query(f,'SELECT * FROM pm_versions'),before)
        event=self.query(f,'SELECT * FROM pm_input_events')[0]
        self.assertEqual(event['state'],'pending');self.assertEqual(event['task_run_id'],task['task_run_id'])
        self.assertNotIn('Private first prompt',json.dumps(self.sqlstate(f)))
        self.assertFalse(out['automatic_binding']['current_input_confirmed'])
        self.assertFalse(out['automatic_binding']['mutation_ready'])

    def test_second_prompt_and_exact_retry_never_open_another_shell(self):
        f=self.fresh();one=self.command(f);run=one['task_run_id']
        replay=self.command(f);self.assertEqual(replay['task_run_id'],run)
        self.command(f,message='message-two')
        self.assertEqual(len(self.query(f,'SELECT * FROM pm_task_runs')),1)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='task_open'")),1)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='task_bind'")),1)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),2)
        self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],2)

    def test_disabled_binding_keeps_first_input_without_creating_a_shell(self):
        for value in ('false','invalid-value'):
            with self.subTest(value=value):
                f=self.fresh()
                with (f.memory/'config.yaml').open('a') as stream:
                    stream.write('  automatic_binding_enabled: '+value+'\n')
                before=(f.memory/'config.yaml').read_bytes();out=self.command(f)
                self.assertEqual(self.query(f,'SELECT task_run_id FROM pm_task_runs'),[])
                self.assertEqual(self.query(f,"SELECT receipt_id FROM pm_commits WHERE operation_type IN ('task_open','task_bind')"),[])
                self.assertTrue(self.query(f,"SELECT event_id FROM pm_input_events WHERE state='pending'"))
                self.assertEqual((f.memory/'config.yaml').read_bytes(),before)
                self.assertFalse(f.core.L.continuity_config(str(f.memory))['automatic_binding_enabled'])

    def test_disabling_binding_preserves_existing_exact_shell(self):
        f=self.fresh();first=self.command(f)
        before=self.query(f,"SELECT receipt_id FROM pm_commits WHERE operation_type IN ('task_open','task_bind')")
        with (f.memory/'config.yaml').open('a') as stream:stream.write('  automatic_binding_enabled: false\n')
        second=self.command(f,message='message-two')
        self.assertEqual(second['task_run_id'],first['task_run_id'])
        self.assertEqual(before,self.query(f,"SELECT receipt_id FROM pm_commits WHERE operation_type IN ('task_open','task_bind')"))
        self.assertEqual(len(self.query(f,'SELECT event_id FROM pm_input_events')),2)

    def capture_actual_fixture(self,f,out):
        row=self.query(f,'SELECT * FROM pm_task_runs WHERE task_run_id=?',(out['task_run_id'],))[0]
        f.identity2.update(self.owner('chat-a'))
        f.identity.update(task_run_id=row['task_run_id'],context_generation=0)
        cap=capture_cases.CaptureTests();body=cap.body(f)
        body['scope']['task_id']=row['task_id'];body['objective']='The fixture agent explicitly captures the requested work.'
        req=cap.capture_request(f,body=body)
        result=f.core.execute('request_capture',req);self.assertTrue(result['ok'],result)
        f.active_request_id=body['active_request_id']
        helper=recovery_cases.FullRecoveryTests();self.addCleanup(helper.doCleanups);helper.ready(f)
        return helper

    def test_B2_foreign_chat_cannot_checkpoint_the_first_chats_request(self):
        f=self.fresh();a=self.command(f);b=self.command(f,chat='chat-b',message='message-b')
        for result in (a,b):self.assertTrue(result.get('operation_result',{}).get('ok'),result)
        self.assertNotEqual(a['task_run_id'],b['task_run_id'])
        helper=self.capture_actual_fixture(f,a);request=helper.checkpoint_request(f)
        before=self.sqlstate(f);request['host_session_key']='codex:chat-b'
        result=f.core.execute('checkpoint_task',request)
        self.assertFalse(result['ok'],result);self.assertEqual(result['error']['code'],'OWNER_MISMATCH')
        self.assertEqual(before,self.sqlstate(f))
        # The same valid shell can acquire intent only through the guarded capture.
        status=self.api(f,'request_status',task_run_id=a['task_run_id'])
        self.assertTrue(status['ok'],status);self.assertTrue(status['data']['requests'])

    def test_generated_numeric_digest_uses_uuid_before_guarded_task_open(self):
        f=self.fresh();meta=self.meta(f);owner=self.owner('numeric-generated-id')
        route=f.module.load_module('auto_id_fixture_routing','memory_v621_binding.py')
        tree=self.query(f,"SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        domain=route.domain(meta,owner,tree);original=f.module.digest
        # 6.6.7 (F39): the identity screen now checks card/IBAN check digits, so the
        # hazard needs a digest whose digits form a real (Luhn-valid Visa) card number.
        digest='a8fb4111111111111111bcd1174b850a'+'a'*32
        fm=f.module.load_module('auto_id_fixture_foundation','memory_v62.py')
        with self.assertRaises(f.module.PMError):
            fm.Foundation(f.core,vars(f.module))._privacy_identifier('TASK-AUTO-'+digest[:32],'task_id')
        with mock.patch.object(f.module,'digest',side_effect=lambda value: digest if value==domain else original(value)):
            task,_,_=ensure_bound(f.core,f.module,meta,owner,str(f.root))
            repeated,_,_=ensure_bound(f.core,f.module,self.meta(f),owner,str(f.root))
        suffix=task['task_id'][len('TASK-AUTO-'):]
        self.assertEqual(str(uuid.UUID(suffix)),suffix)
        self.assertEqual(repeated['task_run_id'],task['task_run_id'])
        self.assertEqual(len(self.query(f,'SELECT * FROM pm_task_runs')),1)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='task_open'")),1)
        self.assertEqual(task['objective'],'')

    def test_accepted_legacy_task_id_survives_partial_open_and_retry(self):
        f=self.fresh();meta=self.meta(f);owner=self.owner('accepted-legacy-id')
        route=f.module.load_module('legacy_id_fixture_routing','memory_v621_binding.py')
        tree=self.query(f,"SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        domain=route.domain(meta,owner,tree);original=f.module.digest;digest='abcd'*16
        def crash(name,core,details):
            if name=='pm65_auto_task_opened':raise SystemExit('fixture partial legacy open')
        with mock.patch.object(f.module,'digest',side_effect=lambda value: digest if value==domain else original(value)):
            f.core.fault_hook=crash
            try:
                with self.assertRaises(SystemExit):ensure_bound(f.core,f.module,meta,owner,str(f.root))
            finally:f.core.fault_hook=None
            before=self.query(f,'SELECT task_run_id,task_id FROM pm_task_runs')[0]
            task,_,out=ensure_bound(f.core,f.module,self.meta(f),owner,str(f.root))
        self.assertEqual(task['task_id'],'TASK-AUTO-'+digest[:32])
        self.assertEqual(task['task_run_id'],before['task_run_id']);self.assertFalse(out['created'])
        self.assertEqual(len(self.query(f,'SELECT * FROM pm_task_runs')),1)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='task_open'")),1)

    def test_B3_missing_identity_unregistered_root_and_explicit_hint_write_no_task(self):
        f=self.fresh();meta=self.meta(f);before=self.sqlstate(f)
        for owner,cwd,hint in [(self.owner(''),str(f.root),None),(self.owner('a'),str(f.root/'unknown'),None),
                               (self.owner('a'),str(f.root),'other-task')]:
            with self.assertRaises(f.module.PMError):
                ensure_bound(f.core,f.module,meta,owner,cwd,explicit_run=hint)
        self.assertEqual(before,self.sqlstate(f))

    def test_B3_two_registered_roots_matching_cwd_refuse_without_bootstrap(self):
        f=self.fresh();row=self.query(f,"SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        row['worktree_id']='WT-duplicate'
        # Current schema already prevents duplicate roots. Keep that constraint.
        with self.assertRaises(f.legacy.sqlite3.IntegrityError):
            capture_cases.CaptureTests().mutate_db(f,
                'INSERT INTO pm_worktrees('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',tuple(row.values()))
        before=self.sqlstate(f)
        # Exercise the defensive cardinality check without weakening the store.
        original=f.core.connection;meta=self.meta(f)
        @contextlib.contextmanager
        def ambiguous(*args,**kwargs):
            with original(*args,**kwargs) as conn:
                class ReadProxy:
                    def execute(self,sql,args=()):
                        result=conn.execute(sql,args)
                        if sql=='SELECT * FROM pm_worktrees WHERE canonical_root=? AND active=1':
                            rows=result.fetchall()
                            return type('Rows',(),{'fetchall':lambda self:rows+rows})()
                        return result
                yield ReadProxy()
        with mock.patch.object(f.core,'connection',ambiguous):
            with self.assertRaises(f.module.PMError):
                ensure_bound(f.core,f.module,meta,self.owner('a'),str(f.root))
        self.assertEqual(before,self.sqlstate(f));self.assertEqual(self.query(f,'SELECT * FROM pm_task_runs'),[])

    def test_existing_foreign_binding_is_not_replaced(self):
        f=self.fresh();a=self.command(f);b=self.command(f,chat='chat-b',message='b')
        for result in (a,b):self.assertTrue(result.get('operation_result',{}).get('ok'),result)
        meta=self.meta(f);routing=f.module.load_module('s4_binding_inspection','memory_v621_binding.py')
        tree=self.query(f,"SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        key=routing.PREFIX+f.module.digest(routing.domain(meta,self.owner('chat-a'),tree))
        self.assertIn(key,meta,{'expected':key,'bindings':{k:v for k,v in meta.items() if k.startswith(routing.PREFIX)}})
        value=json.loads(meta[key]);value['task_run_id']=b['task_run_id']
        capture_cases.CaptureTests().mutate_db(f,'UPDATE meta SET value=? WHERE key=?',(json.dumps(value),key))
        before=self.sqlstate(f)
        with self.assertRaises(f.module.PMError):
            ensure_bound(f.core,f.module,self.meta(f),self.owner('chat-a'),str(f.root))
        self.assertEqual(before,self.sqlstate(f));self.assertEqual(len(self.query(f,'SELECT * FROM pm_task_runs')),2)

    def test_crash_after_open_reuses_receipt_and_original_empty_run(self):
        f=self.fresh();meta=self.meta(f);owner=self.owner('crash-chat')
        def crash(name,core,details):
            if name=='pm65_auto_task_opened':raise SystemExit('fixture crash after task open')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):ensure_bound(f.core,f.module,meta,owner,str(f.root))
        finally:f.core.fault_hook=None
        first=self.query(f,'SELECT * FROM pm_task_runs');self.assertEqual(len(first),1)
        task,binding,out=ensure_bound(f.core,f.module,meta,owner,str(f.root))
        self.assertEqual(task['task_run_id'],first[0]['task_run_id']);self.assertFalse(out['created'])
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='task_open'")),1)
        self.assertEqual(task['objective'],'')

    def test_changed_worktree_after_partial_open_refuses_new_effect_identity(self):
        f=self.fresh();meta=self.meta(f);owner=self.owner('changed-tree')
        def crash(name,core,details):
            if name=='pm65_auto_task_opened':raise SystemExit('fixture partial open')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):ensure_bound(f.core,f.module,meta,owner,str(f.root))
        finally:f.core.fault_hook=None
        capture_cases.CaptureTests().mutate_db(f,"UPDATE pm_worktrees SET branch_ref='refs/heads/changed' WHERE worktree_id='WT-main'")
        before=self.sqlstate(f)
        with self.assertRaises(f.module.PMError):ensure_bound(f.core,f.module,self.meta(f),owner,str(f.root))
        self.assertEqual(before,self.sqlstate(f));self.assertEqual(len(self.query(f,'SELECT * FROM pm_task_runs')),1)

    def test_command_crash_after_open_preserves_notice_and_retry_finishes_original_binding(self):
        f=self.fresh();event=self.event(f)
        def crash(name,core,details):
            if name=='pm65_auto_task_opened':raise SystemExit('fixture crash after opening shell')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):self.command_core(f,event)
        finally:f.core.fault_hook=None
        tasks=self.query(f,'SELECT * FROM pm_task_runs');self.assertEqual(len(tasks),1)
        notices=self.query(f,'SELECT * FROM pm_input_events');self.assertEqual(len(notices),1)
        self.assertEqual(notices[0]['state'],'pending');self.assertIsNone(notices[0]['task_run_id'])
        self.assertEqual(self.query(f,'SELECT * FROM pm_request_bindings'),[])
        out=self.command_core(f,event);self.assertTrue(out['operation_result']['ok'],out)
        self.assertEqual(out['task_run_id'],tasks[0]['task_run_id'])
        notice=self.query(f,'SELECT * FROM pm_input_events')[0]
        self.assertEqual(notice['event_id'],notices[0]['event_id'])
        self.assertEqual(notice['task_run_id'],tasks[0]['task_run_id']);self.assertEqual(notice['state'],'pending')
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='task_open'")),1)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='task_bind'")),1)
        self.assertNotIn(event['prompt'],json.dumps(self.sqlstate(f)))

    def test_command_missing_session_writes_nothing_and_foreign_hint_preserves_only_arrival(self):
        f=self.fresh();before=self.sqlstate(f)
        out=self.command(f,session_id=None)
        self.assertIn('IDENTITY REQUIRED',out['message']);self.assertEqual(before,self.sqlstate(f))
        a=self.command(f);self.assertTrue(a['operation_result']['ok'],a)
        tasks=self.query(f,'SELECT * FROM pm_task_runs');bindings=self.query(f,'SELECT * FROM pm_request_bindings')
        out=self.command(f,chat='chat-b',message='foreign-hint',task_run_id=a['task_run_id'])
        self.assertIn('Automatic exact task binding needs attention',out['message'])
        self.assertIn('explicit task hint',out['binding_error'])
        self.assertTrue(out['notice_result']['notice_persisted'])
        self.assertEqual(tasks,self.query(f,'SELECT * FROM pm_task_runs'))
        self.assertEqual(bindings,self.query(f,'SELECT * FROM pm_request_bindings'))
        notice=self.query(f,'SELECT * FROM pm_input_events WHERE event_id=?',
            (out['notice_result']['data']['event_id'],))[0]
        self.assertIsNone(notice['task_run_id']);self.assertEqual(notice['state'],'pending')

    def test_awaiting_capture_option_cannot_claim_captured_state_or_authority(self):
        f=self.fresh();helper=bootstrap_cases.BootstrapTests()
        # Portable bootstrap proves this is an explicit, strict API option.
        f.identity2['host_session_key']='portable:bootstrap-A';before=self.sqlstate(f)
        for state in ('captured','ready',True,None,{'state':'awaiting_capture'}):
            result=f.core.execute('task_open',helper.open_request(f,capture_state=state))
            self.assertFalse(result['ok'],result);self.assertEqual(result['error']['code'],'VALIDATION_ERROR')
            self.assertEqual(before,self.sqlstate(f))
        result=f.core.execute('task_open',helper.open_request(f,capture_state='awaiting_capture'))
        self.assertTrue(result['ok'],result);self.assertFalse(result['data']['mutation_ready'])
        self.assertEqual(self.query(f,'SELECT objective FROM pm_task_runs'),[{'objective':''}])

    def test_two_command_processes_share_one_empty_task_and_one_pending_notice(self):
        f=self.fresh();event=self.event(f)
        code='''import json,sys,time\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nimport memory_v61_hook as H\nevent=json.loads(sys.stdin.readline())\nPath(sys.argv[4]).write_text("ready")\nuntil=time.monotonic()+10\nwhile not Path(sys.argv[3]).exists():\n if time.monotonic()>until:raise RuntimeError("fixture barrier timeout")\n time.sleep(.01)\nhandled,out=H.handle(str(Path(sys.argv[2]).parent.parent),sys.argv[2],str(Path(sys.argv[1])/"memory_db.py"),event,"codex")\nprint(json.dumps({"handled":handled,"result":out}))\n'''
        go=f.root/'auto-bind-go';processes=[];results=[]
        for i in range(2):
            ready=f.root/('auto-bind-ready-'+str(i))
            child=subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),str(go),str(ready)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1','PROJECT_MEMORY_TASK_RUN_ID':''})
            self.addCleanup(lambda p=child:p.kill() if p.poll() is None else None)
            child.stdin.write(json.dumps(event)+'\n');child.stdin.flush();processes.append((child,ready))
        until=time.monotonic()+10
        while not all(p.exists() for _,p in processes):
            self.assertLess(time.monotonic(),until,'fixture processes did not start');time.sleep(.01)
        go.write_text('go')
        for child,_ in processes:
            stdout,stderr=child.communicate(timeout=20)
            self.assertEqual(child.returncode,0,stderr);result=json.loads(stdout)
            self.assertTrue(result['handled'],result)
            self.assertTrue(result['result'].get('operation_result',{}).get('ok'),result)
            results.append(result['result'])
        tasks=self.query(f,'SELECT * FROM pm_task_runs');self.assertEqual(len(tasks),1)
        self.assertEqual({r['task_run_id'] for r in results},{tasks[0]['task_run_id']})
        self.assertEqual(tasks[0]['objective'],'');self.assertEqual(tasks[0]['input_revision'],1)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='task_open'")),1)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='task_bind'")),1)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),1)
        self.assertEqual(self.query(f,'SELECT * FROM pm_request_bindings'),[])


if __name__=='__main__':unittest.main()
