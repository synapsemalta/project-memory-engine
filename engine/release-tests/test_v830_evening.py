# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: what evening sorting needs from the engine: how full the person's approval list is (in the background report)
and what became of notes between two moments (memory_v801_tidy_up.done_between, for the control panel's line).
Disposable stores only."""
import contextlib
import json
import sqlite3
import unittest

import test_v720_checkpoint_search as history_cases
from test_v801_tidy_up import TidyUpHelpers
from test_v801_catch_up import PILE, old_checkpoints, tidy


def opened(f, name):
    conn = sqlite3.connect('file:%s?mode=ro' % (f.memory / name), uri=True); conn.row_factory = sqlite3.Row
    return contextlib.closing(conn)


class WhatAnEveningDid(TidyUpHelpers):
    def between(self, f, start, end):
        with opened(f, 'memory.sqlite') as durable, opened(f, 'runtime/continuity.sqlite') as continuity:
            return tidy.done_between(durable, continuity, start, end)

    def test_notes_and_records_are_counted_only_between_the_two_moments(self):
        f = self.in_pass(5)
        start = f.core.now()
        self.assertEqual(self.between(f, 0, start), {'sorted': 0, 'saved': 0, 'proposed': 0})
        out = self.dispose(f, [self.promote(f.items[0]), self.promote(f.items[1], 'The press closes at noon on Fridays.', kind='task'),
                               self.propose(f.items[2]), self.choice(f.items[3], 'rejected'), self.choice(f.items[4], 'kept_provisional')])
        self.assertTrue(out['ok'], out)
        self.end(f)
        end = f.core.now() + 1000
        self.assertEqual(self.between(f, start - 1000, end), {'sorted': 5, 'saved': 2, 'proposed': 1})
        self.assertEqual(self.between(f, end + 60000, end + 120000), {'sorted': 0, 'saved': 0, 'proposed': 0})

    def test_the_panel_reads_the_same_numbers_from_the_project(self):
        f = self.in_pass(2)
        out = self.dispose(f, [self.promote(f.items[0]), self.choice(f.items[1], 'rejected')]); self.assertTrue(out['ok'], out)
        panel_data = f.module.load_module('pm830_test_panel', 'memory_v70_panel_data.py')
        found = panel_data.sorted_between(f.module, f.core.L, f.memory.parent, 0, f.core.now() + 1000)
        self.assertEqual(found, {'sorted': 2, 'saved': 1, 'proposed': 0})
        self.assertIsNone(panel_data.sorted_between(f.module, f.core.L, f.memory.parent / 'nowhere', 0, 1))


class HowFullTheListIs(unittest.TestCase):
    def test_a_setting_that_is_not_one_stands_for_the_usual_twenty(self):
        for raw, allowed in ((None, 20), ({}, 20), ({'review_proposals_max': '35'}, 35), ({'review_proposals_max': 5}, 5),
                             ({'review_proposals_max': 'many'}, 20), ({'review_proposals_max': '0'}, 20), ({'review_proposals_max': 999}, 20)):
            self.assertEqual(tidy.proposals_allowed(raw), allowed, raw)


class TheBackgroundReport(history_cases.Base):
    def test_it_says_how_many_proposals_wait_and_how_many_fit(self):
        f = self.store(meaning=False); old_checkpoints(f, PILE)
        status = self.drain(f)[1]
        self.assertEqual(status['proposals'], {'waiting': 0, 'max': 20}, json.dumps(status))
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  review_proposals_max: 7\n')
        self.assertEqual(self.drain(f)[1]['proposals'], {'waiting': 0, 'max': 7})


if __name__ == '__main__':
    unittest.main()
