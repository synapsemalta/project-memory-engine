# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: a chat's real context window for the control panel (disposable stores, made-up numbers).

The panel showed a Claude Code chat as 155% full: it ran in the 1,000,000-token mode and the panel divided by its own
200,000-token default. memory_v70_panel_data now gives each chat window_tokens (the window its app reported, 1M
modes included) and window_known (false when the size is only a guess, as in the Claude Code desktop app, which runs
no status line). Checkpoint timing does not use these fields: it keeps the scheduler's own interval.
"""
import importlib.util
import json
import unittest

from test_v620_m1 import SCRIPTS
import test_v650_claude_collector as collector_cases
import test_v650_claude_hooks as hook_cases


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DATA = load('pm770_panel_window_under_test', 'memory_v70_panel_data.py')


class ChatWindowRuleTests(unittest.TestCase):
    def test_a_reported_window_is_known(self):
        self.assertEqual(DATA.chat_window('code', {}, {'used_tokens': 332900, 'window_tokens': 1000000}),
                         (1000000, True, 'reported'))
        self.assertEqual(DATA.chat_window('codex', {}, {'used_tokens': 90000, 'window_tokens': 272000}),
                         (272000, True, 'reported'))

    def test_an_earlier_report_of_the_same_chat_is_known_until_the_chat_outgrows_it(self):
        state = {'capacity_baseline': {'window_tokens': 1000000, 'model': 'fixture-model'}}
        self.assertEqual(DATA.chat_window('code', state, {'used_tokens': 300000, 'window_tokens': None}),
                         (1000000, True, 'reported_earlier'))
        small = {'capacity_baseline': {'window_tokens': 200000, 'model': 'fixture-model'}}
        self.assertEqual(DATA.chat_window('code', small, {'used_tokens': 332900, 'window_tokens': None}),
                         (1000000, False, 'over_200k'))

    def test_the_desktop_app_has_only_a_guess(self):
        # The case of the 155% gauge: 310,000 tokens in a chat whose window nothing reported.
        self.assertEqual(DATA.chat_window('code', {}, {'used_tokens': 310000, 'window_tokens': None}),
                         (1000000, False, 'over_200k'))
        self.assertEqual(DATA.chat_window('code', {}, {'used_tokens': 50000, 'window_tokens': None}),
                         (200000, False, 'default'))
        self.assertEqual(DATA.chat_window('code', {'claude_compaction_floor': 950000}, {}),
                         (1000000, False, 'over_200k'))
        self.assertEqual(DATA.chat_window('codex', {}, {'used_tokens': 1000}), (272000, False, 'default'))
        self.assertEqual(DATA.chat_window('code', {}, {}), (None, False, None))
        self.assertEqual(DATA.chat_window('code', None, None), (None, False, None))

    def test_a_known_window_is_never_smaller_than_what_the_chat_holds(self):
        for used in (0, 199999, 200001, 999999):
            window, known, _ = DATA.chat_window('code', {}, {'used_tokens': used})
            self.assertFalse(known)
            self.assertGreaterEqual(window, used)


class PanelWindowTests(hook_cases.ClaudeHookWiring):
    for _name in [n for n in dir(hook_cases.ClaudeHookWiring) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def setUp(self):
        # 7.8.0: the store set-up, the hook and the panel reads with the engine's patient clock, so a slower test
        # machine cannot fail this check for want of time alone (test_v650_claude_collector.patient_engine).
        self.enterContext(collector_cases.patient_engine())
        super().setUp()

    def chats(self, f):
        root = f.db.parent.parent
        card = DATA.summary(f.module, f.core.L, root, now_ms=f.core.now())
        page = DATA.detail(f.module, f.core.L, root, now_ms=f.core.now())
        return card['chats_now'], page['watches']

    def test_a_1m_chat_reports_its_real_window_and_checkpoint_timing_is_unchanged(self):
        f = self.fresh()
        self.sample(f, 332900, window=1000000)
        self.command(f, tool_use_id='a')
        now, watches = self.chats(f)
        [chat] = now
        self.assertEqual((chat['window_tokens'], chat['window_known'], chat['window_basis']), (1000000, True, 'reported'))
        self.assertEqual(chat['used_tokens'], 332900)
        self.assertLessEqual(chat['used_tokens'], chat['window_tokens'])
        [watch] = watches
        self.assertEqual((watch['window_tokens'], watch['window_known']), (1000000, True))
        # Checkpoint timing is the scheduler's own: a fifth of the room it measured, as before 7.7.0.
        state = json.loads(self.query(f, 'SELECT state_json FROM pm65_watch', plane='continuity')[0]['state_json'])
        self.assertEqual(watch['interval_tokens'], state['interval_tokens'])
        self.assertEqual(state['interval_tokens'], 200000)


if __name__ == '__main__':
    unittest.main()
