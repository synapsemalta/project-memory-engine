# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""First native recovery read after a late meter sample; synthetic host only."""
from datetime import datetime, timezone
import json
import time
import unittest
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_recovery_fit as fit_cases
import test_v650_watch as meter_cases
import memory_v65_recovery_meter as refresh_module


class RecoveryMeterRefreshTests(M1Fixture):
    def fresh(self):
        helper = fit_cases.RecoveryFitTests()
        self.addCleanup(helper.doCleanups)
        original = meter_cases.WatchTests.sample

        def sample(owner, f, used, window=256000):
            if used != 33971:
                return original(owner, f, used, window)
            # Actual observed host ordering, with synthetic identity and stores:
            # the immediate compaction total has zero component counters.
            row = {'type': 'event_msg', 'timestamp': datetime.now(timezone.utc).isoformat(),
                'payload': {'type': 'token_count', 'info': {'last_token_usage': {
                    'input_tokens': 0, 'output_tokens': 0, 'total_tokens': used},
                    'model_context_window': window}}}
            with f.transcript.open('a') as stream:
                stream.write(json.dumps(row) + '\n')

        with mock.patch.object(meter_cases.WatchTests, 'sample', sample):
            f = helper.fresh(256000, window=475000, post_used=33971)
        f.fit = helper
        self.assertIn('PROJECT MEMORY RECOVERY', f.card['message'])
        self.assertEqual(json.loads(f.cards.ledger(f)['allowance_json'])['max_bytes'], 3000)
        f.card_ref = json.loads(next(line[len('Active request: '):]
            for line in f.card['message'].splitlines() if line.startswith('Active request: ')))
        return f

    def prepare(self, f, **kw):
        return f.fit.call(f, 'memory_prepare_context',
            f.fit.prepare_request(f, active_request_ref=f.card_ref), **kw)

    def test_first_native_prepare_observes_late_sample_without_another_hook(self):
        f = self.fresh()
        before = f.cards.ledger(f)
        episodes = self.query(f, 'SELECT * FROM pm65_compaction_episodes', plane='continuity')
        f.meter_writer.sample(f, 45467, window=475000)
        # Deliberately no PostToolUse or lifecycle call after the newer sample.
        with mock.patch.object(refresh_module, 'read_meter', wraps=refresh_module.read_meter) as reader:
            out, size = self.prepare(f)
        self.assertEqual(reader.call_count, 1)
        self.assertTrue(out['ok'], out)
        self.assertTrue(out['data']['required_complete'])
        self.assertTrue(out['data']['current_request_bound'])
        self.assertTrue(out['data']['checkpoint']['details_complete'])
        after = f.cards.ledger(f)
        self.assertEqual(json.loads(after['allowance_json'])['basis'], 'fresh_occupancy')
        self.assertEqual(json.loads(after['allowance_json'])['max_bytes'], 15360)
        self.assertEqual(after['charged_bytes'], before['charged_bytes'] + size + 600)
        self.assertEqual(after['reserved_bytes'], 0)
        self.assertEqual(after['context_generation'], before['context_generation'])
        self.assertEqual(len(self.query(f, 'SELECT * FROM pm65_compaction_episodes', plane='continuity')), len(episodes))
        self.assertEqual(after['state'], 'prepared')

    def test_no_sdk_identity_cannot_use_the_saved_transcript_locator(self):
        f = self.fresh()
        f.meter_writer.sample(f, 45467, window=475000)
        before = self.query(f, 'SELECT context_id FROM pm_contexts')
        with mock.patch.object(f.core, 'native_request_identity', None, create=True), \
                mock.patch.object(refresh_module, 'read_meter', side_effect=AssertionError('No SDK identity')):
            out = f.core.execute('prepare_context', f.fit.prepare_request(f, active_request_ref=f.card_ref))
        self.assertFalse(out['ok'])
        self.assertEqual(self.query(f, 'SELECT context_id FROM pm_contexts'), before)

    def test_new_compaction_cannot_reuse_the_old_episode_or_reset_itself(self):
        f = self.fresh()
        before = self.query(f, 'SELECT context_id FROM pm_contexts')
        episodes = self.query(f, 'SELECT * FROM pm65_compaction_episodes', plane='continuity')
        f.lifecycle.marker(f)
        f.meter_writer.sample(f, 45467, window=475000)
        with mock.patch.object(refresh_module, 'read_meter', wraps=refresh_module.read_meter) as reader:
            out, _ = self.prepare(f)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'], 'EPISODE_RESET_PENDING')
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(self.query(f, 'SELECT context_id FROM pm_contexts'), before)
        self.assertEqual(self.query(f, 'SELECT * FROM pm65_compaction_episodes', plane='continuity'), episodes)

    def test_stale_new_sample_retains_capacity_but_never_claims_fresh_occupancy(self):
        f = self.fresh()
        f.meter_writer.sample(f, 45467, window=475000)
        with mock.patch('time.time', return_value=time.time() + 31):
            self.prepare(f)
        allowance = json.loads(f.cards.ledger(f)['allowance_json'])
        self.assertEqual(allowance['basis'], 'occupancy_unknown')
        self.assertEqual(allowance['capacity_tokens'], 256000)
        self.assertIsNone(allowance['occupancy_tokens'])
        self.assertEqual(allowance['max_bytes'], 7680)

    def test_replaced_transcript_cannot_rebind_the_current_episode(self):
        f = self.fresh()
        with (f.memory/'config.yaml').open('a') as stream:
            stream.write('  recovery_unknown_capacity_tokens: 1000000\n')
        before = self.query(f, 'SELECT context_id FROM pm_contexts')
        replacement = f.transcript.with_suffix('.replacement')
        replacement.write_bytes(f.transcript.read_bytes())
        replacement.replace(f.transcript)
        f.meter_writer.sample(f, 45467, window=475000)
        out, _ = self.prepare(f)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'], 'RECOVERY_REQUIRED')
        self.assertEqual(self.query(f, 'SELECT context_id FROM pm_contexts'), before)
        self.assertNotEqual(json.loads(f.cards.ledger(f)['allowance_json'])['basis'], 'fresh_occupancy')

    def test_new_marker_refuses_even_with_an_unread_oversized_tail(self):
        f = self.fresh()
        before = self.query(f, 'SELECT context_id FROM pm_contexts')
        f.lifecycle.marker(f)
        with f.transcript.open('a') as stream:
            stream.write(json.dumps({'type': 'response_item', 'payload': {'padding': 'x' * 1100000}}) + '\n')
        out, _ = self.prepare(f)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'], 'EPISODE_RESET_PENDING')
        self.assertEqual(self.query(f, 'SELECT context_id FROM pm_contexts'), before)

    def test_restart_cannot_reuse_a_sample_after_an_older_compaction_marker(self):
        f = self.fresh()
        f.meter_writer.sample(f, 45467, window=475000)
        f.lifecycle.ok(f, 'PostToolUse')
        restarted = f.lifecycle.ok(f, 'SessionStart', source='startup')
        f.generation = restarted['operation_result']['data']['context_generation']
        f.card_ref = json.loads(next(line[len('Active request: '):]
            for line in restarted['message'].splitlines() if line.startswith('Active request: ')))
        # No usage sample follows the restart. The existing marker is older.
        self.prepare(f)
        row = self.query(f, 'SELECT allowance_json FROM pm65_recovery_ledger WHERE context_generation=?',
            (f.generation,), plane='continuity')[0]
        observed = json.loads(row['allowance_json'])
        self.assertEqual(observed['basis'], 'occupancy_unknown')
        self.assertIsNone(observed['occupancy_tokens'])

    def test_unexplained_window_change_never_expands_the_allowance(self):
        f = self.fresh()
        f.meter_writer.sample(f, 45467, window=1000000)
        out, _ = self.prepare(f)
        # 7.5.0: the allowance still never expands; the complete baseline uses the must-have floor instead.
        self.assertTrue(out['ok'], out)
        self.assertTrue(out['data']['recovery_budget']['must_have_floor']['used'])
        self.assertEqual(json.loads(f.cards.ledger(f)['allowance_json'])['max_bytes'], 3000)

    def test_changed_transcript_chat_requires_new_correlation_even_with_room(self):
        f = self.fresh()
        with (f.memory/'config.yaml').open('a') as stream:
            stream.write('  recovery_unknown_capacity_tokens: 1000000\n')
        before = self.query(f, 'SELECT context_id FROM pm_contexts')
        f.transcript.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': 'different-chat'}}) + '\n')
        f.meter_writer.sample(f, 45467, window=475000)
        out, _ = self.prepare(f)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'], 'RECOVERY_REQUIRED')
        self.assertEqual(self.query(f, 'SELECT context_id FROM pm_contexts'), before)

    def test_source_locator_is_not_returned_in_watch_or_recovery_content(self):
        f = self.fresh()
        state = json.loads(self.query(f, 'SELECT state_json FROM pm65_watch', plane='continuity')[0]['state_json'])
        self.assertEqual(state['recovery_meter_source']['path'], str(f.transcript))
        f.meter_writer.sample(f, 45467, window=475000)
        out, _ = self.prepare(f)
        self.assertTrue(out['ok'], out)
        request = f.fit.prepare_request(f)
        for key in ('active_request_ref', 'input_mode', 'response_format', 'max_records', 'query', 'intent'):
            request.pop(key, None)
        watch, _ = f.fit.call(f, 'memory_watch_status', request)
        self.assertTrue(watch['ok'], watch)
        self.assertNotIn('recovery_meter_source', watch['data']['state'])
        self.assertNotIn(str(f.transcript), json.dumps(out))


if __name__ == '__main__':
    unittest.main()
