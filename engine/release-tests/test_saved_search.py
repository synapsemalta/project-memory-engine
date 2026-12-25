# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only recall against disposable stores; never a native user approval."""
import copy
import json
import uuid
from unittest import mock

from test_v620_m1 import M1Fixture
from test_v620_m2_context_05c import Context05CTests
from test_v620_m2_capture import CaptureTests
from test_v610_workers import WorkerTests


class SavedSearchTests(M1Fixture):
    for _name, _fn in vars(Context05CTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def search_request(self, f, **kw):
        discovered = f.core.execute('discover', {'api_version': 2, 'request_id': str(uuid.uuid4())})
        tree = next(t for t in discovered['data']['registered_worktrees'] if t['worktree_id'] == 'WT-main')
        return {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2,
                'worktree_id': tree['worktree_id'], 'expected_worktree_sha256': tree['observation_sha256'],
                'query': 'Optional exact source used by this workflow', 'intent': 'conceptual', **kw}

    def search(self, f, **kw):
        request = self.search_request(f, **kw)
        before = self.sqlstate(f)
        with mock.patch.object(f.core, 'recovery_input_attestor', {
                'attest': mock.Mock(side_effect=AssertionError('Ordinary search must not ask for confirmation'))}, create=True):
            result = f.core.execute('search_memory', request)
        self.assertEqual(before, self.sqlstate(f), 'Search changed a database')
        self.assertFalse(result['data']['mutation_ready'])
        self.assertFalse(result['durable_committed'])
        self.assertFalse(result['continuity_committed'])
        self.assertIsNone(result['data'].get('context_id'))
        return result

    def test_saved_recall_needs_no_form_or_mutation_context(self):
        f = self.seeded()
        result = self.search(f)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['status'], 'saved_knowledge_search')
        self.assertTrue(result['data']['read_only'])
        self.assertIn('KNOWLEDGE-A', {item['id'] for item in result['data']['relevant']})
        self.assertFalse(result['data']['current_input_confirmed'])

    def test_pending_input_is_preserved_and_does_not_block_saved_knowledge(self):
        f = self.seeded()
        CaptureTests().observe(f)
        before = CaptureTests().status(f)['data']['pending_event_ids']
        self.assertTrue(before)
        result = self.search(f)
        self.assertTrue(result['ok'], result)
        self.assertEqual(before, CaptureTests().status(f)['data']['pending_event_ids'])
        self.assertFalse(result['data']['request_state_checked'])

    def test_no_task_binding_is_created_for_a_new_chat(self):
        f = self.seeded()
        f.identity2['host_session_key'] = 'codex:new-read-only-chat'
        result = self.search(f)
        self.assertTrue(result['ok'], result)

    def test_foreign_project_epoch_worktree_or_fingerprint_refuse(self):
        for change, code in [({'project_id': 'foreign-project'}, 'SCOPE_MISMATCH'),
                             ({'store_epoch': 'foreign-epoch'}, 'EPOCH_CHANGED'),
                             ({'worktree_id': 'foreign-worktree'}, 'SCOPE_MISMATCH'),
                             ({'expected_worktree_sha256': '0'*64}, 'REBASE_REQUIRED')]:
            with self.subTest(change=change):
                f = self.seeded()
                result = self.search(f, **change)
                self.assertFalse(result['ok'], result)
                self.assertEqual(result['error']['code'], code)

    def test_caller_cannot_turn_read_results_into_mutation_authority(self):
        f = self.seeded()
        request = self.search_request(f, current_input_confirmed=True)
        before = self.sqlstate(f)
        result = f.core.execute('search_memory', request)
        self.assertFalse(result['ok'], result)
        self.assertEqual(result['error']['code'], 'VALIDATION_ERROR')
        self.assertEqual(before, self.sqlstate(f))
        request = self.prepare_request(f)
        f.core.recovery_input_attestor = None
        result = f.core.execute('prepare_context', request)
        self.assertFalse(result['ok'], result)
        self.assertFalse(result['data']['mutation_ready'])

    def test_captured_request_is_not_exposed_as_saved_knowledge(self):
        f = self.seeded()
        result = self.search(f, query=f.active_request_id, intent='exact')
        self.assertTrue(result['ok'], result)
        returned = result['data']['required'] + result['data']['relevant']
        self.assertNotIn(f.active_request_id, {item['id'] for item in returned})

    def test_exact_saved_record_can_be_retrieved_without_a_ticket(self):
        f = self.seeded()
        result = self.search(f, intent='exact', exact_refs=[{'kind': 'task', 'id': 'KNOWLEDGE-A'}])
        self.assertTrue(result['ok'], result)
        self.assertEqual([item['id'] for item in result['data']['relevant']], ['KNOWLEDGE-A'])

    def test_budget_failure_returns_no_partial_records_or_context(self):
        # 6.7.4: no refusal. 7.7.1: every rule comes in full past a budget too small for it (budget_note says so),
        # none is clipped or cut to a line, the results get the budget sent on top, and no context comes with it.
        f = self.seeded(long_rule=True)
        result = self.search(f, budget={'max_bytes': 2048})
        self.assertTrue(result['ok'], result)
        data = result['data']
        self.assertEqual(data['required_view']['mode'], 'full')
        self.assertEqual({x['id'] for x in data['required']}, {'POLICY-A', 'POLICY-B'})
        self.assertFalse(any(x.get('indexed') for x in data['required']))
        self.assertTrue(all('body' in x['content'] for x in data['required']))
        self.assertIsNone(data.get('context_id'))
        self.assertEqual(data['budget_note']['requested_max_bytes'], 2048)

    def test_vector_retrieval_runs_without_confirmation_or_new_task(self):
        f = WorkerTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.enable_provider()
        self.assertTrue(f.commit([f.mutation(record_id='SEMANTIC-SOURCE')])['ok'])
        f.worker()
        f.identity2 = {k: f.identity[k] for k in ('project_id', 'store_epoch', 'host_session_key', 'agent_id')}
        migrated = f.core.execute('migrate_project', {'api_version': 2,
            'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()), **f.identity2,
            'confirmed': True, 'quiesced': True, 'deadline_ms': 30000})
        self.assertTrue(migrated['ok'], migrated)
        f.identity2['host_session_key'] = 'codex:unbound-read-chat'
        result = self.search(f, query='A concept with different words', intent='conceptual')
        self.assertTrue(result['ok'], result)
        self.assertTrue(result['data']['retrieval']['provider_called'])
        self.assertEqual(result['data']['retrieval']['semantic_status'], 'available')
        self.assertIn('SEMANTIC-SOURCE', {item['id'] for item in result['data']['relevant']})
