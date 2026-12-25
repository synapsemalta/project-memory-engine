# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0 Windows build (W27, W35): the fixes from a hosted test run (#20261102.2, 2-3 Nov 2026).

W27: with more than 64 waiting messages a whole capture is refused before any notice is archived (archiving 64 first
took Windows past the call's 30 s deadline, so the AI got STORAGE_BUSY, a dead end), and a capture archives its notices
in one memory_v62_fs flush batch, in which a folder flushed once is not flushed again until the module adds or removes
an entry in it; a notice already retired at import is not retired again (run 41: the page of 64 was still too slow).
W35: Windows has no O_NOFOLLOW, so the Claude Code transcript reader refuses a link before it opens the file. This file is in the Windows package only (tools/mac/windows_fixes_730.py adds it with the fixes); the Mac engine
is unchanged.

The Windows calls are stood in for here, so these checks run on any system; on Windows, test_v668_capture_and_cues and
test_v730_claude_context_watch run the whole of each for real.
"""
import ast
import contextlib
import os
import pathlib
from pathlib import Path, PureWindowsPath
import shutil
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

import test_v668_capture_and_cues as cues
import test_v730_claude_context_watch as watch

SCRIPTS = Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import memory_v62_fs as fs  # noqa: E402
import memory_v65_adapter_base  # noqa: E402,F401  (loaded before os.name is stood in for below)
import memory_v65_adapter_claude_code  # noqa: E402,F401
from memory_v65_host import read_claude_transcript  # noqa: E402


class RefusedBeforeArchiving(cues.WaitingMessagesTests):
    """W27: a whole capture past 64 waiting messages archives nothing; the classified page is archived once each."""
    for _name in [n for n in vars(cues.WaitingMessagesTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def counting_archives(self, f):
        """Each capture's notice archives (re-establishing, on Windows a retirement and its flushes), by event id.
        The engine loads memory_v62 afresh for every call, so the count goes into each copy as it is loaded."""
        engine = f.core._execute_operation.__func__.__globals__
        original, archived = engine['load_module'], []

        def load_module(name, filename):
            module = original(name, filename)
            if name == 'pm62_foundation':
                archive = module.Foundation._archive_notice

                def counted(foundation, event_id, **options):
                    archived.append(event_id)
                    return archive(foundation, event_id, **options)
                module.Foundation._archive_notice = counted
            return module
        patcher = mock.patch.dict(engine, {'load_module': load_module})
        patcher.start()
        self.addCleanup(patcher.stop)
        return archived

    def test_more_than_64_waiting_are_refused_before_any_notice_is_archived(self):
        f = self.fixture()
        self.capture(f)
        events = [self.notice_for_run(f) for _ in range(66)]
        archived = self.counting_archives(f)
        out = f.core.execute('request_capture', self.capture_request(f, mode='no_request_change'))
        self.assertEqual(out['error']['code'], 'REQUEST_CAPTURE_PENDING', out)
        self.assertIn('classify the oldest 64', out['error']['message'])
        self.assertEqual(archived, [], 'nothing is archived before the refusal')
        page = self.capture_request(f, mode='no_request_change')
        page['classify_subset'] = True
        out = f.core.execute('request_capture', page)
        self.assertTrue(out['ok'], out)
        self.assertEqual(archived, events[:64], 'the classified page is archived, each notice once, oldest first')


class FlushBatch(unittest.TestCase):
    """W27: in a batch memory_v62_fs flushes a folder once until it changes it (the Windows calls stood in for)."""

    def setUp(self):
        self.flushed = []
        api = types.SimpleNamespace(check=lambda ok: ok, k=types.SimpleNamespace(
            FlushFileBuffers=lambda handle: self.flushed.append(handle) or 1))

        @contextlib.contextmanager
        def parents(path, private_parent=True):
            yield fs._path(path)

        @contextlib.contextmanager
        def handle(path, **options):
            yield str(path), None
        for name, value in (('_path', lambda path: PureWindowsPath(os.fspath(path))), ('_api', lambda: api),
                            ('_parents', parents), ('_handle', handle), ('_tick', lambda: None),
                            ('_fault', lambda *args, **details: None)):
            patcher = mock.patch.object(fs, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_an_unchanged_folder_is_flushed_once_in_a_batch(self):
        with fs.flush_batch():
            for _ in range(3):
                fs.sync_chain('C:\\Users\\a\\Shop\\project_memory\\runtime', 'C:\\Users\\a\\Shop')
        self.assertEqual(self.flushed, ['C:\\Users\\a\\Shop\\project_memory\\runtime',
                                        'C:\\Users\\a\\Shop\\project_memory', 'C:\\Users\\a\\Shop'])

    def test_a_folder_changed_in_the_batch_is_flushed_again(self):
        folder = 'C:\\Users\\a\\Shop\\project_memory'
        with fs.flush_batch():
            fs.sync_directory(folder)
            fs._changed(folder)
            fs.sync_directory(folder)
            fs.sync_directory(folder)
        self.assertEqual(self.flushed, [folder, folder])

    def test_outside_a_batch_every_flush_happens(self):
        folder = 'C:\\Users\\a\\Shop\\project_memory'
        fs.sync_directory(folder)
        fs._changed(folder)                     # nothing to forget outside a batch
        fs.sync_directory(folder)
        self.assertEqual(self.flushed, [folder, folder])

    def test_a_nested_batch_keeps_the_enclosing_record(self):
        folder = 'C:\\Users\\a\\Shop\\project_memory'
        with fs.flush_batch():
            fs.sync_directory(folder)
            with fs.flush_batch():
                fs.sync_directory(folder)
            fs.sync_directory(folder)
        self.assertEqual(self.flushed, [folder])

    def test_every_call_that_adds_or_removes_an_entry_marks_its_folder(self):
        changing = {'CreateDirectoryW', 'CreateHardLinkW', 'MoveFileExW', 'DeleteFileW', 'unlink', 'protect'}
        marked = []
        for node in ast.walk(ast.parse(Path(fs.__file__).read_text(encoding='utf-8'))):
            if not isinstance(node, ast.FunctionDef) or node.name == 'protect':
                continue
            calls = [c for c in ast.walk(node) if isinstance(c, ast.Call)]
            names = {c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, 'id', None) for c in calls}
            creates = any(getattr(c.func, 'attr', None) == 'CreateFileW' and len(c.args) > 4
                          and isinstance(c.args[4], ast.Constant) and c.args[4].value in (1, 4) for c in calls)
            if names & changing or creates:                       # 1 CREATE_NEW, 4 OPEN_ALWAYS
                marked.append(node.name)
                self.assertIn('_changed', names, node.name + ' changes a folder without marking it')
        self.assertEqual(sorted(marked), sorted(['private_directory', '_protect_inherited', 'create_private_fd',
                                                 'open_lock', 'publish', '_write_bytes', '_copy_file', 'unlink_and_sync']))

    def test_a_capture_archives_in_one_batch(self):
        requests = (SCRIPTS / 'memory_v62_requests.py').read_text(encoding='utf-8')
        invoke = requests.index('    def invoke(self,response):')
        loop = requests.index("for row in self.pending:\n                        self.f._archive_notice(row['event_id'])", invoke)
        self.assertIn('fs.flush_batch()', requests[loop - 400:loop])
        self.assertIn('More than 64 messages are waiting: classify the oldest 64 first', requests[invoke:loop])


class NoSecondRetirement(unittest.TestCase):
    """W27 (a hosted test run): on Windows a notice retired at import (its pending marker gone) has only its durability
    re-established when a capture re-checks it; one still pending, or a restore's recapture, is retired first as
    before (the write connection and FULL checkpoint per notice that took a page of 64 past the deadline)."""

    def setUp(self):
        folder = tempfile.mkdtemp(prefix='pm730-w27r-')
        self.addCleanup(shutil.rmtree, folder, True)
        self.dir = Path(folder)
        import memory_v62
        self.module = memory_v62
        self.retired, self.archived = [], []

    def archive(self, *, pending=False, legacy=False, restore_control=None):
        paths = {name: self.dir / (name + '.json') for name in ('pending', 'processed', 'legacy-pending', 'legacy-processed')}
        for name, there in (('pending', pending), ('legacy-pending', legacy)):
            if there:
                paths[name].write_text('{}')
        test = self

        @contextlib.contextmanager
        def retirement(event_id, control):
            test.retired.append(event_id)
            yield 'proof'
        foundation = types.SimpleNamespace(
            _notice_paths=lambda event_id: (paths['pending'], paths['processed']),
            _legacy_notice_paths=lambda event_id: (paths['legacy-pending'], paths['legacy-processed']),
            _windows_retirement=retirement,
            _archive_notice_files=lambda event_id: test.archived.append(event_id) or 'archived')
        with mock.patch.object(self.module, 'os', types.SimpleNamespace(name='nt')):
            return self.module.Foundation._archive_notice(foundation, 'EVT-x', restore_control=restore_control)

    def test_a_notice_retired_at_import_is_not_retired_again(self):
        self.assertEqual(self.archive(), 'archived')
        self.assertEqual((self.retired, self.archived), ([], ['EVT-x']))

    def test_a_notice_still_pending_is_retired_first(self):
        self.assertEqual(self.archive(pending=True), 'archived')
        self.assertEqual((self.retired, self.archived), (['EVT-x'], ['EVT-x']))

    def test_an_old_style_pending_notice_is_retired_first(self):
        self.archive(legacy=True)
        self.assertEqual(self.retired, ['EVT-x'])

    def test_a_restore_recapture_is_always_retired(self):
        self.archive(restore_control='RCPT-restore')
        self.assertEqual(self.retired, ['EVT-x'])


class TranscriptLinkOnWindows(unittest.TestCase):
    """W35: where there is no O_NOFOLLOW (Windows), a link named like the chat's transcript is refused before the open."""

    def setUp(self):
        folder = tempfile.mkdtemp(prefix='pm730-w35-')
        self.addCleanup(shutil.rmtree, folder, True)
        self.dir = Path(folder).resolve()
        self.now = int(time.time() * 1000)
        self.elsewhere = self.dir / 'elsewhere.jsonl'
        watch.write(self.elsewhere, [watch.reply(50000, self.now)])

    def read(self, path):
        # Elsewhere Windows is stood in for: no O_NOFOLLOW and os.name 'nt', with this system's own paths kept (Path()
        # would otherwise pick Windows paths, which a Mac cannot open).
        own_paths = pathlib.Path if os.name == 'nt' else pathlib.PosixPath
        with mock.patch.object(os, 'name', 'nt'), mock.patch.object(os, 'O_NOFOLLOW', 0, create=True), \
                mock.patch.object(pathlib, 'Path', own_paths):
            return read_claude_transcript(str(path), watch.SESSION, now_ms=self.now)

    def test_a_link_is_refused(self):
        link = self.dir / (watch.SESSION + '.jsonl')
        os.symlink(self.elsewhere, link)
        out = self.read(link)
        self.assertFalse(out['available'], out)
        self.assertEqual(out['reason'], 'transcript_read_OSError', 'as O_NOFOLLOW refuses it on other systems')

    def test_the_transcript_itself_is_still_read(self):
        own = self.dir / (watch.SESSION + '.jsonl')
        watch.write(own, [watch.reply(50000, self.now)])
        out = self.read(own)
        self.assertTrue(out['available'], out)
        self.assertEqual(out['sample']['used_tokens'], 50000)


if __name__ == '__main__':
    unittest.main()
