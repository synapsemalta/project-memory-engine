# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.1: the rules that always apply reach every chat in full again.

7.7.0 listed the always-applies decisions and rules as one line each in every search, and a chat that sent a small
budget got only their IDs (7.6 did the same for small budgets). Such a chat wrote without the rules. Now:
- every search gives them in full whatever budget was sent, while they fit 131,072 bytes; the budget sent is for the
  optional results, which keep their own room past the rules, and budget_note says when the reply went past it;
- past 131,072 bytes they come as the list with summaries (never IDs alone), the ones matching the question in full;
- every reply is written with the rules first (data.required), so a host that cuts a long reply keeps them.
"""

import json
import sys
from types import SimpleNamespace
import unittest

import test_v671_search_rule_index as index_cases
from test_v620_m1 import SCRIPTS

sys.path.insert(0, str(SCRIPTS))
import memory_v61_adapter as adapter          # noqa: E402
import memory_v62_search as search_module     # noqa: E402

CORE = SimpleNamespace(canonical=lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True,
                                                          separators=(',', ':'), allow_nan=False))


def size(result):
    return len(json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode())


class RulesInFullTests(index_cases.SearchRuleIndexTests):
    for _name in [n for n in dir(index_cases.SearchRuleIndexTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def test_a_small_budget_still_gets_every_rule_in_full(self):
        # The real case: 63 rules of about 35 KB, and a chat that asked for a 12,000-byte reply.
        f = self.seeded_rules(rules=63, body_chars=400)
        result = self.search(f, budget={'max_bytes': 12000})
        self.assertTrue(result['ok'], result.get('error'))
        data = result['data']
        view = data['required_view']
        self.assertEqual((view['mode'], view['items'], view['in_full'], view['by_summary']), ('full', 63, 63, 0))
        self.assertEqual(sorted(self.ids(data)), [f'RULE-{n:03d}' for n in range(63)])
        self.assertTrue(all('body' in x['content'] and not x.get('indexed') for x in data['required']))
        note = data['budget_note']
        self.assertEqual(note['requested_max_bytes'], 12000)
        self.assertGreater(note['granted_max_bytes'], 12000)
        self.assertLessEqual(size(result), note['granted_max_bytes'], 'the reply fits the room it was given')
        self.assertIn('came in full', note['message'])
        self.assertLessEqual(note['suggested_max_bytes'], 65536, 'never suggests a budget a search may not send')
        self.assertNotIn('—', note['message'])
        self.assertTrue(data['relevant'], 'the results keep their own room')

    def test_a_budget_that_holds_the_rules_and_results_is_kept(self):
        f = self.seeded_rules(rules=8, body_chars=400)
        result = self.search(f, budget={'max_bytes': 65536})
        data = result['data']
        self.assertEqual(data['required_view']['mode'], 'full')
        self.assertNotIn('budget_note', data)
        self.assertLessEqual(size(result), 65536)
        self.assertTrue(data['relevant'])

    def test_more_than_a_search_carries_comes_as_a_list_with_summaries(self):
        f = self.seeded_rules(rules=60)   # about 139 KB
        self.assertGreater(search_module.RULES_IN_FULL_MAX, 100000)
        result = self.search(f, budget={'max_bytes': 4096})
        self.assertTrue(result['ok'], result.get('error'))
        data = result['data']
        view = data['required_view']
        self.assertEqual(view['mode'], 'index')
        self.assertGreater(view['full_bytes'], search_module.RULES_IN_FULL_MAX)
        self.assertGreaterEqual(view['summary_chars'], 60, 'a line never drops its summary here')
        self.assertTrue(all('content' in x for x in data['required'] if x.get('indexed')))
        self.assertEqual(sorted(self.ids(data)), [f'RULE-{n:03d}' for n in range(60)], 'no rule is left out')
        self.assertLessEqual(size(result), 65536)
        target = next(x for x in data['required'] if x.get('indexed'))
        again = self.search(f, budget={'max_bytes': 65536}, exact_refs=[{'kind': target['kind'], 'id': target['id']}])
        opened = next(x for x in again['data']['required'] if x['id'] == target['id'])
        self.assertNotIn('indexed', opened)
        self.assertIn('body', opened['content'])
        prepared = f.core.execute('prepare_context', self.prepare_request(f, budget={'max_bytes': 262144}))
        self.assertTrue(prepared['ok'], prepared)
        rules = [x for x in prepared['data']['required'] if x['id'].startswith('RULE-')]
        self.assertEqual(len(rules), 60)
        self.assertTrue(all('body' in x['content'] and not x.get('indexed') for x in rules))

    def test_every_reply_starts_with_the_rules(self):
        f = self.seeded_rules(rules=12, body_chars=400)
        search = self.search(f, budget={'max_bytes': 65536})
        text = adapter.serialize(CORE, search)
        self.assertTrue(text.startswith('{"ok":true,"status":'), text[:80])
        self.assertLess(text.index('"required":['), text.index('"relevant":'))
        self.assertLess(text.index('"required":['), text.index('"retrieval":'))
        self.assertEqual(json.loads(text), search, 'only the order changes')
        self.assertEqual(len(text.encode()), len(CORE.canonical(search).encode()))
        prepared = f.core.execute('prepare_context', self.prepare_request(f, budget={'max_bytes': 262144}))
        text = adapter.serialize(CORE, prepared)
        start = text.index('"data":{') + len('"data":{')
        self.assertEqual(text[start:start + len('"required":[')], '"required":[', text[start:start + 60])
        self.assertLess(text.index('"required":['), text.index('"request_manifest"'))


if __name__ == '__main__':
    unittest.main()
