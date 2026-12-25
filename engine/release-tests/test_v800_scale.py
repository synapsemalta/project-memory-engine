# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: work that grew with the number of notes for no reason.

- Reading a record observed the store's disk again every time (a system call per note). The observation made when
  the connection was opened now stands for every record read through it, so a search or a prepare observes the disk
  the same number of times whether the project holds a few records or many. Outside an open connection a record
  read still observes it.
- The INDEX writer looked each note up in a list of the active tasks; it uses a set, with the same output.
Disposable stores only.
"""
import sys
import unittest
import uuid

from test_v620_m1 import SCRIPTS
from test_v662_search_budget import SearchBudgetTests

sys.path.insert(0, str(SCRIPTS))


class OncePerStoreTests(SearchBudgetTests):
    for _name in [n for n in dir(SearchBudgetTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def observations(self, f, call):
        seen = []
        real = f.core.L._assert_local_storage_paths

        def counting(*paths):
            seen.append(paths)
            return real(*paths)

        f.core.L._assert_local_storage_paths = counting
        try:
            result = call()
        finally:
            f.core.L._assert_local_storage_paths = real
        self.assertTrue(result['ok'], result.get('error'))
        return len(seen), result

    def test_a_search_observes_the_disk_as_often_with_many_records_as_with_few(self):
        counts, returned = {}, {}
        for records in (4, 28):
            f = self.seeded_many(count=records, body_chars=200)
            counts[records], result = self.observations(
                f, lambda: self.search(f, query=self.QUERY, budget={'max_bytes': 65536}, max_records=30))
            returned[records] = len(result['data']['relevant'])
        self.assertEqual(returned, {4: 4, 28: 28}, 'every record was read')
        self.assertEqual(counts[4], counts[28], counts)

    def test_a_record_read_outside_an_open_connection_still_observes_the_disk(self):
        f = self.seeded_many(count=2, body_chars=200)
        core = self.api2_core(f)
        with core.connection(maintenance=True) as conn:
            head = conn.execute("SELECT * FROM pm_records WHERE record_id='POLICY-A'").fetchone()
            row = conn.execute("SELECT * FROM pm_versions WHERE record_id='POLICY-A' AND version=?",
                               (head['current_version'],)).fetchone()
            inside, _ = self.observations(f, lambda: {'ok': True, 'value': core._evaluate_head(head, row)})
        self.assertEqual(core.__dict__.get('_open_profiles'), [], 'nothing is left standing after the connection')
        outside, _ = self.observations(f, lambda: {'ok': True, 'value': core._evaluate_head(head, row)})
        self.assertEqual((inside, outside), (0, 1))

    def test_a_failed_call_leaves_no_observation_standing(self):
        f = self.seeded_many(count=2, body_chars=200)
        core = self.api2_core(f)
        with self.assertRaises(RuntimeError):
            with core.connection(maintenance=True):
                raise RuntimeError('stop')
        self.assertEqual(core.__dict__.get('_open_profiles'), [])

    def api2_core(self, f):
        """A core set up the way an API 2 call sets one up, with 30 seconds."""
        _, foundation = self.foundation(f)
        return foundation._internal_core(30.0)


class IndexWriterTests(unittest.TestCase):
    def test_the_active_task_lookup_is_a_set(self):
        source = (SCRIPTS / 'memory_db.py').read_text(encoding='utf-8')
        start = source.index('def render_index_projection')
        body = source[start:source.index('\ndef ', start + 10)]
        self.assertIn('active_items = {id(item) for item in mandatory_active}', body)
        self.assertNotIn('item in mandatory_active and', body)


if __name__ == '__main__':
    unittest.main()
