# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: the recovery card follows its setting, ending a recovery always names the next step, and smaller fixes.

- continuity recovery_card_max_bytes allows 512 to 9,000 bytes, but the engine kept every card at 2,000. The card now
  follows the setting up to 9,000; it still comes out of the same recovery allowance, the first prepare after it
  still fits (with a fresh reading of the chat's size, and under the must-have floor without one), and Claude Code,
  Codex and OpenClaw print it whole.
- recovery_end refused STALE_REQUEST, naming no next step, when the request was already complete, so a save after a
  compaction waited for the person's next message. The end now closes an episode whose selected request is not
  active (complete or paused) or a task with no selected request, says what comes next, and a refused end names the
  exact reference to send.
- A task lease call with the wrong task_id names the right one.
- Search by meaning asks for a 2,048-token context, which is not part of a vector's fingerprint.
Disposable stores and labelled synthetic host input only; never a native desktop pass.
"""
import copy
import json
import sys
import time
import unittest
import uuid
from unittest import mock

from test_v620_m1 import M1Fixture, SCRIPTS
import test_v620_m2_capture as capture_cases
import test_v650_lease as lease_cases
import test_v650_lifecycle as lifecycle_cases
import test_v650_recovery_card as card_cases
import test_v650_recovery_end as end_cases
import test_v650_recovery_fit as fit_cases

sys.path.insert(0, str(SCRIPTS))
import memory_db  # noqa: E402
import memory_v65_adapter_claude_code as claude_output  # noqa: E402
import memory_v65_recovery_budget as budget  # noqa: E402
import memory_v65_recovery_end as end_module  # noqa: E402
from memory_v65_config import SPECS  # noqa: E402

# About 7,200 characters: a card of about 8,300 bytes, near the 9,000-byte top.
LONG_ACTION = ('Rebuild the harbour ledger from the signed copies, line by line, and compare every total. ' * 80).strip()
EVENT = {'hook_event_name': 'SessionStart'}


def configure(f, size):
    with (f.memory / 'config.yaml').open('a') as stream:
        stream.write('  recovery_card_max_bytes: ' + str(size) + '\n')


class CardLimitTests(unittest.TestCase):
    def test_the_setting_the_cap_and_the_hosts_agree(self):
        default, kind, low, high = SPECS['recovery_card_max_bytes']
        self.assertEqual((default, kind, low, high), (2000, 'int', 512, 9000))
        self.assertEqual(budget.MAX_CARD_BYTES, high)
        self.assertEqual(claude_output.CARD_MAX_BYTES, high)
        hook = (SCRIPTS / 'continuity_hook.py').read_text(encoding='utf-8')
        self.assertIn('OPENCLAW_MAX_BYTES = 9000', hook)

    def test_512_2000_and_9000_bytes_with_room_for_them(self):
        for size in (512, 2000, 9000):
            with self.subTest(size=size):
                room = budget.allowance(475000, 10000, occupancy_fresh=True, meter_available=True,
                                        policy={'recovery_card_max_bytes': size})
                self.assertEqual(budget.card_limit(room), size)
                self.assertEqual(budget.payload_limit(room, kind='card'), size)
                self.assertEqual(budget.charge(room, 0, 'c' * size, kind='card'), size + 200)
                with self.assertRaises(budget.RecoveryBudgetExceeded) as refused:
                    budget.charge(room, 0, 'c' * (size + 1), kind='card')
                self.assertEqual(refused.exception.reason, 'card_limit')

    def test_the_allowance_still_bounds_the_card(self):
        unknown = budget.allowance(policy={'recovery_card_max_bytes': 9000})       # no reading, no known window
        self.assertEqual(unknown.max_bytes, 3000)
        self.assertEqual(budget.payload_limit(unknown, kind='card'), 2800)
        small = budget.allowance(128000, 10000, occupancy_fresh=True, meter_available=True,
                                 policy={'recovery_card_max_bytes': 9000})
        self.assertEqual(small.max_bytes, 7680)
        self.assertEqual(budget.payload_limit(small, kind='card'), 7480)
        spent = budget.charge(small, 0, 'c' * 7480, kind='card')
        self.assertEqual(budget.remaining(small, spent), 0, 'a card never takes more than the allowance holds')

    def test_the_must_have_floor_keeps_room_for_the_first_prepare_after_a_9000_byte_card(self):
        sys.path.insert(0, str(SCRIPTS))
        import memory_v75_watch_limits as limits
        floor = limits.LIMITS['must_have_floor_bytes'][0]
        card = budget.MAX_CARD_BYTES + budget.CARD_OVERHEAD_BYTES
        self.assertEqual(floor - card - budget.TOOL_OVERHEAD_BYTES, 22968)


class CardSizeTests(M1Fixture):
    def card_at(self, size):
        h = card_cases.RecoveryCardTests()
        self.addCleanup(h.doCleanups)
        f = h.fresh(next_action=LONG_ACTION)
        configure(f, size)
        return h, f, h.card(f)

    def test_512_bytes_hold_no_card_and_charge_nothing(self):
        h, f, out = self.card_at(512)
        self.assertIsNone(out['message'])
        self.assertEqual(h.ledger(f)['charged_bytes'], 0)

    def test_2000_bytes_say_the_next_action_continues_in_the_read(self):
        h, f, out = self.card_at(2000)
        message = out['message']
        self.assertIn('CARD INCOMPLETE', message)
        self.assertLessEqual(len(message.encode()), 2000)
        self.assertNotIn(LONG_ACTION[:60], message)
        self.assertEqual(h.ledger(f)['charged_bytes'], len(message.encode()) + 200)

    def test_9000_bytes_hold_the_whole_next_action_and_every_host_prints_it_whole(self):
        h, f, out = self.card_at(9000)
        message = out['message']
        size = len(message.encode())
        self.assertIn(LONG_ACTION, message)
        self.assertGreater(size, 2000)
        self.assertLessEqual(size, 9000)
        card = out['operation_result']['data']['recovery_card']
        self.assertTrue(card['card_complete'])
        self.assertEqual(card['card_payload_bytes'], size)
        self.assertEqual(h.ledger(f)['charged_bytes'], size + 200)
        printed = claude_output.format_result(out, EVENT)
        self.assertEqual(printed['hookSpecificOutput']['additionalContext'], message)
        # Any other message of that length keeps the 2,000-byte ceiling.
        for other in ({'message': message}, {**out, 'operation_result': {'data': {'recovery_card': {
                **card, 'card_payload_bytes': size - 1}}}}):
            text = claude_output.format_result(other, EVENT)['hookSpecificOutput']['additionalContext']
            self.assertIn('UNAVAILABLE', text)
        hook = f.module.load_module('pm780_card_output_fixture', 'continuity_hook.py')
        helper = str(SCRIPTS / 'memory_db.py')
        claude = hook._format_handled('SessionStart', dict(EVENT), 'claude-code', helper, {**out, 'v65_host': 'claude-code'})
        self.assertEqual(claude['hookSpecificOutput']['additionalContext'], message)
        codex = hook._format_handled('SessionStart', dict(EVENT), 'codex', helper, out)
        self.assertEqual(codex['hookSpecificOutput']['additionalContext'], message)
        self.assertEqual(hook._openclaw_answer('SessionStart', out), {'openclaw': {'format': 1, 'context': message}})

    def fit(self, *, stale=False):
        """A recovery whose card was made at 9,000 bytes, then one compact prepare through the native tool. stale: the
        card and the prepare come a minute after the last reading of the chat's size, so there is no fresh reading
        (as test_v650_recovery_direct builds it) and the first prepare may use the must-have floor."""
        helper = fit_cases.RecoveryFitTests()
        self.addCleanup(helper.doCleanups)
        original = card_cases.RecoveryCardTests.card

        def card(owner, f, *args, **kw):
            configure(f, 9000)
            if not stale:
                return original(owner, f, *args, **kw)
            f.synthetic_now = time.time() + 60
            with mock.patch('time.time', return_value=f.synthetic_now):
                return original(owner, f, *args, **kw)
        with mock.patch.object(card_cases.RecoveryCardTests, 'card', card):
            f = (helper.fresh(475000, window=475000, next_action=LONG_ACTION) if stale
                 else helper.fresh(next_action=LONG_ACTION))
        message = f.card['message']
        self.assertIn(LONG_ACTION, message, 'the whole next action is in the card')
        self.assertGreater(len(message.encode()), 2000)
        self.assertLessEqual(len(message.encode()), 9000)
        if stale:
            with mock.patch('time.time', return_value=f.synthetic_now):
                prepared, size = helper.call(f, 'memory_prepare_context', helper.prepare_request(f))
        else:
            prepared, size = helper.call(f, 'memory_prepare_context', helper.prepare_request(f))
        return helper, f, prepared, size

    def test_the_first_prepare_still_fits_after_a_9000_byte_card_with_a_fresh_reading(self):
        helper, f, prepared, size = self.fit()
        self.assertTrue(prepared['ok'], prepared)
        self.assertTrue(prepared['data']['required_complete'])
        self.assertTrue(prepared['data']['mutation_ready'])
        row = f.cards.ledger(f)
        self.assertEqual(json.loads(row['allowance_json'])['basis'], 'fresh_occupancy')
        self.assertEqual(row['state'], 'prepared')
        self.assertEqual(row['charged_bytes'], len(f.card['message'].encode()) + 200 + size + 600)

    def test_the_first_prepare_still_fits_under_the_must_have_floor_without_a_fresh_reading(self):
        helper, f, prepared, size = self.fit(stale=True)
        self.assertTrue(prepared['ok'], prepared)
        self.assertTrue(prepared['data']['required_complete'])
        self.assertTrue(prepared['data']['mutation_ready'])
        row = f.cards.ledger(f)
        allowance = json.loads(row['allowance_json'])
        self.assertNotEqual(allowance['basis'], 'fresh_occupancy')
        self.assertEqual(allowance['max_bytes'], 12288)
        self.assertEqual(row['charged_bytes'], len(f.card['message'].encode()) + 200 + size + 600)
        self.assertGreater(row['charged_bytes'], allowance['max_bytes'], 'the card left the prepare too little room')
        self.assertLessEqual(row['charged_bytes'], 32768, 'card and first prepare together stay within the floor')
        self.assertEqual(prepared['data']['recovery_budget']['must_have_floor'],
                         {'floor_bytes': 32768, 'used': True, 'standard_max_bytes': 12288})


class EndNextStepTests(M1Fixture):
    def fresh(self, change=None):
        """An open recovery after a compaction (as test_v650_recovery_package builds it); `change` runs before it."""
        helper = lifecycle_cases.LifecycleTests()
        self.addCleanup(helper.doCleanups)
        f, b = helper.setup_lifecycle()
        f.lifecycle, f.meter_writer = helper, b
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('  v65_recovery_enabled: true\n')
        f.saved = f.core.execute('checkpoint_task', f.m1_helper.checkpoint_request(f))
        self.assertTrue(f.saved['ok'], f.saved)
        b.sample(f, 100000)
        helper.ok(f, 'PostToolUse')
        f.changed = change(f) if change else None
        helper.ok(f, 'PreCompact')
        helper.marker(f)
        b.sample(f, 10000)
        out = helper.ok(f, 'PostCompact')
        f.episode = out['operation_result']['data']['episode']['episode_id']
        f.generation = out['operation_result']['data']['context_generation']
        return f

    def capture(self, f, mode):
        cap = capture_cases.CaptureTests()
        cap.observe(f)
        out = f.core.execute('request_capture', cap.capture_request(f, mode=mode, rid=f.active_request_id))
        self.assertTrue(out['ok'], out)
        return out

    def end(self, f, ref, **kw):
        return f.core.execute('recovery_end', {
            'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2, 'task_run_id': f.identity['task_run_id'],
            'context_generation': f.generation, 'deadline_ms': 30000, 'operation_id': str(uuid.uuid4()),
            'episode_id': f.episode, 'active_request_ref': ref,
            'reason': 'Explicit fixture end; continue independently until a full baseline is prepared.', **kw})

    def ledger(self, f):
        return self.query(f, 'SELECT * FROM pm65_recovery_ledger', plane='continuity')[0]

    def not_ended(self, f):
        """No ledger of this recovery is ended (a refused end may come before the ledger exists)."""
        states = [row['state'] for row in self.query(f, 'SELECT state FROM pm65_recovery_ledger', plane='continuity')]
        self.assertNotIn('ended', states)

    def assert_named(self, refused, current):
        self.assertFalse(refused['ok'], refused)
        self.assertEqual(refused['error']['code'], 'STALE_REQUEST')
        self.assertEqual(refused['error']['retry_action'], end_module.RETRY_WITH_CURRENT)
        details = refused['error']['details']
        self.assertEqual(details['current_active_request_ref'], current)
        self.assertEqual(details['next_operation'], 'recovery_end')
        self.assertIn('Nothing was ended', refused['error']['message'])
        self.assertNotIn('—', refused['error']['message'])

    def test_an_end_naming_another_request_or_revision_is_told_the_one_to_send(self):
        f = self.fresh()
        current = copy.deepcopy(f.saved['data']['active_request_ref'])
        for wrong in ({**current, 'id': 'REQ-' + str(uuid.uuid4())},
                      {**current, 'binding_revision': current['binding_revision'] + 1}, None):
            with self.subTest(wrong=wrong):
                refused = self.end(f, wrong)
                self.assert_named(refused, current)
                self.assertEqual(refused['error']['details']['request_lifecycle'], 'active')
                self.not_ended(f)
        out = self.end(f, refused['error']['details']['current_active_request_ref'])
        self.assertTrue(out['ok'], out)
        self.assertEqual(self.ledger(f)['state'], 'ended')
        self.assertNotIn('next_step', out['data'], 'an active request ends as before')
        self.assertNotIn('request_lifecycle', json.loads(self.ledger(f)['close_evidence_json']))

    def test_waiting_input_names_capture_first(self):
        f = self.fresh()
        capture_cases.CaptureTests().observe(f)
        refused = self.end(f, f.saved['data']['active_request_ref'])
        self.assertEqual(refused['error']['code'], 'REQUEST_CAPTURE_PENDING')
        self.assertEqual(refused['error']['retry_action'], end_module.RETRY_AFTER_CAPTURE)
        self.not_ended(f)

    def test_a_paused_request_ends_with_its_current_reference_and_says_what_comes_next(self):
        f = self.fresh(lambda f: self.capture(f, 'pause'))
        refused = self.end(f, f.saved['data']['active_request_ref'])       # the reference before the pause
        current = refused['error']['details']['current_active_request_ref']
        self.assert_named(refused, current)
        self.assertEqual(current['id'], f.active_request_id)
        self.assertEqual(refused['error']['details']['request_lifecycle'], 'paused')
        out = self.end(f, current)
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['request_lifecycle'], 'paused')
        self.assertIn('paused', out['data']['next_step'])
        self.assertFalse(out['data']['mutation_ready'])
        self.assertLessEqual(len(f.module.canonical(out).encode()), end_module.MAX_CONTROL_REPLY)
        row = self.ledger(f)
        self.assertEqual(row['state'], 'ended')
        self.assertEqual(json.loads(row['close_evidence_json'])['request_lifecycle'], 'paused')

    def test_with_no_selected_request_the_end_takes_a_null_reference(self):
        f = self.fresh(lambda f: self.capture(f, 'cancel'))
        refused = self.end(f, f.saved['data']['active_request_ref'])
        self.assert_named(refused, None)
        out = self.end(f, None)
        self.assertTrue(out['ok'], out)
        self.assertIsNone(out['data']['active_request_ref'])
        self.assertIsNone(out['data']['request_lifecycle'])
        self.assertIn('No request is selected', out['data']['next_step'])
        self.assertEqual(self.ledger(f)['state'], 'ended')
        self.assertLessEqual(len(f.module.canonical(out).encode()), end_module.MAX_CONTROL_REPLY)

    def test_a_complete_request_ends_and_the_reply_names_both_ways_on(self):
        # A completed request keeps its stored lifecycle "completion_pending" (memory_v62_completion). Completing one
        # needs a full source save, so this case reads the selected request's stored head with that lifecycle; the
        # store, its bindings, revisions and ledger are the real ones.
        f = self.fresh()
        current = copy.deepcopy(f.saved['data']['active_request_ref'])
        real = f.core._head

        def head(conn, kind, record_id, version=None):
            found, payload = real(conn, kind, record_id, version)
            if kind == 'task' and record_id == current['id'] and payload is not None:
                payload = copy.deepcopy(payload)
                payload['content']['request']['lifecycle'] = 'completion_pending'
            return found, payload
        with mock.patch.object(f.core, '_head', head):
            out = self.end(f, current)
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['request_lifecycle'], 'completion_pending')
        step = out['data']['next_step']
        for words in ('complete', 'select_new true', 'memory_request_select', 'prepare_context'):
            self.assertIn(words, step)
        self.assertNotIn('—', step)
        self.assertLessEqual(len(f.module.canonical(out).encode()), end_module.MAX_CONTROL_REPLY)
        self.assertEqual(json.loads(self.ledger(f)['close_evidence_json'])['request_lifecycle'], 'completion_pending')

    def test_the_next_steps_are_plain_and_short(self):
        for lifecycle in ('completion_pending', None, 'paused', 'superseded'):
            text = end_module.next_step(lifecycle)
            self.assertLess(len(text), 400)
            self.assertNotIn('—', text)
            self.assertIn('prepare_context', text)


class EndCompatibilityTests(M1Fixture):
    def test_the_existing_end_still_works_with_the_cards_reference(self):
        h = end_cases.RecoveryEndTests()
        self.addCleanup(h.doCleanups)
        f = h.fresh()
        out = h.end(f)
        self.assertTrue(out['ok'], out)
        self.assertEqual(h.ledger(f)['state'], 'ended')


class LeaseTaskTests(M1Fixture):
    def test_a_wrong_task_id_names_this_runs_task(self):
        h = lease_cases.LeaseTests()
        self.addCleanup(h.doCleanups)
        f = h.boot()
        before = self.sqlstate(f)
        refused = f.core.execute('task_lease', h.lease_request(f, 'claim', task_id='TASK-WRONG'))
        self.assertFalse(refused['ok'], refused)
        self.assertEqual(refused['error']['code'], 'SCOPE_MISMATCH')
        self.assertEqual(refused['error']['details'], {'field': 'task_id', 'expected_task_id': 'TASK-A'})
        self.assertEqual(refused['error']['retry_action'], 'correct_field_before_retrying')
        self.assertIn('TASK-A', refused['error']['message'])
        self.assertEqual(before, self.sqlstate(f))
        status = f.core.execute('task_lease_status', {
            'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2, 'task_run_id': f.identity['task_run_id'],
            'context_generation': f.identity['context_generation'], 'task_id': 'TASK-WRONG'})
        self.assertFalse(status['ok'], status)
        self.assertEqual(status['error']['details']['expected_task_id'], 'TASK-A')
        claimed = f.core.execute('task_lease', h.lease_request(f, 'claim'))
        self.assertTrue(claimed['ok'], claimed)


class EmbedOptionTests(M1Fixture):
    def test_the_search_model_gets_a_2048_token_context_on_every_request(self):
        self.assertEqual(memory_db.EMBED_OPTIONS, {'num_ctx': 2048})
        self.assertEqual(memory_db.embed_request('m', ['x'])['options'], {'num_ctx': 2048})
        self.assertEqual(len(memory_db._embed_text_for('decision', 'x' * 9000, None, None)), 8000)

    def test_the_context_size_is_not_part_of_a_vectors_fingerprint(self):
        f = self.fixture('local-direct')
        identity = f.core._provider_identity()
        self.assertEqual(set(identity), {'model_id', 'model_revision', 'endpoint', 'dimension', 'encoding',
                                         'config_generation'})
        self.assertNotIn('num_ctx', json.dumps(identity))
        with mock.patch.object(f.core.L, 'EMBED_OPTIONS', {'num_ctx': 4096}):
            self.assertEqual(f.core._provider_identity(), identity, 'stored vectors stay current')


if __name__ == '__main__':
    unittest.main()
