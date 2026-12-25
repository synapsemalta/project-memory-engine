# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0 Windows build: the storage module's checks once per operation, on real Windows. Windows only.

The simulated cases are in test_windows_fs_checks_780.py; these repeat the key ones with the real Windows calls, in
disposable folders under the test account's temp folder (permissions changed only with icacls on those folders):
an object's volume serial is the one the drive check found (what the module relies on to check each drive once per
process), a folder the operation holds cannot be renamed until it ends, a junction or a bad new folder below the
memory folder is refused, another thread checks for itself, and the module makes far fewer Windows calls than the
7.7.1 module (windows_fs_reference_771.py) for the same files.
"""
import collections
import contextvars
import ctypes
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import uuid

HERE = Path(__file__).resolve().parent
NEW = HERE.parent / 'codex-skills-folder/project-memory/scripts/memory_v62_fs.py'
OLD = HERE / 'windows_fs_reference_771.py'
DATA = b'{"kind":"notice","text":"' + b'x' * 960 + b'"}\n'


def load(path):
    spec = importlib.util.spec_from_file_location('windows_780_case_' + uuid.uuid4().hex[:8], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Counted:
    """Counts the Windows calls one module makes through its own _Api."""
    NAMES = {'k': ('CreateFileW', 'CloseHandle', 'FlushFileBuffers', 'GetVolumePathNameW', 'GetVolumeInformationW',
                   'GetDriveTypeW', 'GetFileInformationByHandle', 'GetFileInformationByHandleEx'),
             'a': ('GetSecurityInfo', 'ConvertSidToStringSidW', 'GetAce', 'GetAclInformation')}

    def __init__(self, module):
        self.counts = collections.Counter()
        api = module._api()
        for library, names in self.NAMES.items():
            owner = getattr(api, library)
            for name in names:
                setattr(owner, name, self.wrap(name, getattr(owner, name)))

    def wrap(self, name, original):
        def counted(*args):
            self.counts[name] += 1
            return original(*args)
        return counted


def rename_soon(source, target):
    """os.rename, waiting out a virus scanner that holds a new file for a moment."""
    for delay in (0.05, 0.1, 0.2, 0.4, 0.8, 1.6, 3.2, 0):
        try:
            os.rename(source, target)
            return
        except PermissionError:
            if not delay:
                raise
            time.sleep(delay)


def engine_save(fs, path, project, data=DATA):
    """The Windows branch of the engine's protected JSON save (memory_v62 _write_json), call for call."""
    target, anchor = fs._path(path), fs._path(project)
    fs.validate_prefix(target)
    fs.validate_prefix(target.parent)
    fs.private_directory(target.parent)
    fs.validate_prefix(target.parent)
    fs.sync_chain(target.parent, anchor)
    result = fs.write_bytes(target, data, purpose='protected_json')
    if fs.scope_anchor() != anchor:
        fs.validate_prefix(target.parent)
        fs.sync_chain(target.parent, anchor)
    return result


