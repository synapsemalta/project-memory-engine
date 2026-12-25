# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.5.0 Windows build (W37): the watcher's limits file is read again after a quick rewrite.

a hosted test run (#20261103.6, 3 Nov 2026): test_v750_watch_engine's raised-floor test read the old value back after the
limits file was rewritten. The engine keeps the last copy it read and uses it while the file's device, index, size
and last-write time are unchanged; on Windows a file rewritten within one clock tick (about 15 ms) keeps its time, so
a rewrite with the same size went unseen (run 45 passed by the luck of the clock). The Windows engine now uses the
copy only for a file last written over 2 seconds ago. This file is in the Windows package only
(tools/mac/windows_fixes_750.py adds it with the fix); the Mac engine is unchanged.

The rewrite keeps the file's time exactly (os.utime), as Windows' clock does, so these checks run on any system.
"""
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_v620_m1 import SCRIPTS

spec = importlib.util.spec_from_file_location('pm750_w37_limits', SCRIPTS / 'memory_v75_watch_limits.py')
limits = importlib.util.module_from_spec(spec)
spec.loader.exec_module(limits)


class QuickRewrite(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(os.path.realpath(folder.name))
        self.path, self.key = root / 'limits.json', str(root)
        self.reads = mock.patch.object(limits, '_module', wraps=limits._module)
        self.counted = self.reads.start()
        self.addCleanup(self.reads.stop)

    def write(self, value, mtime_ns=None):
        self.path.write_text(json.dumps({'format': 1, 'projects': {self.key: {'must_have_floor_bytes': {'value': value}}}}))
        os.chmod(self.path, 0o600)
        if mtime_ns is not None:
            os.utime(self.path, ns=(mtime_ns, mtime_ns))

    def test_a_rewrite_with_the_same_size_and_time_is_read_again(self):
        self.write(49152)
        self.assertEqual(limits.must_have_floor(self.key, self.path), 49152)
        before = os.lstat(self.path)
        self.write(65536, mtime_ns=before.st_mtime_ns)          # same size, same time: one Windows clock tick
        after = os.lstat(self.path)
        self.assertEqual((after.st_size, after.st_mtime_ns), (before.st_size, before.st_mtime_ns))
        self.assertEqual(limits.must_have_floor(self.key, self.path), 65536)
        self.assertEqual(self.counted.call_count, 2)

    def test_a_file_written_long_ago_is_still_read_once(self):
        self.write(49152, mtime_ns=time.time_ns() - 10_000_000_000)
        for _ in range(3):
            self.assertEqual(limits.must_have_floor(self.key, self.path), 49152)
        self.assertEqual(self.counted.call_count, 1)


if __name__ == '__main__':
    unittest.main()
