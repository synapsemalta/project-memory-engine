# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: the engine's modules are compiled once, not in every process.

load_module reads a module's source afresh and compiled it every time. The compiled code is now kept in the private
cache the hook dispatcher names for Python's own compiled files (sys.pycache_prefix), under a name made from the
exact source bytes and the module's path. Code is only reused for the very bytes it was compiled from; a damaged
entry, a folder that is a link or that others can write to, and a process that names no cache all mean "compile
as before". No store is opened here.
"""
import builtins
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_v620_m1 import SCRIPTS

_spec = importlib.util.spec_from_file_location('pm800_code_cache_core', str(SCRIPTS / 'memory_v61.py'))
core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(core)

SOURCE = b"VALUE = 41 + 1\ndef answer():\n    return VALUE\n"


class CodeCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(os.path.realpath(temp.name))
        self.prefix = self.root / 'pycache'
        self.path = str(self.root / 'helper_module.py')
        core._compile_module_source.cache_clear()
        self.addCleanup(core._compile_module_source.cache_clear)

    def named(self, prefix):
        return mock.patch.object(sys, 'pycache_prefix', None if prefix is None else str(prefix))

    def entries(self):
        return sorted(p for p in self.prefix.rglob('*.bin')) if self.prefix.exists() else []

    def run_code(self, code):
        scope = {}
        exec(code, scope)
        return scope['answer']()

    def compile_fresh(self, source=SOURCE, path=None):
        core._compile_module_source.cache_clear()          # what a new process starts with
        return core._compile_module_source(path or self.path, source)

    def test_without_a_named_cache_nothing_is_kept(self):
        for prefix in (None, 'relative/pycache'):
            with self.subTest(prefix=prefix), self.named(prefix):
                self.assertIsNone(core._code_cache_folder())
                self.assertEqual(self.run_code(self.compile_fresh()), 42)
        self.assertEqual(self.entries(), [])
        self.assertFalse(Path('relative').exists())

    def test_the_second_process_reuses_the_compiled_code(self):
        with self.named(self.prefix):
            first = self.compile_fresh()
            self.assertEqual(len(self.entries()), 1)
            folder = self.entries()[0].parent
            self.assertEqual(folder.parent.name, 'pm-engine-code')
            self.assertIn(importlib.util.MAGIC_NUMBER.hex(), folder.name)        # another Python never shares it
            with mock.patch.object(builtins, 'compile', side_effect=AssertionError('compiled again')):
                second = self.compile_fresh()
            self.assertEqual((self.run_code(first), self.run_code(second)), (42, 42))
            self.assertEqual(second.co_filename, self.path)
            self.assertEqual(len(self.entries()), 1)

    def test_changed_source_is_compiled_again_and_never_served_the_old_code(self):
        with self.named(self.prefix):
            self.compile_fresh()
            changed = SOURCE.replace(b'41 + 1', b'6 * 7 + 1')
            self.assertEqual(self.run_code(self.compile_fresh(changed)), 43)
            self.assertEqual(len(self.entries()), 2)
            self.assertEqual(self.run_code(self.compile_fresh()), 42)

    def test_the_same_source_at_another_path_has_its_own_entry(self):
        other = str(self.root / 'elsewhere' / 'helper_module.py')
        with self.named(self.prefix):
            self.compile_fresh()
            code = self.compile_fresh(path=other)
            self.assertEqual(code.co_filename, other)
            self.assertEqual(len(self.entries()), 2)

    def test_a_damaged_entry_is_ignored_and_replaced(self):
        with self.named(self.prefix):
            self.compile_fresh()
            entry = self.entries()[0]
            good = entry.read_bytes()
            for label, damaged in (('cut short', good[:50]), ('one byte changed', good[:-1] + bytes([good[-1] ^ 1])),
                                   ('empty', b''), ('not ours', b'XXXX' + good[4:])):
                with self.subTest(damage=label):
                    entry.write_bytes(damaged)
                    self.assertIsNone(core._cached_code(self.path, SOURCE))
                    self.assertEqual(self.run_code(self.compile_fresh()), 42)
                    self.assertEqual(entry.read_bytes(), good, 'replaced by a good entry')

    def test_an_entry_for_other_code_is_not_trusted_by_its_name(self):
        # An entry holds code compiled for one path: put under another module's name it is not used.
        other = str(self.root / 'other_module.py')
        with self.named(self.prefix):
            self.compile_fresh()
            self.compile_fresh(b"def answer():\n    return 'other'\n", other)
            ours, theirs = (Path(core._code_cache_path(core._code_cache_folder(), p, s))
                            for p, s in ((self.path, SOURCE), (other, b"def answer():\n    return 'other'\n")))
            ours.write_bytes(theirs.read_bytes())
            self.assertIsNone(core._cached_code(self.path, SOURCE))
            self.assertEqual(self.run_code(self.compile_fresh()), 42)

    @unittest.skipIf(os.name == 'nt', 'folder ownership and modes are checked on Unix only')
    def test_a_folder_others_can_write_to_or_a_link_is_never_used(self):
        with self.named(self.prefix):
            folder = Path(core._code_cache_folder())
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
            self.compile_fresh()
            self.assertEqual(self.entries()[0].stat().st_mode & 0o777, 0o600)
            os.chmod(folder, 0o777)
            self.assertIsNone(core._code_cache_folder())
            with mock.patch.object(core, '_store_code', wraps=core._store_code):
                self.assertEqual(self.run_code(self.compile_fresh()), 42)      # compiled, not read from there
            os.chmod(folder, 0o700)
            real = folder.with_name(folder.name + '-real')
            folder.rename(real)
            os.symlink(real, folder)
            self.assertIsNone(core._code_cache_folder())
            self.assertIsNone(core._cached_code(self.path, SOURCE))

    def test_a_cache_that_cannot_be_written_changes_nothing(self):
        with self.named(self.prefix), mock.patch.object(os, 'replace', side_effect=OSError('disk full')):
            self.assertEqual(self.run_code(self.compile_fresh()), 42)
        self.assertEqual(self.entries(), [])
        leftovers = [p for p in self.prefix.rglob('*.tmp')] if self.prefix.exists() else []
        self.assertEqual(leftovers, [])

    def test_load_module_still_reads_the_source_every_time(self):
        calls = []
        real = Path.read_bytes

        def reading(path):
            calls.append(path.name)
            return real(path)

        with self.named(self.prefix), mock.patch.object(Path, 'read_bytes', reading):
            core.load_module('pm800_probe_a', 'memory_v65_config.py')
            core.load_module('pm800_probe_b', 'memory_v65_config.py')
        self.assertEqual(calls.count('memory_v65_config.py'), 2)


if __name__ == '__main__':
    unittest.main()
