# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""History is never left out in silence (7.4.0). Disposable stores only.

Found while checking 7.2.0: when a project's always-included rules are more than one search reply
can hold, they come as an index sized to fill the reply (6.7.1, 6.7.4), and history from the checkpoint index could
then get no room at all, not even the short note that says it was left out (7.2.0). From 7.4.0 the index keeps room
for that note when it chooses how long its summaries are, and when the reply is still full, the matching notes, the
earlier requests, the lowest ranked results and then the rules given in full beyond the index give way, until the
note fits. A reply that comes past the budget sent (budget_note) already asks for a larger one.
"""
import json

import test_v671_search_rule_index as rule_index
import test_v720_checkpoint_search as history_cases


class HistoryNoteTests(rule_index.SearchRuleIndexTests):
    for _name in [n for n in vars(rule_index.SearchRuleIndexTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name
    add = history_cases.Base.add
    drain = history_cases.Base.drain

    QUESTION = 'zebrafish hatchery tank pump'

    def store(self):
        f = self.seeded_rules()
        self.add(f, [{'last_completed': 'Zebrafish hatchery tank %d moved to the slow pump' % i,
                      'open_questions': ['Does zebrafish hatchery tank %d need a second pump?' % i]} for i in range(6)])
        self.drain(f)
        return f

    def ask(self, f, budget):
        result = self.search(f, query=self.QUESTION, intent='auto', budget={'max_bytes': budget})
        self.assertTrue(result['ok'], result.get('error'))
        return result

    def test_history_that_matched_is_never_left_out_in_silence(self):
        f = self.store()
        matched = self.ask(f, 65536)['data'].get('checkpoint_history')
        self.assertTrue(matched and matched['items'], matched)
        silent = []
        # 7.7.1: these 60 rules (about 139 KB) are more than a search carries in full, so every budget gets them as
        # the list with summaries (never IDs alone), past a smaller budget; history still comes or says why not.
        for budget in list(range(30000, 14000, -500)) + list(range(9000, 4000, -500)):
            data = self.ask(f, budget)['data']
            view = data.get('required_view') or {}
            self.assertEqual(view.get('mode'), 'index', budget)
            self.assertGreaterEqual(view.get('summary_chars') or 0, 60, budget)
            tier = data.get('checkpoint_history')
            if tier is None:
                silent.append(budget)
                continue
            # 8.3.0: up to 14 of them are shown, so what a smaller reply no longer shows among the notes comes here: never fewer
            self.assertGreaterEqual(len(tier['items']) + tier.get('omitted_for_size', 0), len(matched['items']), (budget, tier))
            if not tier['items']:
                self.assertIn('did not fit', tier['left_out'])
        self.assertEqual(silent, [], 'history matched but these replies left it out without saying so')

    def test_every_rule_is_still_listed_and_the_reply_stays_within_its_budget(self):
        f = self.store()
        for budget in (25000, 23000, 16000, 11000):
            result = self.ask(f, budget)
            data = result['data']
            self.assertEqual(sorted(x['id'] for x in data['required']), [f'RULE-{n:03d}' for n in range(60)])
            if not data.get('budget_note'):
                size = len(json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode())
                self.assertLessEqual(size, budget)


if __name__ == '__main__':
    import unittest
    unittest.main()
