# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""05B synthetic trusted adapters; fresh read-only evidence, never work authority.

No native host coverage or live external provider is claimed by these fixtures.
The callback is registered by the embedding application, never through JSON.
"""
from test_v620_m1 import M1Fixture
from test_v620_m2_recovery import RecoveryTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions import PROFILES
import copy
import hashlib
import json
import os
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock


class Recovery05BTests(M1Fixture):
    for _name, _fn in vars(RecoveryTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def adapter(self, f, callback=None):
        calls = []
        def accepted(challenge):
            calls.append(copy.deepcopy(challenge))
            if callback is not None:
                return callback(challenge)
            return {'challenge_sha256': f.module.digest(challenge),
                    'current_input_confirmed': True, 'coverage_revision': 'synthetic-revision-1'}
        f.core.recovery_input_attestor = {
            'adapter_id': 'test-portable',
            'source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'coverage': 'portable_explicit', 'attest': accepted}
        return calls

    def readonly_resume(self, f, *, confirmed=None, request=None):
        before = self.sqlstate(f)
        files = {str(p.relative_to(f.memory)): p.read_bytes()
                 for p in f.memory.rglob('*.json') if 'pending' in p.parts or 'processed' in p.parts}
        out = f.core.execute('resume_task', request or self.resume_request(f))
        d = out['data']
        self.assertIs(out['ok'],bool(d.get('current_input_confirmed')),out)
        if confirmed is not None:self.assertIs(out['ok'],confirmed,out)
        for key in ('recovery_complete', 'mutation_ready', 'effect_executed', 'external_action_authorized'):
            self.assertIs(d.get(key), False, out)
        if confirmed is not None:
            self.assertIs(d.get('current_input_confirmed'), confirmed, out)
            if confirmed:
                self.assertEqual(d['input_confirmation']['adapter_qualification'], 'unqualified')
                self.assertEqual(d['input_confirmation']['coverage'], 'portable_explicit')
                self.assertIs(d['input_confirmation']['valid_for_future_calls'], False)
                self.assertIs(d['input_confirmation']['invocation_scoped'], True)
        self.assertEqual(d.get('completion_state'), 'unverified', out)
        self.assertIs(out['durable_committed'], False, out)
        self.assertIs(out['continuity_committed'], False, out)
        self.assertEqual(out['commit_state'], 'not_committed', out)
        self.assertIsNone(out.get('receipt_id'), out)
        self.assertEqual(before, self.sqlstate(f), out)
        after = {str(p.relative_to(f.memory)): p.read_bytes()
                 for p in f.memory.rglob('*.json') if 'pending' in p.parts or 'processed' in p.parts}
        self.assertEqual(files, after)
        log = os.environ.get('PM_M2_RECOVERY_05B_OBSERVATIONS')
        if log:
            with open(log, 'a') as stream:
                stream.write(json.dumps({'response': out, 'profile': f.core.profile(), 'sql_preserved': True})+'\n')
        return out

    def observed_artifact(self, f):
        plan, _ = self.reserve(f)
        path, evidence = self.artifact(f, plan)
        out = f.core.execute('request_progress', self.observe_req(
            f, plan['action']['action_id'], state='verified', evidence=[evidence], complete=['batch-manifest']))
        self.assertTrue(out['ok'], out)
        return plan, path, evidence

    def observe_all_artifacts(self, f):
        for output in self.current(f)['request']['required_outputs']:
            plan, _ = self.reserve(f, output=output)
            obj = {'memory_action': self.metadata(f, plan, output),
                   'content': copy.deepcopy(plan['action']['expected']['outputs'][output])}
            path = f.core.project_root/(output+'.json'); path.write_text(json.dumps(obj))
            evidence = {'type': 'artifact', 'output_id': output, 'path': path.name,
                        'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
            out = f.core.execute('request_progress', self.observe_req(f, plan['action']['action_id'],
                state='verified', evidence=[evidence]))
            self.assertTrue(out['ok'], out)

    def observed_external(self, f):
        plan, _ = self.reserve(f, typ='external_operation')
        evidence = self.external(f, plan)
        witness = copy.deepcopy(f.core.action_evidence_registry['test.synthetic']['witnesses'][evidence['witness_id']])
        out = f.core.execute('request_progress', self.observe_req(
            f, plan['action']['action_id'], state='verified', evidence=[evidence], complete=['batch-manifest']))
        self.assertTrue(out['ok'], out)
        return plan, evidence, witness

    def external_adapter(self, f, witness, callback=None):
        calls = []
        def observed(challenge):
            calls.append(copy.deepcopy(challenge))
            return callback(challenge) if callback else {
                'challenge_sha256': f.module.digest(challenge), 'witness': copy.deepcopy(witness)}
        f.core.recovery_evidence_attestors = {'test.synthetic': {
            'source_sha256': f.core.action_evidence_registry['test.synthetic']['source_sha256'], 'observe': observed}}
        return calls

    def assert_unresolved(self, out):
        self.assertIsNot(out['data'].get('fresh_evidence_complete'), True, out)
        for item in out['data'].get('evidence_reconciliation', []):
            self.assertIs(item.get('may_resend'), False, item)

    def test_trusted_current_input_is_bound_fresh_and_still_grants_no_context(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); calls = self.adapter(f)
                request = self.resume_request(f)
                out = self.readonly_resume(f, confirmed=True, request=request)
                self.assertEqual(len(calls), 2, calls)
                for challenge in calls:
                    self.assertEqual(challenge['request_id'], request['request_id'])
                    self.assertEqual(challenge['selected_request_ref'], self.current(f)['ref'])
                    self.assertEqual(challenge['context_generation'], f.identity['context_generation'])
                    self.assertEqual(challenge['saved_request'], self.current(f)['request'])
                    for key in ('project_id', 'store_epoch', 'host_session_key', 'agent_id', 'task_run_id'):
                        self.assertEqual(challenge[key], request[key])
                    self.assertEqual(challenge['worktree_id'], self.current(f)['request']['scope']['worktree_id'])
                    self.assertEqual(challenge['input_revision'], self.current(f)['ref']['input_revision'])
                    self.assertEqual(challenge['binding_revision'], self.current(f)['ref']['binding_revision'])
                    self.assertRegex(challenge['owner_key'], r'^[0-9a-f]{64}$')
                    self.assertRegex(challenge['snapshot_sha256'], r'^[0-9a-f]{64}$')
                self.assertNotEqual(calls[0], calls[1], calls)
                self.assertIn(f.identity['task_run_id'], json.dumps(calls))
                self.assertIn(f.active_request_id, json.dumps(calls))
                self.assertIn(f.identity2['store_epoch'], json.dumps(calls))
                self.assertEqual(out['data']['selected_request']['request'], self.current(f)['request'])
                self.assertEqual(self.query(f, 'SELECT * FROM pm_contexts'), [])
                self.assert_unresolved(out)

    def test_absent_adapter_and_caller_booleans_cannot_confirm_latest_input(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                self.readonly_resume(f, confirmed=False)
                for key in ('current_input_confirmed', 'coverage_confirmed', 'recovery_input_attestor'):
                    before = self.sqlstate(f)
                    out = f.core.execute('resume_task', self.resume_request(f, **{key: True}))
                    self.assertFalse(out['ok'], out)
                    self.assertEqual(out['error']['code'], 'VALIDATION_ERROR', out)
                    self.assertIsNot(out['data'].get('current_input_confirmed'), True, out)
                    self.assertIs(out['data']['mutation_ready'], False, out)
                    self.assertEqual(self.sqlstate(f), before)

    def test_input_response_requires_exact_challenge_not_boolean_or_extra_claims(self):
        for value in (True, None, {}, {'current_input_confirmed': True, 'coverage_revision': 'synthetic-revision-1'},
                      {'challenge_sha256': '0'*64, 'current_input_confirmed': True, 'coverage_revision': 'synthetic-revision-1'}):
            with self.subTest(value=value):
                f = self.fresh_captured(); self.adapter(f, lambda c: copy.deepcopy(value))
                self.readonly_resume(f, confirmed=False)
        f = self.fresh_captured()
        self.adapter(f, lambda c: {'challenge_sha256': f.module.digest(c),
            'current_input_confirmed': True, 'mutation_ready': True})
        self.readonly_resume(f, confirmed=False)

    def test_input_callback_exception_or_negative_or_integer_truth_cannot_confirm(self):
        for variant in ('exception', False, 1):
            with self.subTest(variant=variant):
                f = self.fresh_captured()
                def callback(c):
                    if variant == 'exception': raise OSError('synthetic unavailable adapter')
                    return {'challenge_sha256': f.module.digest(c), 'current_input_confirmed': variant, 'coverage_revision': 'synthetic-revision-1'}
                self.adapter(f, callback); self.readonly_resume(f, confirmed=False)

    def test_input_stale_foreign_or_weakened_challenge_is_not_accepted(self):
        for variant in ('nonce', 'owner', 'epoch', 'run', 'generation', 'request', 'input_revision'):
            with self.subTest(variant=variant):
                f = self.fresh_captured()
                def callback(c):
                    changed = copy.deepcopy(c)
                    # An adapter response for any different challenge must fail;
                    # the entire typed binding is protected, not a caller flag.
                    field = {'nonce':'invocation_nonce', 'owner':'owner_key', 'epoch':'store_epoch',
                             'run':'task_run_id', 'generation':'context_generation', 'request':'selected_request_ref',
                             'input_revision':'input_revision'}[variant]
                    self.assertIn(field, changed)
                    changed[field] = 'foreign-or-stale'
                    return {'challenge_sha256': f.module.digest(changed), 'current_input_confirmed': True, 'coverage_revision': 'synthetic-revision-1'}
                self.adapter(f, callback); self.readonly_resume(f, confirmed=False)

    def test_initial_challenge_cannot_be_reused_at_final_check_or_next_invocation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); saved = []
                def replay(c):
                    if not saved: saved.append(f.module.digest(c))
                    return {'challenge_sha256': saved[0], 'current_input_confirmed': True, 'coverage_revision': 'synthetic-revision-1'}
                self.adapter(f, replay); self.readonly_resume(f, confirmed=False)
                self.readonly_resume(f, confirmed=False)

    def test_input_registration_is_narrow_and_cannot_claim_native_coverage(self):
        for key, value in (('coverage', 'native_host'), ('source_sha256', 'bad'),
                           ('attest', True), ('adapter_id', None)):
            with self.subTest(key=key):
                f = self.fresh_captured(); self.adapter(f)
                f.core.recovery_input_attestor[key] = value
                self.readonly_resume(f, confirmed=False)

    def test_input_registration_replacement_between_checks_revokes_confirmation(self):
        f = self.fresh_captured(); seen = []
        def replaced(c):
            seen.append(c)
            if len(seen) == 1:
                f.core.recovery_input_attestor = dict(f.core.recovery_input_attestor)
            return {'challenge_sha256': f.module.digest(c), 'current_input_confirmed': True, 'coverage_revision': 'synthetic-revision-1'}
        self.adapter(f, replaced); self.readonly_resume(f, confirmed=False)

    def test_final_input_check_catches_unpersisted_new_message(self):
        f = self.fresh_captured(); seen = []
        def newer(c):
            seen.append(c)
            return {'challenge_sha256': f.module.digest(c), 'current_input_confirmed': len(seen) == 1, 'coverage_revision': 'synthetic-revision-1'}
        self.adapter(f, newer); self.readonly_resume(f, confirmed=False)
        self.assertEqual(len(seen), 2)

    def test_pending_observed_input_never_calls_input_or_evidence_provider(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); _, _, witness = self.observed_external(f)
                inputs = self.adapter(f); effects = self.external_adapter(f, witness)
                CaptureTests().observe(f)
                out = self.readonly_resume(f, confirmed=False)
                self.assertEqual(out['error']['code'], 'REQUEST_CAPTURE_PENDING', out)
                self.assertEqual(inputs, []); self.assertEqual(effects, [])

    def test_no_confirmed_input_means_no_artifact_or_external_inspection(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); _, _, witness = self.observed_external(f)
                effects = self.external_adapter(f, witness)
                self.readonly_resume(f, confirmed=False); self.assertEqual(effects, [])

    def test_matching_artifact_is_fresh_evidence_without_rewriting_history(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); plan, path, evidence = self.observed_artifact(f)
                original = path.read_bytes(); action = self.row(f, plan['action']['action_id'])
                self.adapter(f); out = self.readonly_resume(f, confirmed=True)
                self.assertIs(out['data'].get('fresh_evidence_checked'), True, out)
                self.assertEqual([a['status'] for a in out['data']['evidence_reconciliation'] if a['action_id'] == plan['action']['action_id']], ['verified'], out)
                self.assertEqual(path.read_bytes(), original); self.assertEqual(self.row(f, plan['action']['action_id']), action)

    def test_missing_changed_corrupt_artifact_and_same_name_do_not_prove_completion(self):
        for variant in ('missing', 'changed-content', 'wrong-dates', 'wrong-request', 'invalid-json', 'same-name'):
            with self.subTest(variant=variant):
                f = self.fresh_captured(); _, path, _ = self.observed_artifact(f)
                if variant == 'missing': path.unlink()
                elif variant == 'invalid-json': path.write_text('{')
                elif variant == 'same-name': path.write_text('{}')
                else:
                    obj = json.loads(path.read_text())
                    if variant == 'changed-content': obj['content']['state'] = 'wrong'
                    elif variant == 'wrong-dates': obj['memory_action']['date_scope']['start'] = '2026-09-14'
                    else: obj['memory_action']['active_request_id'] = 'REQ-foreign'
                    path.write_text(json.dumps(obj))
                self.adapter(f); self.assert_unresolved(self.readonly_resume(f))

    def test_missing_required_output_does_not_make_empty_inventory_complete(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f)
                out = self.readonly_resume(f, confirmed=True)
                self.assert_unresolved(out)
                self.assertIn('batch-manifest', json.dumps(out['data']))

    def test_planned_artifact_without_observation_cannot_use_filename_as_proof(self):
        f = self.fresh_captured(); plan, _ = self.reserve(f); self.artifact(f, plan)
        self.adapter(f); self.assert_unresolved(self.readonly_resume(f, confirmed=True))
        self.assertEqual(self.row(f, plan['action']['action_id'])['state'], 'planned')

    def test_old_intent_actions_cannot_satisfy_revised_request(self):
        f = self.fresh_captured(); old_plan, _, _ = self.observed_artifact(f)
        old = self.row(f, old_plan['action']['action_id'])
        body = CaptureTests().body(f, rid=f.active_request_id); body['objective'] = 'Revised weekly work.'
        self.steer(f, 'revise', body=body); self.adapter(f)
        out = self.readonly_resume(f, confirmed=True); self.assert_unresolved(out)
        self.assertEqual(self.row(f, old_plan['action']['action_id']), old)

    def test_explicit_compatible_artifact_reuse_preserves_original_provenance(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); old_plan, path, evidence = self.observed_artifact(f)
                aid = old_plan['action']['action_id']; original = self.row(f, aid); old_id = f.active_request_id
                c = CaptureTests(); c.observe(f); req = c.capture_request(f, mode='additional', select_new=True)
                self.assertTrue(f.core.execute('request_capture', req)['ok'])
                f.active_request_id = req['structured_request']['active_request_id']; plan, _ = self.reserve(f)
                reuse = {**evidence, 'reuse_from': {'active_request_id': old_id, 'intent_revision': original['intent_revision'],
                    'action_id': aid, 'payload_sha256': original['payload_sha256']}}
                out = f.core.execute('request_progress', self.observe_req(f, plan['action']['action_id'],
                    state='verified', evidence=[reuse], complete=['batch-manifest']))
                self.assertTrue(out['ok'], out); raw = path.read_bytes(); self.adapter(f)
                out = self.readonly_resume(f, confirmed=True)
                self.assertEqual([a['status'] for a in out['data']['evidence_reconciliation'] if a['action_id'] == plan['action']['action_id']], ['verified'], out)
                self.assertEqual(self.row(f, aid), original); self.assertEqual(path.read_bytes(), raw)

    def test_historical_external_registry_alone_is_not_fresh_provider_evidence(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); plan, _, _ = self.observed_external(f)
                self.adapter(f); out = self.readonly_resume(f, confirmed=True); self.assert_unresolved(out)
                self.assertEqual(self.row(f, plan['action']['action_id'])['state'], 'verified')

    def test_fresh_external_callback_reconciles_without_dispatch_or_new_key(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); plan, _, witness = self.observed_external(f)
                original = self.row(f, plan['action']['action_id']); self.adapter(f)
                calls = self.external_adapter(f, witness)
                with mock.patch.object(f.core, 'provider', side_effect=AssertionError('No effect dispatch')):
                    out = self.readonly_resume(f, confirmed=True)
                self.assertGreaterEqual(len(calls), 2, calls)
                self.assertNotEqual(calls[0], calls[-1])
                self.assertEqual([a['status'] for a in out['data']['evidence_reconciliation'] if a['action_id'] == plan['action']['action_id']], ['verified'], out)
                self.assertEqual(self.row(f, plan['action']['action_id']), original)

    def test_external_unknown_or_changed_key_or_date_remains_unresolved(self):
        for variant in ('unknown', 'key', 'date', 'callback-error', 'malformed', 'stale-challenge'):
            with self.subTest(variant=variant):
                f = self.fresh_captured(); plan, _, witness = self.observed_external(f); self.adapter(f)
                def callback(c):
                    if variant == 'callback-error': raise OSError('synthetic provider unavailable')
                    if variant == 'malformed': return True
                    w = copy.deepcopy(witness)
                    if variant == 'unknown': w['outcome'] = 'unknown'
                    elif variant == 'key': w['external_key'] = 'effect:foreign'
                    elif variant == 'date': w['binding']['date_scope']['start'] = '2026-09-14'
                    return {'challenge_sha256': '0'*64 if variant == 'stale-challenge' else f.module.digest(c), 'witness': w}
                self.external_adapter(f, witness, callback); self.assert_unresolved(self.readonly_resume(f))
                self.assertEqual(self.row(f, plan['action']['action_id'])['state'], 'verified')

    def test_unknown_effect_without_saved_witness_never_triggers_blind_resend(self):
        f = self.fresh_captured(); plan, _ = self.reserve(f, typ='external_operation')
        self.assertTrue(f.core.execute('request_progress', self.observe_req(f, plan['action']['action_id']))['ok'])
        self.adapter(f)
        f.core.recovery_evidence_attestors = {'test.synthetic': {'source_sha256': 'a'*64,
            'observe': mock.Mock(side_effect=AssertionError('No witness reference to reconcile'))}}
        out = self.readonly_resume(f, confirmed=True); self.assert_unresolved(out)
        self.assertEqual(self.row(f, plan['action']['action_id'])['state'], 'unknown')
        f.core.recovery_evidence_attestors['test.synthetic']['observe'].assert_not_called()

    def test_response_budget_cannot_leave_confirmation_on_omitted_snapshot(self):
        # 6.7.4: an ordinary read now gets its saved requests past the budget (the smart
        # budget); a guarded recovery read keeps the refusal, which still leaves no confirmation.
        f = self.fresh_captured(); self.adapter(f)
        f.core.pm65_recovery_internal = True
        try:
            out = self.readonly_resume(f, confirmed=False, request=self.resume_request(f, budget={'max_bytes': 2048}))
        finally:
            del f.core.pm65_recovery_internal
        self.assertEqual(out['error']['code'], 'CONTEXT_INCOMPLETE', out)
        self.assertIs(out['data'].get('intent_recovered'), False, out)
        self.assertNotIn('budget_note', out['data'])
        out = self.readonly_resume(f, confirmed=True, request=self.resume_request(f, budget={'max_bytes': 2048}))
        self.assertIs(out['data']['budget_note']['past_requested_budget'], True, out)

    def test_all_ordinary_work_stays_unavailable_after_successful_reconciliation(self):
        f = self.fresh_captured(); self.observe_all_artifacts(f); self.adapter(f)
        out = self.readonly_resume(f, confirmed=True)
        self.assertIs(out['data'].get('fresh_evidence_complete'), True, out)
        for op in ('prepare_context', 'commit_memory', 'request_complete', 'checkpoint_task', 'jobs_run', 'context_reset'):
            with self.subTest(operation=op):
                before = self.sqlstate(f)
                q = self.resume_request(f, operation_id=str(uuid.uuid4()))
                result = f.core.execute(op, q)
                self.assertFalse(result['ok'], result)
                self.assertIs(result['data'].get('mutation_ready'), False, result)
                self.assertEqual(before, self.sqlstate(f))


    def test_coverage_revision_change_without_database_change_revokes_confirmation(self):
        f = self.fresh_captured(); seen = []
        def callback(c):
            seen.append(c)
            return {'challenge_sha256': f.module.digest(c), 'current_input_confirmed': True,
                    'coverage_revision': 'revision-'+str(len(seen))}
        self.adapter(f, callback); self.readonly_resume(f, confirmed=False)
        self.assertEqual(len(seen), 2)

    def test_missing_overbound_or_nontext_coverage_revision_is_not_confirmed(self):
        for value in (None, '', True, 'x'*10000):
            with self.subTest(value_type=type(value).__name__, length=len(str(value))):
                f = self.fresh_captured()
                self.adapter(f, lambda c: {'challenge_sha256': f.module.digest(c),
                    'current_input_confirmed': True, 'coverage_revision': value})
                self.readonly_resume(f, confirmed=False)

    def test_input_and_external_callbacks_run_without_database_or_owner_guards(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); _, _, witness = self.observed_external(f)
                seen = []
                def available(kind):
                    status = self.invoke_child(f, 'request_status', {**CaptureTests().req(f), 'budget': {'max_bytes': 65536}})
                    self.assertTrue(status['ok'], status)
                    seen.append(kind)
                def current(c):
                    available('input')
                    return {'challenge_sha256': f.module.digest(c), 'current_input_confirmed': True,
                            'coverage_revision': 'synthetic-revision-1'}
                def external(c):
                    available('external')
                    return {'challenge_sha256': f.module.digest(c), 'witness': copy.deepcopy(witness)}
                self.adapter(f, current); self.external_adapter(f, witness, external)
                out = self.readonly_resume(f, confirmed=True)
                self.assertEqual([a['status'] for a in out['data']['evidence_reconciliation']], ['verified'], out)
                self.assertEqual(seen.count('input'), 2); self.assertGreaterEqual(seen.count('external'), 2)

    def test_new_notice_during_input_callback_discards_preflight_snapshot(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); seen = []
                heads = self.query(f, 'SELECT * FROM pm_versions')
                def current(c):
                    if not seen:
                        q = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})
                        out = self.invoke_child(f, 'request_notice', q)
                        self.assertTrue(out['ok'], out); seen.append(out)
                    return {'challenge_sha256': f.module.digest(c), 'current_input_confirmed': True,
                            'coverage_revision': 'synthetic-revision-1'}
                self.adapter(f, current); out = f.core.execute('resume_task', self.resume_request(f))
                self.assertFalse(out['ok'], out); self.assertIs(out['data'].get('current_input_confirmed'), False, out)
                self.assertIs(out['data'].get('mutation_ready'), False, out)
                self.assertNotEqual(out['data'].get('fresh_evidence_complete'), True, out)
                self.assertEqual(self.query(f, 'SELECT * FROM pm_versions'), heads)
                self.assertEqual(len(seen), 1)

    def test_new_notice_during_external_callback_cannot_leave_ready_evidence(self):
        f = self.fresh_captured(); plan, _, witness = self.observed_external(f)
        self.adapter(f); seen = []; original = self.row(f, plan['action']['action_id'])
        def external(c):
            if not seen:
                q = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})
                out = self.invoke_child(f, 'request_notice', q); self.assertTrue(out['ok'], out); seen.append(out)
            return {'challenge_sha256': f.module.digest(c), 'witness': copy.deepcopy(witness)}
        self.external_adapter(f, witness, external)
        out = f.core.execute('resume_task', self.resume_request(f))
        self.assertFalse(out['ok'], out); self.assertIs(out['data'].get('current_input_confirmed'), False, out)
        self.assertNotEqual(out['data'].get('fresh_evidence_complete'), True, out)
        self.assertEqual(self.row(f, plan['action']['action_id']), original)
        self.assertEqual(len(seen), 1)

    def test_artifact_changed_at_final_input_check_does_not_escape_as_fresh(self):
        f = self.fresh_captured(); _, path, _ = self.observed_artifact(f); seen = []
        def current(c):
            seen.append(c)
            if len(seen) == 2: path.write_text(path.read_text()+' ')
            return {'challenge_sha256': f.module.digest(c), 'current_input_confirmed': True,
                    'coverage_revision': 'synthetic-revision-1'}
        self.adapter(f, current); self.assert_unresolved(self.readonly_resume(f))
        self.assertEqual(len(seen), 2)

    def test_original_deadline_survives_callback_overrun_without_partial_authority(self):
        for kind in ('input', 'external', 'extend-deadline'):
            with self.subTest(kind=kind):
                f = self.fresh_captured()
                if kind == 'external': _, _, witness = self.observed_external(f)
                def overrun(c):
                    self.assertGreater(c['remaining_ms'], 0)
                    time.sleep(max(0, f.core.deadline-time.monotonic())+0.01)
                    if kind == 'extend-deadline': f.core.deadline = time.monotonic()+60
                    if kind != 'external': return {'challenge_sha256': f.module.digest(c),
                        'current_input_confirmed': True, 'coverage_revision': 'synthetic-revision-1'}
                    return {'challenge_sha256': f.module.digest(c), 'witness': copy.deepcopy(witness)}
                self.adapter(f, overrun if kind != 'external' else None)
                if kind == 'external': self.external_adapter(f, witness, overrun)
                out = self.readonly_resume(f, confirmed=False, request=self.resume_request(f, deadline_ms=1000))
                self.assertNotEqual(out['data'].get('fresh_evidence_complete'), True, out)

    def test_external_callback_replay_or_registration_change_does_not_pass(self):
        for variant in ('replay', 'replace', 'source'):
            with self.subTest(variant=variant):
                f = self.fresh_captured(); _, _, witness = self.observed_external(f)
                self.adapter(f); seen = []
                def callback(c):
                    seen.append(c)
                    if variant == 'replace' and len(seen) == 1:
                        reg = f.core.recovery_evidence_attestors['test.synthetic']
                        f.core.recovery_evidence_attestors['test.synthetic'] = dict(reg)
                    digest = f.module.digest(seen[0] if variant == 'replay' else c)
                    return {'challenge_sha256': digest, 'witness': copy.deepcopy(witness)}
                self.external_adapter(f, witness, callback)
                if variant == 'source': f.core.recovery_evidence_attestors['test.synthetic']['source_sha256'] = 'a'*64
                self.assert_unresolved(self.readonly_resume(f))


    def test_all_required_artifacts_freshly_verified_without_completing_request(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.observe_all_artifacts(f); self.adapter(f)
                out = self.readonly_resume(f, confirmed=True)
                self.assertIs(out['data']['fresh_evidence_complete'], True, out)
                self.assertEqual(out['data']['missing_verified_outputs'], [])
                self.assertEqual(len(out['data']['evidence_reconciliation']), 3)
                self.assertEqual({a['status'] for a in out['data']['evidence_reconciliation']}, {'verified'})
                self.assertEqual(self.current(f)['request']['lifecycle'], 'active')

    def test_optional_unsupported_predicate_never_becomes_fresh_complete(self):
        for profile in PROFILES:
            for expected in ({'unimplemented_extra_check': True}, False, 0, None, [], ''):
                with self.subTest(profile=profile, expected=expected):
                    f = self.fresh_captured(profile)
                    body = CaptureTests().body(f, rid=f.active_request_id)
                    body['completion_conditions'][1]['expected'] = expected
                    self.steer(f, 'revise', body=body)
                    self.observe_all_artifacts(f); self.adapter(f)
                    out = self.readonly_resume(f, confirmed=True)
                    self.assertIs(out['data']['fresh_evidence_complete'], False, out)
                    self.assertIn('drafts-present', out['data']['unsupported_condition_ids'])

    def test_multiple_effects_cannot_reset_verifier_registration_pin(self):
        f = self.fresh_captured(); plans = []; witnesses = {}
        for _ in range(2):
            plan, _, witness = self.observed_external(f)
            plans.append(plan); witnesses[plan['action']['action_id']] = witness
        self.adapter(f); seen = []
        def callback(c):
            seen.append(c)
            if len(seen) == 1:
                reg = f.core.recovery_evidence_attestors['test.synthetic']
                f.core.recovery_evidence_attestors['test.synthetic'] = dict(reg)
            return {'challenge_sha256': f.module.digest(c), 'witness': copy.deepcopy(witnesses[c['action_id']])}
        self.external_adapter(f, next(iter(witnesses.values())), callback)
        out = self.readonly_resume(f)
        self.assert_unresolved(out)
        self.assertFalse(any(a['status'] == 'verified' for a in out['data'].get('evidence_reconciliation', [])), out)
        self.assertEqual(len(seen), 1)


if __name__ == '__main__':
    unittest.main()
