# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Fresh-input/recovery output integration in disposable synthetic host sessions."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v650_claude_collector as collector_cases
import test_v650_recovery_package as package_cases
from memory_v65_adapter_claude import format_result


class RecoveryInputTests(M1Fixture):
    def fresh(self,session='claude-fixture'):
        h=collector_cases.ClaudeWiringTests();self.addCleanup(h.doCleanups);f=h.fresh(session)
        saved=f.core.execute('checkpoint_task',f.helper.checkpoint_request(f));self.assertTrue(saved['ok'],saved)
        f.input_helper=h;h.sample(f,10000);h.command(f,tool_use_id='before')
        h.command(f,'PreCompact');h.sample(f,1000);h.command(f,'PostCompact')
        return f

    def prompt(self,f,prompt_id=None):
        prompt_id=prompt_id or str(uuid.uuid4())
        out=f.input_helper.command(f,'UserPromptSubmit',prompt_id=prompt_id,
            prompt='Continue the same fixture task after compaction.')
        formatted=format_result(out,{'hook_event_name':'UserPromptSubmit'})
        return out,formatted['hookSpecificOutput']['additionalContext'] if formatted else None,prompt_id

    def deliveries(self,f):return self.query(f,'SELECT * FROM pm65_recovery_deliveries ORDER BY rowid',plane='continuity')

    def assert_accounted(self,f,text):
        sha=hashlib.sha256(text.encode()).hexdigest()
        rows=[r for r in self.deliveries(f) if r['payload_sha256']==sha]
        self.assertEqual(len(rows),1,rows);row=rows[0]
        self.assertEqual(row['payload_bytes'],len(text.encode()));self.assertEqual(row['state'],'accounted')
        self.assertLessEqual(row['payload_bytes'],2000);self.assertEqual(row['overhead_bytes'],200)
        return row

    def test_first_prompt_notice_and_card_are_one_exact_accounted_packet(self):
        for session in ('claude-fixture','c'*116):
            f=self.fresh(session);out,text,prompt_id=self.prompt(f)
            self.assertIn('CAPTURE REQUIRED',text);self.assertIn('PROJECT MEMORY RECOVERY',text)
            pending=self.query(f,"SELECT event_id FROM pm_input_events WHERE state='pending'")[0]['event_id']
            self.assertIn(pending,text);self.assertNotIn('Continue the same fixture',text)
            current_ref=json.loads(next(line.removeprefix('Active request: ') for line in text.splitlines()
                if line.startswith('Active request: ')))
            self.assertEqual(current_ref['input_revision'],
                self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'])
            row=self.assert_accounted(f,text);self.assertEqual(row['operation'],'hook_recovery_card')
            self.assertEqual(out['operation_result']['data']['recovery_card']['card_payload_bytes'],len(text.encode()))
            # 6.7.0: Claude Code keeps one prompt_id for every message of a running turn, so a
            # second prompt hook call is a new message: its own notice, never the card again.
            repeated,again,_=self.prompt(f,prompt_id)
            self.assertIn('CAPTURE REQUIRED',again);self.assertNotIn('PROJECT MEMORY RECOVERY',again)
            self.assertNotEqual(again,text)
            self.assertEqual(len([r for r in self.deliveries(f) if r['operation']=='hook_recovery_card']),1)
            self.assertFalse(repeated['native_host_qualified'])

    def test_later_new_input_is_accounted_without_repeating_the_recovery_card(self):
        f=self.fresh();first=f.input_helper.command(f,'SessionStart',source='compact')
        self.assertIn('PROJECT MEMORY RECOVERY',first['message']);self.assert_accounted(f,first['message'])
        out,text,prompt_id=self.prompt(f)
        self.assertIn('CAPTURE REQUIRED',text);self.assertNotIn('PROJECT MEMORY RECOVERY',text)
        self.assertEqual(self.assert_accounted(f,text)['operation'],'hook_input_notice')
        self.assertEqual(out['operation_result']['data']['recovery_card']['card_status'],'input_notice_accounted')
        again=self.prompt(f,prompt_id)[1]   # 6.7.0: the same prompt_id is a new message
        self.assertIn('CAPTURE REQUIRED',again);self.assertNotIn('PROJECT MEMORY RECOVERY',again)
        self.assertEqual(len([r for r in self.deliveries(f) if r['operation']=='hook_recovery_card']),1)
        self.assertEqual(len([r for r in self.deliveries(f) if r['operation']=='hook_input_notice']),2)

    def test_pending_capture_remains_available_but_does_not_clear_baseline(self):
        f=self.fresh();self.prompt(f)
        base={'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,'task_run_id':f.identity['task_run_id']}
        status=f.core.execute('request_status',base);d=status['data']
        self.assertFalse(status['ok']);self.assertEqual(status['error']['code'],'REQUEST_CAPTURE_PENDING')
        self.assertTrue(d['pending_event_ids']);self.assertFalse(d['mutation_ready'])
        captured=f.core.execute('request_capture',{**base,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
            'context_generation':d['context_generation'],'expected_input_revision':d['input_revision'],
            'expected_binding_revision':d['binding_revision'],
            'pending_event_ids':d['pending_event_ids'],'pending_set_sha256':d['pending_set_sha256'],
            'mode':'no_request_change','reason':'The actual fixture instruction continues the existing task.',
            'capture_provenance':{'mode':'agent_interpretation','source_ref':'fixture:recovery-new-input'}})
        self.assertTrue(captured['ok'],captured)
        self.assertEqual(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'"),[])
        self.assertEqual(self.query(f,'SELECT baseline_required FROM pm_task_runs')[0]['baseline_required'],1)
        self.assertFalse(captured['data']['mutation_ready'])

    def test_no_room_keeps_input_pending_and_never_emits_an_unaccounted_legacy_notice(self):
        f=self.fresh();f.input_helper.sample(f,200000)
        out,text,_=self.prompt(f)
        self.assertIsNone(text);self.assertIsNone(out['message'])
        self.assertEqual(out['operation_result']['data']['recovery_card']['error'],'RECOVERY_BUDGET_EXCEEDED')
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'")),1)
        self.assertEqual(self.query(f,'SELECT baseline_required FROM pm_task_runs')[0]['baseline_required'],1)

    def test_crash_after_notice_accounting_never_repeats_the_same_packet(self):
        f=self.fresh();f.input_helper.command(f,'SessionStart',source='compact')
        # Use the original command core's injected fault path through a wrapper,
        # rather than faking a native app delivery or a source receipt.
        original_hook=f.command._handle_v62
        def fault(name,core,details):
            if name=='pm65_card_accounted':raise SystemExit('fixture crash after accounting')
        def injected(core,*args,**kw):core.fault_hook=fault;return original_hook(core,*args,**kw)
        prompt_id=str(uuid.uuid4())
        with mock.patch.object(f.command,'_handle_v62',side_effect=injected):
            with self.assertRaises(SystemExit):self.prompt(f,prompt_id)
        rows=[r for r in self.deliveries(f) if r['operation']=='hook_input_notice']
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['state'],'accounted')
        # 6.7.0: a later prompt hook call (same prompt_id) is a new message with its own notice;
        # the crashed packet itself is never repeated.
        again=self.prompt(f,prompt_id)[1]
        after=[r for r in self.deliveries(f) if r['operation']=='hook_input_notice']
        self.assertEqual(after[:1],rows);self.assertEqual(len(after),2)
        self.assertNotEqual(after[1]['payload_sha256'],rows[0]['payload_sha256'])
        self.assertEqual(hashlib.sha256(again.encode()).hexdigest(),after[1]['payload_sha256'])

    def test_reserved_notice_is_not_refunded_or_blindly_resent(self):
        f=self.fresh();f.input_helper.command(f,'SessionStart',source='compact')
        original_hook=f.command._handle_v62
        def fault(name,core,details):
            if name=='pm65_card_reserved':raise SystemExit('fixture crash after notice reservation')
        def injected(core,*args,**kw):core.fault_hook=fault;return original_hook(core,*args,**kw)
        prompt_id=str(uuid.uuid4())
        with mock.patch.object(f.command,'_handle_v62',side_effect=injected):
            with self.assertRaises(SystemExit):self.prompt(f,prompt_id)
        held=self.query(f,'SELECT reserved_bytes FROM pm65_recovery_ledger',plane='continuity')[0]['reserved_bytes']
        self.assertGreater(held,0)
        # 6.7.0: a later prompt hook call (same prompt_id) is a new message; the crashed
        # reservation is neither refunded nor resent.
        self.assertIn('CAPTURE REQUIRED',self.prompt(f,prompt_id)[1])
        self.assertEqual(self.query(f,'SELECT reserved_bytes FROM pm65_recovery_ledger',plane='continuity')[0]['reserved_bytes'],held)

    def test_new_notice_after_a_card_cannot_bypass_exhausted_allowance(self):
        f=self.fresh();f.input_helper.command(f,'SessionStart',source='compact')
        f.input_helper.sample(f,200000)
        out,text,_=self.prompt(f)
        self.assertIsNone(text);self.assertTrue(out['operation_result']['data']['recovery_output_managed'])
        self.assertEqual(out['operation_result']['data']['recovery_card']['error'],'RECOVERY_BUDGET_EXCEEDED')
        self.assertEqual([r for r in self.deliveries(f) if r['operation']=='hook_input_notice'],[])
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'")),1)

    def test_packaged_outer_command_emits_exactly_the_accounted_text(self):
        f=self.fresh();shutil.copytree(SCRIPTS,f.memory/'scripts',dirs_exist_ok=True,
            ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        # 7.2: Claude Code's own event shape, with its chat log in Claude Code's folder.
        payload={'session_id':f.claude_session,'prompt_id':str(uuid.uuid4()),'hook_event_name':'UserPromptSubmit',
            'cwd':str(f.db.parent.parent),'prompt':'Continue this fixture task.',
            'transcript_path':str(f.db.parent.parent/'.claude'/'projects'/'fixture'/(str(f.claude_session)+'.jsonl'))}
        result=subprocess.run([sys.executable,'-B',str(f.memory/'scripts/continuity_hook.py'),'--host','claude-code'],
            input=json.dumps(payload),capture_output=True,text=True,timeout=15,cwd=f.db.parent.parent,
            env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1',
                 'PROJECT_MEMORY_TASK_RUN_ID':'','PROJECT_MEMORY_HOOK_DEBUG':'1'})
        self.assertEqual(result.returncode,0,result.stderr);self.assertEqual(result.stderr,'')
        text=json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
        self.assertIn('CAPTURE REQUIRED',text);self.assertIn('PROJECT MEMORY RECOVERY',text)
        self.assert_accounted(f,text)

    def test_codex_prompt_uses_the_same_exact_output_accounting(self):
        helper=package_cases.RecoveryPackageTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh()
        out=f.lifecycle.ok(f,'UserPromptSubmit','recovery-new-input',
            message_id='recovery-new-message',prompt='Continue the same fixture task.')
        text=out['message'];self.assertIn('CAPTURE REQUIRED',text)
        self.assertIn('PROJECT MEMORY RECOVERY',text);self.assert_accounted(f,text)
        wrapper=f.module.load_module('recovery_input_codex_output','continuity_hook.py')
        formatted=wrapper._additional_context('UserPromptSubmit',text,'codex')
        self.assertEqual(formatted['hookSpecificOutput']['additionalContext'],text)
        repeated=f.lifecycle.ok(f,'UserPromptSubmit','recovery-new-input',
            message_id='recovery-new-message',prompt='Continue the same fixture task.')
        self.assertIsNone(repeated['message'])
        later=f.lifecycle.ok(f,'UserPromptSubmit','recovery-second-input',
            message_id='recovery-second-message',prompt='Continue checking the same fixture.')
        self.assertIn('CAPTURE REQUIRED',later['message'])
        self.assertNotIn('PROJECT MEMORY RECOVERY',later['message'])
        self.assertEqual(self.assert_accounted(f,later['message'])['operation'],'hook_input_notice')

    def test_codex_exhausted_recovery_does_not_append_a_free_notice(self):
        helper=package_cases.RecoveryPackageTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh(post_used=200000)
        out=f.lifecycle.command(f,'UserPromptSubmit','no-room-input',
            message_id='no-room-message',prompt='Continue the same fixture task.')
        self.assertIsNone(out['message'])
        # 6.5.4: the hook's own notice inspection is not billed (LIVE-TEST-4);
        # the visible notice is still withheld when the allowance has no room.
        self.assertEqual(out['operation_result']['data']['recovery_card']['error'],'RECOVERY_BUDGET_EXCEEDED')
        self.assertNotIn('notice_status',[r['operation'] for r in self.deliveries(f)])
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'")),1)
        self.assertEqual(self.query(f,'SELECT baseline_required FROM pm_task_runs')[0]['baseline_required'],1)

    def test_claude_exhausted_notice_inspection_keeps_the_binding_refusal(self):
        f=self.fresh();f.input_helper.sample(f,200000)
        f.input_helper.command(f,'PostToolUse',tool_use_id='exhausted-observation')
        event={'session_id':f.claude_session,'agent_id':'root','prompt_id':str(uuid.uuid4()),
            'hook_event_name':'UserPromptSubmit','event_id':str(uuid.uuid4()),
            'cwd':str(f.db.parent.parent),'prompt':'Continue the same fixture task.'}
        with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}):
            handled,out=f.command.handle(str(f.db.parent.parent),str(f.db),str(SCRIPTS/'memory_db.py'),event,'claude-code')
        self.assertTrue(handled,out);self.assertIsNone(out['message'])
        self.assertIsNone(format_result(out,event))
        # 6.5.4: the inspection is the hook's own unbilled read; the visible
        # notice is still withheld by the accounted card path.
        self.assertEqual(out['operation_result']['data']['recovery_card']['error'],'RECOVERY_BUDGET_EXCEEDED')
        self.assertNotIn('notice_status',[r['operation'] for r in self.deliveries(f)])
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'")),1)
        self.assertEqual(self.query(f,'SELECT baseline_required FROM pm_task_runs')[0]['baseline_required'],1)


if __name__=='__main__':unittest.main()
