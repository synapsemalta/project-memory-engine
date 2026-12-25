# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2.1 (Mac checks): the APFS clone path of an offline-copy semantic write, which only a Mac takes.

On macOS the offline-copy stage clones the store (fclonefileat) and checks the clone instead of making a SQLite
backup (the fallback, tested everywhere through support_clone_721). Until 7.2.1 no release test covered this path:
the Mac checks found it by hand. Disposable stores only.
"""
import contextlib
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest import mock

from test_v610_core import CoreFixture


@unittest.skipUnless(sys.platform == 'darwin', 'the native clone path exists on macOS only')
class ClonePathTests(CoreFixture):
    def test_the_clone_path_is_used_and_publishes_a_valid_preimage(self):
        self.legacy_db()
        self.core.explicit_direct = False
        with mock.patch.object(self.legacy, '_sqlite_snapshot_locked', side_effect=AssertionError('the fallback ran')):
            with self.core.connection(write=True, semantic=True, maintenance=True) as conn:
                conn.execute("INSERT INTO meta VALUES('new-value','written')")
        backup = Path(str(self.db) + '.bak')
        with contextlib.closing(sqlite3.connect(backup)) as conn:
            self.assertEqual(conn.execute('PRAGMA quick_check').fetchone()[0], 'ok')
            self.assertIsNone(conn.execute("SELECT value FROM meta WHERE key='new-value'").fetchone())
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        with contextlib.closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='new-value'").fetchone()[0], 'written')

    def test_a_failed_backup_on_the_clone_path_refuses_and_changes_nothing(self):
        self.legacy_db()
        self.core.explicit_direct = False
        before = self.db.read_bytes()
        with mock.patch.object(self.legacy, '_streamed_atomic_copy', side_effect=OSError('injected backup failure')):
            with self.assertRaises(OSError):
                with self.core.connection(write=True, semantic=True, maintenance=True):
                    self.fail('The write ran without its backup')
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(self.legacy._conn_meta, {})
        with self.core.connection(write=True, semantic=True, maintenance=True) as conn:   # the same write works again
            conn.execute("INSERT INTO meta VALUES('after','ok')")


if __name__ == '__main__':
    unittest.main()
