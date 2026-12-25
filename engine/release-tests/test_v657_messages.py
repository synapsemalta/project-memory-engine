# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Refusals name what is missing (6.5.7, from LIVE-TEST-7). Disposable stores only.

Codex met, in turn: "active_request_id must be a UUID.", "Expected a REQ UUID.",
"Scope project mismatch." and "Operation requires its explicit task/request
binding or is not available in this interface." Each now says what to send.
"""
import copy
import json
import uuid

from test_v620_m1 import M1Fixture
import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_capture as capture_cases
import test_v620_m2_full_recovery as recovery

FORMAT = 'must be "REQ-" followed by a lowercase UUID'


class Live7MessageTests(M1Fixture):
    for _name, _fn in vars(recovery.FullRecoveryTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def test_every_malformed_request_id_gets_one_named_format(self):
        cap = capture_cases.CaptureTests();f = cap.fixture('local-direct');cap.observe(f)
        for bad in ('REQ-lt7-summary', str(uuid.uuid4()), 'REQ-' + str(uuid.uuid4()).upper(), None, 7):
            with self.subTest(bad=bad):
                request = cap.capture_request(f)
                request['structured_request']['active_request_id'] = bad
                before = self.sqlstate(f)
                out = f.core.execute('request_capture', request)
                self.assertFalse(out['ok']);self.assertEqual(out['error']['code'], 'VALIDATION_ERROR')
                self.assertTrue(out['error']['message'].startswith('structured_request.active_request_id ' + FORMAT),
                                out['error']['message'])
                self.assertIn('Nothing was read or saved.', out['error']['message'])
                self.assertEqual(before, self.sqlstate(f))
        good = cap.capture_request(f);out = f.core.execute('request_capture', good)
        self.assertTrue(out['ok'], out)

    def recovery_on(self, f):
        # As packaged: recovery accounting keeps only fixed texts on read refusals.
        with (f.memory/'config.yaml').open('a') as stream:stream.write('\ncontinuity:\n  v65_recovery_enabled: true\n')

    def test_status_names_the_request_id_format(self):
        cap = capture_cases.CaptureTests();f = cap.fixture('local-direct');self.recovery_on(f)
        out = cap.status(f, rid='REQ-not-a-uuid')
        self.assertFalse(out['ok']);self.assertIn('active_request_id ' + FORMAT, out['error']['message'])
        self.assertEqual(out['error']['retry_action'], 'correct_field_before_retrying')

    def test_a_read_without_its_task_binding_keeps_the_guidance(self):
        f = self.fresh_captured('local-direct');self.recovery_on(f)
        out = f.core.execute('consolidation_status', {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2})
        self.assertFalse(out['ok'])
        self.assertIn('consolidation_status runs inside a task', out['error']['message'])
        self.assertEqual(out['error']['retry_action'], 'add_task_binding_before_retrying')

    def test_read_guidance_matches_the_engine_texts_exactly(self):
        f = self.fresh_captured('local-direct')
        accounting = f.module.load_module('pm657_accounting', 'memory_v65_response_accounting.py')
        engine = f.module.load_module('pm657_v62', 'memory_v62.py')
        requests = f.module.load_module('pm657_requests', 'memory_v62_requests.py')
        texts = [field + requests.REQUEST_ID_FORMAT for field in
                 ('active_request_id', 'active_request_ref.id', 'structured_request.active_request_id')]
        texts += [engine.unavailable_message(op, request) for op, request in (
            ('jobs_run', {}), ('commit_memory', {'task_run_id': 'x'}), ('maintenance', {}),
            ('task_open', {}), ('frobnicate', {'task_run_id': 'x'}))]
        try:
            f.core._scope({'level': 'project'}, f.identity['project_id'])
        except Exception as error:
            texts.append(str(error))
        self.assertEqual(len(texts), 9)
        for text in texts:
            with self.subTest(text=text[:40]):
                self.assertLessEqual(len(text), 300)
                self.assertTrue(any(pattern.fullmatch(text) for pattern, _ in accounting.GUIDANCE), text)

    def checkpoint(self, f, scope):
        q = self.checkpoint_request(f)
        q['payload']['scope'] = scope
        return f.core.execute('checkpoint_task', q)

    def test_checkpoint_scope_without_project_names_the_field(self):
        f = self.fresh_captured('local-direct');task_scope = json.loads(self.task(f)['scope_json'])
        scope = {k: v for k, v in task_scope.items() if k != 'project_id'}
        before = self.sqlstate(f)
        out = self.checkpoint(f, scope)
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'], 'SCOPE_MISMATCH')
        self.assertIn('scope.project_id must equal', out['error']['message'])
        self.assertIn("repeats its task's scope exactly", out['error']['message'])
        self.assertEqual(before, self.sqlstate(f))

    def test_checkpoint_with_another_scope_returns_the_task_scope(self):
        f = self.fresh_captured('local-direct');task_scope = json.loads(self.task(f)['scope_json'])
        out = self.checkpoint(f, {'project_id': f.identity['project_id'], 'level': 'project'})
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'], 'SCOPE_MISMATCH', out['error'])
        self.assertEqual(out['error']['details']['expected_scope'], task_scope)
        self.assertFalse(out['continuity_committed'])
        retry = self.checkpoint(f, out['error']['details']['expected_scope'])
        self.assertTrue(retry['ok'], retry)

    def test_jobs_run_without_its_task_binding_says_what_to_add(self):
        f = self.fresh_captured('local-direct')
        out = f.core.execute('jobs_run', {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
                                          **f.identity2, 'receipt_id': str(uuid.uuid4()), 'max_jobs': 1, 'deadline_ms': 10000})
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'], 'MILESTONE_UNAVAILABLE')
        message = out['error']['message']
        for word in ('jobs_run', 'task_run_id', 'context_generation', 'nothing was run or saved'):
            self.assertIn(word, message)

    def test_save_without_its_request_reference_says_what_to_add(self):
        f = self.fresh_captured('local-direct')
        out = f.core.execute('commit_memory', {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
            **f.identity2, 'task_run_id': f.identity['task_run_id'], 'context_generation': f.identity['context_generation']})
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'], 'MILESTONE_UNAVAILABLE')
        self.assertIn('commit_memory needs the current active_request_ref', out['error']['message'])

    def test_unknown_operation_keeps_a_plain_refusal(self):
        f = self.fresh_captured('local-direct')
        out = f.core.execute('frobnicate', {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2})
        self.assertFalse(out['ok'])
        self.assertNotIn('frobnicate', json.dumps(out.get('error')))


class TaskOpenScopeTests(M1Fixture):
    def test_task_open_without_or_with_a_wrong_scope_names_the_shape(self):
        b = bootstrap_cases.BootstrapTests();self.addCleanup(b.doCleanups);f = b.fresh('local-direct')
        for change in ('missing', 'project_level'):
            with self.subTest(change=change):
                request = b.open_request(f)
                if change == 'missing':request.pop('scope')
                else:request['scope'] = {'project_id': f.identity2['project_id'], 'level': 'project'}
                out = f.core.execute('task_open', request)
                self.assertFalse(out['ok']);self.assertEqual(out['error']['code'], 'SCOPE_MISMATCH')
                for word in ('task_open needs scope', '"level": "task"', 'worktree_id', 'observed_commit', 'discover'):
                    self.assertIn(word, out['error']['message'])
        request, opened = b.opened(f)
        self.assertTrue(opened['ok'])

    def test_task_open_without_identity_binding_says_so(self):
        b = bootstrap_cases.BootstrapTests();self.addCleanup(b.doCleanups);f = b.fresh('local-direct')
        request = b.open_request(f);request.pop('identity_binding')
        out = f.core.execute('task_open', request)
        self.assertFalse(out['ok']);self.assertIn('task_open needs identity_binding', out['error']['message'])


if __name__ == '__main__':
    import unittest;unittest.main()
