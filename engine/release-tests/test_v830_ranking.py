# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: the one number a search ranks by, made of likeness in meaning and the share of the question's words."""
import importlib.util
import random
import sqlite3
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts'
_spec = importlib.util.spec_from_file_location('pm830_ranking_under_test', SCRIPTS / 'memory_v830_ranking.py')
ranking = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ranking)


class Ranking(unittest.TestCase):
    def names(self, wordings):
        return [key for key, _ in ranking.ordered(wordings)]

    def test_a_rare_word_counts_for_more_than_an_everyday_one(self):
        conn = sqlite3.connect(':memory:'); self.addCleanup(conn.close)
        try:
            conn.execute('CREATE VIRTUAL TABLE t USING fts5(name UNINDEXED, body)')
        except sqlite3.OperationalError:
            self.skipTest('this SQLite has no word search')
        texts = {'a%d' % n: 'the meeting about the hall' for n in range(8)}
        texts.update(rare='the trombone', both='the meeting about the trombone', none='something else')
        conn.executemany('INSERT INTO t(name, body) VALUES (?,?)', texts.items())
        found = ranking.shares(conn, 't', ('name',), ['meeting', 'trombone'], len(texts))
        self.assertNotIn('none', found)
        self.assertGreater(found['rare'], found['a0'])
        self.assertGreater(found['both'], found['a0'])                       # it holds the rare word too
        self.assertTrue(all(0 <= share < 2 for share in found.values()), found)
        self.assertEqual(len(ranking.shares(conn, 't', ('name',), ['meeting'], len(texts), limit=3)), 3)
        self.assertEqual(ranking.shares(conn, 't', ('name',), [], len(texts)), {})
        pair = ranking.shares(conn, 't', ('name', 'rowid'), ['trombone'], len(texts))
        self.assertEqual({key[0] for key in pair}, {'rare', 'both'})         # two columns name a text: the key is both

    def test_the_usual_distance_is_measured_only_where_there_are_enough_texts(self):
        self.assertEqual(ranking.usual([]), (0.0, ranking.USUAL))
        self.assertEqual(ranking.usual([0.4, 0.6]), (0.5, ranking.USUAL))
        average, distance = ranking.usual([0.4, 0.6] * 20)
        self.assertAlmostEqual(average, 0.5); self.assertAlmostEqual(distance, 0.1)
        self.assertEqual(ranking.usual([0.5] * 40)[1], ranking.USUAL)        # all alike: no distance of its own

    def test_both_signs_make_one_number(self):
        alike = {'meant': 0.70, 'shares a word': 0.36, 'far': 0.20}
        spread = (0.35, 0.06)
        self.assertEqual(self.names([(alike, spread, {'shares a word': 0.25})]), ['meant', 'shares a word', 'far'])
        # without a search model the words alone decide, and nothing without a word of the question is named
        self.assertEqual(self.names([(None, spread, {'a': 0.2, 'b': 0.9})]), ['b', 'a'])
        self.assertEqual(ranking.ordered([]), [])
        self.assertEqual(self.names([(None, spread, {'b': 0.5, 'a': 0.5})]), ['a', 'b'])      # a tie always falls the same way

    def test_a_text_the_search_model_has_not_read_yet_is_not_behind_all_others(self):
        alike = {'t%02d' % n: 0.30 + n / 1000 for n in range(40)}
        spread = ranking.usual(alike.values())
        order = self.names([(alike, spread, {'unread': 1.0, 't39': 0.1})])
        self.assertEqual(order[0], 'unread')
        self.assertIn('barely', self.names([(alike, spread, {'barely': 0.02})])[:41])

    def test_a_text_that_fits_every_wording_stands_above_one_that_fits_a_single_one(self):
        spread = (0.35, 0.06)
        first, second, third = {'every': 0.55, 'one': 0.66}, {'every': 0.55, 'one': 0.33}, {'every': 0.54, 'one': 0.30}
        self.assertEqual(self.names([(first, spread, {})]), ['one', 'every'])
        self.assertEqual(self.names([(w, spread, {}) for w in (first, second, third)]), ['every', 'one'])

    def test_the_order_does_not_depend_on_a_models_own_scale(self):
        # another search model gives other likenesses for the same texts; measured against their own average nothing changes
        chance = random.Random(83)
        alike = {'t%03d' % n: chance.gauss(0.35, 0.06) for n in range(200)}
        held = {key: chance.random() for key in list(alike)[:30]}
        other = {key: 0.65 + (value - 0.35) * 0.5 for key, value in alike.items()}
        self.assertEqual(self.names([(alike, ranking.usual(alike.values()), held)]),
                         self.names([(other, ranking.usual(other.values()), held)]))


if __name__ == '__main__':
    unittest.main()
