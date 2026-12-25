# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Disposable collector/command/API wiring. All host input here is synthetic."""
import contextlib
import copy
import hashlib
import io
import json
import os
import signal
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_capture as capture_cases
import test_v620_m2_full_recovery as recovery_cases
import test_v621_native_binding as binding_cases
import test_v650_claude_adapter as adapter_cases
import test_v650_auto_binding as auto_cases
from memory_v65_adapter_claude import normalise_hook
from memory_v65_claude_statusline import collect,read_meter

# 7.8.0: room for a slower test machine. The hooks these tests run in-process ask the engine for its usual 5-second
# deadline (memory_v61_hook.py), and the helpers that set up a store ask for the default 5 seconds too. On a slower
# Windows test machine (its storage calls are about ten times slower than a current Mac's, more while another test
# worker runs) a hook sometimes ran out of that time ("Request deadline exhausted") and a test failed for want of time
# alone. Inside patient_engine() the clock the engine measures its deadlines and waits with (time.monotonic) runs
# PATIENCE times slower, so each of them lasts PATIENCE times longer in real time. Nothing else changes: the store's
# own times (core.now(), from time.time), every check a hook makes and everything asserted are as before, and a fast
# machine waits no longer than before (only the room grows), as 7.0.2 gave store set-up the engine's longest deadline.
PATIENCE=4


