# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""S3 guarded-store integration. All capability evidence here is synthetic."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_watch as watch_cases
from test_v610_core import SCRIPTS


class S3WatchTests(M1Fixture):
    def setup_scheduler(self):
        helper = watch_cases.WatchTests()
        self.addCleanup(helper.doCleanups)
        f = helper.ready_watch()
        with (f.memory/'config.yaml').open('a') as stream:
            stream.write('  v65_scheduler_enabled: true\n')
        f.m1_helper.ready(f)
        # A fixture can exercise a qualified branch, but this is never evidence
        # about actual native delivery or a production fingerprint.
        patcher = mock.patch('memory_v65_watch_scheduler.capabilities',
                             return_value={'meter':'qualified','toolgap_verified':True})
        patcher.start()
        self.addCleanup(patcher.stop)
        return f, helper

    def due(self, f, helper):
        helper.observe(f)
        helper.sample(f,70000)
        _, data = helper.observe(f)
        self.assertTrue(data['checkpoint_due'],data)
        self.assertIn('PROJECT MEMORY CHECKPOINT REQUEST',data['message'])
        self.assertFalse(data['native_host_qualified'])
        return data['request_created']

    def test_linked_save_readback_and_capacity_integration(self):
        f,b = self.setup_scheduler()
        created = self.due(f,b)
        saved = f.core.execute('checkpoint_task',b.checkpoint(f,created))
        self.assertTrue(saved['ok'],saved)
        _,data = b.observe(f,tool='memory_checkpoint_task')
        self.assertEqual(data['last_verified']['checkpoint_id'],saved['data']['checkpoint_id'])
        rows=self.query(f,'SELECT state FROM pm65_checkpoint_requests',plane='continuity')
        self.assertEqual(rows,[{'state':'verified'}])
        state=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        self.assertEqual(state['capacity']['effective_capacity_tokens'],256000)
        self.assertEqual(state['capacity']['interval_tokens'],51200)
        self.assertIn('awaiting_baseline_after_sequence',state)

    def test_T3_duplicate_event_has_no_second_state_change(self):
        f,b = self.setup_scheduler()
        self.due(f,b)
        request,result = b.observe(f)
        before=self.sqlstate(f)
        repeated=f.core.execute('hook_event',request)
        self.assertTrue(repeated['ok'],repeated)
        self.assertTrue(repeated['data']['deduplicated_event'])
        self.assertEqual(before,self.sqlstate(f))
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_checkpoint_requests',plane='continuity')),1)

    def test_meterless_fallback_creates_another_exact_request_after_verified_save(self):
        f,b=self.setup_scheduler();f.transcript=f.root/'missing-meter.jsonl'
        for _ in range(5):_,data=b.observe(f)
        self.assertTrue(data['checkpoint_due'],data);first=data['request_created']
        saved=f.core.execute('checkpoint_task',b.checkpoint(f,first));self.assertTrue(saved['ok'],saved)
        _,verified=b.observe(f,tool='memory_checkpoint_task')
        self.assertEqual(verified['last_verified']['checkpoint_id'],saved['data']['checkpoint_id'])
        now=f.core.now()+61000;f.core.clock=lambda:now
        for _ in range(5):_,data=b.observe(f)
        self.assertTrue(data['checkpoint_due'],data);second=data['request_created']
        self.assertNotEqual(first['request_id'],second['request_id'])
        self.assertNotEqual(first['operation_id'],second['operation_id'])
        saved=f.core.execute('checkpoint_task',b.checkpoint(f,second));self.assertTrue(saved['ok'],saved)
        _,verified=b.observe(f,tool='memory_checkpoint_task')
        self.assertEqual(verified['last_verified']['checkpoint_id'],saved['data']['checkpoint_id'])
        self.assertEqual([r['state'] for r in self.query(f,'SELECT state FROM pm65_checkpoint_requests',plane='continuity')],['verified','verified'])

    def test_pending_input_retains_open_effect_and_blocks_checkpoint(self):
        import test_v620_m2_capture as capture_cases
        f,b = self.setup_scheduler()
        created=self.due(f,b)
        cp=b.checkpoint(f,created)
        capture_cases.CaptureTests().observe(f)
        _,data=b.observe(f)
        self.assertTrue(data['waiting_for_capture'])
        self.assertFalse(data['checkpoint_due'])
        saved=f.core.execute('checkpoint_task',cp)
        self.assertFalse(saved['ok'])
        self.assertEqual(saved['error']['code'],'REQUEST_CAPTURE_PENDING')

    def test_Stop_and_Interrupt_use_durable_per_turn_state(self):
        from memory_v65_adapter_codex import normalise_hook
        f,b=self.setup_scheduler()
        # Host turn identity is explicitly supplied by this isolated fixture.
        def deliver(name='PostToolUse', used=None):
            if used is not None:b.sample(f,used)
            request=b.hook_request(f)
            event={'hook_event_name':name,'session_id':'m1-fixture-chat','turn_id':'turn-fixture',
                   'transcript_path':str(f.transcript),'stop_hook_active':False}
            if name=='PostToolUse':event.update(tool_name='Bash',tool_response='ok')
            request.update(event_name=name,v65_event=normalise_hook(event))
            out=f.core.execute('hook_event',request)
            self.assertTrue(out['ok'],out)
            return out['data']
        deliver()
        self.assertTrue(deliver(used=70000)['checkpoint_due'])
        self.assertTrue(deliver('Stop')['continue_turn'])
        self.assertFalse(deliver('Stop')['continue_turn'])
        self.assertEqual(self.query(f,'SELECT state FROM pm65_checkpoint_requests',plane='continuity'),
                         [{'state':'overdue'}])
        deliver('Interrupt')
        self.assertFalse(deliver('Stop')['continue_turn'])

    def test_unknown_capability_evidence_never_becomes_a_native_pass(self):
        f,b=self.setup_scheduler()
        with mock.patch('memory_v65_watch_scheduler.capabilities',
                        return_value={'meter':'unverified','toolgap_verified':False}):
            b.observe(f)
            b.sample(f,90000)
            _,data=b.observe(f)
        self.assertFalse(data['checkpoint_due'])
        self.assertFalse(data['native_host_qualified'])
        self.assertEqual(data['capability_evidence']['meter'],'unverified')

    def test_original_receipt_is_returned_on_second_save_quoting_same_request(self):
        f,b=self.setup_scheduler();created=self.due(f,b)
        request=b.checkpoint(f,created);saved=f.core.execute('checkpoint_task',request)
        self.assertTrue(saved['ok'],saved)
        repeated=f.core.execute('checkpoint_task',{**request,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4())})
        self.assertFalse(repeated['ok'],repeated)
        self.assertEqual(repeated['error']['code'],'REQUEST_ALREADY_SATISFIED')
        original=repeated['error']['details']['original_receipt']
        self.assertEqual(original['receipt_id'],saved['receipt_id'])
        self.assertEqual(original['data']['checkpoint_id'],saved['data']['checkpoint_id'])
        self.assertEqual(len(self.query(f,'SELECT * FROM checkpoints',plane='continuity')),1)

    def test_unlinked_manual_save_rebases_but_keeps_exact_request_open(self):
        f,b=self.setup_scheduler();created=self.due(f,b)
        request=f.m1_helper.checkpoint_request(f)
        saved=f.core.execute('checkpoint_task',request);self.assertTrue(saved['ok'],saved)
        _,data=b.observe(f,tool='memory_checkpoint_task')
        self.assertEqual(data['last_verified']['checkpoint_id'],saved['data']['checkpoint_id'])
        self.assertEqual(self.query(f,'SELECT state FROM pm65_checkpoint_requests',plane='continuity'),[{'state':'delivered'}])
        b.sample(f,80000);b.observe(f)
        state=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        self.assertEqual(state['u_ref'],80000)

    def test_failed_readback_preserves_save_and_refuses_an_extra_save_request(self):
        f,b=self.setup_scheduler();created=self.due(f,b)
        saved=f.core.execute('checkpoint_task',b.checkpoint(f,created));self.assertTrue(saved['ok'],saved)
        rows=self.query(f,'SELECT * FROM pm_continuity_receipts',plane='continuity')
        with mock.patch('memory_v65_watch._readback',side_effect=ValueError('fixture corrupted read')):
            _,data=b.observe(f,tool='memory_checkpoint_task')
        self.assertEqual(data['readback_error']['code'],'CHECKPOINT_READBACK_FAILED')
        self.assertFalse(data['checkpoint_due'])
        self.assertEqual(self.query(f,'SELECT state FROM pm65_checkpoint_requests',plane='continuity'),[{'state':'saved'}])
        self.assertEqual(rows,self.query(f,'SELECT * FROM pm_continuity_receipts',plane='continuity'))
        _,data=b.observe(f,tool='memory_watch_status')
        self.assertIsNone(data['readback_error'])
        self.assertEqual(data['last_verified']['checkpoint_id'],saved['data']['checkpoint_id'])

    def test_invalid_scheduler_config_refuses_before_state_changes(self):
        for field,value in (('stop_continuation_enabled','perhaps'),('checkpoint_request_max_attempts','4'),
                            ('checkpoint_interval_divisor','true')):
            with self.subTest(field=field):
                f,b=self.setup_scheduler()
                with (f.memory/'config.yaml').open('a') as stream:stream.write('  '+field+': '+value+'\n')
                before=self.sqlstate(f)
                result=f.core.execute('hook_event',b.hook_request(f))
                self.assertFalse(result['ok'],result)
                self.assertEqual(before,self.sqlstate(f))

    def test_T4_two_real_processes_share_one_request_without_lost_events(self):
        f,b=self.setup_scheduler();b.observe(f);b.sample(f,70000)
        # Each separate process mocks only qualification evidence. They use real
        # SQLite, OS coordination locks, and distinct hook events concurrently.
        code='''import json,sys,time\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nimport memory_db as L\nimport memory_v61 as V\nimport memory_v65_watch_scheduler as W\nW.capabilities=lambda *a:{"meter":"qualified","toolgap_verified":True}\nrequest=json.loads(sys.stdin.readline())\nPath(sys.argv[4]).write_text("ready")\nuntil=time.monotonic()+10\nwhile not Path(sys.argv[3]).exists():\n if time.monotonic()>until:raise RuntimeError("fixture barrier timeout")\n time.sleep(.01)\nresult=V.Core(L,sys.argv[2],direct_io=True).execute("hook_event",request)\nprint(json.dumps(result))\n'''
        go=f.root/'concurrent-go';processes=[]
        for i in range(2):
            ready=f.root/('ready-'+str(i))
            child=subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),str(go),str(ready)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1'})
            self.addCleanup(lambda p=child:p.kill() if p.poll() is None else None)
            child.stdin.write(json.dumps(b.hook_request(f))+'\n');child.stdin.flush()
            processes.append((child,ready))
        until=time.monotonic()+10
        while not all(p.exists() for _,p in processes):
            self.assertLess(time.monotonic(),until,'fixture processes did not start');time.sleep(.01)
        go.write_text('go');results=[]
        for child,_ in processes:
            stdout,stderr=child.communicate(timeout=20)
            self.assertEqual(child.returncode,0,stderr);out=json.loads(stdout)
            self.assertTrue(out['ok'],out);results.append(out)
        self.assertEqual(sum(bool(x['data'].get('request_created')) for x in results),1)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_checkpoint_requests',plane='continuity')),1)
        state=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        self.assertEqual(state['observed_events'],3)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_event_dedupe',plane='continuity')),3)

    def test_outer_Stop_front_door_blocks_at_most_once_and_recursion_never_blocks(self):
        import test_v621_native_binding as bindings
        from memory_v65_adapter_codex import normalise_hook
        f,b=self.setup_scheduler();self.due(f,b)
        _,bound=bindings.BindingTests().bind(f);self.assertTrue(bound['ok'],bound)
        event={'hook_event_name':'PostToolUse','session_id':'m1-fixture-chat','turn_id':'fixture-turn',
               'tool_name':'Bash','tool_response':'fixture','transcript_path':str(f.transcript)}
        out=f.core.execute('hook_event',{**b.hook_request(f),'v65_event':normalise_hook(event)})
        self.assertTrue(out['ok'],out)
        shutil.copytree(SCRIPTS,f.memory/'scripts',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        def stop(active=False,turn='fixture-turn'):
            payload={'hook_event_name':'Stop','session_id':'m1-fixture-chat','turn_id':turn,
                     'cwd':str(f.root),'stop_hook_active':active,'transcript_path':str(f.transcript)}
            child=subprocess.run([sys.executable,'-B',str(f.memory/'scripts/continuity_hook.py'),'--host','codex'],
                input=json.dumps(payload),capture_output=True,text=True,timeout=15,cwd=f.root,
                env={**os.environ,'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':'','PROJECT_MEMORY_HOOK_DEBUG':'1'})
            self.assertEqual(child.returncode,0,child.stderr)
            return json.loads(child.stdout) if child.stdout.strip() else None
        self.assertIsNone(stop(active=True))
        self.assertIsNone(stop(turn='late-other-turn'))
        first=stop();self.assertEqual(first['decision'],'block');self.assertIn('then stop',first['reason'])
        self.assertIsNone(stop())
        self.assertEqual(self.query(f,'SELECT state FROM pm65_checkpoint_requests',plane='continuity'),[{'state':'overdue'}])


if __name__=='__main__':unittest.main()

