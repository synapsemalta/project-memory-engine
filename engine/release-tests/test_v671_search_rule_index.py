# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Always-included knowledge too large for any search (6.7.1, F64). Disposable stores only.

A Windows 6.7.0 project with 2,518 notes had 78 imported always-included decisions (about
121 KB). Every saved search was refused (CONTEXT_INCOMPLETE, "needs trimming"): the
always-included knowledge is never cut, and no search may return more than 65,536 bytes.
From 6.7.1 such a search lists every always-included item by ID and the start of its
summary (none left out), gives the ones named in exact_refs or matching the question in
full as the budget allows, and still returns the search results. Projects whose
always-included knowledge fits are unchanged (test_v662_search_budget). From 6.7.4 a budget too
small for this list gets it with shorter summaries instead of a refusal (test_v674_smart_budget).
7.7.0 (the thin rulebook): every search lists them this way, also when they would fit in full.
"""
import json
import uuid

from test_v620_m1 import M1Fixture
import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_capture as capture_cases
import test_saved_search as saved_cases


class SearchRuleIndexTests(M1Fixture):
    for _name, _fn in vars(saved_cases.SavedSearchTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    QUERY = 'Optional exact source used by this workflow'

    def seeded_rules(self, rules=60, body_chars=1700, optional=6, seed_budget=262144):
        f = self.fixture('local-direct', migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        f.core.approval_attestor = lambda mutation, actor: {
            'approved': True, 'actor': 'synthetic fixture human', 'source_ref': 'fixture:explicit-seed'}
        muts = []
        for n in range(rules):
            topic = 'zebrafish hatchery' if n in (3, 41) else f'ledger column {n}'
            muts.append({'action': 'create', 'kind': 'constraint' if n % 2 else 'decision', 'id': f'RULE-{n:03d}',
                         'expected_version': 0, 'status': 'accepted',
                         'content': {'summary': f'Rule {n} about the {topic}: keep the weekly figures exact',
                                     'body': (f'Approved wording for {topic}, kept word for word. ' * 60)[:body_chars]}})
        for n in range(optional):
            muts.append({'action': 'create', 'kind': 'decision', 'id': f'KNOWLEDGE-{n:02d}', 'expected_version': 0,
                         'status': 'proposed', 'content': {'summary': f'{self.QUERY} part {n}', 'body': 'Short.'}})
        for start in range(0, len(muts), 50):       # a save takes at most 50 changes
            c = f.core.execute('prepare_context', f.req(query='Seed governed knowledge', budget={'max_bytes': seed_budget}))
            self.assertTrue(c['ok'], c)
            saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()),
                                                          context_id=c['data']['context_id'],
                                                          mutations=muts[start:start + 50]))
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

    def ids(self, data):
        return [x['id'] for x in data['required']]

    def test_every_rule_is_listed_when_none_could_fit_in_full(self):
        f = self.seeded_rules()
        result = self.search(f, budget={'max_bytes': 65536})
        self.assertTrue(result['ok'], result.get('error'))
        data = result['data']
        view = data['required_view']
        self.assertEqual(view['mode'], 'index')
        self.assertEqual(view['items'], 60)
        self.assertGreater(view['full_bytes'], 65536)
        self.assertEqual(sorted(self.ids(data)), [f'RULE-{n:03d}' for n in range(60)], 'no rule is left out')
        self.assertEqual(view['in_full'] + view['by_summary'], 60)
        for item in data['required']:
            if item.get('indexed'):
                self.assertEqual(set(item['content']), {'summary'})
                self.assertTrue(item['content']['summary'].startswith('Rule '))
                # 7.7.0: a line carries the reference itself (kind, id, version); authority only when unusual.
                self.assertTrue({'kind', 'id', 'version'} <= set(item), item)
                self.assertIn(item.get('authority', 'accepted'), {'accepted', 'legacy_operative'})
        self.assertTrue(data['required_set_hash'])
        self.assertIn('exact_refs', view['about'])
        self.assertLessEqual(self.size(result), 65536)

    def test_search_results_still_come_back(self):
        f = self.seeded_rules()
        data = self.search(f, budget={'max_bytes': 65536})['data']
        self.assertTrue(data['relevant'], 'the search results are not crowded out by the rules')
        self.assertTrue(all(x['id'].startswith('KNOWLEDGE-') for x in data['relevant']))

    def test_rules_matching_the_question_come_in_full(self):
        f = self.seeded_rules()
        data = self.search(f, query='zebrafish hatchery figures', budget={'max_bytes': 65536})['data']
        full = {x['id']: x for x in data['required'] if not x.get('indexed')}
        self.assertIn('RULE-003', full)
        self.assertIn('RULE-041', full)
        self.assertIn('body', full['RULE-003']['content'])
        self.assertEqual(data['required_view']['in_full'], len(full))

    def test_exact_refs_open_an_indexed_rule_in_full(self):
        f = self.seeded_rules()
        first = self.search(f, budget={'max_bytes': 65536})['data']
        target = next(x for x in first['required'] if x.get('indexed'))
        again = self.search(f, budget={'max_bytes': 65536},
                            exact_refs=[{'kind': target['kind'], 'id': target['id']}])
        self.assertTrue(again['ok'], again.get('error'))
        opened = next(x for x in again['data']['required'] if x['id'] == target['id'])
        self.assertNotIn('indexed', opened)
        self.assertIn('body', opened['content'])
        self.assertNotIn('exact_refs_not_in_full', again['data']['required_view'])

    def test_a_small_budget_is_told_which_budget_holds_the_list(self):
        # 6.7.4: no refusal. 7.7.1: these 60 rules (about 139 KB) are more than a search carries in full, so they
        # come as the list with summaries, never IDs alone, past a smaller budget, and budget_note says so.
        f = self.seeded_rules()
        result = self.search(f)
        self.assertTrue(result['ok'], result.get('error'))
        data = result['data']
        view = data['required_view']
        self.assertEqual(view['mode'], 'index')
        self.assertGreaterEqual(view['summary_chars'], 60, 'a line keeps its summary')
        self.assertEqual(sorted(self.ids(data)), [f'RULE-{n:03d}' for n in range(60)], 'no rule is left out')
        self.assertEqual(data['budget_note']['granted_max_bytes'], 65536)
        self.assertLessEqual(self.size(result), 65536)
        again = self.search(f, budget={'max_bytes': 32768})
        self.assertTrue(again['ok'], again.get('error'))
        self.assertGreaterEqual(again['data']['required_view']['summary_chars'], 60)

    def test_rules_that_fit_come_in_full(self):
        # 7.7.1: rules that fit a search come in full again, whatever the question (7.7.0 listed them as lines).
        f = self.seeded_rules(rules=12)
        data = self.search(f, budget={'max_bytes': 65536})['data']
        view = data['required_view']
        self.assertEqual((view['mode'], view['items'], view['in_full'], view['by_summary']), ('full', 12, 12, 0))
        self.assertFalse(any(x.get('indexed') for x in data['required']))
        self.assertTrue(all('body' in x['content'] for x in data['required']))
        self.assertEqual(sorted(self.ids(data)), [f'RULE-{n:03d}' for n in range(12)])

    def test_hundreds_of_rules_still_come_as_a_list(self):
        # 7.7.0: a line is only kind, ID and version when there is no room for summaries (about 64 bytes), so 340
        # rules (refused before as too many even for a list) now come as a list. Only past about 1,050 rules does
        # even that list pass the 65,536-byte maximum; such a search is still refused, with the same message.
        f = self.seeded_rules(rules=340, body_chars=40, optional=0)
        result = self.search(f, budget={'max_bytes': 65536})
        self.assertTrue(result['ok'], result.get('error'))
        self.assertEqual(sorted(self.ids(result['data'])), sorted(f'RULE-{n:03d}' for n in range(340)))
        self.assertLessEqual(self.size(result), 65536)


if __name__ == '__main__':
    import unittest; unittest.main()
