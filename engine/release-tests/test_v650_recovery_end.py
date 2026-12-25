# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Explicit end, later preparation and crash evidence in disposable stores."""
import asyncio
from contextvars import ContextVar
import copy
import json
from types import SimpleNamespace
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_recovery_guard as guard_cases
import test_v620_m2_capture as capture_cases
import test_v650_episode_store as episode_cases


class RecoveryEndTests(M1Fixture):
    def test_large_baseline_after_end_keeps_the_prepare_default_through_final_delivery(self):
        constraints=['Fixture constraint '+str(i)+': '+('retain the complete instruction. '*70) for i in range(6)]
        f=self.fresh(constraints=constraints);self.assertTrue(self.end(f)['ok'])
        spent=self.ledger(f)['charged_bytes']
        out=f.guard.prepare(f)
        self.assertTrue(out['ok'],out)
        self.assertGreater(len(f.module.canonical(out).encode()),16000)
        self.assertLess(len(f.module.canonical(out).encode()),1048576)
        self.assertTrue(out['data']['required_complete'])
        self.assertEqual(out['data']['checkpoint']['working_details']['user_constraints'],constraints)
        self.assertEqual(self.ledger(f)['charged_bytes'],spent)
        self.assertFalse(self.state(f)['recovery_due'])

    def test_large_post_end_baseline_still_refuses_explicit_small_byte_or_token_limits(self):
        constraints=['Fixture constraint '+str(i)+': '+('retain the complete instruction. '*70) for i in range(6)]
        for budget in ({'max_bytes':16000},{'max_tokens':16000}):
            with self.subTest(budget=budget):
                f=self.fresh(constraints=constraints);self.assertTrue(self.end(f)['ok'])
                before=self.query(f,'SELECT context_id FROM pm_contexts')
                out=f.guard.prepare(f,budget=budget)
                self.assertFalse(out['ok'],out)
                self.assertFalse(out['data']['mutation_ready'])
                self.assertEqual(before,self.query(f,'SELECT context_id FROM pm_contexts'))
                self.assertTrue(self.state(f)['recovery_due'])

    def fresh(self,**kw):
        h=guard_cases.RecoveryReadGuardTests();self.addCleanup(h.doCleanups)
        f=h.fresh(**kw);f.guard=h;return f

    def request(self,f,**kw):
        return f.guard.base(f,operation_id=str(uuid.uuid4()),episode_id=f.episode,
            active_request_ref=copy.deepcopy(f.saved['data']['active_request_ref']),
            reason='Explicit fixture end; continue independently until a full baseline is prepared.',**kw)

    def end(self,f,request=None):return f.core.execute('recovery_end',request or self.request(f))
    def ledger(self,f):return f.guard.ledger(f)
    def state(self,f):return json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
    def task(self,f):return self.query(f,'SELECT * FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]

    def test_end_keeps_baseline_required_and_all_saved_bytes_with_a_small_control_receipt(self):
        f=self.fresh();package=f.package_helper.package(f);self.assertTrue(package['ok'],package)
        durable=self.sqlstate(f)['durable'];before=self.ledger(f);out=self.end(f);self.assertTrue(out['ok'],out)
        self.assertEqual(durable,self.sqlstate(f)['durable']);after=self.ledger(f)
        self.assertEqual(after['state'],'ended');self.assertEqual(after['charged_bytes'],before['charged_bytes'])
        self.assertEqual(after['reserved_bytes'],before['reserved_bytes']);self.assertEqual(self.task(f)['baseline_required'],1)
        self.assertTrue(self.state(f)['recovery_due']);self.assertNotIn('post_recovery_anchor',self.state(f))
        self.assertFalse(out['data']['mutation_ready']);self.assertFalse(out['data']['recovery_complete'])
        self.assertNotIn('package',out['data']);self.assertNotIn('request_manifest',out['data'])
        self.assertTrue(out['continuity_committed']);self.assertFalse(out['durable_committed'])
        self.assertLessEqual(len(f.module.canonical(out).encode()),2048)
        again=f.package_helper.package(f);self.assertFalse(again['ok'],again)
        self.assertEqual(self.ledger(f)['charged_bytes'],before['charged_bytes'])

    def test_zero_allowance_can_end_before_returning_only_the_bounded_control_notice(self):
        f=self.fresh(post_used=200000);out=self.end(f);self.assertTrue(out['ok'],out)
        ledger=self.ledger(f);self.assertEqual(json.loads(ledger['allowance_json'])['max_bytes'],0)
        self.assertEqual(ledger['charged_bytes'],0);self.assertEqual(ledger['state'],'ended')
        self.assertTrue(out['data']['control_reply_after_accounting_end'])
        self.assertLessEqual(len(f.module.canonical(out).encode()),2048)
        self.assertEqual(self.task(f)['baseline_required'],1)

    def test_exhausted_allowance_refusal_names_the_way_out_and_following_it_finishes(self):
        # A chat must never be left with a refusal it cannot act on.
        f=self.fresh(post_used=200000)
        refused=f.guard.prepare(f);self.assertFalse(refused['ok'],refused)
        self.assertEqual(refused['error']['code'],'RECOVERY_BUDGET_EXCEEDED')
        self.assertEqual(refused['error']['details'],{'next_operation':'recovery_end','episode_id':f.episode})
        self.assertEqual(refused['error']['retry_action'],'recovery_end_then_prepare_context')
        self.assertLessEqual(len(f.module.canonical(refused).encode()),2048)
        self.assertTrue(self.end(f)['ok'])
        out=f.guard.prepare(f);self.assertTrue(out['ok'],out)
        self.assertTrue(out['data']['required_complete']);self.assertFalse(self.state(f)['recovery_due'])

    def test_end_retry_is_exact_and_changed_operation_payload_cannot_replay(self):
        f=self.fresh();request=self.request(f);first=self.end(f,request);self.assertTrue(first['ok'],first)
        before=self.sqlstate(f);again=self.end(f,{**request,'request_id':str(uuid.uuid4())})
        self.assertTrue(again['ok'],again);self.assertTrue(again['replayed'])
        self.assertEqual(first['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))
        changed=self.end(f,{**request,'request_id':str(uuid.uuid4()),'reason':'Changed meaning'})
        self.assertFalse(changed['ok'],changed);self.assertEqual(changed['error']['code'],'IDEMPOTENCY_KEY_REUSE')
        self.assertEqual(before,self.sqlstate(f))
        later=self.end(f);self.assertFalse(later['ok'],later);self.assertEqual(later['error']['code'],'RECOVERY_CLOSED')

    def test_new_input_foreign_owner_stale_generation_and_injected_authority_do_not_end(self):
        f=self.fresh();self.assertTrue(f.package_helper.package(f)['ok']);before=self.sqlstate(f)
        for patch in ({'agent_id':'other-fixture'},{'context_generation':0},
                      {'current_input_confirmed':True},{'preserve_uncertain':True}):
            result=self.end(f,{**self.request(f),**patch});self.assertFalse(result['ok'],result)
            self.assertEqual(before,self.sqlstate(f))
        capture_cases.CaptureTests().observe(f)
        result=self.end(f);self.assertFalse(result['ok'],result)
        self.assertEqual(result['error']['code'],'REQUEST_CAPTURE_PENDING')
        self.assertEqual(self.ledger(f)['state'],'open')
        self.assertTrue(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'"))

    def test_unknown_reservations_survive_end_and_later_verified_preparation(self):
        f=self.fresh();f.guard.larger_window_fixture(f)
        def crash(name,core,details):
            if name=='pm65_package_reserved':raise SystemExit('fixture lost delivery')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):f.package_helper.package(f)
        finally:f.core.fault_hook=None
        held=self.ledger(f)['reserved_bytes'];self.assertGreater(held,0)
        self.assertTrue(self.end(f)['ok']);self.assertEqual(self.ledger(f)['reserved_bytes'],held)
        prepared=f.guard.prepare(f);self.assertTrue(prepared['ok'],prepared)
        row=self.ledger(f);self.assertEqual(row['state'],'ended');self.assertEqual(row['reserved_bytes'],held)
        proof=json.loads(row['close_evidence_json']);self.assertTrue(proof['explicit_accounting_end'])
        self.assertEqual(proof['prepared_after_end']['context_id'],prepared['data']['context_id'])
        self.assertFalse(self.state(f)['recovery_due']);self.assertEqual(self.task(f)['baseline_required'],0)

    def test_later_prepare_returns_full_content_and_queues_one_anchor_without_reopening_accounting(self):
        f=self.fresh();f.guard.larger_window_fixture(f)
        first=f.package_helper.package(f);self.assertTrue(first['ok'],first)
        self.assertTrue(self.end(f)['ok']);spent=self.ledger(f)['charged_bytes']
        prepared=f.guard.prepare(f);self.assertTrue(prepared['ok'],prepared)
        self.assertEqual(prepared['data']['recovery_completion']['accounting_state'],'ended_before_preparation')
        objective=prepared['data']['checkpoint']['working_details']['objective'];self.assertIsInstance(objective,str)
        self.assertEqual(self.ledger(f)['charged_bytes'],spent);self.assertEqual(self.ledger(f)['state'],'ended')
        hook=f.lifecycle.ok(f,'PostToolUse','after-ended-preparation',tool_name='memory_prepare_context')
        self.assertEqual(hook['operation_result']['data']['trigger_reason'],'post_recovery_anchor')
        f.lifecycle.ok(f,'PostToolUse','after-ended-preparation',tool_name='memory_prepare_context')
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_checkpoint_requests',plane='continuity')),1)

    def test_new_input_after_post_end_preparation_leaves_its_context_historical(self):
        f=self.fresh();self.assertTrue(self.end(f)['ok']);fired=[]
        def steer(name,core,details):
            if name=='pm65_ended_prepare_ready' and not fired:
                fired.append(True);capture_cases.CaptureTests().observe(f)
        f.core.fault_hook=steer
        try:out=f.guard.prepare(f)
        finally:f.core.fault_hook=None
        self.assertTrue(fired);self.assertFalse(out['ok'],out);self.assertFalse(out['data']['mutation_ready'])
        self.assertTrue(out['durable_committed']);self.assertIn('historical_context_id',out['data'])
        self.assertEqual(self.ledger(f)['state'],'ended');self.assertTrue(self.state(f)['recovery_due'])
        self.assertNotIn('post_recovery_anchor',self.state(f))
        self.assertTrue(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'"))

    def test_crash_after_commit_is_recovered_from_operation_status_without_repeating_end(self):
        f=self.fresh();request=self.request(f)
        def crash(name,core,details):
            if name=='pm65_recovery_end_committed':raise SystemExit('fixture response lost')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):self.end(f,request)
        finally:f.core.fault_hook=None
        before=self.sqlstate(f)
        out=self.invoke_child(f,'operation_status',f.guard.base(f,operation_id=request['operation_id']))
        self.assertTrue(out['ok'],out);self.assertTrue(out['data']['accounting_ended'])
        self.assertEqual(before,self.sqlstate(f));self.assertEqual(self.ledger(f)['state'],'ended')

    def test_hooks_stay_quiet_after_explicit_end_and_cannot_request_a_checkpoint_without_baseline(self):
        f=self.fresh();self.assertTrue(self.end(f)['ok'])
        for event in ('PostToolUse','Stop'):
            hook=f.lifecycle.ok(f,event)
            self.assertIsNone(hook['message']);self.assertFalse(hook.get('continue_turn',False))
            self.assertFalse(hook['operation_result']['data']['checkpoint_due'])
            self.assertEqual(hook['operation_result']['data']['recovery_card']['card_status'],'accounting_ended')
        self.assertEqual(self.ledger(f)['state'],'ended');self.assertEqual(self.task(f)['baseline_required'],1)

    def test_memory_changes_baseline_after_end_also_finishes_without_reopening_accounting(self):
        f=self.fresh();self.assertTrue(self.end(f)['ok'])
        result=f.core.execute('memory_changes',f.guard.base(f,
            active_request_ref=f.saved['data']['active_request_ref'],cursor=None,baseline_if_needed=True))
        self.assertTrue(result['ok'],result);self.assertIn('request_manifest',result['data'])
        self.assertEqual(self.ledger(f)['state'],'ended');self.assertFalse(self.state(f)['recovery_due'])
        self.assertEqual(self.state(f)['post_recovery_anchor']['state'],'pending')

    def test_missing_end_receipt_refuses_before_creating_a_post_end_context(self):
        f=self.fresh();self.assertTrue(self.end(f)['ok']);before=self.query(f,'SELECT context_id FROM pm_contexts')
        helper=episode_cases.EpisodeStoreTests();self.addCleanup(helper.doCleanups)
        with helper.tx(f) as conn:
            row=conn.execute('SELECT watch_key,state_json FROM pm65_watch').fetchone();state=json.loads(row[1])
            state['recovery_accounting_end']['receipt_id']='RCPT-'+str(uuid.uuid4())
            conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?',(json.dumps(state),row[0]))
        out=f.guard.prepare(f);self.assertFalse(out['ok'],out)
        self.assertEqual(before,self.query(f,'SELECT context_id FROM pm_contexts'))
        self.assertTrue(self.state(f)['recovery_due']);self.assertNotIn('post_recovery_anchor',self.state(f))

    def test_failure_before_end_commit_rolls_back_the_ledger_and_receipt_together(self):
        f=self.fresh();self.assertTrue(f.package_helper.package(f)['ok']);before=self.sqlstate(f)
        def crash(name,core,details):
            if name=='pm65_recovery_end_written':raise ValueError('fixture rollback')
        f.core.fault_hook=crash
        try:out=self.end(f)
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok'],out);self.assertFalse(out['continuity_committed'])
        self.assertEqual(before,self.sqlstate(f));self.assertEqual(self.ledger(f)['state'],'open')

    def test_compact_native_tool_has_bounded_receipt_and_cross_chat_guard(self):
        f=self.fresh();server,registered=f.package_helper.server_tools(f,True)
        native=ContextVar('s5-end-request');token=native.set(SimpleNamespace(
            meta={'x-codex-turn-metadata':{'thread_id':'m1-fixture-chat','turn_id':'fixture-turn'}},session=object()))
        self.addCleanup(native.reset,token)
        with mock.patch('mcp.server.lowlevel.server.request_ctx',native):
            out=asyncio.run(registered['memory_recovery_end'](self.request(f),str(f.root)))
            bad=self.request(f);bad['host_session_key']='codex:other-fixture-chat'
            with self.assertRaises(server.AccessDenied):asyncio.run(registered['memory_recovery_end'](bad,str(f.root)))
        self.assertEqual(len(out.content),1);body=out.content[0].text;result=json.loads(body)
        self.assertTrue(result['ok'],result);self.assertLessEqual(len(body.encode()),2048)
        self.assertNotIn('native_confirmation_reason',result['data']);self.assertNotIn('memory_health',result['data'])


if __name__=='__main__':unittest.main()
