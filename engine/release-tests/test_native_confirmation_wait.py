# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Disposable stores and synthetic MCP replies; never native human approval proof."""
import asyncio
import os
import time
from types import SimpleNamespace as NS
from unittest import mock

from test_v620_m1 import M1Fixture
from test_v621_mcp_input import MCPInputTests


class NativeWaitTests(M1Fixture):
    for _name, _fn in vars(MCPInputTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def delayed(self, *, delay=1.2, deadline_ms=1000, action='accept',
                content=None, mutate=None, after_wait=None, human_wait_ms=None):
        f = self.fresh_captured('local-direct')
        module = f.module.load_module('test_native_wait', 'memory_v621_mcp_input.py')
        calls, cancelled = [], []
        before = self.query(f, 'SELECT * FROM pm_contexts')
        async def form(message, schema, related_request_id):
            calls.append((message, schema, related_request_id))
            try:
                await asyncio.sleep(delay)
                if mutate:
                    mutate(f)
                return NS(action=action, content={'current': True} if content is None else content)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise
        ctx = NS(session=NS(client_params=NS(capabilities=NS(elicitation={})), elicit_form=form),
                 request_id='synthetic-wait-request', meta={'x-codex-turn-metadata': {
                     'thread_id': 'native-test-chat', 'turn_id': 'synthetic-wait-turn'}})
        async def invoke():
            registration = module.registration(ctx, asyncio.get_running_loop())
            original = registration['attest']
            if after_wait or human_wait_ms is not None:
                def wrapped(challenge):
                    # A shorter synthetic adapter timeout keeps this failure
                    # test fast. It never increases the core's human allowance.
                    if human_wait_ms is not None:
                        challenge = {**challenge, 'human_wait_ms': human_wait_ms}
                    try:
                        result = original(challenge)
                    finally:
                        wrapped.native_form_wait_receipt = getattr(original, 'native_form_wait_receipt', None)
                        wrapped.diagnostic = getattr(original, 'diagnostic', {})
                    if challenge['phase'] == 'initial' and after_wait:
                        after_wait(f)
                    return result
                registration['attest'] = wrapped
            f.core.recovery_input_attestor = registration
            result = await asyncio.to_thread(f.core.execute, 'prepare_context',
                                            self.prepare_request(f, deadline_ms=deadline_ms))
            await asyncio.sleep(0)
            return result
        started = time.monotonic()
        result = asyncio.run(invoke())
        if not result['ok']:
            self.assertEqual(before, self.query(f, 'SELECT * FROM pm_contexts'))
            self.assertIsNot(result['data'].get('mutation_ready'), True)
        return f, result, calls, cancelled, time.monotonic() - started

    def test_human_wait_longer_than_processing_budget_can_finish(self):
        # 6.6.5 Windows build 2: the processing budget follows this computer's measured speed.
        # A slow PC (x64 emulation on Windows on ARM needed 1.4 s for work done here in 0.4 s)
        # checks the same rule: a human wait longer than the budget must not consume it. The
        # budget is three times the measured work, never below the original 1 s, at most 15 s.
        _, probe, _, _, work = self.delayed(delay=0.0, deadline_ms=30000)
        self.assertTrue(probe['ok'], probe)
        budget_ms = min(15000, max(1000, int(work * 3000)))
        f, result, calls, _, elapsed = self.delayed(delay=budget_ms * 1.2 / 1000, deadline_ms=budget_ms)
        self.assertTrue(result['ok'], result)
        self.assertTrue(result['data']['current_input_confirmed'])
        self.assertEqual(len(calls), 1)
        self.assertGreater(elapsed, budget_ms / 1000)
        self.assertIn('5 minutes', calls[0][0])

    def test_real_wall_clock_response_after_thirty_seconds(self):
        delay = float(os.environ.get('PM_CONFIRMATION_WALL_DELAY', '35'))
        _, result, calls, _, elapsed = self.delayed(delay=delay, deadline_ms=30000)
        self.assertTrue(result['ok'], result)
        self.assertEqual(len(calls), 1)
        self.assertGreaterEqual(elapsed, delay)

    def test_human_timeout_is_not_misreported_as_storage_contention(self):
        f, result, calls, cancelled, _ = self.delayed(delay=.5, deadline_ms=1000, human_wait_ms=100)
        self.assertFalse(result['ok'], result)
        self.assertEqual(result['error']['code'], 'REQUEST_RECOVERY_INCOMPLETE')
        diagnostic = f.core.recovery_input_attestor['attest'].diagnostic
        self.assertEqual(diagnostic['code'], 'native_form_timeout')
        self.assertEqual(diagnostic['confirmation_timeout_ms'], 100)
        self.assertTrue(cancelled)
        self.assertEqual(len(calls), 1)

    def test_delayed_decline_cancel_and_false_never_prepare_context(self):
        for action, content in [('decline', {}), ('cancel', {}), ('accept', {'current': False})]:
            with self.subTest(action=action, content=content):
                # Rejection semantics are separate from the one-second processing-budget test.
                f, result, calls, _, _ = self.delayed(action=action, content=content, deadline_ms=30000)
                self.assertFalse(result['ok'], result)
                self.assertEqual(result['error']['code'], 'REQUEST_RECOVERY_INCOMPLETE')
                self.assertEqual(len(calls), 1)

    def test_new_input_during_longer_form_wait_still_blocks(self):
        def new_input(f):
            req = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})
            self.assertTrue(self.invoke_child(f, 'request_notice', req)['ok'])
        _, result, calls, _, _ = self.delayed(mutate=new_input)
        self.assertFalse(result['ok'], result)
        self.assertEqual(result['error']['code'], 'REQUEST_CAPTURE_PENDING')
        self.assertEqual(len(calls), 1)

    def test_processing_after_form_still_has_original_deadline(self):
        _, result, _, _, _ = self.delayed(delay=.2, after_wait=lambda f: time.sleep(1.1))
        self.assertFalse(result['ok'], result)
        self.assertEqual(result['error']['code'], 'STORAGE_BUSY')

    def test_native_callback_cannot_change_processing_deadline(self):
        def extend(f):
            f.core.deadline = time.monotonic() + 60
        _, result, _, _, _ = self.delayed(delay=.1, after_wait=extend)
        self.assertFalse(result['ok'], result)

    def test_ready_future_received_after_expiry_is_not_accepted(self):
        f = self.fresh_captured('local-direct')
        module = f.module.load_module('test_late_future', 'memory_v621_mcp_input.py')
        clock, cancelled = [0.0], []
        challenge = {key: 'synthetic' for key in (
            'project_id', 'store_epoch', 'agent_id', 'task_run_id', 'worktree_id',
            'snapshot_sha256', 'invocation_nonce')}
        challenge.update(host_session_key='codex:native-test-chat', context_generation=0,
                         input_revision=1, binding_revision=1, selected_request_ref={'id': 'test'},
                         saved_request={'objective': 'Synthetic late-response test'},
                         phase='initial', remaining_ms=1000, human_wait_ms=100)
        def late_result(timeout):
            clock[0] = timeout + 1
            return NS(action='accept', content={'current': True})
        def scheduled(coroutine, loop):
            coroutine.close()
            return NS(result=late_result, cancel=lambda: cancelled.append(True))
        ctx = NS(session=NS(client_params=NS(capabilities=NS(elicitation={})),
                            elicit_form=lambda *args: None), request_id='synthetic-late-request',
                 meta={'x-codex-turn-metadata': {'thread_id': 'native-test-chat', 'turn_id': 'test'}})
        provider = module.registration(ctx, None)
        with mock.patch.object(module.time, 'monotonic', side_effect=lambda: clock[0]), \
             mock.patch.object(module.asyncio, 'run_coroutine_threadsafe', side_effect=scheduled):
            with self.assertRaises(module.NativeConfirmationError):
                provider['attest'](challenge)
        self.assertEqual(provider['attest'].diagnostic['code'], 'native_form_timeout')
        self.assertFalse(provider['attest'].diagnostic['current_input_confirmed'])
        self.assertTrue(cancelled)
