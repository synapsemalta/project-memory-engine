# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Filesystem admission tests; no live stores and no mounted-share claims."""
import io
import importlib.util
import os
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest import mock
from test_v610_core import CoreFixture, SCRIPTS

spec = importlib.util.spec_from_file_location('storage650_tests', SCRIPTS/'memory_v65_storage.py')
storage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage)


class StorageTypeTests(unittest.TestCase):
    def test_remote_families_refuse_and_local_types_remain(self):
        for name in ('fuse', 'fuse.sshfs', 'macfuse', 'osxfuse', 'fusefs', 'nfs4',
                     'smbfs', 'cifs', '9p', 'virtiofs', 'afpfs', 'webdav', 'ceph'):
            with self.subTest(filesystem=name), self.assertRaises(storage.StorageAdmissionError) as raised:
                storage.admit_type(name)
            self.assertEqual(raised.exception.code, 'STORAGE_REMOTE_UNSUPPORTED')
        for name in ('apfs', 'hfs', 'ext4', 'xfs', 'btrfs', 'tmpfs', 'overlay', 'ntfs'):
            self.assertEqual(storage.admit_type(name), name)

    def test_missing_type_is_unverified_not_assumed_local(self):
        for value in ('', ' ', None):
            with self.assertRaises(storage.StorageAdmissionError) as raised:
                storage.admit_type(value)
            self.assertEqual(raised.exception.code, 'STORAGE_LOCATION_UNVERIFIED')

    def test_linux_longest_mount_and_component_boundary(self):
        lines = ('1 0 1:1 / / rw - ext4 /dev/root rw\n'
                 '2 1 0:2 / /mnt/share rw - fuse.portal share rw\n'
                 '3 2 0:3 / /mnt/share/local rw - tmpfs tmpfs rw\n')
        # This fixture models Linux path semantics even when run on Windows.
        with mock.patch.object(storage, 'Path', PurePosixPath):
            self.assertEqual(storage.linux_filesystem('/mnt/share/store', lines), 'fuse.portal')
            self.assertEqual(storage.linux_filesystem('/mnt/shared/store', lines), 'ext4')
            self.assertEqual(storage.linux_filesystem('/mnt/share/local/store', lines), 'tmpfs')

    def test_mount_escapes_bind_roots_and_equal_depth_overmounts(self):
        lines = ('1 0 1:1 / / rw - ext4 /dev/root rw\n'
                 '2 1 0:2 /a /path\\040with\\040spaces rw - nfs server rw\n'
                 '3 1 0:3 /b /path\\040with\\040spaces rw - cifs server rw\n')
        with mock.patch.object(storage, 'Path', PurePosixPath):
            self.assertEqual(storage.linux_filesystem('/path with spaces/db', lines), 'cifs')
            with self.assertRaises(storage.StorageAdmissionError):
                storage.linux_filesystem('/store', 'malformed mount information')

    def test_symlink_is_resolved_before_mount_inspection(self):
        with tempfile.TemporaryDirectory(prefix='pm650-mount-') as temp:
            root = Path(temp)
            real = root/'real'; real.mkdir()
            link = root/'link'; link.symlink_to(real, target_is_directory=True)
            expected = real.resolve()
            self.assertEqual(storage.existing_ancestor(link/'new'/'memory.sqlite'), expected)

    def test_inspection_error_fails_closed_without_creating_paths(self):
        with tempfile.TemporaryDirectory(prefix='pm650-inspect-') as temp:
            path = Path(temp)/'missing'/'memory.sqlite'
            with mock.patch.object(storage, 'sys', SimpleNamespace(platform='darwin')), \
                 mock.patch.object(storage, 'os', SimpleNamespace(name='posix')), \
                 mock.patch.object(storage, 'darwin_filesystem', side_effect=OSError('not readable')) as inspect:
                with self.assertRaises(storage.StorageAdmissionError) as raised:
                    storage.assert_local_storage([path])
            self.assertEqual(raised.exception.code, 'STORAGE_LOCATION_UNVERIFIED')
            inspect.assert_called_once()
            self.assertFalse(path.parent.exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'native Darwin structure smoke test')
    def test_native_darwin_inspection_uses_sdk_layout(self):
        self.assertEqual(storage._DarwinStatFS64.fstypename.offset, 72)
        self.assertTrue(storage.darwin_filesystem(Path(tempfile.gettempdir())))

    def test_both_store_paths_are_inspected(self):
        with tempfile.TemporaryDirectory(prefix='pm650-pair-') as temp:
            root = Path(temp); (root/'runtime').mkdir()
            visited = []
            def inspect(path):
                visited.append(path)
                return 'nfs' if path.name == 'runtime' else 'apfs'
            with mock.patch.object(storage, 'sys', SimpleNamespace(platform='darwin')), \
                 mock.patch.object(storage, 'os', SimpleNamespace(name='posix')), \
                 mock.patch.object(storage, 'darwin_filesystem', side_effect=inspect):
                with self.assertRaises(storage.StorageAdmissionError):
                    storage.assert_local_storage([root/'memory.sqlite', root/'runtime/continuity.sqlite'])
            self.assertEqual(len(visited), 2)


class CoreStorageGuardTests(CoreFixture):
    def refusal(self):
        error = self.legacy.StorageModeError('STORAGE_REMOTE_UNSUPPORTED: fixture remote mount')
        error.code = 'STORAGE_REMOTE_UNSUPPORTED'
        return error

    def test_api_observer_refuses_before_sqlite_open(self):
        self.legacy_db()
        before = self.db.read_bytes()
        with mock.patch.object(self.legacy, '_assert_local_storage_paths', side_effect=self.refusal()), \
             mock.patch.object(self.module.sqlite3, 'connect', side_effect=AssertionError('SQLite opened')):
            result = self.core.execute('discover', self.request())
        self.assertFalse(result['ok'])
        self.assertEqual(result['error']['code'], 'STORAGE_REMOTE_UNSUPPORTED')
        self.assertEqual(self.db.read_bytes(), before)

    def test_legacy_observer_refuses_before_lock_or_sqlite(self):
        with mock.patch.object(self.legacy, '_assert_local_storage_paths', side_effect=self.refusal()), \
             mock.patch.object(self.legacy, '_acquire_io_guard', side_effect=AssertionError('lock created')):
            with self.assertRaises(self.legacy.StorageModeError):
                self.legacy.get_observer_conn(str(self.db), direct_io=True)
        self.assertFalse(self.db.exists())


if __name__ == '__main__':
    unittest.main()
