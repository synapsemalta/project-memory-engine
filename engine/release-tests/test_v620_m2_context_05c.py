# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Retained05C safety cases, updated for complete M2 request-bound baselines.

The trusted callback is synthetic and application-registered. These tests claim
neither native host coverage nor complete request recovery/source-write support.
"""
from test_v620_m1 import M1Fixture
from test_v620_m2_recovery_05b import Recovery05BTests
from test_v620_m2_bootstrap import BootstrapTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions import PROFILES
import copy
import json
import os
import time
import unittest
import uuid
from unittest import mock


class Context05CTests(M1Fixture):
    for _name, _fn in vars(Recovery05BTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def prepare_request(self, f, **kw):
        q = self.resume_request(f, query='Current weekly batch and all governing knowledge',
            intent='implementation', max_records=8, active_request_ref=copy.deepcopy(self.current(f)['ref']))
        q.update(kw)
        return q

    def reset_request(self, f, **kw):
        return {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
            **f.identity2, 'task_run_id': f.identity['task_run_id'],
            'context_generation': f.identity['context_generation'],
            'previous_context_generation': f.identity['context_generation'],
            'reason': 'compaction', 'deadline_ms': 10000, **kw}

    def business(self, f):
        return {table: self.query(f, 'SELECT * FROM '+table) for table in (
            'pm_records', 'pm_versions', 'pm_input_events', 'pm_request_bindings',
            'pm_request_actions', 'pm_jobs')}

    def task(self, f):
        return self.query(f, 'SELECT * FROM pm_task_runs WHERE task_run_id=?',
                          (f.identity['task_run_id'],))[0]

    def context(self, f, cid):
        return self.query(f, 'SELECT * FROM pm_contexts WHERE context_id=?', (cid,))[0]

    def record_context(self, case, f, out):
        path = os.environ.get('PM_M2_CONTEXT_05C_OBSERVATIONS')
        if path:
            with open(path, 'a') as stream:
                stream.write(json.dumps({'case': case, 'profile': f.core.profile(), 'response': out})+'\n')

    def prepared(self, f, **kw):
        before = self.business(f)
        out = f.core.execute('prepare_context', self.prepare_request(f, **kw))
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['status'], 'context_prepared', out)
        d = out['data']
        for key in ('context_prepared', 'required_complete', 'current_input_confirmed', 'mutation_ready', 'recovery_complete'):
            self.assertIs(d.get(key), True, out)
        for key in ('effect_executed', 'external_action_authorized'):
            self.assertIs(d.get(key), False, out)
        self.assertEqual(d.get('mutation_context_id'), d['context_id'], out)
        self.assertEqual(d.get('completion_state'), 'unverified', out)
        self.assertTrue(d.get('context_id'), out)
        self.assertEqual(before, self.business(f))
        self.assertIsInstance(d.get('fresh_evidence'), dict, out)
        observation = json.loads(self.context(f, d['context_id'])['continuity_observation_json'])
        self.assertEqual(observation['evidence_reconciliation'], d['fresh_evidence'])
        self.assertEqual(self.task(f)['baseline_required'], 0)
        self.assertEqual(self.task(f)['request_recovered_generation'], f.identity['context_generation'])
        self.assertEqual(self.context(f, d['context_id'])['required_complete'], 1)
        self.record_context('prepared', f, out)
        return out

    def refused_prepare(self, f, request=None, code=None):
        contexts = self.query(f, 'SELECT * FROM pm_contexts')
        out = f.core.execute('prepare_context', request or self.prepare_request(f))
        self.assertFalse(out['ok'], out)
        if code: self.assertEqual(out['error']['code'], code, out)
        self.assertIsNot(out['data'].get('mutation_ready'), True, out)
        self.assertIsNot(out['data'].get('recovery_complete'), True, out)
        self.assertIsNone(out['data'].get('context_id'), out)
        self.assertEqual(contexts, self.query(f, 'SELECT * FROM pm_contexts'))
        self.record_context('refused', f, out)
        return out

    def seeded(self, profile='local-direct', *, long_rule=False):
        # Create valid source through the supported R7 API BEFORE v8 migration.
        # Historical seed provenance stays distinct from current API-2 source evidence.
        f = self.fixture(profile, migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        f.core.approval_attestor = lambda mutation, actor: {
            'approved': True, 'actor': 'synthetic fixture human', 'source_ref': 'fixture:explicit-seed'}
        c = f.core.execute('prepare_context', f.req(query='Seed governed knowledge'))
        self.assertTrue(c['ok'], c)
        muts = [
            {'action': 'create', 'kind': 'constraint', 'id': 'POLICY-A', 'expected_version': 0,
             'status': 'accepted', 'content': {'summary': 'Retain exact weekly scope',
             'body': ('Preserve dates and original operation keys. '*400 if long_rule else
                      'Preserve 21 to 27 September and original operation keys.')}},
            {'action': 'create', 'kind': 'decision', 'id': 'POLICY-B', 'expected_version': 0,
             'status': 'accepted', 'content': {'summary': 'Other mandatory policy', 'body': 'Never equate an old receipt with completion.'}},
            {'action': 'create', 'kind': 'task', 'id': 'KNOWLEDGE-A', 'expected_version': 0,
             'content': {'summary': 'Optional exact source used by this workflow'}}]
        saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()),
            context_id=c['data']['context_id'], mutations=muts))
        self.assertTrue(saved['ok'], saved)
        migrated = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(migrated['ok'], migrated)
        f.identity2['host_session_key'] = 'portable:bootstrap-A'
        BootstrapTests().opened(f)
        capture = CaptureTests(); capture.observe(f)
        q = capture.capture_request(f); out = f.core.execute('request_capture', q)
        self.assertTrue(out['ok'], out)
        f.active_request_id = q['structured_request']['active_request_id']
        self.adapter(f)
        return f

    def test_complete_context_keeps_exact_intent_and_required_knowledge(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.seeded(profile); expected = self.current(f)
                out = self.prepared(f, query='unrelated selective query', max_records=0)
                d = out['data']; self.assertEqual(d['selected_request']['request'], expected['request']); self.assertEqual(d['selected_request']['ref'], expected['ref'])
                self.assertEqual({x['id'] for x in d['required']}, {'POLICY-A', 'POLICY-B'})
                self.assertEqual(d['selected_request']['request']['date_scope']['start'], '2026-09-21')
                self.assertEqual(d['selected_request']['request']['date_scope']['end'], '2026-09-27')
                row = self.context(f, d['context_id'])
                saved = json.loads(row['continuity_observation_json'])
                self.assertEqual(saved['context_kind'], 'request_mutation_m2')
                self.assertEqual(saved['request_manifest']['request'], expected['request'])
                self.assertEqual(saved['request_manifest']['active_request_ref'], expected['ref'])
                self.assertEqual(row['context_generation'], f.identity['context_generation'])

    def test_budget_overflow_never_registers_clipped_required_or_request_context(self):
        # 6.7.4: a budget too small for the must-haves gets them in full past it (with a
        # budget_note), never clipped; the refusal remains past the 262,144-byte ceiling.
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.seeded(profile, long_rule=True)
                out = self.prepared(f, budget={'max_bytes': 2048})
                note = out['data']['budget_note']
                self.assertEqual(note['requested_max_bytes'], 2048)
                self.assertLessEqual(len(f.module.canonical(out).encode()), note['granted_max_bytes'])
                rule = next(x for x in out['data']['required'] if x['id'] == 'POLICY-A')
                self.assertEqual(rule['content']['body'], 'Preserve dates and original operation keys. '*400)
                full = self.prepared(f)
                rule = next(x for x in full['data']['required'] if x['id'] == 'POLICY-A')
                self.assertEqual(rule['content']['body'], 'Preserve dates and original operation keys. '*400)

    def test_exact_missing_or_wrong_version_knowledge_refuses(self):
        for profile in PROFILES:
            for ref in ({'kind': 'task', 'id': 'absent', 'version': 1},
                        {'kind': 'task', 'id': 'KNOWLEDGE-A', 'version': 99}):
                with self.subTest(profile=profile, ref=ref):
                    f = self.seeded(profile)
                    self.refused_prepare(f, self.prepare_request(f, intent='exact', exact_refs=[ref]))
        f = self.seeded()
        out = self.prepared(f, intent='exact', exact_refs=[{'kind': 'task', 'id': 'KNOWLEDGE-A', 'version': 1}])
        self.assertIn('KNOWLEDGE-A', {x['id'] for x in out['data']['relevant']})

    def test_no_attestor_or_caller_resume_result_can_grant_context(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                self.refused_prepare(f)
                self.adapter(f); previous = f.core.execute('resume_task', self.resume_request(f))
                self.assertTrue(previous['data']['current_input_confirmed'])
                del f.core.recovery_input_attestor
                for injected in ({'current_input_confirmed': True}, {'resume_result': previous},
                                 {'recovery_complete': True}, {'input_confirmation': previous['data']['input_confirmation']}):
                    self.refused_prepare(f, self.prepare_request(f, **injected), 'VALIDATION_ERROR')
                self.refused_prepare(f)

    def test_fresh_callbacks_are_two_phases_and_not_reused_from_resume(self):
        f = self.fresh_captured(); calls = self.adapter(f)
        old = f.core.execute('resume_task', self.resume_request(f)); self.assertTrue(old['ok']); self.assertFalse(old['data']['mutation_ready'])
        before = copy.deepcopy(calls); out = self.prepared(f)
        self.assertEqual(len(calls), 4)
        self.assertNotEqual(before[0]['invocation_nonce'], calls[2]['invocation_nonce'])
        self.assertEqual(calls[2]['selected_request_ref'], self.current(f)['ref'])
        self.assertNotEqual(calls[2]['phase'], calls[3]['phase'])
        self.assertEqual(out['data']['request_manifest']['input_confirmation']['adapter_qualification'], 'unqualified')

    def test_new_input_between_confirmation_and_registration_blocks_context(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f); fired = []
                def race(name, core, details):
                    if name == 'm2_context_confirmation_prepared' and not fired:
                        fired.append(True); CaptureTests().observe(f)
                f.core.fault_hook = race
                self.refused_prepare(f)
                self.assertTrue(fired)
                self.assertTrue(self.query(f, "SELECT * FROM pm_input_events WHERE state='pending'"))

    def test_changed_intent_between_snapshot_and_registration_refuses(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f); request = self.prepare_request(f); fired = []
                def race(name, core, details):
                    if name == 'm2_context_snapshot_prepared' and not fired:
                        fired.append(True); self.steer(f, 'pause')
                f.core.fault_hook = race; self.refused_prepare(f, request)
                self.assertTrue(fired); self.assertEqual(self.current(f)['request']['lifecycle'], 'paused')

    def test_pending_bound_disk_and_owner_unbound_input_refuse_without_adapters(self):
        for profile in PROFILES:
            for kind in ('bound', 'disk', 'unbound'):
                with self.subTest(profile=profile, kind=kind):
                    f = self.fresh_captured(profile); calls = self.adapter(f); request = self.prepare_request(f)
                    q = self.notice(f, observation=({'task_run_id': f.identity['task_run_id']} if kind != 'unbound' else {}))
                    if kind == 'disk':
                        with mock.patch.object(f.core, 'connection', side_effect=OSError('synthetic outage')):
                            notice = f.core.execute('request_notice', q)
                        self.assertTrue(notice['notice_persisted'])
                    else: self.assertTrue(f.core.execute('request_notice', q)['ok'])
                    self.refused_prepare(f, request, 'REQUEST_CAPTURE_PENDING')
                    self.assertEqual(calls, [])

    def test_missing_ambiguous_paused_cancelled_request_never_yields_context(self):
        for mode in ('unselected', 'pause', 'cancel'):
            with self.subTest(mode=mode):
                f = self.fresh_captured(); self.adapter(f); req = self.prepare_request(f)
                if mode == 'unselected': self.select_request(f, f.active_request_id, False)
                else: self.steer(f, mode)
                self.refused_prepare(f, req)

    def test_foreign_owner_epoch_run_and_generation_do_not_leak_intent(self):
        for field, value in (('host_session_key', 'portable:foreign'), ('agent_id', 'foreign'),
                             ('store_epoch', str(uuid.uuid4())), ('task_run_id', str(uuid.uuid4())),
                             ('context_generation', 99)):
            with self.subTest(field=field):
                f = self.fresh_captured(); calls = self.adapter(f)
                out = self.refused_prepare(f, self.prepare_request(f, **{field: value}))
                self.assertIsNone(out['data'].get('selected_request'))
                self.assertEqual(calls, [])

    def test_stale_request_reference_and_cross_task_reference_refuse(self):
        for field in ('id', 'intent_revision', 'record_version', 'input_revision', 'binding_revision'):
            with self.subTest(field=field):
                f = self.fresh_captured(); self.adapter(f); q = self.prepare_request(f)
                if field == 'id': q['active_request_ref'][field] = 'REQ-'+str(uuid.uuid4())
                else: q['active_request_ref'][field] += 1
                self.refused_prepare(f, q)

    def test_bad_input_witness_and_coverage_movement_never_register(self):
        for kind in ('false', 'stale', 'coverage-change', 'exception'):
            with self.subTest(kind=kind):
                f = self.fresh_captured(); count = []
                def callback(c):
                    count.append(c)
                    if kind == 'exception': raise OSError('synthetic unavailable input')
                    return {'challenge_sha256': ('0'*64 if kind == 'stale' else f.module.digest(c)),
                            'current_input_confirmed': kind != 'false',
                            'coverage_revision': str(len(count)) if kind == 'coverage-change' else 'stable'}
                self.adapter(f, callback); self.refused_prepare(f)

    def test_input_callbacks_run_outside_database_and_ingress_guards(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); observed = []
                def callback(c):
                    out = self.invoke_child(f, 'request_status', CaptureTests().req(f))
                    self.assertTrue(out['ok'], out); observed.append(out)
                    return {'challenge_sha256': f.module.digest(c), 'current_input_confirmed': True, 'coverage_revision': 'stable'}
                self.adapter(f, callback); self.prepared(f); self.assertEqual(len(observed), 2)

    def test_recorded_artifact_rechecked_and_changed_bytes_not_reported_fresh(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); plan, path, _ = self.observed_artifact(f); self.adapter(f)
                out = self.prepared(f)
                self.assertEqual(next(x for x in out['data']['fresh_evidence']['evidence_reconciliation'] if x['action_id'] == plan['action']['action_id'])['status'], 'verified')
                path.write_text('{}')
                out = self.prepared(f)
                item = next(x for x in out['data']['fresh_evidence']['evidence_reconciliation'] if x['action_id'] == plan['action']['action_id'])
                self.assertNotEqual(item['status'], 'verified'); self.assertIs(item['may_resend'], False)

    def test_pending_unknown_effect_stays_explicit_and_keeps_original_key(self):
        f = self.fresh_captured(); plan, _ = self.reserve(f, typ='external_operation'); self.adapter(f)
        out = self.prepared(f)
        item = next(x for x in out['data']['fresh_evidence']['evidence_reconciliation'] if x['action_id'] == plan['action']['action_id'])
        self.assertIs(item['may_resend'], False)
        self.assertEqual(item['external_key'], plan['action']['external_key'])
        self.assertIs(out['data']['fresh_evidence']['fresh_evidence_complete'], False)

    def test_original_deadline_cannot_be_extended_by_callback(self):
        for extend in (False, True):
            with self.subTest(extend=extend):
                f = self.fresh_captured()
                def callback(c):
                    time.sleep(max(0, f.core.deadline-time.monotonic())+0.01)
                    if extend: f.core.deadline = time.monotonic()+60
                    return {'challenge_sha256': f.module.digest(c), 'current_input_confirmed': True, 'coverage_revision': 'stable'}
                self.adapter(f, callback)
                self.refused_prepare(f, self.prepare_request(f, deadline_ms=1000), 'STORAGE_BUSY')

    def test_registration_failure_rolls_back_ticket_and_preserves_baseline_requirement(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f)
                def fail(name, core, details):
                    if name == 'm2_context_registered': raise OSError('synthetic precommit failure')
                f.core.fault_hook = fail; self.refused_prepare(f)
                self.assertEqual(self.task(f)['baseline_required'], 1)

    def test_prepared_context_does_not_enable_later_operations(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f); out = self.prepared(f); before = self.sqlstate(f)
                for op in ('commit_memory', 'request_complete', 'checkpoint_task', 'jobs_run', 'memory_changes', 'expand_records'):
                    r = f.core.execute(op, self.request(f, context_id=out['data']['context_id']))
                    self.assertFalse(r['ok'], r); self.assertIsNot(r['data'].get('mutation_ready'), True)
                self.assertEqual(self.sqlstate(f), before)

    def test_reset_increments_once_revokes_contexts_and_preserves_request_business(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f)
                contexts = [self.prepared(f)['data']['context_id'] for _ in range(2)]
                before = self.business(f); req = self.reset_request(f); out = f.core.execute('context_reset', req)
                self.assertTrue(out['ok'], out); self.assert_receipt(f, out)
                self.assertEqual(out['data']['context_generation'], 1)
                self.assertEqual(self.task(f)['context_generation'], 1)
                self.assertEqual(self.task(f)['baseline_required'], 1)
                self.assertIsNone(self.task(f)['request_recovered_generation'])
                after=self.business(f)
                self.assertEqual({k:v for k,v in before.items() if k!='pm_jobs'},{k:v for k,v in after.items() if k!='pm_jobs'})
                original_ids={j['job_id'] for j in before['pm_jobs']}
                self.assertEqual([j for j in after['pm_jobs'] if j['job_id'] in original_ids],before['pm_jobs'])
                new_jobs=[j for j in after['pm_jobs'] if j['job_id'] not in original_ids]
                self.assertEqual(len(new_jobs),1);self.assertEqual(new_jobs[0]['kind'],'continuity_delivery')
                self.assertEqual(new_jobs[0]['receipt_id'],out['receipt_id'])
                self.assertEqual(out['data']['follow_up']['job_ids'],[new_jobs[0]['job_id']])
                for cid in contexts: self.assertIsNotNone(self.context(f, cid)['revoked_at_ms'])
                old = self.sqlstate(f)
                again = f.core.execute('context_reset', {**req, 'request_id': str(uuid.uuid4())})
                self.assertTrue(again['ok'], again); self.assertEqual(again['receipt_id'], out['receipt_id'])
                self.assertEqual(again['data']['persisted_operation_result'], out['data']['persisted_operation_result'])
                self.assertEqual(old, self.sqlstate(f))

    def test_reset_replay_after_later_generation_preserves_old_exact_effect(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); req = self.reset_request(f); first = f.core.execute('context_reset', req)
                self.assertTrue(first['ok'], first); f.identity['context_generation'] = 1
                second = f.core.execute('context_reset', self.reset_request(f, reason='uncertain'))
                self.assertTrue(second['ok'], second); self.assertEqual(self.task(f)['context_generation'], 2)
                before = self.sqlstate(f); replay = f.core.execute('context_reset', {**req, 'request_id': str(uuid.uuid4())})
                self.assertTrue(replay['ok'], replay); self.assert_receipt(f, replay)
                self.assertEqual(replay['receipt_id'], first['receipt_id'])
                self.assertEqual(replay['data']['persisted_operation_result'], first['data']['persisted_operation_result'])
                self.assertEqual(self.sqlstate(f), before)

    def test_reset_same_host_event_is_deduplicated_but_new_event_increments(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                first = f.core.execute('context_reset', self.reset_request(f, observed_host_generation=7))
                self.assertTrue(first['ok'], first); f.identity['context_generation'] = 1
                repeated = f.core.execute('context_reset', self.reset_request(f, observed_host_generation=7))
                self.assertTrue(repeated['ok'], repeated); self.assertEqual(self.task(f)['context_generation'], 1)
                self.assertTrue(repeated['data']['persisted_operation_result']['deduplicated_host_event'])
                out = f.core.execute('context_reset', self.reset_request(f, observed_host_generation=8))
                self.assertTrue(out['ok'], out); self.assertEqual(self.task(f)['context_generation'], 2)

    def test_reset_rejects_conflicting_operation_reuse_and_stale_generation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); req = self.reset_request(f)
                self.assertTrue(f.core.execute('context_reset', req)['ok']); before = self.sqlstate(f)
                for changed in ({**req, 'reason': 'uncertain'}, self.reset_request(f)):
                    out = f.core.execute('context_reset', changed); self.assertFalse(out['ok'], out)
                self.assertEqual(self.sqlstate(f), before)

    def test_reset_foreign_owner_run_epoch_and_reserved_operation_refuse(self):
        for field, value in (('host_session_key', 'portable:foreign'), ('agent_id', 'foreign'),
                             ('task_run_id', str(uuid.uuid4())), ('store_epoch', str(uuid.uuid4()))):
            with self.subTest(field=field):
                f = self.fresh_captured(); before = self.sqlstate(f)
                out = f.core.execute('context_reset', self.reset_request(f, **{field: value}))
                self.assertFalse(out['ok'], out); self.assertIsNone(out.get('receipt_id'))
                self.assertEqual(before, self.sqlstate(f))
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); plan, _ = self.reserve(f); before = self.sqlstate(f)
                out = f.core.execute('context_reset', self.reset_request(f, operation_id=plan['action']['original_operation_id']))
                self.assertFalse(out['ok'], out); self.assertEqual(before, self.sqlstate(f))

    def test_reset_preserves_pending_input_and_requires_fresh_capture_afterward(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); q = self.prepare_request(f); CaptureTests().observe(f)
                inputs = self.query(f, 'SELECT * FROM pm_input_events'); req = self.reset_request(f)
                out = f.core.execute('context_reset', req); self.assertTrue(out['ok'], out)
                self.assertEqual(inputs, self.query(f, 'SELECT * FROM pm_input_events'))
                f.identity['context_generation'] = 1; q['context_generation'] = 1
                self.adapter(f); self.refused_prepare(f, q, 'REQUEST_CAPTURE_PENDING')

    def test_reset_without_captured_request_still_revokes_generation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                b = BootstrapTests(); self.addCleanup(b.doCleanups); f = b.fresh(profile); b.opened(f)
                out = f.core.execute('context_reset', self.reset_request(f)); self.assertTrue(out['ok'], out)
                self.assertEqual(self.task(f)['context_generation'], 1)
                self.assertEqual(self.query(f, 'SELECT * FROM pm_request_bindings'), [])

    def test_reset_precommit_fault_rolls_back_generation_receipt_and_revocation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f); self.prepared(f); before = self.sqlstate(f)
                def fail(name, core, details):
                    if name == 'm2_context_reset_written': raise OSError('synthetic before-commit fault')
                f.core.fault_hook = fail; out = f.core.execute('context_reset', self.reset_request(f))
                self.assertFalse(out['ok'], out); self.assertIs(out['durable_committed'], False)
                self.assertEqual(before, self.sqlstate(f))

    def test_reset_known_commit_failure_preserves_receipt_and_same_retry(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); req = self.reset_request(f)
                def fail(name, core, details):
                    if name == 'm2_context_reset_committed': raise OSError('synthetic observer after commitment')
                f.core.fault_hook = fail; out = f.core.execute('context_reset', req)
                self.assertFalse(out['ok'], out); self.assert_receipt(f, out)
                self.assertEqual(self.task(f)['context_generation'], 1)
                f.core.fault_hook = None; before = self.sqlstate(f)
                replay = f.core.execute('context_reset', req); self.assertTrue(replay['ok'], replay)
                self.assertEqual(replay['receipt_id'], out['receipt_id']); self.assertEqual(before, self.sqlstate(f))

    def test_reset_unknown_offline_publication_does_not_invent_commitment(self):
        f = self.fresh_captured('offline-copy'); req = self.reset_request(f)
        original = f.legacy._streamed_atomic_copy; fired = []
        def uncertain(src, dest, *args, **kw):
            result = original(src, dest, *args, **kw)
            if str(dest) == str(f.db) and not fired:
                fired.append(True)
                raise f.module.PMError('COMMIT_UNKNOWN', 'synthetic replacement acknowledgement lost', commit_state='unknown')
            return result
        from compat_publication import copy_publication
        with copy_publication(f.core, uncertain):
            out = f.core.execute('context_reset', req)
        self.assertTrue(fired); self.assertFalse(out['ok'], out)
        self.assertEqual(out['commit_state'], 'unknown'); self.assertIsNone(out['durable_committed'])
        self.assertFalse(out['retry_safe']); before = self.sqlstate(f)
        replay = f.core.execute('context_reset', req); self.assertTrue(replay['ok'], replay)
        self.assertEqual(self.task(f)['context_generation'], 1); self.assertEqual(before, self.sqlstate(f))

    def test_reset_is_task_scoped_and_preserves_other_run_contexts(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f)
                original_identity = copy.deepcopy(f.identity); original_identity2 = copy.deepcopy(f.identity2)
                original_request = f.active_request_id
                old = self.prepared(f)['data']['context_id']; original_task = self.task(f)
                f.identity2['host_session_key'] = 'portable:other-run'
                BootstrapTests().opened(f, task_id='TASK-OTHER', scope={'project_id': f.identity2['project_id'],
                    'level': 'task', 'task_id': 'TASK-OTHER', 'worktree_id': 'WT-main', 'branch_ref': None, 'observed_commit': None})
                CaptureTests().observe(f); cap = CaptureTests().capture_request(f)
                cap['structured_request']['scope']['task_id'] = 'TASK-OTHER'
                captured = f.core.execute('request_capture', cap); self.assertTrue(captured['ok'], captured)
                f.active_request_id = cap['structured_request']['active_request_id']
                other = self.prepared(f)['data']['context_id']
                reset = f.core.execute('context_reset', self.reset_request(f)); self.assertTrue(reset['ok'], reset)
                self.assertIsNotNone(self.context(f, other)['revoked_at_ms'])
                self.assertIsNone(self.context(f, old)['revoked_at_ms'])
                f.identity, f.identity2, f.active_request_id = original_identity, original_identity2, original_request
                self.assertEqual(self.task(f), original_task)

    def test_reset_then_reprepare_binds_only_new_generation_without_business_authority(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f); old_request = self.prepare_request(f)
                self.prepared(f)
                out = f.core.execute('context_reset', self.reset_request(f)); self.assertTrue(out['ok'], out)
                self.refused_prepare(f, old_request, 'REBASE_REQUIRED')
                f.identity['context_generation'] = 1
                new = self.prepared(f)
                self.assertEqual(self.context(f, new['data']['context_id'])['context_generation'], 1)
                self.assertTrue(new['data']['mutation_ready']); self.assertFalse(new['data']['external_action_authorized'])


    def test_complete_envelope_budget_keeps_all_action_results_and_required_intent(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.seeded(profile)
                ids = [self.reserve(f, output=output)[0]['action']['action_id']
                       for output in self.current(f)['request']['required_outputs']]
                successes = []
                for limit in (2048, 8192, 16384, 32768, 65536):
                    before = self.query(f, 'SELECT * FROM pm_contexts')
                    out = f.core.execute('prepare_context', self.prepare_request(f, budget={'max_bytes': limit}))
                    # 6.7.4: past a too-small budget only with a note, within the room it names.
                    note = out['data'].get('budget_note')
                    self.assertLessEqual(len(f.module.canonical(out).encode()), note['granted_max_bytes'] if note else limit, out)
                    if note:self.assertEqual(note['requested_max_bytes'], limit)
                    if out['ok']:
                        successes.append(limit); d = out['data']
                        self.assertEqual({x['id'] for x in d['required']}, {'POLICY-A','POLICY-B'})
                        self.assertEqual(d['selected_request']['request'], self.current(f)['request'])
                        evidence = d['fresh_evidence']
                        self.assertEqual({x['action_id'] for x in evidence['evidence_reconciliation']}, set(ids))
                        row = self.context(f, d['context_id'])
                        self.assertEqual(json.loads(row['continuity_observation_json'])['evidence_reconciliation'], evidence)
                    else:
                        self.assertEqual(out['error']['code'], 'CONTEXT_INCOMPLETE', out)
                        self.assertIsNone(out['data'].get('context_id'))
                        self.assertEqual(before, self.query(f, 'SELECT * FROM pm_contexts'))
                self.assertIn(65536, successes)

    def test_artifact_mutation_after_budget_check_refuses_registration(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); _, path, _ = self.observed_artifact(f)
                self.adapter(f); before = self.business(f); fired = []
                def race(name, core, details):
                    if name == 'm2_context_budget_prepared' and not fired:
                        fired.append(True); path.write_text(path.read_text()+' ')
                f.core.fault_hook = race; self.refused_prepare(f)
                self.assertTrue(fired); self.assertEqual(before, self.business(f))

    def test_context_known_postcommit_observer_error_reports_registered_context(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f); before = self.business(f)
                def fail(name, core, details):
                    if name == 'm2_context_committed': raise OSError('synthetic acknowledgement failure')
                f.core.fault_hook = fail
                out = f.core.execute('prepare_context', self.prepare_request(f))
                self.assertFalse(out['ok'], out); self.assertIs(out['durable_committed'], True, out)
                self.assertEqual(out['commit_state'], 'committed'); self.assertIs(out['retry_safe'], False)
                self.assertIs(out['data']['context_prepared'], True)
                self.assertEqual(self.context(f, out['data']['context_id'])['required_complete'], 1)
                self.assertFalse(out['data']['mutation_ready']); self.assertEqual(before, self.business(f))

    def test_context_unknown_offline_publication_does_not_claim_registered_context(self):
        f = self.fresh_captured('offline-copy'); self.adapter(f); before = self.business(f)
        original = f.legacy._streamed_atomic_copy; fired = []
        def uncertain(src, dest, *args, **kw):
            result = original(src, dest, *args, **kw)
            if str(dest) == str(f.db) and not fired:
                fired.append(True)
                raise f.module.PMError('COMMIT_UNKNOWN', 'synthetic context publication uncertain', commit_state='unknown')
            return result
        from compat_publication import copy_publication
        with copy_publication(f.core, uncertain):
            out = f.core.execute('prepare_context', self.prepare_request(f))
        self.assertTrue(fired); self.assertFalse(out['ok'], out)
        self.assertEqual(out['commit_state'], 'unknown'); self.assertIsNone(out['durable_committed'])
        self.assertIsNot(out['data'].get('context_prepared'), True); self.assertIsNone(out['data'].get('context_id'))
        self.assertFalse(out['retry_safe']); self.assertFalse(out['data']['mutation_ready'])
        self.assertEqual(before, self.business(f))
        # The injected lost acknowledgement follows real publication. Stored state
        # is inspectable, but the failing response must not invent that certainty.
        self.assertEqual(len(self.query(f, 'SELECT * FROM pm_contexts')), 1)

    def test_required_policy_changed_between_snapshot_and_registration_refuses(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.seeded(profile); fired = []
                def corruption(name, core, details):
                    if name == 'm2_context_snapshot_prepared' and not fired:
                        fired.append(True)
                        CaptureTests().mutate_db(f, "UPDATE pm_records SET payload_sha256=? WHERE record_id='POLICY-A'", ('0'*64,))
                f.core.fault_hook = corruption; self.refused_prepare(f); self.assertTrue(fired)

    def test_optional_exact_dependency_changed_before_registration_refuses(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.seeded(profile); fired = []
                def corruption(name, core, details):
                    if name == 'm2_context_snapshot_prepared' and not fired:
                        fired.append(True)
                        CaptureTests().mutate_db(f, "UPDATE pm_records SET payload_sha256=? WHERE record_id='KNOWLEDGE-A'", ('0'*64,))
                f.core.fault_hook = corruption
                self.refused_prepare(f, self.prepare_request(f, intent='exact', exact_refs=[{'kind':'task','id':'KNOWLEDGE-A','version':1}]))
                self.assertTrue(fired)

    def test_scope_json_and_caller_policy_overrides_cannot_hide_required_knowledge(self):
        f = self.seeded()
        for fields in ({'scope': {'level': 'task', 'task_id': 'unrelated'}}, {'required_complete': True},
                       {'required': []}, {'request_manifest': {}}, {'mutation_context_id': 'forged'}):
            with self.subTest(fields=fields):
                self.refused_prepare(f, self.prepare_request(f, **fields), 'VALIDATION_ERROR')
        self.prepared(f, query='nothing matches', max_records=0)

    def test_ordinary_progress_reprepare_carries_new_record_without_invented_intent(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f)
                before = self.current(f); prior_context = self.prepared(f)
                plan, _ = self.reserve(f)
                observed = f.core.execute('request_progress', self.observe_req(f, plan['action']['action_id']))
                self.assertTrue(observed['ok'], observed)
                current = self.current(f); self.assertEqual(before['ref']['intent_revision'], current['ref']['intent_revision'])
                self.assertGreater(current['ref']['record_version'], before['ref']['record_version'])
                out = self.prepared(f)
                self.assertEqual(out['data']['selected_request']['ref'], current['ref'])
                self.assertEqual(out['data']['selected_request']['request']['objective'], before['request']['objective'])
                self.assertEqual(out['data']['input_set_hash'], prior_context['data']['input_set_hash'])

    def test_reset_deadline_exhausted_before_commit_rolls_back_without_fresh_budget(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); before = self.sqlstate(f); fired = []
                def expire(name, core, details):
                    if name == 'm2_context_reset_written':
                        fired.append(True); time.sleep(max(0, core.deadline-time.monotonic())+0.01)
                f.core.fault_hook = expire
                out = f.core.execute('context_reset', self.reset_request(f, deadline_ms=1000))
                self.assertTrue(fired); self.assertFalse(out['ok'], out)
                self.assertIs(out['durable_committed'], False); self.assertEqual(self.sqlstate(f), before)


    def test_fresh_reset_refuses_changed_worktree_but_exact_receipt_replay_survives(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); req = self.reset_request(f)
                original = f.core.execute('context_reset', req); self.assertTrue(original['ok'], original)
                f.identity['context_generation'] = 1
                CaptureTests().mutate_db(f, "UPDATE pm_worktrees SET observed_commit='changed-after-reset' WHERE worktree_id='WT-main'")
                before = self.sqlstate(f)
                fresh = f.core.execute('context_reset', self.reset_request(f))
                self.assertFalse(fresh['ok'], fresh); self.assertEqual(fresh['error']['code'], 'REBASE_REQUIRED')
                replay = f.core.execute('context_reset', req); self.assertTrue(replay['ok'], replay)
                self.assertEqual(replay['receipt_id'], original['receipt_id'])
                self.assertEqual(before, self.sqlstate(f))

    def test_fresh_reset_honors_current_fence_and_foreign_active_lease(self):
        for profile in PROFILES:
            for foreign in (False, True):
                with self.subTest(profile=profile, foreign=foreign):
                    f = self.fresh_captured(profile); original_identity = copy.deepcopy(f.identity)
                    original_identity2 = copy.deepcopy(f.identity2); owner = f.identity['task_run_id']
                    if foreign:
                        f.identity2['host_session_key'] = 'portable:competing-owner'
                        BootstrapTests().opened(f); owner = f.identity['task_run_id']
                        f.identity, f.identity2 = original_identity, original_identity2
                    now = int(time.time()*1000)
                    CaptureTests().mutate_db(f,
                        'INSERT INTO pm_leases(task_id,owner_task_run_id,fence,expires_at_ms,updated_at_ms) VALUES(?,?,?,?,?)',
                        ('TASK-A', owner, 3, now+90000, now))
                    before = self.sqlstate(f)
                    out = f.core.execute('context_reset', self.reset_request(f, task_fence=3 if foreign else 2))
                    self.assertFalse(out['ok'], out); self.assertEqual(before, self.sqlstate(f))
                    if not foreign:
                        good = f.core.execute('context_reset', self.reset_request(f, task_fence=3))
                        self.assertTrue(good['ok'], good); self.assertEqual(self.task(f)['context_generation'], 1)


    def test_context_deadline_at_registration_rolls_back_ticket(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f); fired = []
                def expire(name, core, details):
                    if name == 'm2_context_registered':
                        fired.append(True); time.sleep(max(0, core.deadline-time.monotonic())+0.01)
                f.core.fault_hook = expire
                self.refused_prepare(f, self.prepare_request(f, deadline_ms=1000))
                self.assertTrue(fired); self.assertEqual(self.task(f)['baseline_required'], 1)

    def test_configuration_changed_after_budget_check_refuses_context(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile); self.adapter(f); fired = []
                path = f.memory/'config.yaml'
                def change(name, core, details):
                    if name == 'm2_context_budget_prepared' and not fired:
                        fired.append(True); path.write_text(path.read_text()+'\n# Synthetic concurrent configuration publication\n')
                f.core.fault_hook = change
                self.refused_prepare(f); self.assertTrue(fired)


if __name__ == '__main__':
    unittest.main(verbosity=2)
