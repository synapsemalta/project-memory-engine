# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: the checked copy of a store file is renewed once a day, not before every change.

Before 8.0.0 almost every change first copied the whole store to <store>.bak and checked the copy: six copies in one
ordinary save, each as long as the store is large. The copy is now renewed before the first change after
store_backup_interval_hours (24) and whenever there is none; a copy that fails its check still refuses the change;
a copy that runs out of time lets the change go on, keeps the backup that was there and leaves the work to the
background chores, which get more time. 0 hours keeps the old behaviour. Disposable stores only.
"""
import os
import sqlite3
import sys
import time
import unittest
from unittest import mock

from test_v620_m1 import M1Fixture, SCRIPTS

sys.path.insert(0, str(SCRIPTS))
from memory_v65_config import SPECS  # noqa: E402


class StoreBackupTests(M1Fixture):
    def change(self, f, plane='durable'):
        """One change of the kind that used to copy the store first (nothing is written in it)."""
        with self.api2_core(f).connection(write=True, semantic=True, plane=plane, maintenance=True):
            pass

    def api2_core(self, f):
        """A core set up the way an API 2 call sets one up, with 30 seconds."""
        _, foundation = self.foundation(f)
        return foundation._internal_core(30.0)

    def paths(self, f, plane='durable'):
        store = str(f.db) if plane == 'durable' else str(f.memory / 'runtime' / 'continuity.sqlite')
        return store, store + '.bak', store + '.bak.late'

    def age(self, path, hours):
        when = time.time() - hours * 3600
        os.utime(path, (when, when))

    def stamp(self, path):
        info = os.stat(path)
        return info.st_mtime_ns, info.st_size

    def test_the_setting(self):
        self.assertEqual(SPECS['store_backup_interval_hours'], (24, 'int', 0, 8760))

    def test_a_backup_is_made_when_there_is_none_and_kept_for_a_day(self):
        for plane in ('durable', 'continuity'):
            with self.subTest(plane=plane):
                f = self.fixture('local-direct')
                store, bak, late = self.paths(f, plane)
                if os.path.exists(bak):
                    os.remove(bak)
                self.change(f, plane)
                self.assertTrue(os.path.isfile(bak), 'no backup yet: the first change makes one')
                with sqlite3.connect('file:' + bak + '?mode=ro', uri=True) as copy:
                    self.assertEqual(copy.execute('PRAGMA quick_check').fetchone()[0], 'ok')
                self.age(bak, 2)
                before = self.stamp(bak)
                with mock.patch.object(f.core.L, '_sqlite_snapshot_locked', side_effect=AssertionError('copied again')):
                    self.change(f, plane); self.change(f, plane)
                self.assertEqual(self.stamp(bak), before, 'two hours old: later changes leave it alone')
                self.assertFalse(os.path.exists(late))

    def test_a_backup_older_than_the_interval_is_renewed_before_the_next_change(self):
        f = self.fixture('local-direct')
        store, bak, _ = self.paths(f)
        self.change(f)
        self.age(bak, 25)
        before = self.stamp(bak)
        self.assertTrue(self.api2_core(f).backup_due(store))
        self.change(f)
        self.assertNotEqual(self.stamp(bak), before)
        self.assertFalse(self.api2_core(f).backup_due(store))

    def test_a_backup_dated_in_the_future_is_renewed(self):
        f = self.fixture('local-direct')
        store, bak, _ = self.paths(f)
        self.change(f)
        self.age(bak, -48)                         # a clock that jumped back
        self.assertTrue(self.api2_core(f).backup_due(store))
        self.change(f)
        self.assertFalse(self.api2_core(f).backup_due(store))

    def test_zero_hours_copies_before_every_change_as_before(self):
        f = self.fixture('local-direct')
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  store_backup_interval_hours: 0\n')
        store, bak, _ = self.paths(f)
        self.change(f)
        calls = []
        real = f.core.L._sqlite_snapshot_locked
        with mock.patch.object(f.core.L, '_sqlite_snapshot_locked',
                               side_effect=lambda *a, **k: (calls.append(a), real(*a, **k))[1]):
            self.change(f); self.change(f)
        self.assertEqual(len(calls), 2)
        with mock.patch.object(f.core.L, '_sqlite_snapshot_locked', side_effect=f.core.L.BackupDeadline('late')):
            with self.assertRaises(sqlite3.OperationalError):
                self.change(f)                     # the old behaviour: its time-out refuses the change

    def test_a_copy_that_fails_its_check_still_refuses_the_change(self):
        f = self.fixture('local-direct')
        store, bak, late = self.paths(f)
        self.change(f)
        self.age(bak, 30)
        before = self.stamp(bak)
        with mock.patch.object(f.core.L, '_sqlite_snapshot_locked',
                               side_effect=sqlite3.DatabaseError('Backup failed integrity validation')):
            with self.assertRaises(sqlite3.DatabaseError):
                self.change(f)
        self.assertEqual(self.stamp(bak), before, 'the good backup is never replaced by a failed one')
        self.assertFalse(os.path.exists(late))

    def test_a_copy_that_runs_out_of_time_lets_the_change_go_on(self):
        f = self.fixture('local-direct')
        store, bak, late = self.paths(f)
        self.change(f)
        self.age(bak, 30)
        before = self.stamp(bak)
        attempts = []

        def too_slow(*args, **kwargs):
            attempts.append(f.core.L._snapshot_time.seconds)        # the time the engine allowed this copy
            raise f.core.L.BackupDeadline('Backup deadline exceeded')

        with mock.patch.object(f.core.L, '_sqlite_snapshot_locked', side_effect=too_slow):
            self.change(f)                         # no error: the change itself is not refused
            self.change(f); self.change(f)
        self.assertEqual(len(attempts), 1, 'not tried again in a call for an hour')
        self.assertLessEqual(attempts[0], 10.0)
        self.assertEqual(self.stamp(bak), before)
        self.assertTrue(os.path.isfile(late))
        # The background chores make it, with more time, and clear the mark.
        self.assertEqual(self.api2_core(f).backup_now('durable', seconds=60.0), 'made')
        self.assertNotEqual(self.stamp(bak), before)
        self.assertFalse(os.path.exists(late))
        self.assertEqual(self.api2_core(f).backup_now('durable', seconds=60.0), 'fresh')

    def test_after_an_hour_a_call_tries_again(self):
        f = self.fixture('local-direct')
        store, bak, late = self.paths(f)
        self.change(f)
        self.age(bak, 30)
        with mock.patch.object(f.core.L, '_sqlite_snapshot_locked', side_effect=f.core.L.BackupDeadline('late')):
            self.change(f)
        self.age(late, 2)
        self.change(f)
        self.assertFalse(self.api2_core(f).backup_due(store))
        self.assertFalse(os.path.exists(late))

    def test_the_copy_itself_stops_at_its_time_and_publishes_nothing(self):
        f = self.fixture('local-direct')
        store, bak, _ = self.paths(f)
        self.change(f)
        before = self.stamp(bak)
        with self.assertRaises(f.core.L.BackupDeadline):
            with f.core.L.snapshot_within(-1.0):
                f.core.L._sqlite_snapshot_locked(store, bak)
        self.assertFalse(hasattr(f.core.L._snapshot_time, 'seconds'), 'the time named for one call does not stay')
        self.assertEqual(self.stamp(bak), before)
        leftovers = [name for name in os.listdir(os.path.dirname(bak)) if name.startswith('.pm-snapshot-')]
        self.assertEqual(leftovers, [])

    def test_the_background_chores_report_what_they_made(self):
        f = self.fixture('local-direct')
        store, bak, _ = self.paths(f)
        self.change(f); self.change(f, 'continuity')
        self.age(bak, 30)
        import memory_v65_background as background
        _, foundation = self.foundation(f)
        status = {}
        background._store_backups(status, foundation)
        self.assertEqual(status, {'backups': {'durable': 'made'}})
        status = {}
        background._store_backups(status, foundation)
        self.assertEqual(status, {})


if __name__ == '__main__':
    unittest.main()
