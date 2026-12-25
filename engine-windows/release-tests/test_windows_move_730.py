# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0 Windows build (W34): Move out flushes its finished file through a handle Windows can flush.

a hosted test run (#20261102.1, 2 Nov 2026): 20 Move tests stopped at memory_v67_move.py:633, where the finished move
file was opened read-only and flushed. Windows flushes a file only through a handle that may write to it, so
os.fsync failed there with [Errno 9] Bad file descriptor and Move out never finished on Windows. The Windows engine
opens the file for update ('r+b': nothing is truncated, moved or written), as memory_db already does for its staged
copy; other systems keep the read-only open. This file is in the Windows package only (tools/mac/windows_fixes_730.py
adds it with the fix); the Mac engine is unchanged.

The Windows branch is chosen explicitly here, so these checks run on any system; on Windows, test_v675_move runs the
whole Move (out, file, in, where it is) for real.
"""
import ast
import errno
import hashlib
import inspect
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import test_v675_move as moves

MOVE = moves.MOVE


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class FlushModes(unittest.TestCase):
    """flush_file opens for update on Windows and read-only elsewhere, and never changes the file."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / '.Website Redesign.pmmove.partial-0a1b2c3d'
        self.path.write_bytes(b'PK\x03\x04' + bytes(range(256)) * 64)

    def flushed(self, **choice):
        opened, synced = [], []
        real_open, real_fsync = open, os.fsync
        # Another system's branch is only recorded, never flushed for real: Windows cannot flush the read-only handle
        # the other systems open (that is W34 itself; a hosted test run ran it for real there and got [Errno 9]).
        this_system = choice.get('windows', os.name == 'nt') == (os.name == 'nt')

        def recording_open(file, mode='r', *args, **kwargs):
            handle = real_open(file, mode, *args, **kwargs)
            opened.append((Path(file), mode, handle.fileno()))
            return handle

        def recording_fsync(descriptor):
            synced.append(descriptor)
            return real_fsync(descriptor) if this_system else None
        before = (digest(self.path), self.path.stat().st_size)
        with mock.patch.object(MOVE, 'open', recording_open, create=True), \
                mock.patch.object(MOVE.os, 'fsync', recording_fsync):
            MOVE.flush_file(self.path, **choice)
        self.assertEqual((digest(self.path), self.path.stat().st_size), before, 'the file is flushed, never changed')
        self.assertEqual(len(opened), 1, opened)
        path, mode, descriptor = opened[0]
        self.assertEqual(path, self.path)
        self.assertEqual(synced, [descriptor], 'the handle just opened is the one flushed')
        return mode

    def test_windows_opens_the_finished_file_for_update(self):
        self.assertEqual(self.flushed(windows=True), 'r+b')

    def test_other_systems_keep_the_read_only_open(self):
        self.assertEqual(self.flushed(windows=False), 'rb')

    def test_the_default_follows_this_system(self):
        self.assertEqual(self.flushed(), 'r+b' if os.name == 'nt' else 'rb')

    def test_move_out_flushes_only_through_it(self):
        self.assertEqual(inspect.getsource(MOVE.write_package).count('flush_file(partial)'), 1)
        self.assertEqual(read_only_flushes(inspect.getsource(MOVE)), [],
                         'no handle opened read-only is flushed anywhere in the Move module')


def read_only_flushes(source):
    """Lines of `with open(..., <read-only mode>) as h:` blocks that call os.fsync(h.fileno()) (run 39's pattern)."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.With):
            continue
        for item in node.items:
            call, name = item.context_expr, item.optional_vars
            if not isinstance(call, ast.Call) or not isinstance(name, ast.Name):
                continue
            if isinstance(call.func, ast.Name) and call.func.id == 'open':
                mode = call.args[1] if len(call.args) > 1 else None
            elif isinstance(call.func, ast.Attribute) and call.func.attr == 'open':
                mode = call.args[0] if call.args else None
            else:
                continue
            mode = next((k.value for k in call.keywords if k.arg == 'mode'), mode)
            text = mode.value if isinstance(mode, ast.Constant) and isinstance(mode.value, str) else ('r' if mode is None else None)
            if text is None or set(text) & set('wax+'):
                continue                      # written to, or chosen at run time (flush_file's 'r+b' on Windows)
            for inner in ast.walk(node):
                if (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute) and inner.func.attr == 'fsync'
                        and inner.args and ast.unparse(inner.args[0]) == name.id + '.fileno()'):
                    found.append(node.lineno)
    return found


class WindowsFlushInMoveOut(moves.MoveFixture):
    """The whole Move out, with the Windows open mode: the file is made, read back, sealed and published."""

    def test_move_out_finishes_through_the_handle_windows_can_flush(self):
        real, flushed = MOVE.flush_file, []

        def as_on_windows(path, *, windows=None):
            flushed.append(Path(path))
            return real(path, windows=True)
        with mock.patch.object(MOVE, 'flush_file', as_on_windows):
            f, out = self.moved_out()
        self.assertEqual(out['state'], 'moved_out')
        moved = Path(out['file'])
        self.assertEqual(len(flushed), 1, flushed)
        self.assertEqual(flushed[0].parent, moved.parent)
        self.assertTrue(flushed[0].name.startswith('.' + moved.name + '.partial-'), flushed[0].name)
        self.assertFalse(flushed[0].exists(), 'published under its own name')
        self.assertEqual(digest(moved), out['sha256'])
        summary = MOVE.inspect_file(moved)          # the seal and every member checked again
        self.assertTrue(summary['ok'])
        self.assertEqual(summary['bytes'], out['bytes'])

    @unittest.skipIf(os.name == 'nt', 'Windows applies this rule itself: test_v675_move runs under it')
    def test_under_windows_flush_rule_the_old_open_fails_as_in_run_39_and_the_fix_finishes(self):
        """Windows's rule, applied to the Move module here: a flush through a handle it opened read-only fails."""
        handles, real_open, real_fsync = [], open, os.fsync

        def move_open(file, mode='r', *args, **kwargs):
            handle = real_open(file, mode, *args, **kwargs)
            if not set(mode) & set('wax+'):
                handles.append(handle)
            return handle

        def fsync(descriptor):
            if any(not h.closed and h.fileno() == descriptor for h in handles):
                raise OSError(errno.EBADF, 'Bad file descriptor')      # what Windows said in run 39
            return real_fsync(descriptor)
        real = MOVE.flush_file
        with mock.patch.object(MOVE, 'open', move_open, create=True), mock.patch.object(MOVE.os, 'fsync', fsync):
            with mock.patch.object(MOVE, 'flush_file', lambda path, *, windows=None: real(path, windows=False)):
                with self.assertRaises(OSError) as refused:
                    self.moved_out()
            self.assertEqual(refused.exception.errno, errno.EBADF)
            with mock.patch.object(MOVE, 'flush_file', lambda path, *, windows=None: real(path, windows=True)):
                f, out = self.moved_out()
        self.assertEqual(out['state'], 'moved_out')
        self.assertTrue(MOVE.inspect_file(out['file'])['ok'])

    def test_make_the_file_again_goes_through_it_too(self):
        f, first = self.moved_out()
        real, flushed = MOVE.flush_file, []

        def as_on_windows(path, *, windows=None):
            flushed.append(Path(path))
            return real(path, windows=True)
        again = self.folder('second-stick') / 'Website Redesign'
        with mock.patch.object(MOVE, 'flush_file', as_on_windows):
            out = MOVE.move_out(f.root, again, again=True, name='Website Redesign')
        self.assertEqual((out['state'], out['again']), ('moved_out', True))
        self.assertEqual(len(flushed), 1, flushed)
        self.assertTrue(MOVE.inspect_file(out['file'])['ok'])


if __name__ == '__main__':
    unittest.main()
