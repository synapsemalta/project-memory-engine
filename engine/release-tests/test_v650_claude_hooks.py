# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Claude hook contracts and real local subprocesses with synthetic host input.

These tests never establish host trust, SDK identity or native qualification.
"""
import copy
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
import test_v650_claude_adapter as adapter_cases
from memory_v65_adapter_claude import normalise_hook,hook_context,format_result
from memory_v65_claude_tools import account,MAX_RECENT
from memory_v65_claude_statusline import collect


def tool(identity,name='Read',response='fixture'):
    return {'tool_use_id':identity,'tool_name':name,'tool_response':response}


def event(name,**kw):
    # 7.2: every Claude Code hook call names its transcript in Claude Code's own folder.
    return {'session_id':'claude-fixture','prompt_id':adapter_cases.PROMPT,'hook_event_name':name,
            'transcript_path':'/home/user/.claude/projects/fixture/claude-fixture.jsonl',**kw}


class ClaudeHookContracts(unittest.TestCase):
    def test_batch_is_sorted_bounded_and_contains_no_tool_or_prompt_content(self):
        body=event('PostToolBatch',tool_calls=[tool('b',response='SECRET'),tool('a',response={'private':'SECRET'})],prompt='SECRET')
        out=normalise_hook(body);self.assertEqual([x['tool_use_id'] for x in out['tools']],['a','b'])
        self.assertNotIn('SECRET',json.dumps(out));self.assertEqual(out['authority'],'observation_only')
        for calls in ([],[tool('x')]*2,[tool(str(i)) for i in range(129)],[{'tool_name':'Read'}]):
            with self.assertRaises(ValueError):normalise_hook(event('PostToolBatch',tool_calls=calls))
        with self.assertRaises(ValueError):normalise_hook(event('PostToolBatch',tool_uses=[tool('legacy')]))

    def test_model_switch_retains_only_model_identity_and_known_source(self):
        for name,sources in [('PreModelSwitch',('command','picker','sdk')),('PostModelSwitch',('command','picker','sdk','auto','resume'))]:
            for source in sources:
                out=normalise_hook(event(name,source=source,from_model='old',to_model='new',context_tokens=999,
                    requested_model='SECRET',estimated_cache_write_usd='SECRET'))
                self.assertEqual(out['to_model'],'new');self.assertNotIn('SECRET',json.dumps(out))
                self.assertNotIn('context_tokens',out)
        with self.assertRaises(ValueError):normalise_hook(event('PreModelSwitch',source='auto',from_model='old',to_model='new'))

    def test_single_and_batch_credit_each_tool_once_and_only_larger_byte_representation(self):
        for reverse in (False,True):
            state={};single=normalise_hook(event('PostToolUse',**tool('a',response='x')))
            batch=normalise_hook(event('PostToolBatch',tool_calls=[tool('a',response='xx'),tool('b'),tool('save','memory_checkpoint_task','SECRET')]))
            events=[batch,single] if reverse else [single,batch]
            actual=[account(state,x) for x in events]
            self.assertEqual(sum(x['tool_count'] for x in actual),2)
            self.assertEqual(sum(x['tool_response_bytes'] for x in actual),len(json.dumps('xx'))+len(json.dumps('fixture')))
            self.assertEqual(account(state,batch)['tool_count'],0)
            self.assertNotIn('SECRET',json.dumps(state));self.assertNotIn('memory_checkpoint',json.dumps(state))

    def test_unidentified_single_tool_defers_credit_and_changed_tool_kind_refuses(self):
        state={};out=account(state,normalise_hook(event('PostToolUse',tool_name='Read',tool_response='data')))
        self.assertEqual(out['tool_count'],0);self.assertEqual(out['tool_response_bytes'],0)
        self.assertFalse(out['tool_identity_available'])
        account(state,normalise_hook(event('PostToolUse',**tool('same','Read'))))
        with self.assertRaises(ValueError):account(state,normalise_hook(event('PostToolUse',**tool('same','memory_checkpoint_task'))))

    def test_credit_history_is_bounded_and_keeps_recent_retry(self):
        state={}
        for i in range(MAX_RECENT+20):account(state,normalise_hook(event('PostToolUse',**tool(str(i)))))
        self.assertEqual(len(state['claude_tool_credits']),MAX_RECENT)
        self.assertEqual(account(state,normalise_hook(event('PostToolUse',**tool(str(MAX_RECENT+19)))))['tool_count'],0)

    def test_corrupt_credit_history_is_refused_without_partial_update(self):
        obs=normalise_hook(event('PostToolUse',**tool('one')))
        key=hashlib.sha256(b'one').hexdigest()
        for history in ([[key,3,False],[key,3,False]],[['x'*64,1,False]],[[key,-1,False]]):
            state={'claude_tool_credits':history};before=copy.deepcopy(state)
            with self.assertRaises(ValueError):account(state,obs)
            self.assertEqual(state,before)

    def test_output_contracts_bound_text_and_do_not_control_compaction_or_model_switch(self):
        for name in ('PreCompact','PostCompact','PreModelSwitch'):
            self.assertIsNone(format_result({'message':'private fixture instruction'},event(name)))
        for name in ('PostToolBatch','PostModelSwitch','SubagentStart'):
            self.assertEqual(format_result({'message':'fixture'},event(name))['hookSpecificOutput']['hookEventName'],name)
        out=format_result({'message':'日'*667},event('PostToolUse'))
        self.assertIn('UNAVAILABLE',out['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('日',json.dumps(out,ensure_ascii=False))
        hook_context('日'*3000,event='PostToolBatch',max_bytes=9000)
        with self.assertRaises(ValueError):hook_context('日'*3001,event='PostToolBatch',max_bytes=9000)

    def test_stop_only_emits_for_one_scheduler_authorized_continuation(self):
        self.assertIsNone(format_result({'message':'x'},event('Stop',stop_hook_active=False)))
        self.assertIsNone(format_result({'message':'x','continue_turn':True},event('Stop',stop_hook_active=True)))
        out=format_result({'message':'save then stop','continue_turn':True},event('Stop',stop_hook_active=False))
        self.assertEqual(out['hookSpecificOutput']['hookEventName'],'Stop');self.assertNotIn('decision',out)
        self.assertIsNone(format_result({'message':'x'*2001,'continue_turn':True},event('Stop',stop_hook_active=False)))


class ClaudeHookWiring(M1Fixture):
    def fresh(self):
        h=collector_cases.ClaudeWiringTests();self.addCleanup(h.doCleanups);f=h.fresh();f.hooks=h
        return f

    def state(self,f):return json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])

    def sample(self,f,used=10000,window=256000,model='fixture-model'):
        body=adapter_cases.payload(str(f.db.parent.parent.resolve()),window);body.update(session_id='claude-fixture',model={'id':model})
        body['context_window']={'context_window_size':window,'current_usage':{'input_tokens':used,'output_tokens':0,'cache_read_input_tokens':0,'cache_creation_input_tokens':0}}
        collect(body,f.db.parent.parent,now_ms=f.core.now())

    def command(self,f,name='PostToolUse',**kw):return f.hooks.command(f,name,**kw)

    def test_overlapping_command_hooks_and_reordered_retry_keep_one_tool_gap(self):
        f=self.fresh();self.sample(f)
        self.command(f,tool_use_id='a',tool_name='Read',tool_response='x')
        calls=[tool('a',response='xx'),tool('b')]
        self.command(f,'PostToolBatch',event_id=None,tool_calls=calls)
        before=self.state(f);self.command(f,'PostToolBatch',event_id=None,tool_calls=list(reversed(calls)))
        after=self.state(f);self.assertEqual(before,after)
        self.assertEqual(after['tool_gap'],2);self.assertEqual(after['observed_tool_events'],2)
        self.assertEqual(after['capability_observation']['command_tool_events'],2)
        reply=f.core.execute('watch_status',{'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
            'task_run_id':f.identity['task_run_id'],'context_generation':0})
        self.assertTrue(reply['ok'],reply);self.assertNotIn('claude_tool_credits',reply['data']['state'])

    def test_batch_only_can_request_under_explicit_synthetic_qualification(self):
        f=self.fresh();self.sample(f)
        with mock.patch('memory_v65_watch_scheduler.capabilities',return_value={'meter':'qualified','toolgap_verified':True}):
            self.command(f,'PostToolBatch',tool_calls=[tool('a')]);self.sample(f,90000)
            out=self.command(f,'PostToolBatch',tool_calls=[tool('b')])
        self.assertIn('CHECKPOINT REQUEST',out['message']);self.assertFalse(out['native_host_qualified'])

    def test_model_switch_waits_for_matching_new_sample_and_preserves_growth_baseline(self):
        f=self.fresh();self.sample(f,10000,1000000,'old')
        with mock.patch('memory_v65_watch_scheduler.capabilities',return_value={'meter':'qualified','toolgap_verified':True}):
            self.command(f,tool_use_id='a')
            pre=self.command(f,'PreModelSwitch',source='command',from_model='old',to_model='new')
            self.assertIsNone(pre['message'])
            out=self.command(f,'PostModelSwitch',source='command',from_model='old',to_model='new')
            self.assertFalse(out['operation_result']['data']['checkpoint_due'])
            self.assertEqual(self.state(f)['meter_reason'],'model_change_not_observed')
            self.sample(f,100000,256000,'new');out=self.command(f,tool_use_id='b')
        state=self.state(f);self.assertEqual(state['u_ref'],10000);self.assertEqual(state['interval_tokens'],51200)
        self.assertNotIn('claude_pending_model',state);self.assertIn('CHECKPOINT REQUEST',out['message'])
        self.assertEqual(self.query(f,'SELECT context_generation FROM pm_task_runs')[0]['context_generation'],0)

    def test_stop_continuation_is_still_bounded_after_batch_observation(self):
        f=self.fresh();self.sample(f)
        with mock.patch('memory_v65_watch_scheduler.capabilities',return_value={'meter':'qualified','toolgap_verified':True,'interruption_verified':True}):
            self.command(f,'PostToolBatch',tool_calls=[tool('a')]);self.sample(f,90000)
            one=self.command(f,'Stop',stop_hook_active=False)
            two=self.command(f,'Stop',stop_hook_active=False)
            recursive=self.command(f,'Stop',stop_hook_active=True)
        self.assertTrue(one['continue_turn']);self.assertFalse(two['continue_turn']);self.assertFalse(recursive['continue_turn'])
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_checkpoint_requests',plane='continuity')),1)

    def test_meter_and_toolgap_proof_without_interruption_proof_cannot_continue_claude(self):
        f=self.fresh();self.sample(f)
        with mock.patch('memory_v65_watch_scheduler.capabilities',return_value={'meter':'qualified','toolgap_verified':True}):
            self.command(f,'PostToolBatch',tool_calls=[tool('a')]);self.sample(f,90000)
            out=self.command(f,'Stop',stop_hook_active=False)
        self.assertFalse(out['continue_turn']);self.assertIsNone(out['message'])
        self.assertEqual(self.query(f,'SELECT * FROM pm65_checkpoint_requests',plane='continuity'),[])

    def test_batch_delivery_encoding_does_not_trip_numeric_privacy_filters(self):
        f=self.fresh();self.sample(f)
        # The old bare SHA256 for this synthetic ID matched the card-number
        # pattern. Keep the privacy check intact and encode the ID as a UUID.
        calls=[tool('fixture-privacy-24')]
        self.command(f,'PostToolBatch',event_id=None,tool_calls=calls)
        rows=self.query(f,'SELECT event_id,metadata_json FROM pm65_host_observations',plane='continuity')
        identity=rows[-1]['event_id'];self.assertTrue(identity.startswith('batch:'))
        self.assertEqual(str(uuid.UUID(identity[6:])),identity[6:])
        body=json.loads(rows[-1]['metadata_json'])
        self.assertEqual(body['tool_response_bytes'],len(json.dumps('fixture')))
        self.assertEqual(body['credited_tool_count'],1)
        self.assertEqual(body['credited_tool_response_bytes'],len(json.dumps('fixture')))
        self.command(f,'PostToolBatch',event_id=None,tool_calls=calls)
        self.assertEqual(self.state(f)['tool_gap'],1)

    def test_invalid_batch_refuses_before_lifecycle_or_scheduler_writes(self):
        f=self.fresh();before=self.sqlstate(f)
        bad=normalise_hook(event('PostToolBatch',tool_calls=[tool('a')]))
        bad['tools'][0]['tool_response_bytes']=-1
        out=f.core.execute('hook_event',{'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
            **f.identity2,'task_run_id':f.identity['task_run_id'],'context_generation':0,
            'event_name':'PostToolBatch','event_id':'invalid-batch','v65_event':bad})
        self.assertFalse(out['ok']);self.assertEqual(before,self.sqlstate(f))

    def test_memory_only_batch_does_not_schedule_another_save(self):
        f=self.fresh();self.sample(f)
        with mock.patch('memory_v65_watch_scheduler.capabilities',return_value={'meter':'qualified','toolgap_verified':True}):
            self.command(f,'PostToolBatch',tool_calls=[tool('read')]);self.sample(f,90000)
            out=self.command(f,'PostToolBatch',tool_calls=[tool('memory','memory_checkpoint_task')])
        self.assertFalse(out['operation_result']['data']['checkpoint_due']);self.assertIsNone(out['message'])
        self.assertEqual(self.state(f)['tool_gap'],1)

    def test_batch_delivers_one_bounded_recovery_card_after_compaction(self):
        f=self.fresh();self.sample(f);self.command(f,tool_use_id='before')
        self.command(f,'PreCompact');self.sample(f,1000);self.command(f,'PostCompact')
        out=self.command(f,'PostToolBatch',event_id=None,tool_calls=[tool('after')])
        self.assertIn('PROJECT MEMORY',out['message']);self.assertLessEqual(len(out['message'].encode()),2000)
        repeated=self.command(f,'PostToolBatch',event_id=None,tool_calls=[tool('after')])
        self.assertIsNone(repeated['message'])
        self.assertEqual(self.query(f,'SELECT context_generation FROM pm_task_runs')[0]['context_generation'],1)

    def test_claude_clear_resets_only_the_exact_task_and_fork_keeps_context(self):
        for source,generation in (('clear',1),('fork',0)):
            f=self.fresh();self.sample(f);self.command(f,tool_use_id='before')
            identity='session-start-'+source
            self.command(f,'SessionStart',event_id=identity,source=source)
            self.command(f,'SessionStart',event_id=identity,source=source)
            tasks=self.query(f,'SELECT context_generation FROM pm_task_runs')
            self.assertEqual(len(tasks),1);self.assertEqual(tasks[0]['context_generation'],generation)

    def outer(self,f):
        shutil.copytree(SCRIPTS,f.memory/'scripts',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        def send(name,**kw):
            value=event(name,cwd=str(f.db.parent.parent),**kw)
            reply=subprocess.run([sys.executable,'-B',str(f.memory/'scripts/continuity_hook.py'),'--host','claude-code'],
                input=json.dumps(value),capture_output=True,text=True,timeout=15,cwd=f.db.parent.parent,
                env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1','PROJECT_MEMORY_TASK_RUN_ID':'','PROJECT_MEMORY_HOOK_DEBUG':'1'})
            self.assertEqual(reply.returncode,0,reply.stderr);self.assertEqual(reply.stderr,'')
            return json.loads(reply.stdout) if reply.stdout.strip() else None
        return send

    def test_steer_in_a_running_turn_keeps_its_own_notice_and_is_marked(self):
        # 6.7.0 live test: Claude Code sends the same prompt_id for every message of a running
        # turn. A message sent while the agent works must not look like a replay of the first.
        f=self.fresh();self.sample(f);send=self.outer(f)
        send('UserPromptSubmit',prompt='PRIVATE first fixture message')
        self.assertIsNone(send('PostToolUse',**tool('a')))
        out=send('UserPromptSubmit',prompt='PRIVATE steer fixture message')
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'")),2)
        marker=self.state(f).get('priority_checkpoint') or {}
        self.assertEqual(marker.get('cue'),'mid_turn');self.assertEqual(marker.get('state'),'pending')
        text=out['hookSpecificOutput']['additionalContext']
        self.assertIn('marked important',text);self.assertNotIn('PRIVATE',json.dumps(out))
        # A third message in the same turn is recorded too.
        send('UserPromptSubmit',prompt='PRIVATE second steer')
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'")),3)

    def test_real_outer_command_routes_batch_and_bounded_first_prompt_output(self):
        f=self.fresh();self.sample(f);send=self.outer(f)
        self.assertIsNone(send('PostToolBatch',tool_calls=[tool('a'),tool('b')]))
        self.assertEqual(self.state(f)['tool_gap'],2)
        self.assertIsNone(send('PreModelSwitch',source='command',from_model='fixture-model',to_model='new'))
        out=send('UserPromptSubmit',prompt='PRIVATE fixture instruction')
        text=out['hookSpecificOutput']['additionalContext']
        self.assertIn('CAPTURE REQUIRED',text);self.assertLessEqual(len(text.encode()),2000)
        self.assertNotIn('PRIVATE',json.dumps(out));self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'")),1)


if __name__=='__main__':unittest.main()
