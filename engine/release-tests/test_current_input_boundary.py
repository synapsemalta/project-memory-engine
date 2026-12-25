# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Boundary regression: disposable stores, synthetic hooks, no live application calls."""
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from test_v620_m1 import M1Fixture, SCRIPTS
from test_v620_m2_context_05c import Context05CTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_adapters_complete import AdapterCompleteTests


class CurrentInputBoundaryTests(M1Fixture):
    for _name, _fn in vars(Context05CTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def test_captured_request_without_attestor_reports_precise_memory_limit(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                before = self.sqlstate(f)
                result = f.core.execute('resume_task', self.resume_request(f))
                self.assert_no_authority(result, recovered=True)
                self.assertEqual(result['data']['incomplete_reasons'], ['latest_input_confirmation_required'])
                self.assertFalse(result['data']['input_confirmation_adapter_registered'])
                self.assertEqual(result['data']['authorization_scope'], 'project_memory_records_and_recovered_intent')
                self.assertEqual(result['data']['external_authorization_source'], 'current_user_instruction_and_host_policy')
                self.assertNotIn('not_implemented', json.dumps(result['data']['incomplete_reasons']))
                self.assertEqual(before, self.sqlstate(f))

    def test_memory_context_refuses_without_trusted_input_provider(self):
        f = self.fresh_captured()
        before = self.sqlstate(f)
        result = self.refused_prepare(f, code='REQUEST_RECOVERY_INCOMPLETE')
        # Error wording is explanatory, not the safety contract.
        self.assertIsNot(result['data'].get('current_input_confirmed'), True)
        self.assertIsNot(result['data'].get('current_request_bound'), True)
        self.assertIsNot(result['data'].get('effect_executed'), True)
        self.assertTrue(result['error']['message'])
        self.assertEqual(before, self.sqlstate(f))

    def test_scope_metadata_cannot_be_supplied_as_an_authority_override(self):
        f = self.fresh_captured()
        for key in ('authorization_scope', 'external_authorization_source', 'input_confirmation_adapter_registered'):
            before = self.sqlstate(f)
            result = f.core.execute('prepare_context', self.prepare_request(f, **{key: True}))
            self.assertEqual(result['error']['code'], 'VALIDATION_ERROR')
            self.assertIsNot(result['data'].get('mutation_ready'), True)
            self.assertEqual(before, self.sqlstate(f))

    def test_pending_input_remains_pending_on_recovery(self):
        f = self.fresh_captured()
        CaptureTests().observe(f)
        before = self.sqlstate(f)
        result = f.core.execute('resume_task', self.resume_request(f))
        self.assertEqual(result['error']['code'], 'REQUEST_CAPTURE_PENDING')
        self.assertEqual(result['data']['incomplete_reasons'], ['pending_input_capture_required'])
        self.assertTrue(result['data']['pending_event_ids'])
        self.assertEqual(before, self.sqlstate(f))

    def test_saved_unknown_external_effect_is_not_replayed_or_completed(self):
        f = self.fresh_captured()
        plan, _ = self.reserve(f, typ='external_operation')
        result = f.core.execute('request_progress', self.observe_req(f, plan['action']['action_id'], state='unknown'))
        self.assertTrue(result['ok'], result)
        before = self.sqlstate(f)
        result = f.core.execute('resume_task', self.resume_request(f))
        self.assert_no_authority(result, recovered=True)
        self.assertIn('saved_evidence_not_revalidated', result['data']['incomplete_reasons'])
        action = result['data']['unresolved_actions'][0]
        self.assertFalse(action['may_resend'])
        self.assertEqual(action['state'], 'unknown')
        self.assertEqual(before, self.sqlstate(f))

    def test_hook_notice_explains_boundary_and_preserves_readonly_exception(self):
        f = self.fixture()
        CaptureTests().capture(f)
        adapter = AdapterCompleteTests()
        event = adapter.event(f)
        handled, result = adapter.hook(f, event)
        self.assertTrue(handled)
        self.assertTrue(result['notice_result']['notice_persisted'])
        message = result['message']
        for text in ('dependent Project Memory writes', 'about Project Memory only', 'leave this notice pending',
                     'save nothing to Project Memory', 'never limits other tools',
                     'without asking again for permission they already gave', 'no terminal CONFIRM',
                     'grants no new permission', 'ambiguous inputs', 'unknown effects', 'sending/payment approval'):
            self.assertIn(text, message)
        # 7.4: read as a ban on every tool, this made a Codex chat refuse authorized work.
        self.assertNotIn('use read-only tools only', message)
        self.assertFalse(result['native_host_qualified'])
        self.assertFalse(result['raw_prompt_retained'])
        self.assertEqual(self.status(f)['error']['code'], 'REQUEST_CAPTURE_PENDING')

    def test_unbound_hook_does_not_select_latest_or_block_independent_work(self):
        f = self.fresh_captured()
        adapter = AdapterCompleteTests()
        event = adapter.event(f, hook_event_name='PostToolUse')
        event.pop('task_run_id')
        before = self.sqlstate(f)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('PROJECT_MEMORY_TASK_RUN_ID', None)
            _, result = adapter.hook(f, event)
        self.assertIsNone(result['message'])
        self.assertEqual(result['memory_state'], 'deferred_unverified')
        self.assertTrue(result['binding_error'])
        self.assertNotIn('task_run_id', result)
        self.assertEqual(before, self.sqlstate(f))

    def test_cli_recovery_returns_without_terminal_input_or_store_changes(self):
        f = self.fresh_captured()
        before = self.sqlstate(f)
        command = [sys.executable, '-B', str(SCRIPTS/'memory_db.py'), str(f.db),
                   'resume_task', '--request-json', '-', '--direct-io']
        proc = subprocess.run(command, input=json.dumps(self.resume_request(f)),
                              text=True, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 6)
        result = json.loads(proc.stdout)
        self.assert_no_authority(result, recovered=True)
        self.assertNotIn('Type CONFIRM', proc.stderr)
        self.assertEqual(before, self.sqlstate(f))

    def test_direct_context_prepare_does_not_require_a_prior_confirmed_resume(self):
        f = self.fresh_captured()
        calls = self.adapter(f)  # Explicitly synthetic trusted application, never live attestation.
        result = self.prepared(f)
        self.assertTrue(result['data']['mutation_ready'])
        self.assertFalse(result['data']['external_action_authorized'])
        self.assertEqual([c['phase'] for c in calls], ['initial', 'final'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
