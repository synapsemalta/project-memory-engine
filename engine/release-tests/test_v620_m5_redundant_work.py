# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Focused compilation/preimage contracts on isolated files and stores."""
import contextlib
import os
from pathlib import Path
import sqlite3
import time
from unittest import mock

from support_clone_721 import no_native_clone
from test_v610_core import CoreFixture


class RedundantWorkTests(CoreFixture):
    def test_compilation_reuse_keeps_fresh_modules_and_globals(self):
        path = self.root / 'extension.py'
        path.write_text('items = []\nclass Marker: pass\n')
        with mock.patch.object(self.module, '__file__', str(self.root / 'core.py')):
            first = self.module.load_module('first', path.name)
            first.items.append('private state')
            second = self.module.load_module('second', path.name)
        self.assertIsNot(first, second)
        self.assertIsNot(first.Marker, second.Marker)
        self.assertEqual(second.items, [])
        self.assertEqual((first.__name__, second.__name__), ('first', 'second'))
        info = self.module._compile_module_source.cache_info()
        self.assertEqual((info.misses, info.hits), (1, 1))

    def test_same_size_same_timestamp_source_change_is_observed(self):
        path = self.root / 'extension.py'
        path.write_text('value = 1\n')
        stamp = path.stat()
        with mock.patch.object(self.module, '__file__', str(self.root / 'core.py')):
            self.assertEqual(self.module.load_module('first', path.name).value, 1)
            path.write_text('value = 2\n')
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(self.module.load_module('second', path.name).value, 2)
            path.write_text('bad syntax !!!\n')
            with self.assertRaises(SyntaxError):
                self.module.load_module('third', path.name)
            path.unlink()
            with self.assertRaises(FileNotFoundError):
                self.module.load_module('fourth', path.name)

    def test_compilation_cache_is_bounded(self):
        path = self.root / 'extension.py'
        with mock.patch.object(self.module, '__file__', str(self.root / 'core.py')):
            for i in range(70):
                path.write_text('value = %d\n' % i)
                self.assertEqual(self.module.load_module('extension', path.name).value, i)
        self.assertEqual(self.module._compile_module_source.cache_info().currsize, 64)

    def test_offline_backup_is_exact_validated_preimage_before_write(self):
        self.legacy_db()
        self.core.explicit_direct = False
        snapshots = []
        original = self.legacy._sqlite_snapshot_locked
        def snapshot(source, target):
            original(source, target)
            snapshots.append((str(target), Path(target).read_bytes()))
        # 7.2.1 (Mac checks): the fallback backup on every computer (a Mac would clone; see support_clone_721).
        with mock.patch.object(self.legacy, '_sqlite_snapshot_locked', side_effect=snapshot), no_native_clone():
            with self.core.connection(write=True, semantic=True, maintenance=True) as conn:
                self.assertEqual(len(snapshots), 1)
                self.assertEqual(Path(str(self.db)+'.bak').read_bytes(), snapshots[0][1])
                conn.execute("INSERT INTO meta VALUES('new-value','written')")
        backup = Path(str(self.db)+'.bak')
        self.assertEqual(backup.read_bytes(), snapshots[0][1])
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        with contextlib.closing(sqlite3.connect(backup)) as conn:
            self.assertEqual(conn.execute('PRAGMA quick_check').fetchone()[0], 'ok')
            self.assertIsNone(conn.execute("SELECT value FROM meta WHERE key='new-value'").fetchone())
        with contextlib.closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='new-value'").fetchone()[0], 'written')

    def test_offline_backup_replacement_failure_preserves_old_backup_and_source(self):
        self.legacy_db()
        self.core.explicit_direct = False
        backup = Path(str(self.db)+'.bak')
        backup.write_bytes(b'prior retained backup')
        before = self.db.read_bytes()
        original = self.legacy._replace_with_retry
        def replace(source, target):
            if str(target) == str(backup):
                raise OSError('backup replacement fault')
            return original(source, target)
        with mock.patch.object(self.legacy, '_replace_with_retry', side_effect=replace):
            with self.assertRaises(OSError):
                with self.core.connection(write=True, semantic=True, maintenance=True):
                    self.fail('Mutation body ran before backup was durable')
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(backup.read_bytes(), b'prior retained backup')
        self.assertEqual(self.legacy._conn_meta, {})

    def test_snapshot_validation_failure_does_not_publish_backup(self):
        self.legacy_db()
        self.core.explicit_direct = False
        before = self.db.read_bytes()
        with mock.patch.object(self.legacy, '_sqlite_snapshot_locked', side_effect=sqlite3.DatabaseError('invalid preimage')), \
                no_native_clone():
            with mock.patch.object(self.legacy, '_streamed_atomic_copy') as publish:
                with self.assertRaises(sqlite3.DatabaseError):
                    with self.core.connection(write=True, semantic=True, maintenance=True):
                        self.fail('Unvalidated preimage was accepted')
                publish.assert_not_called()
        self.assertEqual(self.db.read_bytes(), before)

    def test_direct_semantic_backup_still_uses_sqlite_snapshot(self):
        self.legacy_db()
        original = self.legacy._sqlite_snapshot_locked
        # 8.0.0: the backup is renewed once a day (and when there is none), still by the same checked snapshot.
        if os.path.exists(str(self.db)+'.bak'):
            os.utime(str(self.db)+'.bak', (1, 1))
        self.core.deadline = time.monotonic() + 30
        with mock.patch.object(self.legacy, '_sqlite_snapshot_locked', wraps=original) as snapshot:
            with self.core.connection(write=True, semantic=True, maintenance=True):
                pass
            with self.core.connection(write=True, semantic=True, maintenance=True):
                pass
        snapshot.assert_called_once_with(str(self.db), str(self.db)+'.bak')
