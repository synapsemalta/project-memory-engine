# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""A search keeps room for its results (6.7.3, F68). Disposable stores only.

A real project had 62 always-included decisions and rules, about 61 KB:
they fit a search in full, but a search at 61,440 bytes then returned none of its results (five
dropped for size). Since 6.7.1 a project whose always-included knowledge is more than any search
can hold lists it as an index (test_v671_search_rule_index). From 6.7.3 the same index is used
when the always-included knowledge takes most of the budget and pushes the results out, if that
returns more of them. Nothing is left out, and prepare_context still gives every item in full.

7.7.0 (the thin rulebook): every search lists the always-included knowledge that way (required_view.reason
"thin_rulebook"), so results always keep their room; the cases below check that at every size.
"""
import uuid

import test_v671_search_rule_index as index_cases
import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_capture as capture_cases


class SearchRoomTests(index_cases.SearchRuleIndexTests):
    for _name in [n for n in dir(index_cases.SearchRuleIndexTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def seeded(self, rules=30, body_chars=1700, optional=6, optional_chars=1600):
        f = self.fixture('local-direct', migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        f.core.approval_attestor = lambda mutation, actor: {
            'approved': True, 'actor': 'synthetic fixture human', 'source_ref': 'fixture:explicit-seed'}
        muts = []
        for n in range(rules):
            muts.append({'action': 'create', 'kind': 'constraint' if n % 2 else 'decision', 'id': f'RULE-{n:03d}',
                         'expected_version': 0, 'status': 'accepted',
                         'content': {'summary': f'Rule {n} about ledger column {n}: keep the weekly figures exact',
                                     'body': (f'Approved wording for ledger column {n}, kept word for word. ' * 60)[:body_chars]}})
        for n in range(optional):
            muts.append({'action': 'create', 'kind': 'decision', 'id': f'KNOWLEDGE-{n:02d}', 'expected_version': 0,
                         'status': 'proposed', 'content': {'summary': f'{self.QUERY} part {n}',
                                                           'body': ('Badge text stays white on the preview. ' * 60)[:optional_chars]}})
        c = f.core.execute('prepare_context', f.req(query='Seed governed knowledge', budget={'max_bytes': 262144}))
        self.assertTrue(c['ok'], c)
        saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()), context_id=c['data']['context_id'],
                                                      mutations=muts))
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

    def test_crowded_out_results_come_back_with_every_rule_listed(self):
        f = self.seeded(rules=26)   # about 60 KB of rules: before 7.7.0 they filled the reply and pushed results out
        result = self.search(f, budget={'max_bytes': 65536})
        self.assertTrue(result['ok'], result.get('error'))
        data = result['data']
        view = data['required_view']
        # 7.7.1: the rules come in full and the results keep their own room past the budget (budget_note says so).
        self.assertEqual((view['mode'], view['in_full'], view['by_summary']), ('full', 26, 0))
        self.assertIn('Every decision and rule', view['about'])
        self.assertEqual(sorted(self.ids(data)), [f'RULE-{n:03d}' for n in range(26)], 'no rule is left out')
        self.assertGreaterEqual(len(data['relevant']), 3)
        self.assertTrue(all(x['id'].startswith('KNOWLEDGE-') for x in data['relevant']))
        self.assertLessEqual(self.size(result), data['budget_note']['granted_max_bytes'])

    def test_results_keep_their_room_at_every_budget(self):
        # The real case: a search at the budget that just held the rules returned none of its results.
        f = self.seeded(rules=26)
        for budget in range(16 * 1024, 64 * 1024 + 1, 8 * 1024):
            data = self.search(f, budget={'max_bytes': budget})['data']
            self.assertEqual(sorted(self.ids(data)), [f'RULE-{n:03d}' for n in range(26)], budget)
            self.assertTrue(data['relevant'], budget)

    def test_a_few_rules_are_listed_and_every_result_comes(self):
        f = self.seeded(rules=8)
        data = self.search(f, budget={'max_bytes': 65536})['data']
        self.assertEqual(data['required_view']['mode'], 'full')   # 7.7.1: in full
        self.assertEqual(sorted(self.ids(data)), [f'RULE-{n:03d}' for n in range(8)])
        self.assertEqual(len(data['relevant']), 6)
        self.assertNotIn('budget_note', data)

    def test_results_crowded_out_by_each_other_never_drop_a_rule(self):
        f = self.seeded(rules=1)
        for budget in range(4096, 16384, 512):
            data = self.search(f, budget={'max_bytes': budget}).get('data') or {}
            self.assertEqual(self.ids(data), ['RULE-000'], budget)
            if data.get('relevant_omitted_for_size'):
                break
        else:
            self.fail('no budget crowded the results out')
        self.assertEqual(data['retrieval']['omitted_for_size'], data['relevant_omitted_for_size'])
