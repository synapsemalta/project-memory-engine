# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Search that does not fit its response budget (6.6.2). Disposable stores only.

A live 6.5.8 recall on a real project was refused with
CONTEXT_INCOMPLETE "Saved knowledge exceeds the response budget; no truncated
result returned." The always-included knowledge plus the optional results did not
fit the 16,000-byte default; max_records limits only the optional part, and the
refusal named no sizes and a retry step meant for saves. From 6.6.2 the optional
results shrink to fit and say so; only the always-included knowledge alone can
refuse, with its sizes and the budget that fits.

6.7.4: always-included knowledge too big for the budget sent no longer refuses the
search: it is listed as the 6.7.1 index within the budget (required_view.reason "budget"), and a
larger budget gives it in full (test_v674_smart_budget for the rest).

7.7.0 (the thin rulebook): every search lists the always-included knowledge that way, one line per item, with the
ones named in exact_refs or matching the question in full (required_view.reason "thin_rulebook"); exact_refs opens
any line in full.
"""
import json
import uuid

from test_v620_m1 import M1Fixture
import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_capture as capture_cases
import test_saved_search as saved_cases


class SearchBudgetTests(M1Fixture):
    for _name, _fn in vars(saved_cases.SavedSearchTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    QUERY = 'Optional exact source used by this workflow'

    def seeded_many(self, count=14, body_chars=1600):
        # As seeded(), plus many optional records that all match the query.
        f = self.fixture('local-direct', migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        f.core.approval_attestor = lambda mutation, actor: {
            'approved': True, 'actor': 'synthetic fixture human', 'source_ref': 'fixture:explicit-seed'}
        c = f.core.execute('prepare_context', f.req(query='Seed governed knowledge'))
        self.assertTrue(c['ok'], c)
        muts = [
            {'action': 'create', 'kind': 'constraint', 'id': 'POLICY-A', 'expected_version': 0,
             'status': 'accepted', 'content': {'summary': 'Retain exact weekly scope',
                                               'body': 'Preserve 21 to 27 September and original operation keys.'}},
            {'action': 'create', 'kind': 'decision', 'id': 'POLICY-B', 'expected_version': 0,
             'status': 'accepted', 'content': {'summary': 'Other mandatory policy', 'body': 'Never equate an old receipt with completion.'}}]
        for n in range(count):
            # Proposed decisions are optional results; only accepted ones are always included.
            muts.append({'action': 'create', 'kind': 'decision', 'id': f'KNOWLEDGE-{n:02d}', 'expected_version': 0,
                         'status': 'proposed', 'content': {'summary': f'{self.QUERY} part {n}',
                                     'body': ('Sheet additions for the brass unit, row by row. ' * 40)[:body_chars]}})
        saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()),
                                                      context_id=c['data']['context_id'], mutations=muts))
        self.assertTrue(saved['ok'], saved)
        migrated = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(migrated['ok'], migrated)
        f.identity2['host_session_key'] = 'portable:bootstrap-A'
        bootstrap_cases.BootstrapTests().opened(f)
        capture = capture_cases.CaptureTests(); capture.observe(f)
        q = capture.capture_request(f); out = f.core.execute('request_capture', q)
        self.assertTrue(out['ok'], out)
        f.active_request_id = q['structured_request']['active_request_id']
        self.adapter(f)
        return f

    def size(self, result):
        return len(json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode())

    def test_optional_results_shrink_to_fit_and_say_how_many_were_left_out(self):
        f = self.seeded_many()
        result = self.search(f, query=self.QUERY, budget={'max_bytes': 16000})   # 8.0.0: the default holds them all
        self.assertTrue(result['ok'], result.get('error'))
        data = result['data']
        self.assertGreater(data['relevant_omitted_for_size'], 0)
        self.assertEqual(data['retrieval']['omitted_for_size'], data['relevant_omitted_for_size'])
        self.assertEqual(data['retrieval']['returned_count'], len(data['relevant']))
        self.assertEqual({x['id'] for x in data['required']}, {'POLICY-A', 'POLICY-B'}, 'required knowledge is never cut')
        self.assertLessEqual(self.size(result), 16000)
        wide = self.search(f, query=self.QUERY, budget={'max_bytes': 65536})
        self.assertTrue(wide['ok'], wide.get('error'))
        self.assertNotIn('relevant_omitted_for_size', wide['data'])
        kept = [x['id'] for x in data['relevant']]
        self.assertEqual(kept, [x['id'] for x in wide['data']['relevant']][:len(kept)], 'the highest ranked are kept')

    def test_required_knowledge_alone_too_big_names_sizes_and_the_budget_to_retry(self):
        f = self.seeded(long_rule=True)
        result = self.search(f, budget={'max_bytes': 16000})
        self.assertTrue(result['ok'], result.get('error'))   # 6.7.4: no refusal
        data = result['data']
        # 7.7.1: in full past the budget sent, and budget_note says so (7.7.0 listed them as lines within it).
        self.assertEqual(data['required_view']['mode'], 'full')
        self.assertEqual({x['id'] for x in data['required']}, {'POLICY-A', 'POLICY-B'}, 'required knowledge is never cut')
        self.assertTrue(all('body' in x['content'] for x in data['required']))
        self.assertGreater(data['required_view']['full_bytes'], 16000)
        self.assertLessEqual(self.size(result), data['budget_note']['granted_max_bytes'])
        again = self.search(f, budget={'max_bytes': 65536}, exact_refs=[{'kind': 'constraint', 'id': 'POLICY-A'}])
        self.assertTrue(again['ok'], again.get('error'))
        rule = next(x for x in again['data']['required'] if x['id'] == 'POLICY-A')
        self.assertNotIn('indexed', rule)
        self.assertIn('body', rule['content'])

    def test_a_new_unbound_chat_gets_the_same_sizes_and_retry(self):
        f = self.seeded(long_rule=True)
        f.identity2['host_session_key'] = 'codex:new-read-only-chat'
        result = self.search(f)
        self.assertTrue(result['ok'], result.get('error'))
        self.assertEqual(result['data']['required_view']['mode'], 'full')   # 7.7.1
        again = self.search(f, budget={'max_bytes': 65536}, exact_refs=[{'kind': 'constraint', 'id': 'POLICY-A'}])
        self.assertTrue(again['ok'], again.get('error'))
        self.assertEqual(again['data']['required_view']['in_full'], 2)

    def test_a_search_that_fits_is_unchanged(self):
        f = self.seeded()
        result = self.search(f)
        self.assertTrue(result['ok'], result.get('error'))
        self.assertNotIn('relevant_omitted_for_size', result['data'])
        self.assertNotIn('omitted_for_size', result['data']['retrieval'])


if __name__ == '__main__':
    import unittest; unittest.main()
