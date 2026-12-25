# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.0 Phase 3: labelled search tiers for unsorted checkpoint notes and past requests."""
import json
import os
import unittest
import uuid
from unittest import mock

from test_v620_m1 import M1Fixture
import test_v620_m2_capture as capture_cases
import test_v620_m2_full_recovery as recovery_cases
import test_v650_consolidation_completion as completion_cases
import test_saved_search as search_cases


def borrow(source, names=None):
    """Copy a fixture class's helpers without inheriting its tests."""
    return {name: fn for name, fn in vars(source).items()
            if callable(fn) and not name.startswith('test_') and (names is None or name in names)}


class NotesTier(M1Fixture):
    locals().update(borrow(completion_cases.ConsolidationCompletionTests))
    locals().update(borrow(search_cases.SavedSearchTests, {'search_request', 'search'}))

    def notes_fixture(self):
        f = self.fresh(2)                      # one verified checkpoint: evidence 'Observation 0'
        self.prepare(f)
        cp = recovery_cases.FullRecoveryTests.checkpoint_request(f.h, f)
        cp.update(task_fence=f.fence)
        cp['payload'].update(
            user_constraints=['Keep the violet lending card wording exactly as the person wrote it'],
            evidence=['The lighthouse library closes at 18:40 on Wednesdays'],
            last_completed='Checked the violet lending card fixture',
            provisional_hypotheses=['Maybe the violet cards expire monthly'],
            open_questions=['Do violet cards cover the lighthouse on weekends?'])
        saved = f.core.execute('checkpoint_task', cp); self.assertTrue(saved['ok'], saved)
        return f

    def notes(self, result):
        self.assertTrue(result['ok'], result)
        return result['data'].get('provisional_notes')

    def test_constraints_evidence_and_done_steps_are_found_labelled_and_read_only(self):
        f = self.notes_fixture()
        tier = self.notes(self.search(f, query='violet lending card lighthouse', intent='auto'))
        self.assertEqual(tier['authority'], 'provisional'); self.assertIn('Provisional', tier['about'])
        kinds = [item['kind'] for item in tier['items']]
        self.assertEqual(kinds[0], 'your constraint')          # constraints rank first on equal matches
        texts = {item['note'] for item in tier['items']}
        self.assertIn('The lighthouse library closes at 18:40 on Wednesdays', texts)
        self.assertIn('Checked the violet lending card fixture', texts)
        self.assertFalse({'Maybe the violet cards expire monthly', 'Do violet cards cover the lighthouse on weekends?'} & texts,
                         'hunches and open questions stay out')
        for item in tier['items']:
            self.assertEqual(item['task_id'], 'TASK-A'); self.assertRegex(item['saved'], r'^\d{4}-\d{2}-\d{2}$')
            self.assertIn(item['state'], {'unsorted', 'parked'})

    def test_sorted_notes_leave_and_kept_ones_are_labelled(self):
        f = self.notes_fixture()
        evidence = next(x for x in f.items if x['field'] == 'evidence')
        done = next(x for x in f.items if x['field'] == 'last_completed')
        self.prepare(f); self.disposition(f, items=[evidence], kind='rejected')
        self.prepare(f); self.disposition(f, items=[done], kind='kept_provisional')
        tier = self.notes(self.search(f, query='Observation captured batch dates', intent='auto'))
        texts = {item['note']: item['state'] for item in tier['items']}
        self.assertNotIn('Observation 0', texts)
        self.assertEqual(texts.get('Captured current batch dates'), 'kept_provisional')

    def test_no_match_no_query_terms_and_switched_off(self):
        f = self.notes_fixture()
        # 6.6.6 (F19): with no keyword match the most recent notes (at most 3) come back,
        # labelled as unmatched, instead of nothing; a query of only common words too.
        for query in ('zebra quantum', 'the and of'):
            tier = self.notes(self.search(f, query=query, intent='auto'))
            self.assertEqual(tier['matching'], 'recent_unmatched'); self.assertEqual(tier['matched'], 0)
            self.assertTrue(1 <= len(tier['items']) <= 3, tier); self.assertIn('may be unrelated', tier['note'])
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('  search_notes_max_items: 0\n')
        self.assertIsNone(self.notes(self.search(f, query='violet lending card', intent='auto')))

    def test_a_small_budget_trims_notes_instead_of_failing(self):
        f = self.notes_fixture()
        full = self.notes(self.search(f, query='violet lending card lighthouse', intent='auto'))
        size = len(json.dumps(self.search(f, query='violet lending card lighthouse', intent='auto')).encode())
        tight = self.search(f, query='violet lending card lighthouse', intent='auto', budget={'max_bytes': size + 1000})
        self.assertTrue(tight['ok'], tight)
        trimmed = self.notes(tight)
        if trimmed is not None:
            self.assertLessEqual(len(trimmed['items']), len(full['items']))
            self.assertEqual(len(trimmed['items']) + trimmed['omitted_for_size'], len(full['items']))