@unittest.skipUnless(os.name == 'nt', 'Windows storage calls')
class NativeChecks780(unittest.TestCase):
    def setUp(self):
        self.fs = load(NEW)
        self.root = self.fs.private_directory(Path(tempfile.mkdtemp(prefix='w780-')))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.project = self.root / 'Shop'
        self.memory = self.project / 'project_memory'
        self.project.mkdir()

    def test_a_checked_object_is_on_the_volume_the_drive_check_found(self):
        anchor = self.root.anchor
        serial, maximum, flags = ctypes.c_uint32(), ctypes.c_uint32(), ctypes.c_uint32()
        name = ctypes.create_unicode_buffer(64)
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        self.assertTrue(kernel32.GetVolumeInformationW(anchor, None, 0, ctypes.byref(serial), ctypes.byref(maximum),
                                                       ctypes.byref(flags), name, 64), ctypes.get_last_error())
        identity = self.fs.validate_private(self.root, directory=True)
        self.assertEqual(identity[0], serial.value, 'GetFileInformationByHandle and GetVolumeInformationW agree')
        self.assertEqual(self.fs._volume(self.fs._path(anchor)), serial.value)
        self.assertEqual(self.fs._process.volumes.get(self.fs._drive(anchor)), serial.value)

    def test_only_folders_only_administrators_can_change_are_remembered(self):
        self.fs.write_bytes(self.memory / 'a.json', DATA)
        remembered = []
        for folder in [*reversed(self.fs._path(self.memory).parents)][:3]:
            verdict = {}
            with self.fs._handle(folder, private=False, directory=True, verdict=verdict):
                pass
            parent_ok = folder.parent == folder or str(folder.parent) in remembered
            expected = verdict['admin_only'] and parent_ok
            self.assertEqual(str(folder) in self.fs._process.system, expected, (str(folder), verdict))
            if expected:
                remembered.append(str(folder))
            print('folder', folder, 'only administrators can change it:', verdict['admin_only'])
        self.assertNotIn(str(self.root), self.fs._process.system, 'the account\'s own folders are never remembered')

    def test_far_fewer_windows_calls_than_771_for_the_same_saves(self):
        totals = {}
        for label, path in (('7.7.1', OLD), ('7.8.0', NEW)):
            fs = load(path)
            project = self.root / ('p' + label.replace('.', ''))
            memory = project / 'project_memory'
            project.mkdir()
            with fs.operation(memory):                      # warm up: the first save makes the folders
                engine_save(fs, memory / 'runtime' / 'state.json', project)
            counted = Counted(fs)
            started = time.perf_counter()
            with fs.operation(memory):
                for index in range(5):
                    engine_save(fs, memory / 'runtime' / 'state.json', project, DATA + bytes([index]))
                    fs.write_bytes(memory / 'runtime' / 'background' / 'save.json', DATA)
            totals[label] = (dict(counted.counts), (time.perf_counter() - started) / 5)
            self.assertEqual((memory / 'runtime' / 'state.json').read_bytes(), DATA + bytes([4]))
        for label, (counts, seconds) in totals.items():
            print(label, 'per engine save and safe save: %.1f ms,' % (seconds * 1000),
                  {name: count / 5 for name, count in sorted(counts.items())})
        old, new = totals['7.7.1'][0], totals['7.8.0'][0]
        self.assertLessEqual(new['GetSecurityInfo'], old['GetSecurityInfo'] * 0.6)
        self.assertEqual(new.get('GetVolumePathNameW', 0), 0)
        self.assertEqual(new.get('ConvertSidToStringSidW', 0), 0)
        self.assertEqual(new['FlushFileBuffers'], old['FlushFileBuffers'])

    def test_the_same_files_and_refusals_as_771(self):
        outcomes = {}
        for label, path in (('7.7.1', OLD), ('7.8.0', NEW)):
            fs = load(path)
            project = self.root / ('s' + label.replace('.', ''))
            memory = project / 'project_memory'
            project.mkdir()
            steps = []

            def attempt(name, fn, *args, **kwargs):
                try:
                    fn(*args, **kwargs)
                    steps.append((name, 'ok'))
                except Exception as error:
                    steps.append((name, type(error).__name__, getattr(error, 'reason', None)))
            with fs.operation(memory):
                attempt('save', engine_save, fs, memory / 'runtime' / 'state.json', project)
                attempt('exclusive', fs.write_bytes, memory / 'pending' / 'a.json', DATA, exclusive=True)
                attempt('exclusive again', fs.write_bytes, memory / 'pending' / 'a.json', DATA, exclusive=True)
                attempt('copy', fs.copy_file, memory / 'runtime' / 'state.json', memory / 'backup' / 'state.json')
                attempt('preimage', fs.immutable_copy, memory / 'runtime' / 'state.json', memory / 'pre' / 's.json')
                attempt('archive', fs.archive, memory / 'pending' / 'a.json', memory / 'done' / 'a.json', project)
                attempt('remove', fs.unlink_and_sync, memory / 'backup' / 'state.json')
            result = subprocess.run(['icacls', str(memory / 'runtime'), '/grant', '*S-1-1-0:(OI)(CI)M'],
                                    capture_output=True, text=True, timeout=30,
                                    stdin=subprocess.DEVNULL)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            with fs.operation(memory):
                attempt('refused', engine_save, fs, memory / 'runtime' / 'state.json', project, DATA + b'2')
            files = sorted((p.relative_to(memory).as_posix(), p.read_bytes()) for p in memory.rglob('*') if p.is_file())
            outcomes[label] = (steps, files)
        self.assertEqual(outcomes['7.8.0'], outcomes['7.7.1'])
        self.assertEqual(outcomes['7.8.0'][0][-1], ('refused', 'WindowsStorageError', 'untrusted_principal'))

    def test_a_folder_held_by_the_operation_cannot_be_renamed_until_it_ends(self):
        with self.fs.operation(self.memory):
            engine_save(self.fs, self.memory / 'runtime' / 'state.json', self.project)
            with self.assertRaises(PermissionError) as refused:
                os.rename(self.project, self.root / 'aside')
            # Windows refuses to rename a folder that is held open: access denied (5) on Windows Server 2022,
            # a sharing violation (32) where the system reports the open handle that way.
            self.assertIn(refused.exception.winerror, (5, 32), 'refused: the operation holds the folder')
        rename_soon(self.project, self.root / 'aside')
        self.assertTrue((self.root / 'aside' / 'project_memory' / 'runtime' / 'state.json').is_file())

    def test_a_junction_put_below_the_memory_folder_between_calls_is_refused(self):
        elsewhere = self.fs.private_directory(self.root / 'elsewhere')
        runtime = self.memory / 'runtime'
        with self.fs.operation(self.memory):
            engine_save(self.fs, runtime / 'state.json', self.project)
            rename_soon(runtime, self.memory / 'runtime-aside')    # not held between calls: below the root
            result = subprocess.run(['cmd', '/d', '/c', 'mklink', '/J', str(runtime), str(elsewhere)],
                                    capture_output=True, text=True, timeout=30,
                                    stdin=subprocess.DEVNULL)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.addCleanup(os.rmdir, runtime)
            with self.assertRaises(self.fs.WindowsStorageError) as refused:
                engine_save(self.fs, runtime / 'state.json', self.project, DATA + b'2')
        self.assertEqual(refused.exception.reason, 'reparse')
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_a_bad_new_folder_inside_a_held_folder_is_refused(self):
        with self.fs.operation(self.memory):
            engine_save(self.fs, self.memory / 'runtime' / 'state.json', self.project)
            shared = self.fs.private_directory(self.memory / 'shared')
            result = subprocess.run(['icacls', str(shared), '/grant', '*S-1-1-0:(OI)(CI)M'],
                                    capture_output=True, text=True, timeout=30,
                                    stdin=subprocess.DEVNULL)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            with self.assertRaises(self.fs.WindowsStorageError) as refused:
                self.fs.write_bytes(shared / 'a.json', DATA)
        self.assertEqual(refused.exception.reason, 'untrusted_principal')
        self.assertFalse((shared / 'a.json').exists())

    def test_another_thread_checks_the_held_folders_for_itself(self):
        path = self.memory / 'runtime' / 'state.json'
        with self.fs.operation(self.memory):
            engine_save(self.fs, path, self.project)
            counted = Counted(self.fs)
            self.fs.validate_prefix(path)
            here = counted.counts['GetSecurityInfo']
            context, seen = contextvars.copy_context(), []

            def other():
                before = counted.counts['GetSecurityInfo']
                context.run(self.fs.validate_prefix, path)
                seen.append(counted.counts['GetSecurityInfo'] - before)
            worker = threading.Thread(target=other)
            worker.start()
            worker.join()
        self.assertEqual(here, 2, 'on its own thread: the runtime folder and the file')
        self.assertGreater(seen[0], here + 2, 'another thread checks the folders the operation holds')


if __name__ == '__main__':
    unittest.main()
