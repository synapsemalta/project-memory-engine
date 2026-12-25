# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Real disposable-store hook regressions; these are not native desktop claims."""
import os
from unittest import mock

from test_v620_m1 import M1Fixture, SCRIPTS
import test_v621_native_binding as binding
import test_v620_m2_full_recovery as recovery


class HookIdentityTests(M1Fixture):
    fresh = binding.BindingTests.fresh
    open_request = binding.BindingTests.open_request
    opened = binding.BindingTests.opened
    make = binding.BindingTests.make
    bind = binding.BindingTests.bind

    def bound(self):
        f = self.make()
        self.assertTrue(self.bind(f)[1]['ok'])
        return f

    def deliver(self, f, name='PostToolUse', **fields):
        hook = f.module.load_module('test636hook', 'memory_v61_hook.py')
        host, session = f.identity2['host_session_key'].split(':', 1)
        event = {'hook_event_name': name, 'session_id': session,
                 'cwd': str(f.root), 'agent_id': 'root', 'turn_id': 'one-native-turn', **fields}
        with mock.patch.dict(os.environ, {'MEMORY_DIRECT_IO': '1', 'PROJECT_MEMORY_TASK_RUN_ID': ''}):
            handled, out = hook.handle(str(f.root), str(f.db), str(SCRIPTS / 'memory_db.py'), event, host)
        self.assertTrue(handled)
        result = out['operation_result']
        self.assertTrue(result['ok'], result)
        return result

    def test_distinct_tool_calls_in_one_turn_advance_counter(self):
        f = self.bound()
        first = self.deliver(f, tool_use_id='tool-A')
        second = self.deliver(f, tool_use_id='tool-B')
        self.assertNotEqual(first['receipt_id'], second['receipt_id'])
        self.assertEqual(second['data']['tool_gap'], 2)

    def test_exact_tool_delivery_retry_preserves_receipt_and_counter(self):
        f = self.bound()
        first = self.deliver(f, tool_use_id='tool-A')
        retry = self.deliver(f, tool_use_id='tool-A')
        self.assertEqual(first['receipt_id'], retry['receipt_id'])
        self.assertEqual(retry['data']['tool_gap'], 1)

    def test_tool_call_id_alias_does_not_collapse_separate_calls(self):
        f = self.bound()
        first = self.deliver(f, tool_call_id='call-A')
        second = self.deliver(f, tool_call_id='call-B')
        self.assertNotEqual(first['receipt_id'], second['receipt_id'])
        self.assertEqual(second['data']['tool_gap'], 2)

    def test_turn_only_events_are_not_assumed_identical(self):
        f = self.bound()
        first = self.deliver(f)
        second = self.deliver(f)
        self.assertNotEqual(first['receipt_id'], second['receipt_id'])
        self.assertEqual(second['data']['tool_gap'], 2)

    def test_lifecycle_needs_an_actual_delivery_id_for_replay(self):
        f = self.bound()
        first = self.deliver(f, 'SessionStart')
        second = self.deliver(f, 'SessionStart')
        self.assertEqual(first['data']['context_generation'], 1)
        self.assertEqual(second['data']['context_generation'], 2)
        identified = self.deliver(f, 'SessionStart', event_id='session-event-C')
        retry = self.deliver(f, 'SessionStart', event_id='session-event-C')
        self.assertEqual(identified['receipt_id'], retry['receipt_id'])
        self.assertEqual(retry['data']['context_generation'], 3)

    def test_new_checkpoint_is_observed_by_next_tool_in_same_turn(self):
        helper = recovery.FullRecoveryTests()
        self.addCleanup(helper.doCleanups)
        f = helper.fresh_captured('local-direct')
        self.assertTrue(self.bind(f)[1]['ok'])
        self.deliver(f, tool_use_id='tool-before-save')
        checkpoint = f.core.execute('checkpoint_task', helper.checkpoint_request(f))
        self.assertTrue(checkpoint['ok'], checkpoint)
        after = self.deliver(f, tool_use_id='tool-save-checkpoint')
        self.assertEqual(after['data']['tool_gap'], 0)
        later = self.deliver(f, tool_use_id='tool-after-save')
        self.assertEqual(later['data']['tool_gap'], 1)