@contextlib.contextmanager
def patient_engine(patience=PATIENCE):
    if getattr(time.monotonic,'pm_patient',False):   # already inside: the clock is slowed once, never twice
        yield
        return
    real=time.monotonic;start=real()
    def slower():return start+(real()-start)/patience
    slower.pm_patient=True
    with mock.patch.object(time,'monotonic',slower):
        yield


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='pm650-collector-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();(self.root/'project_memory').mkdir()
        self.now=adapter_cases.NOW;self.session=adapter_cases.SESSION

    def payload(self,**kw):
        value=adapter_cases.payload(str(self.root));value.update(kw);return value

    def read(self,session=None,**kw):return read_meter(self.root,session or self.session,now_ms=self.now,**kw)

    def test_only_bounded_numeric_metadata_is_persisted_without_databases(self):
        value=self.payload(prompt='SECRET',tool_response='SECRET',credentials={'key':'SECRET'})
        out=collect(value,self.root,now_ms=self.now);self.assertTrue(out['recorded'])
        self.assertEqual(out['sequence'],1);self.assertLessEqual(out['bytes'],16384)
        files=list(self.root.rglob('*.json'));self.assertEqual(len(files),1)
        self.assertNotIn('SECRET',files[0].read_text());self.assertEqual(list(self.root.rglob('*.sqlite')),[])
        result=self.read();self.assertEqual(result['sample']['used_tokens'],157000)
        self.assertFalse(result['native_identity_verified']);self.assertFalse(result['native_host_qualified'])

    def test_sessions_are_isolated_and_sequence_is_monotonic_on_repeated_clock(self):
        collect(self.payload(),self.root,now_ms=self.now);first=self.read()
        collect(self.payload(session_id='another'),self.root,now_ms=self.now)
        collect(self.payload(),self.root,now_ms=self.now);second=self.read(cursor=first['cursor'])
        self.assertEqual(second['sample']['sequence'],2);self.assertEqual(self.read('another')['sample']['sequence'],1)
        self.assertFalse(self.read(cursor=second['cursor'])['sample_changed'])
        self.assertFalse(self.read('missing')['available'])

    def test_bad_new_numeric_reading_invalidates_old_sample_instead_of_resurrecting_it(self):
        collect(self.payload(),self.root,now_ms=self.now);old=self.read()
        bad=self.payload();bad['context_window']['current_usage']['input_tokens']='tokens'
        result=collect(bad,self.root,now_ms=self.now+1);self.assertFalse(result['valid'])
        self.now+=1;out=self.read(cursor=old['cursor']);self.assertFalse(out['available']);self.assertIsNone(out['sample'])
        self.assertEqual(out['reason'],'invalid_input_tokens')

    def test_foreign_project_or_subagent_cannot_replace_root_observation(self):
        collect(self.payload(),self.root,now_ms=self.now);path=next(self.root.rglob('*.json'));before=path.read_bytes()
        for body in (self.payload(task={}),self.payload(agent_id='child'),self.payload(parent_session_id='parent')):
            with self.assertRaises(ValueError):collect(body,self.root,now_ms=self.now)
        body=self.payload();body['workspace']['project_dir']='/unknown/foreign'
        with self.assertRaises((ValueError,OSError)):collect(body,self.root,now_ms=self.now)
        self.assertEqual(path.read_bytes(),before)

    def test_quota_never_deletes_other_sessions_and_existing_session_can_advance(self):
        with mock.patch('memory_v65_claude_statusline.MAX_SESSIONS',1):
            collect(self.payload(),self.root,now_ms=self.now)
            with self.assertRaises(ValueError):collect(self.payload(session_id='second'),self.root,now_ms=self.now)
            collect(self.payload(),self.root,now_ms=self.now)
        self.assertEqual(self.read()['sample']['sequence'],2)

    def test_rewound_clock_stale_read_and_corrupt_snapshot_are_explicit(self):
        collect(self.payload(),self.root,now_ms=self.now)
        with self.assertRaises(ValueError):collect(self.payload(),self.root,now_ms=self.now-1)
        stale=read_meter(self.root,self.session,now_ms=self.now+700000)
        self.assertFalse(stale['fresh']);self.assertEqual(stale['reason'],'stale_collector_sample')
        path=next(self.root.rglob('*.json'));path.write_text('{broken')
        out=self.read();self.assertFalse(out['available']);self.assertIsNone(out['sample'])

    def test_symlink_cache_directory_or_snapshot_never_writes_through_alias(self):
        if os.name=='nt':
            # Native reparse/ACL coverage is in the Windows filesystem gate.
            # This branch still exercises a non-directory refusal on every OS.
            (self.root/'project_memory'/'runtime').write_text('occupied')
            with self.assertRaises((ValueError,OSError)):collect(self.payload(),self.root,now_ms=self.now)
            return
        other=self.root/'other';other.mkdir()
        (self.root/'project_memory'/'runtime').symlink_to(other,target_is_directory=True)
        with self.assertRaises((ValueError,OSError)):collect(self.payload(),self.root,now_ms=self.now)
        self.assertEqual(list(other.iterdir()),[])
        (self.root/'project_memory'/'runtime').unlink()
        collect(self.payload(),self.root,now_ms=self.now)
        path=next(self.root.rglob('*.json'));saved=path.read_bytes();target=other/'untouched.json';target.write_bytes(saved)
        path.unlink();path.symlink_to(target)
        with self.assertRaises((ValueError,OSError)):collect(self.payload(),self.root,now_ms=self.now)
        self.assertEqual(target.read_bytes(),saved)

    def test_wrapper_preserves_original_bytes_stdout_and_exit_even_if_collection_fails(self):
        child=self.root/'previous.py';child.write_text('import sys,hashlib; data=sys.stdin.buffer.read(); print(hashlib.sha256(data).hexdigest()); raise SystemExit(7)')
        argv=self.root/'argv.json';argv.write_text(json.dumps([sys.executable,str(child)]))
        for raw in (json.dumps(self.payload()).encode(),b'not-json',b'x'*180000):
            result=subprocess.run([sys.executable,'-B',str(SCRIPTS/'pm_statusline.py'),'--project-root',str(self.root),
                '--previous-argv-file',str(argv)],input=raw,capture_output=True,timeout=10,
                env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'})
            self.assertEqual(result.returncode,7,result.stderr)
            self.assertEqual(result.stdout.decode().strip(),hashlib.sha256(raw).hexdigest())

    def test_concurrent_collectors_do_not_lose_sequence_or_mix_numeric_snapshots(self):
        command=[sys.executable,'-B','-c',
            'import sys,json;sys.path.insert(0,sys.argv[1]);from memory_v65_claude_statusline import collect;print(json.dumps(collect(json.load(sys.stdin),sys.argv[2],now_ms=int(sys.argv[3]))))',
            str(SCRIPTS),str(self.root),str(self.now)]
        children=[]
        for i in range(2):
            child=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'})
            self.addCleanup(lambda p=child:p.kill() if p.poll() is None else None)
            child.stdin.write(json.dumps(self.payload()).encode());child.stdin.close();child.stdin=None
            children.append(child)
        sequences=[]
        for child in children:
            out,error=child.communicate(timeout=10);self.assertEqual(child.returncode,0,error)
            sequences.append(json.loads(out)['sequence'])
        self.assertEqual(sorted(sequences),[1,2]);self.assertEqual(self.read()['sample']['sequence'],2)

    def test_losing_exclusive_lock_creation_opens_existing_inode_without_replacement(self):
        from memory_v65_claude_statusline import _lock_fd
        with mock.patch('memory_v65_claude_statusline.os.open',side_effect=[FileNotFoundError(),FileExistsError(),91]) as opened:
            self.assertEqual(_lock_fd(37),91)
        calls=opened.call_args_list
        self.assertFalse(calls[0].args[1]&os.O_CREAT)
        self.assertTrue(calls[1].args[1]&os.O_EXCL)
        self.assertFalse(calls[2].args[1]&os.O_CREAT)
        self.assertEqual([c.kwargs['dir_fd'] for c in calls],[37,37,37])

    def test_wrapper_rejects_duplicate_json_but_preserves_empty_previous_arguments(self):
        child=self.root/'previous.py';child.write_text('import sys,json;sys.stdin.buffer.read();print(json.dumps(sys.argv[1:]))')
        argv=self.root/'argv.json';argv.write_text(json.dumps([sys.executable,str(child),'','literal ; value']))
        raw=b'{"session_id":"first","session_id":"second"}'
        out=subprocess.run([sys.executable,'-B',str(SCRIPTS/'pm_statusline.py'),'--project-root',str(self.root),
            '--previous-argv-file',str(argv)],input=raw,capture_output=True,timeout=10)
        self.assertEqual(out.returncode,0,out.stderr);self.assertEqual(json.loads(out.stdout),['','literal ; value'])
        self.assertEqual(list((self.root/'project_memory').rglob('*.json')),[])

    def test_interrupted_forwarding_terminates_only_owned_child_and_restores_handlers(self):
        from memory_v65_claude_statusline import run_statusline
        class Interrupted(io.BytesIO):
            calls=0
            def read(self,size=-1):
                self.calls+=1
                if self.calls>1:raise KeyboardInterrupt()
                return super().read(size)
        child=mock.Mock();child.pid=7391;child.poll.return_value=None;child.wait.return_value=0
        handlers={s:signal.getsignal(s) for s in (signal.SIGINT,signal.SIGTERM)}
        with mock.patch('memory_v65_claude_statusline.spawn',return_value=child), \
                mock.patch('memory_v65_claude_statusline.os.killpg',create=True) as group:
            with self.assertRaises(KeyboardInterrupt):
                run_statusline(self.root,input_stream=Interrupted(b'{}'),previous_argv=['fixture-command'])
        if os.name=='nt':
            child.kill.assert_called_once();group.assert_not_called()
            child.wait.assert_called_once_with()
        else:
            group.assert_called_once_with(child.pid,signal.SIGKILL);child.terminate.assert_not_called()
            child.wait.assert_called_once_with()
        self.assertEqual(handlers,{s:signal.getsignal(s) for s in handlers})


class ClaudeWiringTests(M1Fixture):
    def setUp(self):
        # 7.8.0: the whole test (set-up, hooks and reads) with the engine's patient clock (see patient_engine).
        self.enterContext(patient_engine())
        super().setUp()

    def test_first_prompt_and_a_second_prompt_in_the_same_turn_bind_one_empty_claude_task(self):
        # 6.7.0 (live test): Claude Code sends the same prompt_id for every message of a
        # running turn, so a second prompt hook call with that prompt_id is a new message (a
        # steer), not a replay: both stay pending, as Codex records every prompt hook call.
        h=auto_cases.AutomaticBindingTests();self.addCleanup(h.doCleanups);f=h.fresh()
        with (f.memory/'config.yaml').open('a') as stream:stream.write('  v65_claude_enabled: true\n  v65_recovery_enabled: true\n')
        event={'hook_event_name':'UserPromptSubmit','session_id':'new-claude-chat','prompt_id':adapter_cases.PROMPT,
            'agent_id':'root','cwd':str(f.db.parent.parent),'prompt':'Private fixture instruction'}
        replies=[]
        for _ in range(2):
            with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}):
                handled,out=f.hook.handle(str(f.db.parent.parent),str(f.db),str(SCRIPTS/'memory_db.py'),event,'claude-code')
            self.assertTrue(handled);self.assertTrue(out['operation_result']['ok'],out);replies.append(out)
        self.assertEqual(replies[0]['task_run_id'],replies[1]['task_run_id'])
        rows=self.query(f,'SELECT * FROM pm_task_runs');self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['objective'],'');self.assertEqual(rows[0]['input_revision'],2)
        pending=self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'");self.assertEqual(len(pending),2)
        status=f.core.execute('request_status',{'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
            'host_session_key':'claude-code:new-claude-chat','task_run_id':rows[0]['task_run_id']})
        self.assertFalse(status['ok']);self.assertEqual(status['error']['code'],'REQUEST_CAPTURE_PENDING')
        self.assertEqual(sorted(status['data']['pending_event_ids']),sorted(p['event_id'] for p in pending))
        self.assertFalse(status['data']['mutation_ready'])

    def fresh(self,session='claude-fixture'):
        # 7.8.0: other files' tests call fresh, sample and command on a helper instance: each brings its own patience.
        with patient_engine():
            b=bootstrap_cases.BootstrapTests();self.addCleanup(b.doCleanups);f=b.fresh('local-direct')
            f.claude_session=session
            f.identity2['host_session_key']='claude-code:'+session;f.identity.update(f.identity2)
            b.opened(f,identity_binding={'mode':'host_explicit','host':'claude-code','source_ref':'test:claude-fixture'})
            with (f.memory/'config.yaml').open('a') as stream:stream.write('\ncontinuity:\n  v65_scheduler_enabled: true\n  v65_claude_enabled: true\n  v65_recovery_enabled: true\n')
            cap=capture_cases.CaptureTests();request,out=cap.capture(f);f.active_request_id=request['structured_request']['active_request_id']
            ready=recovery_cases.FullRecoveryTests();self.addCleanup(ready.doCleanups);ready.ready(f);f.helper=ready
            self.assertTrue(binding_cases.BindingTests().bind(f)[1]['ok'])
            f.command=f.module.load_module('claude_command_fixture','memory_v61_hook.py')
        return f

    def sample(self,f,used):
        body=adapter_cases.payload(str(f.db.parent.parent.resolve()),256000)
        body.update(session_id=getattr(f,'claude_session','claude-fixture'))
        body['context_window']={'context_window_size':256000,'current_usage':{'input_tokens':used,
            'output_tokens':0,'cache_read_input_tokens':0,'cache_creation_input_tokens':0}}
        with patient_engine():
            return collect(body,f.db.parent.parent,now_ms=f.core.now())

    def command(self,f,name='PostToolUse',**kw):
        event={'session_id':getattr(f,'claude_session','claude-fixture'),'agent_id':'root','prompt_id':adapter_cases.PROMPT,
            'hook_event_name':name,'event_id':str(uuid.uuid4()),'cwd':str(f.db.parent.parent),
            'tool_name':'Bash','tool_response':'fixture','trigger':'auto','source':'compact',**kw}
        with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}),patient_engine():
            handled,out=f.command.handle(str(f.db.parent.parent),str(f.db),str(SCRIPTS/'memory_db.py'),event,'claude-code')
        self.assertTrue(handled,out);self.assertTrue(out['operation_result']['ok'],out)
        return out

    def test_unverified_claude_meter_does_not_inherit_codex_fallback_or_native_proof(self):
        f=self.fresh();self.sample(f,10000);out=self.command(f)
        self.assertFalse(out['operation_result']['data']['checkpoint_due'])
        self.sample(f,120000);out=self.command(f)
        self.assertFalse(out['operation_result']['data']['checkpoint_due'])
        state=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        self.assertEqual(state['last_sample']['source'],'claude_statusline_current_usage')
        row=self.query(f,'SELECT fingerprint_json FROM pm65_host_fingerprints',plane='continuity')[0]
        self.assertEqual(json.loads(row['fingerprint_json'])['components']['host'],'claude-code')
        self.assertFalse(out['native_host_qualified'])

    def test_disabled_claude_gate_and_foreign_host_event_refuse_before_watch_writes(self):
        f=self.fresh();self.sample(f,10000)
        event=normalise_hook({'session_id':'claude-fixture','hook_event_name':'PostToolUse','tool_name':'Bash'})
        request={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
            'task_run_id':f.identity['task_run_id'],'context_generation':0,'event_name':'PostToolUse',
            'event_id':'fixture-event','v65_event':event}
        bad={**request,'v65_event':{**event,'host':'codex'}}
        before=self.sqlstate(f);out=f.core.execute('hook_event',bad);self.assertFalse(out['ok'],out)
        self.assertEqual(before,self.sqlstate(f))
        with (f.memory/'config.yaml').open('a') as stream:stream.write('  v65_claude_enabled: false\n')
        before=self.sqlstate(f);out=f.core.execute('hook_event',request);self.assertFalse(out['ok'],out)
        self.assertEqual(out['error']['code'],'M1_DISABLED');self.assertEqual(before,self.sqlstate(f))

    def test_qualified_fixture_meter_drives_existing_scheduler_with_exact_claude_binding(self):
        f=self.fresh()
        with mock.patch('memory_v65_watch_scheduler.capabilities',return_value={'meter':'qualified','toolgap_verified':True}):
            self.sample(f,10000);self.command(f)
            self.sample(f,90000);out=self.command(f)
        data=out['operation_result']['data'];self.assertTrue(data['checkpoint_due'],out)
        self.assertIsNotNone(data['request_created']);self.assertIn('PROJECT MEMORY CHECKPOINT REQUEST',out['message'])
        self.assertFalse(out['native_host_qualified'])

    def test_pre_post_and_sessionstart_compact_share_one_reset_on_claude(self):
        f=self.fresh();self.sample(f,10000);self.command(f)
        self.command(f,'PreCompact');self.sample(f,1000);self.command(f,'PostCompact')
        self.command(f,'SessionStart')
        task=self.query(f,'SELECT context_generation FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]
        self.assertEqual(task['context_generation'],1)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_compaction_episodes',plane='continuity')),1)


if __name__=='__main__':unittest.main()
