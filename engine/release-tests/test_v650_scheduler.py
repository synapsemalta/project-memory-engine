# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Pure scheduler boundary tests; fixtures are not native host evidence."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] /
                       'codex-skills-folder/project-memory/scripts'))
from memory_v65_scheduler import advance, policy
from memory_v65_capacity import resolve_capacity


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.state, self.request, self.seq, self.now = {}, None, 0, 1000
        self.capacity = resolve_capacity(256000)
        self.settings = {'fallback_verified': True}
        self.sample = None

    def step(self, used=None, *, name='PostToolUse', tool='Bash', size=0,
             elapsed=1000, fresh=True, missing=False, quality='qualified',
             can=True, turn='turn-a', active=False, generation=0, input_revision=1,
             verified=None, pending_episode=False, obsolete=False, anchor=False):
        self.now += elapsed
        if used is not None:
            self.seq += 1
            self.sample = {'used_tokens': used, 'window_tokens': 256000,
                           'sequence': self.seq, 'timestamp_ms': self.now}
        meter = {'available': not missing and self.sample is not None,
                 'sample': self.sample, 'fresh': fresh,
                 'reason': 'missing' if missing else None}
        event = {'event': name, 'turn_id': turn, 'tool_name': tool,
                 'tool_response_bytes': size, 'stop_hook_active': active}
        out = advance(self.state, self.request, event, meter, self.capacity,
                      now_ms=self.now, generation=generation, can_checkpoint=can,
                      input_revision=input_revision, meter_quality=quality,
                      verified=verified, episode_pending=pending_episode,
                      request_obsolete=obsolete, recovery_anchor=anchor,
                      settings=self.settings)
        self.state = out['state']
        if out['transition'] in ('verified', 'overtaken'):
            self.request = None
        elif out['transition'] and self.request:
            self.request['state'] = out['transition']
        if out['action'] == 'request':
            self.request = {'request_id': 'request-' + str(self.now), 'state': 'delivered',
                            'updated_ms': self.now, 'operation_id': 'stable-operation'}
            self.state['delivery']['request_id'] = self.request['request_id']
        return out

    def due(self):
        self.step(10000)
        result = self.step(70000)
        self.assertEqual(result['action'], 'request')
        return copy.deepcopy(self.request)

    def test_T1_three_interval_jump_coalesces_and_save_rebases(self):
        self.step(10000)
        result = self.step(170000)
        self.assertEqual(result['action'], 'request')
        self.assertEqual((self.state['band_from'], self.state['band_to']), (0, 3))
        self.assertIsNone(self.step(175000)['action'])
        self.step(180000, tool='memory_checkpoint_task',
                  verified={'checkpoint_id': 'cp-one','checkpoint_request_id':self.request['request_id']})
        self.assertIsNone(self.request)
        # Same-sample and first-new-sample save overhead cannot request again.
        self.assertIsNone(self.step(tool='memory_watch_status')['action'])
        self.assertIsNone(self.step(185000)['action'])
        # 6.6.8: the sample that arrived with the save itself is the new baseline, so the
        # later 5,000 tokens count as new work (no longer dropped from the next count).
        self.assertEqual(self.state['u_ref'], 180000)

    def test_T2_retry_requires_both_bounds_and_never_changes_effect(self):
        original = self.due()
        for _ in range(3):
            self.assertIsNone(self.step()['action'])
        self.assertEqual(self.step(elapsed=120000)['action'], 'redeliver')
        self.assertEqual(self.request['request_id'], original['request_id'])
        self.assertEqual(self.request['operation_id'], original['operation_id'])
        self.assertIsNone(self.step(elapsed=120000)['action'])
        self.assertIsNone(self.step()['action'])
        third = self.step()
        self.assertEqual(third['action'], 'redeliver')
        self.assertEqual(third['transition'], 'overdue')
        for _ in range(10):
            self.assertIsNone(self.step(elapsed=120000)['action'])
        self.assertEqual(self.state['delivery']['attempts'], 3)

    def test_T5_stale_meter_byte_bound_triggers_early(self):
        self.step(10000)
        self.step(size=18000)
        self.step(size=18000)
        result = self.step(size=18000)
        self.assertEqual(result['action'], 'request')
        self.assertEqual(result['trigger_reason'], 'stale_meter_byte_upper_bound')
        self.assertEqual(self.state['observed_growth_tokens'], 0)
        self.assertEqual(self.state['growth_upper_bound_tokens'], 54000)

    def test_T6_no_meter_uses_verified_labelled_floor(self):
        for _ in range(4):
            self.assertIsNone(self.step(missing=True)['action'])
        result = self.step(missing=True)
        self.assertEqual(result['action'], 'request')
        self.assertEqual(result['trigger_reason'], 'meter_unavailable_toolgap')
        self.assertIsNone(self.state['observed_growth_tokens'])

    def test_unknown_fallback_is_not_silently_qualified(self):
        self.settings['fallback_verified'] = False
        for _ in range(8):
            result = self.step(missing=True)
        self.assertIsNone(result['action'])
        self.assertFalse(self.state['fallback_verified'])

    def test_verified_fallback_repeats_without_a_numeric_sample_and_keeps_cooldown(self):
        for cycle in range(3):
            for _ in range(5):out=self.step(missing=True,elapsed=15000)
            self.assertEqual(out['action'],'request')
            self.step(missing=True,tool='memory_checkpoint_task',verified={
                'checkpoint_id':'cp-'+str(cycle),'checkpoint_request_id':self.request['request_id']})
            self.assertEqual(self.state['tool_gap'],0)
            self.assertIsNone(self.step(missing=True,tool='memory_watch_status')['action'])
            self.assertIsNone(self.request)
        for _ in range(5):out=self.step(missing=True,elapsed=1000)
        self.assertIsNone(out['action'])
        self.assertEqual(self.step(missing=True,elapsed=60000)['action'],'request')

    def test_pending_numeric_baseline_uses_verified_fallback_until_fresh_sample_returns(self):
        original=self.due()
        self.step(tool='memory_checkpoint_task',verified={
            'checkpoint_id':'cp-one','checkpoint_request_id':original['request_id']})
        for _ in range(5):out=self.step(elapsed=15000)
        self.assertEqual(out['action'],'request')
        self.assertEqual(out['trigger_reason'],'meter_baseline_pending_toolgap')
        self.assertIn('awaiting_baseline_after_sequence',self.state)
        self.step(80000,tool='memory_watch_status')
        self.assertNotIn('awaiting_baseline_after_sequence',self.state)
        self.assertEqual(self.state['u_ref'],80000)

    def test_pending_baseline_never_qualifies_fallback_without_evidence(self):
        original=self.due()
        self.step(missing=True,tool='memory_checkpoint_task',verified={
            'checkpoint_id':'cp-one','checkpoint_request_id':original['request_id']})
        self.settings['fallback_verified']=False
        for _ in range(12):out=self.step(missing=True,elapsed=60000)
        self.assertIsNone(out['action']);self.assertIsNone(self.request)

    def test_T7_capacity_drop_requests_once_preserving_baseline(self):
        self.step(100000)
        self.capacity = resolve_capacity(256000, user_cap=80000)
        result = self.step(101000)
        self.assertEqual(result['action'], 'request')
        self.assertEqual(result['trigger_reason'], 'capacity_drop')
        self.assertEqual(self.state['u_ref'], 100000)
        self.assertIsNone(self.step(102000)['action'])

    def test_T8_new_model_capacity_recomputes_interval(self):
        self.step(10000)
        self.capacity = resolve_capacity(1000000)
        self.assertIsNone(self.step(150000)['action'])
        self.assertEqual(self.state['interval_tokens'], 200000)
        self.capacity = resolve_capacity(256000)
        self.assertEqual(self.step(151000)['action'], 'request')

    def test_T9_memory_calls_do_not_create_requests_or_toolgap(self):
        self.step(10000)
        for _ in range(10):
            self.assertIsNone(self.step(100000, tool='mcp__project_memory__memory_search_saved', size=90000)['action'])
        self.assertEqual(self.state['tool_gap'], 1)
        self.assertEqual(self.state['unmetered_bytes'], 0)

    def test_T10_active_Stop_never_continues(self):
        self.due()
        result = self.step(name='Stop', active=True)
        self.assertFalse(result['continue_turn'])
        self.assertIsNone(result['action'])

    def test_T11_once_per_turn_then_visible_overdue(self):
        self.due()
        result = self.step(name='Stop')
        self.assertTrue(result['continue_turn'])
        self.assertEqual(result['action'], 'redeliver')
        result = self.step(name='Stop')
        self.assertFalse(result['continue_turn'])
        self.assertEqual(self.request['state'], 'overdue')

    def test_T12_interrupt_blocks_Stop(self):
        self.due()
        self.step(name='Interrupt')
        self.assertFalse(self.step(name='Stop')['continue_turn'])

    def test_T12_pending_input_or_paused_request_blocks_Stop(self):
        self.due()
        self.assertFalse(self.step(name='Stop', can=False)['continue_turn'])
        # 6.6.8: input that changed during the turn (a steer, or a capture after the
        # agent's first tool call) no longer switches the one continuation off; the
        # request text tells the agent to capture any pending input first.
        self.assertTrue(self.step(name='Stop', input_revision=2)['continue_turn'])

    def test_missing_or_late_turn_identity_cannot_continue(self):
        self.due()
        self.assertFalse(self.step(name='Stop', turn=None)['continue_turn'])
        self.assertFalse(self.step(name='Stop', turn='old-turn')['continue_turn'])

    def test_episode_pauses_retry_and_Stop_without_spending_attempt(self):
        self.due()
        for _ in range(5):
            result = self.step(elapsed=120000, pending_episode=True)
            self.assertIsNone(result['action'])
        self.assertFalse(self.step(name='Stop', pending_episode=True)['continue_turn'])
        self.assertEqual(self.state['delivery']['attempts'], 1)

    def test_Stop_uses_same_delivery_budget_no_fourth_prompt(self):
        self.due()
        for _ in range(6):
            self.step(elapsed=120000)
        self.assertEqual(self.state['delivery']['attempts'], 3)
        self.assertFalse(self.step(name='Stop')['continue_turn'])

    def test_U16_provisional_underreport_keeps_floor_active(self):
        self.step(10000, quality='unverified')
        for _ in range(3):
            self.assertIsNone(self.step(10000, quality='unverified')['action'])
        result = self.step(10000, quality='unverified')
        self.assertEqual(result['action'], 'request')
        self.assertEqual(result['trigger_reason'], 'provisional_meter_toolgap')

    def test_saved_request_waits_for_readback_not_another_effect(self):
        self.due()
        self.request['state'] = 'saved'
        for _ in range(5):
            self.assertIsNone(self.step(elapsed=120000)['action'])
        self.assertFalse(self.step(name='Stop')['continue_turn'])

    def test_pending_capture_does_not_consume_retry_attempts(self):
        self.due()
        for _ in range(5):
            self.assertIsNone(self.step(can=False, elapsed=120000)['action'])
        self.assertEqual(self.state['delivery']['attempts'], 1)

    def test_generation_change_discards_old_baseline(self):
        self.due()
        result = self.step(10000, generation=1, obsolete=True)
        self.assertEqual(result['transition'], 'overtaken')
        self.assertIsNone(result['action'])
        self.assertEqual(self.state['u_ref'], 10000)

    def test_verified_manual_save_rebases_even_without_request(self):
        self.step(10000)
        self.step(20000, tool='memory_checkpoint_task', verified={'checkpoint_id': 'manual'})
        # Inside the cooldown no request, but (6.6.8) the 70,000 tokens after the save count.
        self.assertIsNone(self.step(90000)['action'])
        self.assertEqual(self.state['u_ref'], 20000)
        out = self.step(91000, elapsed=60000)
        self.assertEqual(out['action'], 'request')
        self.assertEqual(out['trigger_reason'], 'numeric_growth')

    def test_save_without_a_new_sample_waits_for_the_next_one(self):
        self.step(10000)
        self.step(tool='memory_checkpoint_task', verified={'checkpoint_id': 'manual'})
        self.assertIn('awaiting_baseline_after_sequence', self.state)
        self.step(12000)
        self.assertNotIn('awaiting_baseline_after_sequence', self.state)
        self.assertEqual(self.state['u_ref'], 12000)

    def test_manual_save_rebases_but_does_not_fulfil_an_unlinked_request(self):
        original=self.due()
        result=self.step(71000,tool='memory_checkpoint_task',verified={'checkpoint_id':'manual','checkpoint_request_id':None})
        self.assertIsNone(result['transition'])
        self.assertEqual(self.request,original)
        self.assertIsNone(self.step(72000)['action'])
        self.assertEqual(self.state['u_ref'],71000)

    def test_ordinary_save_releases_an_exhausted_request(self):
        # 6.6.8: an overdue request no longer blocks every later automatic request.
        original=self.due()
        for _ in range(2):
            self.step();self.step()
            self.assertEqual(self.step(elapsed=130000)['action'],'redeliver')
        self.assertEqual(self.request['state'],'overdue')
        self.assertIsNone(self.step(elapsed=130000)['action'])   # exhausted: nothing more is asked
        result=self.step(75000,tool='memory_checkpoint_task',verified={'checkpoint_id':'manual','checkpoint_request_id':None})
        self.assertEqual(result['transition'],'overtaken')
        self.assertIsNone(self.request)
        out=self.step(140000,elapsed=60000)
        self.assertEqual(out['action'],'request')

    def test_U16_after_save_underreported_growth_cannot_hold_off_verified_floor(self):
        self.step(10000)
        self.step(10010,tool='memory_checkpoint_task',verified={'checkpoint_id':'manual'})
        self.step(10020,quality='unverified',elapsed=60000)
        for _ in range(4):out=self.step(10020,quality='unverified')
        self.assertEqual(out['action'],'request')
        self.assertEqual(out['trigger_reason'],'provisional_meter_toolgap')

    def test_meter_marked_unavailable_cannot_trigger_numeric_growth(self):
        self.step(10000,quality='unavailable')
        out=self.step(190000,quality='unavailable')
        self.assertIsNone(out['action'])
        for _ in range(3):out=self.step(190000,quality='unavailable')
        self.assertEqual(out['action'],'request')
        self.assertEqual(out['trigger_reason'],'meter_unavailable_toolgap')

    def test_large_output_near_half_interval_requests_early(self):
        self.step(10000)
        result = self.step(36000, size=20000)
        self.assertEqual(result['action'], 'request')
        self.assertEqual(result['trigger_reason'], 'large_output')

    def test_cooldown_requires_elapsed_time_and_growth(self):
        self.step(10000)
        self.step(15000, verified={'checkpoint_id': 'cp'})
        self.step(20000)
        self.assertIsNone(self.step(80000)['action'])
        self.assertEqual(self.step(80000, elapsed=60000)['action'], 'request')

    def test_policy_bounds_do_not_accept_boolean_numbers(self):
        for change in ({'max_deliveries': 4}, {'retry_events': True}, {'stop_enabled': 1},
                       {'unknown': 1}, {'toolgap_limit': 0}):
            with self.assertRaises(ValueError):
                policy(change)


if __name__ == '__main__':
    unittest.main()

