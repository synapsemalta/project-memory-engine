# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""05A durable-intent inspection, not complete recovery or host qualification.

Fixtures use supported fresh bootstrap/notice/capture/actions APIs. Corruption
and races are explicitly injected into disposable stores. Fresh-process reads
cannot rely on an earlier in-memory request or conversation checkpoint.
"""
from test_v620_m1 import M1Fixture
from test_v620_m2_actions import ActionProgressTests, PROFILES
from test_v620_m2_bootstrap import BootstrapTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions_r3 import ReplayOutcomeTests
import test_v620_m2_actions_r3 as actions_r3     # 7.1: the module, so its stand-in class is not collected here too
import copy
import hashlib
import json
import os
import time
import unittest
import uuid
from unittest import mock


class RecoveryTests(M1Fixture):
    # Reuse fixture helpers without inheriting/recounting prior test methods.
    for _name, _fn in vars(ActionProgressTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def resume_request(self, f, **kw):
        return {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2,
                'task_run_id': f.identity['task_run_id'],
                'context_generation': f.identity['context_generation'],
                'budget': {'max_bytes': 65536}, 'deadline_ms': 10000, **kw}

    def record_recovery(self, name, **data):
        path = os.environ.get('PM_M2_RECOVERY_OBSERVATIONS')
        if path:
            with open(path, 'a') as out:
                out.write(json.dumps({'case': name, **data}, default=str) + '\n')

    def assert_no_authority(self, out, *, recovered=False):
        self.assertFalse(out['ok'], out)
        data = out['data']
        for key in ('recovery_complete', 'current_input_confirmed', 'mutation_ready',
                    'effect_executed', 'external_action_authorized'):
            self.assertIn(key, data, out)
            self.assertIs(data[key], False, out)
        # 7.0.2: since 6.5 a refused guarded read is the bounded diagnostic, whose fixed keys say
        # memory_content_returned False in place of intent_recovered.
        if recovered or 'intent_recovered' in data:
            self.assertIs(data['intent_recovered'], recovered, out)
        else:
            self.assertIs(data['memory_content_returned'], False, out)
        self.assertEqual(data['completion_state'], 'unverified', out)
        self.assertIs(out['durable_committed'], False, out)
        self.assertIs(out['continuity_committed'], False, out)
        self.assertEqual(out['commit_state'], 'not_committed', out)
        self.assertIsNone(out.get('receipt_id'), out)

    def read_resume(self, f, code='REQUEST_RECOVERY_INCOMPLETE', *, recovered=True,
                    request=None, child=True):
        before = self.sqlstate(f)
        req = request or self.resume_request(f)
        out = (self.invoke_child(f, 'resume_task', req) if child
               else f.core.execute('resume_task', req))
        self.assertEqual(out['error']['code'], code, out)
        self.assert_no_authority(out, recovered=recovered)
        self.assertEqual(before, self.sqlstate(f), out)
        self.record_recovery('read-only-resume', profile=f.core.profile(),
                             request=req, response=out,
                             sql_before_sha256=hashlib.sha256(repr(before).encode()).hexdigest(),
                             sql_after_sha256=hashlib.sha256(repr(self.sqlstate(f)).encode()).hexdigest(),
                             fresh_process=child)
        return out

    def assert_selected(self, out, expected):
        d = out['data']
        self.assertEqual(d['selected_request_id'], expected['ref']['id'])
        self.assertEqual(d['selected_request']['request'], expected['request'])
        self.assertEqual(d['selected_request']['ref'], expected['ref'])
        self.assertEqual(d['selected_request'], next(
            r for r in d['requests'] if r['ref']['id'] == expected['ref']['id']))

    def select_request(self, f, rid, selected):
        d = self.status(f)['data']
        ref = next(x['ref'] for x in d['requests'] if x['ref']['id'] == rid)
        q = self.resume_request(f, operation_id=str(uuid.uuid4()),
             active_request_ref=ref, expected_input_revision=d['input_revision'],
             expected_binding_revision=d['binding_revision'], selected=selected)
        out = f.core.execute('request_select', q)
        self.assertTrue(out['ok'], out)
        return out

    def test_fresh_process_recovers_exact_weekly_intent_without_checkpoint(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                expected = self.current(f)
                self.assertEqual(self.query(f, 'SELECT * FROM pm_checkpoint_meta', plane='continuity'), [])
                out = self.read_resume(f)
                self.assert_selected(out, expected)
                self.assertEqual(out['data']['unfinished_request_ids'], [f.active_request_id])
                self.assertEqual(out['data']['selected_request']['request']['date_scope']['start'], '2026-09-21')
                self.assertEqual(out['data']['selected_request']['request']['date_scope']['end'], '2026-09-27')

    def test_old_receipt_cannot_replace_new_weekly_request_or_claim_completion(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                old_body = CaptureTests().body(f, workflow='older-scheduling-request')
                old_body['objective'] = 'Check a previous scheduling receipt.'
                old_body['date_scope'].update(start='2026-09-14', end='2026-09-20', source_wording='14–20 September')
                old_body['completion_conditions'][0]['expected'].update(start='2026-09-14', end='2026-09-20')
                q, _ = CaptureTests().capture(f, mode='replace', rid=f.active_request_id,
                                             body=old_body, select_new=True)
                f.active_request_id = q['structured_request']['active_request_id']
                old_id = f.active_request_id
                plan, _ = self.reserve(f)
                _, evidence = self.artifact(f, plan)
                progress = self.observe_req(f, plan['action']['action_id'], state='verified',
                                           evidence=[evidence], complete=['batch-manifest'])
                old = f.core.execute('request_progress', progress)
                self.assertTrue(old['ok'], old)
                cap = CaptureTests()
                q, new = cap.capture(f, mode='additional', select_new=True)
                f.active_request_id = q['structured_request']['active_request_id']
                expected = self.current(f)
                before = self.sqlstate(f)
                replay = self.invoke_child(f, 'request_progress', progress)
                self.assertEqual(replay['receipt_id'], old['receipt_id'])
                self.assertEqual(replay['data']['persisted_operation_result'], old['data']['persisted_operation_result'])
                self.assertEqual(before, self.sqlstate(f))
                out = self.read_resume(f)
                self.assert_selected(out, expected)
                self.assertEqual(set(out['data']['unfinished_request_ids']), {old_id, f.active_request_id})
                self.assertNotEqual(out['data']['selected_request_id'], old_id)

    def test_repeated_process_resume_creates_no_context_generation_jobs_or_receipts(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                expected, before = self.current(f), self.sqlstate(f)
                for _ in range(3):
                    self.assert_selected(self.read_resume(f), expected)
                self.assertEqual(before, self.sqlstate(f))
                self.assertEqual(self.query(f, 'SELECT * FROM pm_contexts'), [])
                self.assertEqual(self.query(f, 'SELECT request_recovered_generation FROM pm_task_runs'),
                                 [{'request_recovered_generation': None}])

    def test_pending_bound_input_blocks_previous_intent_authority(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                _, notice = CaptureTests().observe(f)
                out = self.read_resume(f, 'REQUEST_CAPTURE_PENDING', recovered=False)
                self.assertNotEqual(out['data'].get('completion_state'), 'complete')
                self.assertEqual(self.query(f, 'SELECT state FROM pm_input_events WHERE event_id=?',
                                 (notice['data']['event_id'],)), [{'state': 'pending'}])

    def test_disk_only_and_owner_unbound_notices_never_fall_back_to_old_intent(self):
        for profile in PROFILES:
            for kind in ('disk-only', 'owner-unbound'):
                with self.subTest(profile=profile, kind=kind):
                    f = self.fresh_captured(profile)
                    request = self.notice(f, observation=({'task_run_id': f.identity['task_run_id']}
                                                         if kind == 'disk-only' else {}))
                    if kind == 'disk-only':
                        with mock.patch.object(f.core, 'connection', side_effect=OSError('simulated database outage')):
                            notice = f.core.execute('request_notice', request)
                        self.assertFalse(notice['ok'], notice)
                        path = self.notice_path(f, request['notice']['event_id'], 'pending')
                        before_bytes = path.read_bytes()
                    else:
                        notice = f.core.execute('request_notice', request)
                        self.assertTrue(notice['ok'], notice)
                    self.read_resume(f, 'REQUEST_CAPTURE_PENDING', recovered=False)
                    if kind == 'disk-only':
                        self.assertEqual(path.read_bytes(), before_bytes)
                        self.assertEqual(self.query(f, 'SELECT * FROM pm_input_events WHERE event_id=?',
                                         (request['notice']['event_id'],)), [])

    def test_no_captured_request_requires_binding_not_guessed_prior_objective(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                b = BootstrapTests(); self.addCleanup(b.doCleanups)
                f = b.fresh(profile); b.opened(f)
                out = self.read_resume(f, 'REQUEST_BINDING_REQUIRED', recovered=False)
                self.assertEqual(out['data'].get('requests', []), [])
                self.assertIsNone(out['data'].get('selected_request'))

    def test_resolved_unknown_epoch_and_later_explicit_binding_preserve_saved_intent(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                b = BootstrapTests(); self.addCleanup(b.doCleanups)
                f = b.fresh(profile)
                notice = self.notice(f); notice['store_epoch'] = None
                nr = f.core.execute('request_notice', notice)
                self.assertFalse(nr['ok'], nr)
                event = notice['notice']['event_id']
                raw = self.notice_path(f, event, 'pending').read_bytes()
                envelope = json.loads(raw); envelope.pop('integrity_sha256')
                b.opened(f)
                q = {'api_version': 2, 'request_id': str(uuid.uuid4()),
                     'operation_id': str(uuid.uuid4()), **f.identity2,
                     'event_id': event, 'expected_envelope_sha256': f.module.digest(envelope),
                     'confirmed': True, 'reason': 'same_store_after_outage'}
                resolved = f.core.execute('notice_resolve_epoch', q)
                self.assertTrue(resolved['ok'], resolved)
                bind = {k: v for k, v in q.items() if k != 'reason'}
                bind.update(operation_id=str(uuid.uuid4()), task_run_id=f.identity['task_run_id'])
                bound = f.core.execute('notice_bind', bind)
                self.assertTrue(bound['ok'], bound)
                capture = CaptureTests().capture_request(f)
                result = f.core.execute('request_capture', capture)
                self.assertTrue(result['ok'], result)
                f.active_request_id = capture['structured_request']['active_request_id']
                self.assert_selected(self.read_resume(f), self.current(f))
                self.assertEqual(self.notice_path(f, event, 'processed').read_bytes(), raw)

    def test_multiple_requests_keep_explicit_selection_and_require_it_when_cleared(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); original = f.active_request_id
                cap = CaptureTests()
                q, _ = cap.capture(f, mode='additional', select_new=False)
                added = q['structured_request']['active_request_id']
                out = self.read_resume(f)
                self.assertEqual(out['data']['selected_request_id'], original)
                self.assertEqual(set(out['data']['unfinished_request_ids']), {original, added})
                self.select_request(f, original, False)
                out = self.read_resume(f, 'REQUEST_CLARIFICATION_REQUIRED', recovered=False)
                self.assertIsNone(out['data']['selected_request_id'])
                self.assertEqual(set(out['data']['unfinished_request_ids']), {original, added})
                self.select_request(f, added, True)
                self.assert_selected(self.read_resume(f), self.current(f, added))

    def test_pause_cancel_and_remaining_other_request_are_truthful(self):
        for profile in PROFILES:
            for mode in ('pause', 'cancel', 'cancel-with-other'):
                with self.subTest(profile=profile, mode=mode):
                    f = self.fresh_captured(profile)
                    if mode == 'cancel-with-other':
                        CaptureTests().capture(f, mode='additional', select_new=False)
                    self.steer(f, 'pause' if mode == 'pause' else 'cancel')
                    expected_code = {'pause': 'REQUEST_PAUSED', 'cancel': 'REQUEST_CANCELLED',
                                     'cancel-with-other': 'REQUEST_CLARIFICATION_REQUIRED'}[mode]
                    out = self.read_resume(f, expected_code, recovered=False)
                    item = next(x for x in out['data']['requests'] if x['ref']['id'] == f.active_request_id)
                    self.assertEqual(item['request']['lifecycle'], 'paused' if mode == 'pause' else 'cancelled')

    def test_wrong_owner_agent_task_epoch_and_generation_do_not_expose_intent(self):
        for profile in PROFILES:
            for field, value, code in (
                ('host_session_key', 'portable:foreign', 'OWNER_MISMATCH'),
                ('agent_id', 'foreign', 'OWNER_MISMATCH'),
                ('task_run_id', str(uuid.uuid4()), 'REQUEST_BINDING_REQUIRED'),
                ('store_epoch', str(uuid.uuid4()), 'EPOCH_CHANGED'),
                ('context_generation', 1, 'REBASE_REQUIRED')):
                with self.subTest(profile=profile, field=field):
                    f = self.fresh_captured(profile)
                    out = self.read_resume(f, code, recovered=False,
                                          request=self.resume_request(f, **{field: value}))
                    self.assertEqual(out['data'].get('requests', []), [])
                    self.assertIsNone(out['data'].get('selected_request'))

    def test_changed_worktree_observation_refuses_without_rebinding(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                CaptureTests().mutate_db(f, "UPDATE pm_worktrees SET observed_commit='changed' WHERE worktree_id='WT-main'")
                self.read_resume(f, 'SCOPE_MISMATCH', recovered=False)

    def test_corrupt_binding_head_and_capture_receipt_fail_without_history_repair(self):
        for profile in PROFILES:
            for kind in ('head-missing', 'binding-task', 'capture-receipt'):
                with self.subTest(profile=profile, kind=kind):
                    f = self.fresh_captured(profile); c = CaptureTests()
                    if kind == 'head-missing':
                        c.mutate_db(f, "UPDATE pm_records SET current_version=current_version+1 WHERE record_id=?", (f.active_request_id,))
                    elif kind == 'binding-task':
                        c.mutate_db(f, "UPDATE pm_request_bindings SET task_id='TASK-foreign'")
                    else:
                        c.mutate_db(f, "UPDATE pm_input_events SET resolution_receipt='missing'")
                    out = self.read_resume(f, 'REQUEST_RECOVERY_INCOMPLETE', recovered=False)
                    self.assertEqual(out['data'].get('requests', []), [])

    def test_captured_event_metadata_hashes_and_receipt_provenance_are_authenticated(self):
        for profile in PROFILES:
            for kind in ('metadata', 'event-digest', 'envelope-digest', 'receipt-provenance'):
                with self.subTest(profile=profile, kind=kind):
                    f = self.fresh_captured(profile); c = CaptureTests()
                    event = self.query(f, "SELECT * FROM pm_input_events WHERE state='captured'")[0]
                    if kind == 'metadata':
                        body = json.loads(event['metadata_json'])
                        body['first_observation']['content_available'] = not body['first_observation']['content_available']
                        c.mutate_db(f, 'UPDATE pm_input_events SET metadata_json=? WHERE event_id=?',
                                    (json.dumps(body), event['event_id']))
                    elif kind in ('event-digest', 'envelope-digest'):
                        column = 'event_sha256' if kind == 'event-digest' else 'envelope_sha256'
                        c.mutate_db(f, 'UPDATE pm_input_events SET '+column+'=? WHERE event_id=?',
                                    ('0' * 64, event['event_id']))
                    else:
                        receipt = self.query(f, 'SELECT * FROM pm_commits WHERE receipt_id=?',
                                             (event['resolution_receipt'],))[0]
                        validation = json.loads(receipt['validation_manifest_json'])
                        validation['capture_provenance']['source_ref'] = 'portable:unrelated-message'
                        c.mutate_db(f, 'UPDATE pm_commits SET validation_manifest_json=? WHERE receipt_id=?',
                                    (json.dumps(validation), receipt['receipt_id']))
                    out = self.read_resume(f, 'REQUEST_RECOVERY_INCOMPLETE', recovered=False)
                    self.assertEqual(out['data'].get('requests', []), [])

    def test_rehashed_boolean_or_float_intent_revision_is_not_an_integer_identity(self):
        for profile in PROFILES:
            for value in (True, 1.0):
                with self.subTest(profile=profile, value_type=type(value).__name__):
                    f = self.fresh_captured(profile); c = CaptureTests()
                    row = self.query(f, 'SELECT * FROM pm_versions WHERE record_id=?', (f.active_request_id,))[0]
                    payload = json.loads(row['payload_json'])
                    self.assertEqual(payload['content']['request']['intent_revision'], 1)
                    payload['content']['request']['intent_revision'] = value
                    digest = f.module.digest(payload)
                    c.mutate_db(f, 'UPDATE pm_versions SET payload_json=?,payload_sha256=? WHERE record_id=?',
                                (json.dumps(payload), digest, f.active_request_id))
                    c.mutate_db(f, 'UPDATE pm_records SET payload_sha256=? WHERE record_id=?',
                                (digest, f.active_request_id))
                    out = self.read_resume(f, 'REQUEST_RECOVERY_INCOMPLETE', recovered=False)
                    self.assertEqual(out['data'].get('requests', []), [])

    def test_incomplete_or_multiple_selected_inventory_is_never_truncated_or_guessed(self):
        for profile in PROFILES:
            for kind in ('missing-head', 'multiple-selected'):
                with self.subTest(profile=profile, kind=kind):
                    f = self.fresh_captured(profile); c = CaptureTests()
                    q, _ = c.capture(f, mode='additional', select_new=False)
                    added = q['structured_request']['active_request_id']
                    if kind == 'missing-head':
                        c.mutate_db(f, 'UPDATE pm_records SET current_version=current_version+1 WHERE record_id=?', (added,))
                    else:
                        c.mutate_db(f, 'DROP INDEX pm_request_selected')
                        c.mutate_db(f, 'UPDATE pm_request_bindings SET selected=1')
                    out = self.read_resume(f, 'REQUEST_RECOVERY_INCOMPLETE', recovered=False)
                    self.assertEqual(out['data'].get('requests', []), [])
                    self.assertIsNone(out['data'].get('selected_request'))

    def test_too_small_budget_returns_no_partial_intent_and_larger_budget_is_exact(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                body = CaptureTests().body(f, rid=f.active_request_id)
                body['objective'] = 'Prepare every item in this explicitly scoped weekly batch. ' * 15
                self.steer(f, 'revise', body=body)
                expected = self.current(f)
                # 6.7.4: an ordinary read now gets the whole request past a too-small budget
                # (with a budget note); a guarded recovery read keeps the refusal, with no partial intent.
                f.core.pm65_recovery_internal = True
                try:
                    out = self.read_resume(f, 'CONTEXT_INCOMPLETE', recovered=False, child=False,
                                           request=self.resume_request(f, budget={'max_bytes': 2048}))
                finally:
                    del f.core.pm65_recovery_internal
                self.assertEqual(out['data'].get('requests', []), [])
                self.assertIsNone(out['data'].get('selected_request'))
                small = self.read_resume(f, request=self.resume_request(f, budget={'max_bytes': 2048}))
                self.assert_selected(small, expected)
                self.assertTrue(small['data']['budget_note']['past_requested_budget'])
                self.assert_selected(self.read_resume(f), expected)

    def test_unknown_external_action_remains_unknown_without_dispatch_or_new_effect(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                plan, _ = self.reserve(f, typ='external_operation'); aid = plan['action']['action_id']
                unknown = f.core.execute('request_progress', self.observe_req(f, aid))
                self.assertTrue(unknown['ok'], unknown)
                row = self.row(f, aid)
                with mock.patch.object(f.core, 'provider', side_effect=AssertionError('must not call provider')):
                    out = self.read_resume(f, child=False)
                self.assertEqual(self.row(f, aid), row)
                action = next(x for x in out['data']['selected_request']['actions'] if x['action_id'] == aid)
                self.assertEqual(action['state'], 'unknown')
                self.assertFalse(out['data']['external_action_authorized'])
                unresolved = next(x for x in out['data']['unresolved_actions'] if x['action_id'] == aid)
                self.assertTrue(unresolved['requires_reconciliation'])
                self.assertFalse(unresolved['may_resend'])

    def test_changed_or_missing_artifact_is_only_historical_observation_not_fresh_proof(self):
        for profile in PROFILES:
            for kind in ('changed', 'missing'):
                with self.subTest(profile=profile, kind=kind):
                    f = self.fresh_captured(profile); plan, _ = self.reserve(f)
                    path, evidence = self.artifact(f, plan)
                    out = f.core.execute('request_progress', self.observe_req(f, plan['action']['action_id'],
                        state='verified', evidence=[evidence], complete=['batch-manifest']))
                    self.assertTrue(out['ok'], out)
                    if kind == 'changed': path.write_text('Changed after the stored observation.')
                    else: path.unlink()
                    recovered = self.read_resume(f)
                    self.assertEqual(recovered['data']['selected_request']['actions'][0]['state'], 'verified')
                    self.assertFalse(recovered['data']['recovery_complete'])
                    self.assertEqual(recovered['data']['completion_state'], 'unverified')
                    self.assertEqual(recovered['data']['evidence_freshness'], 'stored_historical_observation_not_revalidated')
                    self.assertFalse(recovered['data']['required_jobs_observed'])
                    self.assertTrue(all(x['requires_reconciliation'] and not x['may_resend']
                                        for x in recovered['data']['unresolved_actions']))

    def test_genuine_unsafe_checkpoint04_action_refuses_without_repair_or_resend(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                old = ReplayOutcomeTests(); self.addCleanup(old.doCleanups)
                f, _, _, original = old.historical(profile)
                before_receipts = self.query(f, 'SELECT * FROM pm_commits ORDER BY receipt_id')
                self.read_resume(f, 'REQUEST_RECOVERY_INCOMPLETE', recovered=False)
                self.assertEqual(before_receipts, self.query(f, 'SELECT * FROM pm_commits ORDER BY receipt_id'))
                self.assertIn(original['receipt_id'], [r['receipt_id'] for r in before_receipts])

    def test_notice_arriving_between_snapshots_blocks_intent_without_importing(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); called = []
                notice = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})
                expected_after = []
                def race(name, core, data):
                    if name == 'm2_recovery_snapshot_prepared' and not called:
                        called.append(name)
                        out = self.invoke_child(f, 'request_notice', notice)
                        self.assertTrue(out['ok'], out)
                        expected_after.append(self.sqlstate(f))
                f.core.fault_hook = race
                try: out = f.core.execute('resume_task', self.resume_request(f))
                finally: f.core.fault_hook = None
                self.assertEqual(called, ['m2_recovery_snapshot_prepared'])
                self.assertEqual(out['error']['code'], 'REQUEST_CAPTURE_PENDING', out)
                self.assert_no_authority(out)
                self.assertEqual(expected_after[0], self.sqlstate(f))

    def test_progress_between_snapshots_invalidates_snapshot_without_repeating_progress(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); plan, _ = self.reserve(f)
                progress = self.observe_req(f, plan['action']['action_id'])
                called, expected_after = [], []
                def race(name, core, data):
                    if name == 'm2_recovery_snapshot_prepared' and not called:
                        called.append(name)
                        r = self.invoke_child(f, 'request_progress', progress)
                        self.assertTrue(r['ok'], r); expected_after.append(self.sqlstate(f))
                f.core.fault_hook = race
                try: out = f.core.execute('resume_task', self.resume_request(f))
                finally: f.core.fault_hook = None
                self.assertEqual(called, ['m2_recovery_snapshot_prepared'])
                self.assertEqual(out['error']['code'], 'REQUEST_RECOVERY_INCOMPLETE', out)
                self.assert_no_authority(out)
                self.assertEqual(out['data'].get('requests', []), [])
                self.assertEqual(expected_after[0], self.sqlstate(f))
                self.assertEqual(self.row(f, plan['action']['action_id'])['observation_revision'], 1)

    def test_artifact_change_between_reads_cannot_be_presented_as_fresh_evidence(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); plan, _ = self.reserve(f)
                path, evidence = self.artifact(f, plan)
                progress = f.core.execute('request_progress', self.observe_req(f, plan['action']['action_id'],
                    state='verified', evidence=[evidence], complete=['batch-manifest']))
                self.assertTrue(progress['ok'], progress)
                called = []
                def race(name, core, data):
                    if name == 'm2_recovery_snapshot_prepared':
                        called.append(name); path.write_text('The artifact changed after observation.')
                f.core.fault_hook = race
                try: out = self.read_resume(f, child=False)
                finally: f.core.fault_hook = None
                self.assertEqual(called, ['m2_recovery_snapshot_prepared'])
                self.assertEqual(out['data']['evidence_freshness'], 'stored_historical_observation_not_revalidated')
                self.assertFalse(out['data']['required_jobs_observed'])
                self.assertTrue(all(x['requires_reconciliation'] and not x['may_resend']
                                    for x in out['data']['unresolved_actions']))

    def test_deadline_between_snapshots_never_returns_recovered_authority_or_writes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); before = self.sqlstate(f); called = []
                def deadline(name, core, data):
                    if name == 'm2_recovery_snapshot_prepared':
                        called.append(name); core.deadline = time.monotonic() - 1
                f.core.fault_hook = deadline
                try: out = f.core.execute('resume_task', self.resume_request(f))
                finally: f.core.fault_hook = None
                self.assertEqual(called, ['m2_recovery_snapshot_prepared'])
                self.assert_no_authority(out)
                self.assertEqual(before, self.sqlstate(f))
                self.assertEqual(out['data'].get('requests', []), [])

    def test_inspection_does_not_unlock_unimplemented_context_write_completion_or_workers(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.read_resume(f)
                before = self.sqlstate(f)
                for operation in ('prepare_context', 'context_reset', 'memory_changes',
                                  'commit_memory', 'request_complete', 'jobs_run', 'checkpoint_task'):
                    with self.subTest(operation=operation):
                        out = f.core.execute(operation, self.resume_request(f, operation_id=str(uuid.uuid4())))
                        self.assertFalse(out['ok'], out)
                        self.assertFalse(out['data']['mutation_ready'], out)
                self.assertEqual(before, self.sqlstate(f))


class StandInCheckpoint04RecoveryTests(M1Fixture):
    """7.1: test_genuine_unsafe_checkpoint04_action_refuses_without_repair_or_resend with the labelled stand-in
    writer (test_v620_m2_actions_r3.STAND_IN_NOTE). Only this file collects it; the original still needs the sources."""
    for _name, _fn in vars(RecoveryTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def test_standin_unsafe_checkpoint04_action_refuses_without_repair_or_resend(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                old = actions_r3.StandInCheckpoint04ReplayTests(); self.addCleanup(old.doCleanups)
                f, _, _, original = old.historical(profile)
                before_receipts = self.query(f, 'SELECT * FROM pm_commits ORDER BY receipt_id')
                self.read_resume(f, 'REQUEST_RECOVERY_INCOMPLETE', recovered=False)
                self.assertEqual(before_receipts, self.query(f, 'SELECT * FROM pm_commits ORDER BY receipt_id'))
                self.assertIn(original['receipt_id'], [r['receipt_id'] for r in before_receipts])


if __name__ == '__main__':
    unittest.main()
