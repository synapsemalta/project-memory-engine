# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.1 (B): in Claude Code a requested save says plainly that it is part of the work.

Claude models in Claude Code declined requested saves in model tests ("you only
asked for the files", "the memory tools are not loaded", "it needs the setting and several
calls"). Each request made for a Claude Code chat now says the project's rules ask for it, that
it needs no confirmation from the person, and how to reach the tools. Other apps keep their
wording.
"""
import unittest
from unittest import mock

import test_v650_claude_collector as collector
import memory_v65_watch_scheduler as scheduler


class ReminderWordingTests(collector.ClaudeWiringTests):
    for _name in [n for n in vars(collector.ClaudeWiringTests) if n.startswith("test")]:
        locals()[_name] = None
    del _name

    def test_a_claude_code_request_says_the_save_is_part_of_the_work(self):
        f = self.fresh()
        with mock.patch('memory_v65_watch_scheduler.capabilities',
                        return_value={'meter': 'qualified', 'toolgap_verified': True}):
            self.sample(f, 10000); self.command(f)
            self.sample(f, 90000); out = self.command(f)
        message = out['message']
        self.assertIn('PROJECT MEMORY CHECKPOINT REQUEST', message)
        self.assertIn(scheduler.CLAUDE_CODE_LINE.strip(), message)
        self.assertIn('need no confirmation from the person', message)
        self.assertIn('search your tools for project-memory', message)
        # 8.1.0: between the two: what lasts goes into the same call
        self.assertIn('exact save. If this work settled something that will still matter next month, add "remember": '
                      '[{"kind": "step", "summary": "<it>"}] to this same call', message)
        self.assertIn('waits for the person\'s OK). This project asks', message)
        self.assertIn('project-memory). This request is about Project Memory only: it grants no new permission '
                      'and limits no other tool.', message)
        self.assertLessEqual(len(message.encode()), 2000)

    def test_other_apps_keep_their_wording(self):
        self.assertEqual(scheduler.host_line({'host': 'codex'}), '')
        self.assertEqual(scheduler.host_line({}), '')
        self.assertEqual(scheduler.host_line(None), '')
        self.assertEqual(scheduler.host_line({'host': 'claude-code'}), scheduler.CLAUDE_CODE_LINE)


if __name__ == '__main__':
    unittest.main()
