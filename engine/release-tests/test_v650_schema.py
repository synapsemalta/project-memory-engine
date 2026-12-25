# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Extension preservation and rollback contracts on disposable stores."""
import importlib.util
import contextlib
import sqlite3
import unittest
from test_v620_m1 import M1Fixture, SCRIPTS

spec = importlib.util.spec_from_file_location('schema650_tests', SCRIPTS/'memory_v65_schema.py')
schema = importlib.util.module_from_spec(spec)
spec.loader.exec_module(schema)


class ExtensionTests(M1Fixture):
    @contextlib.contextmanager
    def extension_conn(self, f):
        # This creates the proposed schema on this test's own disposable store.
        # It is fixture setup, not a production write or an authority shortcut.
        with contextlib.closing(sqlite3.connect(f.memory/'runtime/continuity.sqlite')) as conn:
            conn.execute('PRAGMA foreign_keys=ON')
            conn.execute('BEGIN IMMEDIATE')
            try:
                yield conn
            finally:
                if conn.in_transaction:
                    conn.rollback()

    def test_addition_preserves_old_rows_versions_and_both_stores(self):
        f = self.fixture('local-direct')
        before = self.sqlstate(f)
        with self.extension_conn(f) as conn:
            if not conn.in_transaction:
                conn.execute('BEGIN IMMEDIATE')
            schema.ensure(conn)
            conn.commit()
        after = self.sqlstate(f)
        self.assertEqual(before['durable'], after['durable'])
        self.assertEqual([x for x in after['continuity'] if 'pm65_' not in x],
                         before['continuity'])
        with self.extension_conn(f) as conn:
            if not conn.in_transaction:
                conn.execute('BEGIN IMMEDIATE')
            schema.ensure(conn)
            conn.commit()
        self.assertEqual(after, self.sqlstate(f))

    def test_no_transaction_or_wrong_store_is_refused(self):
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        with self.assertRaisesRegex(ValueError, 'transaction'):
            schema.ensure(conn)
        conn.execute('BEGIN')
        with self.assertRaisesRegex(ValueError, 'continuity store'):
            schema.ensure(conn)
        self.assertEqual(list(conn.execute("SELECT name FROM sqlite_master")), [])

    def test_newer_feature_version_is_preserved(self):
        f = self.fixture('local-direct')
        with self.extension_conn(f) as conn:
            if not conn.in_transaction:
                conn.execute('BEGIN IMMEDIATE')
            schema.ensure(conn)
            conn.execute("UPDATE pm65_meta SET value='99' WHERE key='feature_version'")
            conn.commit()
        before = self.sqlstate(f)
        with self.extension_conn(f) as conn:
            if not conn.in_transaction:
                conn.execute('BEGIN IMMEDIATE')
            with self.assertRaisesRegex(ValueError, 'downgrade'):
                schema.ensure(conn)
        self.assertEqual(before, self.sqlstate(f))

    def test_transaction_rollback_removes_all_extension_changes(self):
        f = self.fixture('local-direct')
        before = self.sqlstate(f)
        with self.extension_conn(f) as conn:
            if not conn.in_transaction:
                conn.execute('BEGIN IMMEDIATE')
            schema.ensure(conn)
            conn.rollback()
        self.assertEqual(before, self.sqlstate(f))


if __name__ == '__main__':
    unittest.main()