class PastRequestsTier(M1Fixture):
    locals().update(borrow(capture_cases.CaptureTests))
    locals().update(borrow(search_cases.SavedSearchTests, {'search_request', 'search'}))

    def provider_fixture(self):
        f = self.fixture('local-direct')
        config = f.memory / 'config.yaml'
        config.write_text(config.read_text(encoding='utf-8').replace('mode: off', 'mode: auto', 1), encoding='utf-8')
        f.core.provider = lambda texts, identity, timeout: [[1.0, 0.0, 0.5] for _ in texts]
        return f

    def run_jobs(self, f, receipt):
        out = f.core.execute('jobs_run', self.req(f, operation_id=str(uuid.uuid4()), context_generation=f.identity['context_generation'],
                                                  receipt_id=receipt, max_jobs=10, once=True))
        self.assertTrue(out['ok'], out); return out

    def test_capture_queues_only_the_safe_summary_for_embedding(self):
        f = self.provider_fixture(); req, out = self.capture(f)
        jobs = self.query(f, "SELECT kind,payload_json FROM pm_jobs WHERE receipt_id=? AND kind='embedding'", (out['receipt_id'],))
        self.assertEqual(len(jobs), 1)
        text = json.loads(jobs[0]['payload_json'])['text']
        self.assertEqual(json.loads(text), {'kind': 'task', 'content': {'summary': req['structured_request']['objective']}})
        self.assertNotIn('completion_conditions', text); self.assertNotIn('date_scope', text)

    def test_embeddings_off_queue_nothing_for_requests(self):
        f = self.fixture('local-direct'); _, out = self.capture(f)
        self.assertEqual(self.query(f, "SELECT kind FROM pm_jobs WHERE receipt_id=?", (out['receipt_id'],)),
                         [{'kind': 'projection_refresh'}])

    def test_past_request_is_found_by_keyword_and_meaning_but_never_as_knowledge(self):
        f = self.provider_fixture(); req, out = self.capture(f); rid = req['structured_request']['active_request_id']
        self.run_jobs(f, out['receipt_id'])
        self.assertEqual(len(self.query(f, "SELECT * FROM pm_vectors WHERE kind='task' AND record_id=?", (rid,))), 1)
        lexical = self.search(f, query='weekly batch', intent='auto')
        self.assertTrue(lexical['ok'], lexical)
        tier = lexical['data']['past_requests']
        self.assertEqual(tier['authority'], 'history'); self.assertIn('never current instructions', tier['about'])
        self.assertEqual([item['request_id'] for item in tier['items']], [rid])
        self.assertEqual(tier['items'][0]['summary'], req['structured_request']['objective'])
        self.assertNotIn(rid, {x['id'] for x in lexical['data']['relevant'] + lexical['data']['required']})
        semantic = self.search(f, query='completely different words about nothing', intent='conceptual')
        self.assertEqual(semantic['data']['past_requests']['semantic_status'], 'available')
        self.assertIn(rid, [item['request_id'] for item in semantic['data']['past_requests']['items']])

    def test_a_same_summary_revision_keeps_its_vector_and_queues_nothing(self):
        f = self.provider_fixture(); req, out = self.capture(f); rid = req['structured_request']['active_request_id']
        self.run_jobs(f, out['receipt_id'])
        body = dict(req['structured_request'])
        _, again = self.capture(f, mode='revise', rid=rid, body=body)
        self.assertEqual(self.query(f, "SELECT kind FROM pm_jobs WHERE receipt_id=? AND kind='embedding'", (again['receipt_id'],)), [])
        self.assertEqual(len(self.query(f, "SELECT * FROM pm_vectors WHERE kind='task' AND record_id=?", (rid,))), 1)
        job = self.query(f, "SELECT state FROM pm_jobs WHERE receipt_id=? AND kind='embedding'", (out['receipt_id'],))
        self.assertEqual(job, [{'state': 'succeeded'}])

    def test_housekeeping_embeds_the_request_summary_after_capture(self):
        f = self.provider_fixture()
        # 7.0.2: the longest housekeeping time the settings allow (5 s). The default (1 s, or as long as the save
        # took, up to 4 s) ran out on a busy machine before the embedding job; alone the test passes in 2.4 s.
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  housekeeping_deadline_ms: 5000\n')
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_HOUSEKEEPING': '1', 'PROJECT_MEMORY_HOOK_PROCESS': ''}):
            req, out = self.capture(f)
        rid = req['structured_request']['active_request_id']
        self.assertEqual(len(self.query(f, "SELECT * FROM pm_vectors WHERE kind='task' AND record_id=?", (rid,))), 1)

    def test_switched_off_tier_is_absent(self):
        f = self.fixture('local-direct'); self.capture(f)
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  search_past_requests_max_items: 0\n')
        result = self.search(f, query='weekly batch', intent='auto')
        self.assertTrue(result['ok'], result); self.assertNotIn('past_requests', result['data'])


if __name__ == '__main__':
    unittest.main()
