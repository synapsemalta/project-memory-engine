# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Disposable command-front-door cards; no native host delivery is claimed."""
import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v650_recovery_package as package_cases
import test_v650_lifecycle as lifecycle_cases


class RecoveryCardTests(M1Fixture):
    def test_command_session_start_without_host_delivery_id_still_gets_one_episode_card(self):
        f=self.fresh()
        event={'session_id':'m1-fixture-chat','hook_event_name':'SessionStart','source':'compact',
            'agent_id':'root','cwd':str(f.root),'turn_id':'one-turn','transcript_path':str(f.transcript)}
        messages=[]
        for _ in range(2):
            with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}):
                handled,out=f.hook.handle(str(f.root),str(f.db),str(SCRIPTS/'memory_db.py'),event,'codex')
            self.assertTrue(handled);self.assertTrue(out['operation_result']['ok'],out)
            if out.get('message'):messages.append(out['message'])
        self.assertEqual(len(messages),1)
        self.assertIn('generation '+str(f.generation),messages[0])
        self.assertEqual(self.ledger(f)['charged_bytes'],len(messages[0].encode())+200)

    def fresh(self,**kw):
        helper=package_cases.RecoveryPackageTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh(**kw);f.package_helper=helper
        return f

    def card(self,f,event_id='compact-card'):
        return f.lifecycle.ok(f,'SessionStart',event_id,source='compact')

    def ledger(self,f):return f.package_helper.ledger(f)

    def test_one_card_for_exact_episode_and_no_repeated_hook_messages(self):
        f=self.fresh();first=self.card(f);message=first['message']
        self.assertIn(f.saved['data']['checkpoint_id'],message)
        self.assertIn(f.saved['data']['payload_sha256'],message)
        self.assertIn(f.episode,message);self.assertIn(f.identity['task_run_id'],message)
        self.assertIn('Continue missing current batch outputs',message)
        self.assertLessEqual(len(message.encode()),2000)
        before=self.ledger(f)['charged_bytes'];self.assertEqual(before,len(message.encode())+200)
        for out in (self.card(f),self.card(f,'different-compact-delivery'),f.lifecycle.ok(f,'PostToolUse')):
            self.assertIsNone(out['message']);self.assertTrue(out['operation_result']['data']['recovery_due'])
        self.assertEqual(self.ledger(f)['charged_bytes'],before)
        self.assertEqual(self.ledger(f)['reserved_bytes'],0)
        self.assertFalse(first['native_host_qualified'])

    def test_card_and_package_share_allowance_and_next_action_is_not_repeated(self):
        f=self.fresh();card=self.card(f);package=f.package_helper.package(f)
        self.assertTrue(package['ok'],package)
        field=package['data']['package']['core']['exact_next_action']
        did=card['operation_result']['data']['recovery_card']['card_delivery_id']
        self.assertEqual(field['delivered_in'],did)
        self.assertTrue(field['in_card'])
        total=len(card['message'].encode())+200+len(f.module.canonical(package).encode())+600
        self.assertEqual(self.ledger(f)['charged_bytes'],total)

    def test_R7_multilingual_card_counts_bytes_and_preserves_whole_action(self):
        action='確認して続行 🔧 راجع القرار e\u0301'
        f=self.fresh(next_action=action);out=self.card(f);message=out['message']
        self.assertIn(action,message);self.assertGreater(len(message.encode()),len(message))
        data=out['operation_result']['data']['recovery_card'];self.assertTrue(data['card_complete'])
        self.assertEqual(data['card_payload_bytes'],len(message.encode()))
        wrapper=f.module.load_module('pm650_card_output_fixture','continuity_hook.py')._additional_context('SessionStart',message,'codex')
        self.assertEqual(json.loads(json.dumps(wrapper,ensure_ascii=False))['hookSpecificOutput']['additionalContext'],message)

    def test_R10_long_next_action_is_explicitly_incomplete_and_package_retains_it(self):
        action='次の作業🔧e\u0301 '*180
        f=self.fresh(next_action=action);out=self.card(f)
        self.assertFalse(out['operation_result']['data']['recovery_card']['card_complete'])
        self.assertIn('CARD INCOMPLETE: next action continues in the complete recovery read.',out['message'])
        self.assertNotIn(action[:80],out['message']);self.assertLessEqual(len(out['message'].encode()),2000)
        package=f.package_helper.package(f);self.assertTrue(package['ok'],package)
        self.assertEqual(package['data']['package']['core']['exact_next_action'],action)

    def test_no_card_on_non_model_visible_compaction_hooks_or_portable_json(self):
        f=self.fresh()
        portable=f.core.execute('hook_event',f.lifecycle.portable(f,'PostToolUse'))
        self.assertTrue(portable['ok'],portable);self.assertIsNone(portable['data']['message'])
        self.assertEqual(self.query(f,'SELECT * FROM pm65_recovery_ledger',plane='continuity'),[])
        forged=f.package_helper.package(f,pm65_hook_card={'event_id':'forged'})
        self.assertFalse(forged['ok']);self.assertEqual(forged['error']['code'],'VALIDATION_ERROR')
        self.assertEqual(self.query(f,'SELECT * FROM pm65_recovery_ledger',plane='continuity'),[])

    def test_card_reservation_survives_crash_and_is_not_refunded_or_blindly_resent(self):
        f=self.fresh()
        with mock.patch('memory_v65_recovery_card.account',side_effect=SystemExit('fixture crash before card accounting')):
            with self.assertRaises(SystemExit):self.card(f)
        held=self.ledger(f)['reserved_bytes'];self.assertGreater(held,0)
        out=self.card(f,'retry-after-crash');self.assertIsNone(out['message'])
        self.assertEqual(out['operation_result']['data']['recovery_card']['card_status'],'already_reserved')
        self.assertEqual(self.ledger(f)['reserved_bytes'],held);self.assertEqual(self.ledger(f)['charged_bytes'],0)

    def test_small_allowance_reports_error_without_card_or_baseline_then_fresh_meter_can_retry(self):
        f=self.fresh(post_used=153550);out=self.card(f)
        self.assertIsNone(out['message']);self.assertEqual(out['operation_result']['data']['recovery_card']['error'],'RECOVERY_BUDGET_EXCEEDED')
        state=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        self.assertEqual(state['recovery_card']['error'],'RECOVERY_BUDGET_EXCEEDED')
        self.assertFalse(state['recovery_card']['host_delivery_confirmed'])
        self.assertEqual(self.ledger(f)['charged_bytes'],0);self.assertEqual(self.ledger(f)['reserved_bytes'],0)
        self.assertEqual(self.query(f,'SELECT baseline_required FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]['baseline_required'],1)
        f.meter_writer.sample(f,10000);later=f.lifecycle.ok(f,'PostToolUse')
        self.assertIn('PROJECT MEMORY RECOVERY',later['message'])
        self.assertEqual(self.ledger(f)['charged_bytes'],len(later['message'].encode())+200)

    def test_a_second_episode_gets_its_own_card_and_invalidates_old_references(self):
        f=self.fresh();one=self.card(f);first=self.ledger(f)
        f.meter_writer.sample(f,110000);f.lifecycle.ok(f,'PostToolUse');f.lifecycle.ok(f,'PreCompact')
        f.lifecycle.marker(f);f.meter_writer.sample(f,11000);f.lifecycle.ok(f,'PostCompact')
        two=self.card(f,'second-episode-card')
        self.assertIn('generation 2',two['message'])
        rows=self.query(f,'SELECT recovery_id,state,charged_bytes FROM pm65_recovery_ledger ORDER BY context_generation',plane='continuity')
        self.assertEqual([r['state'] for r in rows],['superseded','open'])
        self.assertEqual(rows[0]['recovery_id'],first['recovery_id'])
        self.assertEqual([r['charged_bytes'] for r in rows],[len(x['message'].encode())+200 for x in (one,two)])

    def test_K1_exact_signal_order_produces_two_resets_and_two_cards(self):
        helper=lifecycle_cases.LifecycleTests();self.addCleanup(helper.doCleanups)
        f,b=helper.setup_lifecycle()
        with (f.memory/'config.yaml').open('a') as stream:stream.write('  v65_recovery_enabled: true\n')
        saved=f.core.execute('checkpoint_task',f.m1_helper.checkpoint_request(f))
        self.assertTrue(saved['ok'],saved)
        delivered=[]
        def emit(name,event_id,**extra):
            result=helper.ok(f,name,event_id,**extra)
            if result.get('message'):delivered.append(result['message'])
            return result
        b.sample(f,100000);emit('PostToolUse','initial-activity')
        emit('PreCompact','first-pre');emit('PreCompact','first-pre')
        helper.marker(f);b.sample(f,10000)
        emit('PostCompact','first-post');emit('SessionStart','first-session',source='compact')
        emit('PostCompact','first-post')
        self.assertEqual(helper.generation(f),1);self.assertEqual(len(delivered),1)
        b.sample(f,110000);emit('PostToolUse','continued-activity')
        emit('PreCompact','second-pre');helper.marker(f);b.sample(f,11000)
        emit('SessionStart','second-session',source='compact')
        emit('SessionStart','second-session',source='compact')
        emit('PostCompact','second-post');emit('PostCompact','second-post')
        self.assertEqual(helper.generation(f),2);self.assertEqual(len(delivered),2)
        rows=helper.rows(f)
        self.assertEqual([r['seq'] for r in rows],[1,2])
        self.assertEqual(len({r['reset_receipt_id'] for r in rows}),2)
        self.assertTrue(all(r['reset_receipt_id'] for r in rows))
        for generation,message in enumerate(delivered,1):
            self.assertIn('generation '+str(generation),message)
            self.assertIn(saved['data']['checkpoint_id'],message)
            self.assertLessEqual(len(message.encode()),2000)
        ledgers=self.query(f,'SELECT state,charged_bytes,reserved_bytes FROM pm65_recovery_ledger ORDER BY context_generation',plane='continuity')
        self.assertEqual([r['state'] for r in ledgers],['superseded','open'])
        self.assertEqual([r['charged_bytes'] for r in ledgers],[len(message.encode())+200 for message in delivered])
        self.assertTrue(all(r['reserved_bytes']==0 for r in ledgers))

    def test_two_command_processes_deliver_at_most_one_card(self):
        f=self.fresh();go=f.root/'card-go';children=[]
        code='''import json,sys,time\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nimport memory_v61_hook as H\nevent=json.loads(sys.stdin.readline())\nPath(sys.argv[4]).write_text("ready")\nuntil=time.monotonic()+10\nwhile not Path(sys.argv[3]).exists():\n if time.monotonic()>until:raise RuntimeError("fixture card barrier timeout")\n time.sleep(.01)\nhandled,result=H.handle(str(Path(sys.argv[2]).parent.parent),sys.argv[2],str(Path(sys.argv[1])/"memory_db.py"),event,"codex")\nprint(json.dumps({"handled":handled,"result":result}))\n'''
        for i in range(2):
            ready=f.root/('card-ready-'+str(i))
            event={'session_id':'m1-fixture-chat','hook_event_name':'SessionStart','source':'compact',
                'agent_id':'root','cwd':str(f.root),'event_id':'concurrent-card-'+str(i),
                'turn_id':'one-turn','transcript_path':str(f.transcript)}
            child=subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),str(go),str(ready)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1','PROJECT_MEMORY_TASK_RUN_ID':''})
            self.addCleanup(lambda p=child:p.kill() if p.poll() is None else None)
            child.stdin.write(json.dumps(event)+'\n');child.stdin.flush();children.append((child,ready))
        until=time.monotonic()+10
        while not all(path.exists() for _,path in children):
            self.assertLess(time.monotonic(),until,'fixture card processes did not start');time.sleep(.01)
        go.write_text('go');results=[]
        for child,_ in children:
            stdout,stderr=child.communicate(timeout=20);self.assertEqual(child.returncode,0,stderr)
            out=json.loads(stdout);self.assertTrue(out['handled']);self.assertTrue(out['result']['operation_result']['ok'],out)
            results.append(out['result'])
        messages=[x['message'] for x in results if x['message']]
        self.assertEqual(len(messages),1);self.assertEqual(self.ledger(f)['charged_bytes'],len(messages[0].encode())+200)


if __name__=='__main__':unittest.main()
