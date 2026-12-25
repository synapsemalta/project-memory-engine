# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Recovery completion/anchor integration in disposable stores, never native proof."""
import json
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_recovery_guard as guard_cases
import test_v620_m2_capture as capture_cases


class RecoveryFinishTests(M1Fixture):
    def fresh(self):
        helper=guard_cases.RecoveryReadGuardTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh();helper.larger_window_fixture(f);f.guard_helper=helper
        return f

    def prepare(self,f):return f.guard_helper.prepare(f)
    def ledger(self,f):return f.guard_helper.ledger(f)
    def watch(self,f):return json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])

    def test_complete_baseline_closes_exact_episode_and_next_memory_hook_requests_one_anchor(self):
        f=self.fresh();result=self.prepare(f);self.assertTrue(result['ok'],result)
        ledger=self.ledger(f);self.assertEqual(ledger['state'],'prepared')
        self.assertEqual(ledger['charged_bytes'],len(f.module.canonical(result).encode())+600)
        state=self.watch(f);self.assertFalse(state['recovery_due']);self.assertFalse(state['episode_cursor']['recovery_due'])
        self.assertEqual(state['episode_cursor']['latest_episode']['state'],'recovered')
        anchor=state['post_recovery_anchor'];self.assertEqual(anchor['state'],'pending')
        self.assertEqual(anchor['context_id'],result['data']['context_id'])
        out=f.lifecycle.ok(f,'PostToolUse','prepared-result',tool_name='memory_prepare_context')
        self.assertEqual(out['operation_result']['data']['trigger_reason'],'post_recovery_anchor')
        self.assertTrue(out['operation_result']['data']['checkpoint_due'])
        request=out['operation_result']['data']['request_created'];self.assertIsNotNone(request)
        self.assertEqual(self.watch(f)['post_recovery_anchor']['request_id'],request['request_id'])
        self.assertIsNone(f.lifecycle.ok(f,'PostToolUse','prepared-result',tool_name='memory_prepare_context')['message'])
        self.assertIsNone(f.lifecycle.ok(f,'PostToolUse','another-memory-result',tool_name='memory_search_saved')['message'])
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_checkpoint_requests',plane='continuity')),1)

    def test_anchor_save_and_readback_complete_without_requesting_a_second_anchor(self):
        f=self.fresh();self.assertTrue(self.prepare(f)['ok'])
        out=f.lifecycle.ok(f,'PostToolUse','prepared');request=out['operation_result']['data']['request_created']
        self.assertIsNotNone(request)
        f.identity['context_generation']=f.generation
        checkpoint=f.m1_helper.checkpoint_request(f)
        checkpoint.update(operation_id=request['operation_id'],checkpoint_request_id=request['request_id'])
        saved=f.core.execute('checkpoint_task',checkpoint);self.assertTrue(saved['ok'],saved)
        out=f.lifecycle.ok(f,'PostToolUse','saved',tool_name='memory_checkpoint_task')
        self.assertEqual(self.watch(f)['post_recovery_anchor']['state'],'verified')
        self.assertIsNone(out['message'])
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_checkpoint_requests',plane='continuity')),1)

    def test_new_input_between_preparation_and_accounting_does_not_close_recovery(self):
        f=self.fresh();helper=capture_cases.CaptureTests();self.addCleanup(helper.doCleanups);injected=[]
        def new_input(name,core,details):
            if name=='pm65_read_response_reserved' and not injected:
                injected.append(True)
                req=helper.notice(f,observation={'task_run_id':f.identity['task_run_id']})
                out=self.invoke_child(f,'request_notice',req);self.assertTrue(out['ok'],out)
        f.core.fault_hook=new_input
        try:result=self.prepare(f)
        finally:f.core.fault_hook=None
        self.assertFalse(result['ok'],result);self.assertEqual(result['error']['details']['cause'],'STALE_REQUEST')
        self.assertTrue(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'"))
        self.assertEqual(self.ledger(f)['state'],'open');self.assertTrue(self.watch(f)['recovery_due'])
        self.assertNotIn('post_recovery_anchor',self.watch(f));self.assertFalse(result['data']['mutation_ready'])

    def test_failure_inside_close_rolls_back_response_accounting_and_anchor_together(self):
        f=self.fresh()
        with mock.patch('memory_v65_recovery_finish.close',side_effect=ValueError('fixture closure write failure')):
            result=self.prepare(f)
        self.assertFalse(result['ok'],result);self.assertEqual(self.ledger(f)['state'],'open')
        self.assertEqual(self.ledger(f)['charged_bytes'],len(f.module.canonical(result).encode())+600)
        self.assertGreater(self.ledger(f)['reserved_bytes'],0)
        rows=self.query(f,'SELECT state,payload_sha256 FROM pm65_recovery_deliveries',plane='continuity')
        self.assertEqual(sum(row['state']=='accounted' for row in rows),1)
        self.assertEqual(next(row['payload_sha256'] for row in rows if row['state']=='accounted'),
                         f.module.digest(result))
        self.assertNotIn('post_recovery_anchor',self.watch(f))

    def test_successful_retry_can_close_while_preserving_older_uncertain_reservation(self):
        f=self.fresh()
        def interrupted(name,core,details):
            if name=='pm65_read_response_reserved':raise SystemExit('fixture interrupted delivery')
        f.core.fault_hook=interrupted
        try:
            with self.assertRaises(SystemExit):self.prepare(f)
        finally:f.core.fault_hook=None
        held=self.ledger(f)['reserved_bytes'];self.assertGreater(held,0)
        result=self.prepare(f);self.assertTrue(result['ok'],result)
        ledger=self.ledger(f);self.assertEqual(ledger['state'],'prepared');self.assertEqual(ledger['reserved_bytes'],held)
        self.assertEqual(json.loads(ledger['close_evidence_json'])['uncertain_reserved_bytes_preserved'],held)
        self.assertEqual(ledger['charged_bytes'],len(f.module.canonical(result).encode())+600)

    def test_crash_after_atomic_close_keeps_one_pending_anchor_on_restart(self):
        f=self.fresh()
        def interrupted(name,core,details):
            if name=='pm65_read_response_accounted':raise SystemExit('fixture lost reply after committed closure')
        f.core.fault_hook=interrupted
        try:
            with self.assertRaises(SystemExit):self.prepare(f)
        finally:f.core.fault_hook=None
        self.assertEqual(self.ledger(f)['state'],'prepared');self.assertEqual(self.watch(f)['post_recovery_anchor']['state'],'pending')
        one=f.lifecycle.ok(f,'PostToolUse','after-restart');self.assertTrue(one['operation_result']['data']['checkpoint_due'])
        self.assertIsNone(f.lifecycle.ok(f,'PostToolUse','after-restart')['message'])
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_checkpoint_requests',plane='continuity')),1)

    def test_aborted_second_compaction_does_not_hide_current_recovery_or_skip_its_budget(self):
        f=self.fresh();f.meter_writer.sample(f,11000,window=475000)
        card=f.lifecycle.ok(f,'PostToolUse','work-before-next-attempt')
        f.lifecycle.ok(f,'PreCompact','second-pre')
        f.meter_writer.sample(f,12000,window=475000);f.lifecycle.ok(f,'PostToolUse','continued-work')
        self.assertEqual(self.watch(f)['episode_cursor']['latest_episode']['state'],'not_completed')
        package=f.package_helper.package(f);self.assertTrue(package['ok'],package)
        self.assertEqual(package['data']['recovery_budget']['basis'],'fresh_occupancy')
        result=self.prepare(f);self.assertTrue(result['ok'],result)
        self.assertFalse(self.watch(f)['recovery_due']);self.assertEqual(self.ledger(f)['state'],'prepared')
        self.assertEqual(self.ledger(f)['charged_bytes'],len(card['message'].encode())+200+
                         sum(len(f.module.canonical(x).encode())+600 for x in (package,result)))

    def test_another_compaction_before_closure_invalidates_the_earlier_prepared_context(self):
        f=self.fresh();injected=[]
        def compact(name,core,details):
            if name=='pm65_read_response_reserved' and not injected:
                injected.append(True);f.meter_writer.sample(f,100000)
                f.lifecycle.ok(f,'PreCompact','overlapping-pre');f.lifecycle.marker(f)
                f.meter_writer.sample(f,10000);f.lifecycle.ok(f,'PostCompact','overlapping-post')
        f.core.fault_hook=compact
        try:result=self.prepare(f)
        finally:f.core.fault_hook=None
        self.assertFalse(result['ok'],result)
        self.assertEqual(result['error']['details']['cause'],'REBASE_REQUIRED')
        self.assertEqual(f.lifecycle.generation(f),2)
        self.assertTrue(self.watch(f)['recovery_due']);self.assertNotIn('post_recovery_anchor',self.watch(f))

    def test_memory_changes_full_baseline_also_closes_instead_of_bypassing_recovery(self):
        f=self.fresh()
        request=f.guard_helper.base(f,active_request_ref=f.saved['data']['active_request_ref'],
                                    cursor=None,baseline_if_needed=True)
        result=f.core.execute('memory_changes',request);self.assertTrue(result['ok'],result)
        self.assertEqual(self.ledger(f)['state'],'prepared');self.assertIn('request_manifest',result['data'])


if __name__=='__main__':unittest.main()
