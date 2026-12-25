# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Restart grouping and bounded recovery on disposable exact-task fixtures."""
import copy
import json
import os
import subprocess
import sys
import time
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v650_lifecycle as lifecycle_cases
import test_v650_recovery_package as package_cases
import test_v650_claude_hooks as claude_cases
import test_v650_recovery_guard as guard_cases


class RestartTests(M1Fixture):
    def fresh(self):
        h=lifecycle_cases.LifecycleTests();self.addCleanup(h.doCleanups)
        f,b=h.setup_lifecycle();return h,f,b

    def missing_id(self,h,f,source='startup',**extra):
        event={'session_id':'m1-fixture-chat','hook_event_name':'SessionStart','agent_id':'root',
            'cwd':str(f.root),'source':source,'transcript_path':str(f.transcript),**extra}
        with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}):
            handled,out=f.hook.handle(str(f.root),str(f.db),str(SCRIPTS/'memory_db.py'),event,'codex')
        self.assertTrue(handled,out);self.assertTrue(out['operation_result']['ok'],out)
        return out

    def portable(self,h,f):
        r=h.portable(f,'SessionStart');r['event_id']=None
        r['v65_event']['source']='startup';return r

    def count_resets(self,f):
        return self.query(f,"SELECT COUNT(*) AS n FROM pm_commits WHERE operation_type='context_reset'")[0]['n']

    def test_missing_ids_share_one_restart_receipt_and_resume_adds_none(self):
        # Codex restarts arrive as startup; a resume keeps the chat's context.
        for source in ('startup',):
            with self.subTest(source=source):
                h,f,b=self.fresh();one=self.missing_id(h,f,source)
                two=self.missing_id(h,f,source);three=self.missing_id(h,f,source)
                self.assertEqual(h.generation(f),1);self.assertEqual(self.count_resets(f),1)
                self.assertEqual(len(h.rows(f)),1)
                receipts=[out['operation_result']['data']['restart_receipt_id'] for out in (one,two,three)]
                self.assertTrue(receipts[0]);self.assertEqual(len(set(receipts)),1)
                self.assertFalse(two['continue_turn'])
                request=json.loads(h.rows(f)[0]['reset_request_json'])
                self.assertEqual(request['reason'],'host_restart')
                self.missing_id(h,f,'resume');self.assertEqual(h.generation(f),1)
                self.assertEqual(self.count_resets(f),1)

    def test_claude_clear_missing_ids_group_and_fork_keeps_context(self):
        for source,generation in (('clear',1),('fork',0)):
            with self.subTest(source=source):
                h=claude_cases.ClaudeHookWiring();self.addCleanup(h.doCleanups)
                f=h.fresh();h.sample(f)
                one=h.command(f,'SessionStart',source=source,event_id=None)
                two=h.command(f,'SessionStart',source=source,event_id=None)
                self.assertEqual(one['operation_result']['data']['context_generation'],generation)
                self.assertEqual(two['operation_result']['data']['context_generation'],generation)
                self.assertEqual(self.count_resets(f),generation)

    def test_fresh_sample_or_tool_activity_allows_a_later_restart_in_the_same_turn(self):
        h,f,b=self.fresh();self.missing_id(h,f)
        b.sample(f,11000);self.missing_id(h,f,'startup')
        self.assertEqual(h.generation(f),2)
        h.ok(f,'PostToolUse',transcript_path=str(f.root/'missing.jsonl'))
        self.missing_id(h,f,'startup',transcript_path=str(f.root/'missing.jsonl'))
        self.assertEqual(h.generation(f),3);self.assertEqual(self.count_resets(f),3)
        self.assertEqual(len({row['reset_operation_id'] for row in h.rows(f)}),3)

    def test_restart_and_new_marker_in_one_delivery_reserve_only_one_reset(self):
        h,f,b=self.fresh();b.sample(f,100000);h.ok(f,'PostToolUse')
        h.marker(f);b.sample(f,10000);self.missing_id(h,f)
        self.assertEqual(h.generation(f),1);self.assertEqual(len(h.rows(f)),1)
        self.assertEqual(self.count_resets(f),1)
        self.assertEqual(json.loads(h.rows(f)[0]['reset_request_json'])['reason'],'compaction')
        self.missing_id(h,f,'resume');self.assertEqual(h.generation(f),1)

    def test_restart_with_completion_marker_preserves_the_pending_compaction(self):
        h,f,b=self.fresh();b.sample(f,100000);h.ok(f,'PreCompact')
        pending=h.rows(f)[0];h.marker(f);b.sample(f,10000)
        out=self.missing_id(h,f,'startup');self.assertEqual(h.generation(f),1)
        rows=h.rows(f);self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['episode_id'],pending['episode_id'])
        self.assertEqual(rows[0]['state'],'recovering')
        self.assertEqual(rows[0]['reset_operation_id'],pending['reset_operation_id'])
        self.assertEqual(json.loads(rows[0]['reset_request_json'])['reason'],'compaction')
        self.assertEqual(out['operation_result']['data']['restart_receipt_id'],rows[0]['reset_receipt_id'])
        self.missing_id(h,f,'resume');self.assertEqual(h.generation(f),1)
        self.assertEqual(self.count_resets(f),1)

    def test_restart_closes_uncompleted_compaction_and_next_real_compaction_is_distinct(self):
        h,f,b=self.fresh();b.sample(f,100000);h.ok(f,'PreCompact')
        self.missing_id(h,f);self.assertEqual(h.generation(f),1)
        self.assertEqual(h.rows(f)[0]['state'],'not_completed')
        self.assertIsNone(h.rows(f)[0]['reset_receipt_id'])
        b.sample(f,110000);h.ok(f,'PostToolUse');h.ok(f,'PreCompact')
        h.marker(f);b.sample(f,10000);h.ok(f,'PostCompact')
        self.assertEqual(h.generation(f),2);self.assertEqual(self.count_resets(f),2)
        self.assertEqual(json.loads(h.rows(f)[-1]['reset_request_json'])['reason'],'compaction')

    def test_crash_after_reset_replays_reserved_operation_without_another_generation(self):
        h,f,b=self.fresh();request=self.portable(h,f)
        def crash(name,core,details):
            if name=='pm65_episode_reset_committed':raise SystemExit('fixture lost restart acknowledgement')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):f.core.execute('hook_event',request)
        finally:f.core.fault_hook=None
        self.assertEqual(h.generation(f),1);self.assertEqual(self.count_resets(f),1)
        self.assertIsNone(h.rows(f)[0]['reset_receipt_id'])
        saved_operation=h.rows(f)[0]['reset_operation_id']
        replay=f.core.execute('hook_event',request);self.assertTrue(replay['ok'],replay)
        self.assertEqual(h.generation(f),1);self.assertEqual(self.count_resets(f),1)
        self.assertEqual(h.rows(f)[0]['reset_operation_id'],saved_operation)
        self.assertTrue(replay['data']['resets'][0]['replayed'])
        self.assertTrue(replay['data']['restart_receipt_id'])
        self.assertFalse(replay['data']['reset_pending'])

    def test_legacy_restart_generation_floor_and_separate_resets_are_preserved(self):
        h,f,b=self.fresh();self.missing_id(h,f)
        request={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
            **f.identity2,'task_run_id':f.identity['task_run_id'],'context_generation':1,
            'previous_context_generation':1,'observed_host_generation':17,'reason':'host_restart'}
        out=f.core.execute('context_reset',request);self.assertTrue(out['ok'],out)
        self.missing_id(h,f,'startup');self.assertEqual(h.generation(f),3)
        self.assertEqual(h.rows(f)[-1]['seq'],18)
        self.missing_id(h,f,'startup');self.assertEqual(h.generation(f),3)
        self.assertEqual(self.count_resets(f),3)

    def test_crash_after_reservation_before_effect_keeps_one_reset_operation(self):
        h,f,b=self.fresh();request=self.portable(h,f)
        def crash(name,core,details):
            if name=='pm65_episode_observed':raise SystemExit('fixture lost restart before effect')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):f.core.execute('hook_event',request)
        finally:f.core.fault_hook=None
        self.assertEqual(h.generation(f),0);self.assertEqual(self.count_resets(f),0)
        before=h.rows(f)[0];self.assertIsNotNone(before['reset_request_json'])
        result=f.core.execute('hook_event',request);self.assertTrue(result['ok'],result)
        self.assertEqual(h.generation(f),1);self.assertEqual(self.count_resets(f),1)
        self.assertEqual(h.rows(f)[0]['reset_operation_id'],before['reset_operation_id'])

    def test_changed_identified_event_and_foreign_owner_do_not_reset(self):
        h,f,b=self.fresh();request=self.portable(h,f);request['event_id']='restart-exact'
        self.assertTrue(f.core.execute('hook_event',request)['ok'])
        before=self.sqlstate(f);changed=copy.deepcopy(request);changed['v65_event']['source']='resume'
        out=f.core.execute('hook_event',changed);self.assertFalse(out['ok'],out)
        self.assertEqual(out['error']['code'],'INPUT_IDENTITY_CONFLICT');self.assertEqual(before,self.sqlstate(f))
        changed=copy.deepcopy(request);changed['host_session_key']='codex:foreign'
        self.assertFalse(f.core.execute('hook_event',changed)['ok']);self.assertEqual(before,self.sqlstate(f))

    def test_restart_card_and_package_share_a_new_bounded_recovery(self):
        h=package_cases.RecoveryPackageTests();self.addCleanup(h.doCleanups);f=h.fresh()
        old_generation=f.generation
        missing=self.missing_id(f.lifecycle,f)
        # The private command path can deliver the episode's card even when the
        # host omits its delivery ID; this never supplies calibration proof.
        self.assertIsNotNone(missing['message'])
        self.assertLessEqual(len(missing['message'].encode()),2000)
        out=f.lifecycle.ok(f,'SessionStart','restart-package-fixture',source='startup')
        data=out['operation_result']['data']
        f.generation=data['context_generation'];f.episode=data['episode']['episode_id']
        self.assertEqual(f.generation,old_generation+1)
        self.assertEqual(data['episode']['opened_by'],'SessionStartRestart')
        self.assertIsNone(out['message'])
        first=self.query(f,'SELECT * FROM pm65_recovery_ledger WHERE context_generation=?',(f.generation,),plane='continuity')[0]
        self.assertEqual(first['charged_bytes'],len(missing['message'].encode())+200)
        result=h.package(f);self.assertTrue(result['ok'],result)
        self.assertEqual(result['data']['recovery_budget']['recovery_id'],first['recovery_id'])
        row=self.query(f,'SELECT * FROM pm65_recovery_ledger WHERE recovery_id=?',(first['recovery_id'],),plane='continuity')[0]
        self.assertEqual(row['charged_bytes'],first['charged_bytes']+len(f.module.canonical(result).encode())+600)
        self.assertFalse(result['data']['mutation_ready'])

    def test_concurrent_unidentified_restarts_commit_at_most_one_reset(self):
        h,f,b=self.fresh()
        code='''import json,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import memory_db as L
import memory_v61 as V
request=json.loads(sys.stdin.readline())
Path(sys.argv[4]).write_text("ready")
until=time.monotonic()+10
while not Path(sys.argv[3]).exists():
 if time.monotonic()>until:raise RuntimeError("fixture barrier timeout")
 time.sleep(.01)
print(json.dumps(V.Core(L,sys.argv[2],direct_io=True).execute("hook_event",request)))
'''
        go=f.root/'restart-go';processes=[]
        for i in range(2):
            ready=f.root/('restart-ready-'+str(i));request=self.portable(h,f)
            child=subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),str(go),str(ready)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1'})
            self.addCleanup(lambda p=child:p.kill() if p.poll() is None else None)
            child.stdin.write(json.dumps(request)+'\n');child.stdin.flush();processes.append((child,ready))
        until=time.monotonic()+10
        while not all(path.exists() for _,path in processes):
            self.assertLess(time.monotonic(),until,'fixture processes did not start');time.sleep(.01)
        go.write_text('go');successes=0
        for child,_ in processes:
            stdout,stderr=child.communicate(timeout=20);self.assertEqual(child.returncode,0,stderr)
            result=json.loads(stdout)
            if result['ok']:successes+=1
            else:self.assertEqual(result['error']['code'],'REBASE_REQUIRED',result)
        self.assertGreaterEqual(successes,1)
        self.assertEqual(h.generation(f),1);self.assertEqual(self.count_resets(f),1)
        self.assertEqual(len(h.rows(f)),1)
        self.missing_id(h,f);self.assertEqual(h.generation(f),1)

    def test_restart_recovery_prepares_one_complete_baseline_and_closes_its_budget(self):
        h=guard_cases.RecoveryReadGuardTests();self.addCleanup(h.doCleanups);f=h.fresh()
        out=f.lifecycle.ok(f,'SessionStart','baseline-restart-fixture',source='resume')
        data=out['operation_result']['data'];f.generation=data['context_generation']
        f.episode=data['episode']['episode_id']
        f.meter_writer.sample(f,20000);f.lifecycle.ok(f,'PostToolUse')
        h.larger_window_fixture(f)
        package=f.package_helper.package(f);self.assertTrue(package['ok'],package)
        prepared=h.prepare(f);self.assertTrue(prepared['ok'],prepared)
        self.assertTrue(prepared['data']['required_complete']);self.assertTrue(prepared['data']['mutation_ready'])
        self.assertFalse(prepared['data']['recovery_budget']['recovery_open'])
        self.assertEqual(prepared['data']['context_generation'],f.generation)
        row=self.query(f,'SELECT state,charged_bytes,allowance_json FROM pm65_recovery_ledger WHERE episode_id=?',
            (f.episode,),plane='continuity')[0]
        self.assertEqual(row['state'],'prepared')
        self.assertLessEqual(row['charged_bytes'],json.loads(row['allowance_json'])['max_bytes'])
        state=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        self.assertFalse(state['recovery_due']);self.assertFalse(state['reset_pending'])
