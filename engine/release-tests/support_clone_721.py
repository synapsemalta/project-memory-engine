# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2.1 (Mac checks): make the native clone unavailable for a test of the SQLite-backup fallback.

The offline-copy stage (memory_v62_offline_stage) clones the store on APFS with fclonefileat (macOS only) and
validates the clone; the SQLite backup (memory_db._sqlite_snapshot_locked) is its fallback where cloning is
unavailable, which on Linux is always. Tests that inject faults into that fallback make cloning unavailable, so
they test the same path on every computer. The clone path itself is tested in test_v721_clone_path.py (macOS).
"""
import contextlib
import ctypes
from unittest import mock


class _WithoutClone:
    def __init__(self, library):
        self._library = library

    def __getattr__(self, name):
        if name == 'fclonefileat':
            raise AttributeError(name)            # _clone_fd then reports cloning as unsupported
        return getattr(self._library, name)


@contextlib.contextmanager
def no_native_clone():
    real = ctypes.CDLL

    def cdll(name, *args, **kwargs):
        library = real(name, *args, **kwargs)
        return _WithoutClone(library) if name is None else library
    with mock.patch.object(ctypes, 'CDLL', side_effect=cdll):
        yield
