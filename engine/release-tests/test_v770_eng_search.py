# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: the thin rulebook and search budgets sized to the chat (disposable stores, made-up records only).

The thin rulebook: every search lists every always-applies decision and rule as one line (ID and the start of its
summary); the ones named in exact_refs or matching the question come in full; any other is one search with
exact_refs away; prepare_context still gives every one in full; required_view says how many came in full and how many
as lines; nothing is dropped. Before 7.7.0 this happened only past 64 KB, and a project with 62 rules spent most of
every search on their full text.

Budgets sized to the chat: a search that sends no budget gets about 1% of the chat's context window (4 bytes per
token), never under 28,000 (16,000 before 8.0.0) or over 65,536 bytes; an explicit budget always wins; a chat whose app
never reported its window keeps 28,000. The reply (data.search_budget) and health_status say which size and why.
"""
import json
import unittest
import uuid

from test_v620_m1 import SCRIPTS
import test_v671_search_rule_index as index_cases
import test_v650_claude_hooks as hook_cases
import test_saved_search as saved_cases
import sys

sys.path.insert(0, str(SCRIPTS))
import memory_v62_search as search_module   # noqa: E402


def size(result):
    return len(json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode())


class BudgetRuleTests(unittest.TestCase):
    def test_one_percent_of_the_window_between_the_floor_and_the_ceiling(self):
        budget = search_module.window_budget
        self.assertEqual(budget(None), 28000)       # 8.0.0: the floor is 28,000 (was 16,000)
        self.assertEqual(budget(200000), 28000)     # 8,000 bytes: the floor
        self.assertEqual(budget(272000), 28000)
        self.assertEqual(budget(500000), 28000)
        self.assertEqual(budget(800000), 32000)
        self.assertEqual(budget(1000000), 40000)
        self.assertEqual(budget(2000000), 65536)    # 80,000 bytes: the ceiling

    def test_the_health_sentence(self):
        text = search_module.budget_choice_text({'max_bytes': 40000, 'basis': 'chat_window', 'window_tokens': 1000000})
        self.assertIn('40,000 bytes', text); self.assertIn('1,000,000-token', text); self.assertNotIn('—', text)
        self.assertIn('not reported', search_module.budget_choice_text({'max_bytes': 28000, 'basis': 'window_unknown'}))


# 7.7.1: the thin rulebook (every search listing the rules as one line each) is gone; its tests are replaced by
# test_v771_rules_full.py (every rule in full again, whatever budget is sent, up to 131,072 bytes).


class ChatBudgetTests(hook_cases.ClaudeHookWiring):
    for _name in [n for n in dir(hook_cases.ClaudeHookWiring) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None
    for _name, _fn in vars(saved_cases.SavedSearchTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def health(self, f):
        out = f.core.execute('health_status', {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2})
        self.assertTrue(out['ok'], out)
        return out['data']['search_budget']

    def test_a_1m_chat_searches_with_more_room_and_says_why(self):
        f = self.fresh()
        self.sample(f, 300000, window=1000000)
        self.command(f, tool_use_id='a')
        result = f.core.execute('search_memory', self.search_request(f))
        self.assertTrue(result['ok'], result)
        choice = result['data']['search_budget']
        self.assertEqual((choice['max_bytes'], choice['basis'], choice['window_tokens']), (40000, 'chat_window', 1000000))
        self.assertLessEqual(size(result), 40000)
        shown = self.health(f)
        self.assertEqual((shown['max_bytes'], shown['basis']), (40000, 'chat_window'))
        self.assertIn('40,000 bytes', shown['note'])
        sent = f.core.execute('search_memory', self.search_request(f, budget={'max_bytes': 20000}))
        self.assertEqual(sent['data']['search_budget']['basis'], 'budget_sent')   # an explicit budget always wins
        self.assertEqual(sent['data']['search_budget']['max_bytes'], 20000)

    def test_a_chat_whose_window_is_unknown_keeps_the_floor(self):
        f = self.fresh()
        f.identity2['host_session_key'] = 'claude-code:another-fixture-chat'
        result = f.core.execute('search_memory', self.search_request(f))
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['data']['search_budget']['basis'], 'window_unknown')
        self.assertEqual(result['data']['search_budget']['max_bytes'], 28000)
        self.assertEqual(self.health(f)['basis'], 'window_unknown')


if __name__ == '__main__':
    unittest.main()
