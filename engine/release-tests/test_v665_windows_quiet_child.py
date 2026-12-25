# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.5 Windows build 3 (W15): helper programs never inherit the MCP server's stdin.

In a live VM test every Codex checkpoint hung. A stdio MCP server's stdin
is the host's request pipe, with the server's reader waiting on it. On Windows a child
that inherits that pipe blocks in its C runtime start-up until the host sends its next
message, so the checkpoint's `git -C <project> rev-parse HEAD` (in a folder that is not
even a repository) stayed alive for 52 minutes. subprocess.run(timeout=5) could not
help: Git for Windows' `git` is a launcher whose real git is a grandchild holding the
captured pipes, and CPython's Windows timeout path waits for those pipes without a bound.
The engine's quiet runner gives children an empty stdin, no console window, bounded
output reading and a whole-tree stop on timeout.
"""
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest

PACKAGE = Path(__file__).resolve().parents[1]
SCRIPTS = PACKAGE / 'codex-skills-folder/project-memory/scripts'
SERVER = PACKAGE / 'codex-plugin-folder/project-memory/mcp-server'
sys.path.insert(0, str(SCRIPTS))
os.environ.setdefault('MEMORY_DIRECT_IO', '1')

import memory_db  # noqa: E402

WINDOWS = os.name == 'nt'

# Runs in a child whose stdin is a pipe the test keeps open and silent, with one thread
# waiting on it: the same position a stdio MCP server is in between host messages.
CHILD = r'''
import json, os, subprocess, sys, threading, time
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
os.environ['MEMORY_DIRECT_IO'] = '1'
import memory_db, memory_v61
project = Path(sys.argv[2])
threading.Thread(target=lambda: sys.stdin.buffer.read(1), daemon=True).start()
time.sleep(0.5)
report = {}
started = time.monotonic()
try:
    done = memory_db.run_quiet(['git', '-C', str(project), 'rev-parse', 'HEAD'], timeout=10)
    report['quiet'] = {'returncode': done.returncode, 'seconds': time.monotonic() - started}
except subprocess.TimeoutExpired:
    report['quiet'] = {'timeout': True, 'seconds': time.monotonic() - started}
started = time.monotonic()
report['run_git'] = memory_db._run_git(str(project), 'rev-parse', 'HEAD')
report['run_git_seconds'] = time.monotonic() - started
core = SimpleNamespace(L=memory_db, project_root=project, workspace_root=project,
                       _workspace_db_hint=lambda: str(project / 'project_memory/memory.sqlite'),
                       _redact_value=lambda value: value)
started = time.monotonic()
snapshot = memory_v61.Core._workspace_snapshot(core, [])
report['checkpoint_snapshot_seconds'] = time.monotonic() - started
report['checkpoint_snapshot_head'] = snapshot['git_head']
# The hazard itself, recorded for the evidence: an inheriting child is expected to
# block on Windows and not elsewhere. The fix is asserted, not this observation.
probe = subprocess.Popen(['git', '-C', str(project), 'rev-parse', 'HEAD'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    probe.wait(timeout=3)
    report['inherited_child_blocked'] = False
except subprocess.TimeoutExpired:
    report['inherited_child_blocked'] = True
    probe.kill()
print(json.dumps(report), flush=True)
os._exit(0)  # the stdin reader thread must not hold up interpreter shutdown
'''

# Like Git for Windows' launcher: the real program is a child that shares our pipes.
LAUNCHER = r'''
import subprocess, sys, time
subprocess.Popen([sys.executable, '-c', 'import os, sys, time; '
                  'open(sys.argv[1], "w").write(str(os.getpid())); time.sleep(120)', sys.argv[1]])
time.sleep(120)
'''


def windows_process_ended(pid, seconds):
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x00100000 | 0x1000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED
    if not handle:
        return True
    try:
        return kernel.WaitForSingleObject(handle, int(seconds * 1000)) == 0
    finally:
        kernel.CloseHandle(handle)


class QuietChildTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('git'), 'git is not installed on this computer')
    def test_git_from_a_stdio_server_never_waits_for_the_hosts_next_message(self):
        with tempfile.TemporaryDirectory() as project:
            # A repository with no commits: `rev-parse HEAD` fails the same way wherever
            # the temporary folder happens to live.
            subprocess.run(['git', 'init', '-q', project], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=True)
            child = subprocess.Popen([sys.executable, '-I', '-B', '-c', CHILD, str(SCRIPTS), project],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE)
            try:
                child.wait(timeout=120)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                self.fail('A helper started like a memory server waited for the next host message.')
            finally:
                child.stdin.close()
            out, err = child.stdout.read(), child.stderr.read()
            child.stdout.close()
            child.stderr.close()
            self.assertEqual(child.returncode, 0, err.decode('utf-8', 'replace')[-2000:])
            report = json.loads(out.decode('utf-8').strip().splitlines()[-1])
            sys.stderr.write('W15 evidence: ' + json.dumps(report, sort_keys=True) + '\n')
            self.assertNotIn('timeout', report['quiet'], report)
            self.assertNotEqual(report['quiet']['returncode'], 0, 'a fresh folder is not a repository')
            self.assertLess(report['quiet']['seconds'], 8, report)
            self.assertIsNone(report['run_git'], report)
            self.assertLess(report['run_git_seconds'], 8, report)
            self.assertIsNone(report['checkpoint_snapshot_head'], report)
            self.assertLess(report['checkpoint_snapshot_seconds'], 20, report)

    def test_a_timeout_stops_the_helper_tree_and_returns_promptly(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / 'grandchild.pid'
            started = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                memory_db.run_quiet([sys.executable, '-I', '-B', '-c', LAUNCHER, str(marker)], timeout=10)
            elapsed = time.monotonic() - started
            # timeout + the kill wait + one bounded join per output pipe, with slack
            self.assertLess(elapsed, 10 + 5 + 2 * memory_db.QUIET_READ_GRACE_SECONDS + 8)
            pid = int(marker.read_text()) if marker.exists() else None
            if WINDOWS:
                self.assertIsNotNone(pid, 'the launcher did not start its child within the timeout')
                self.assertTrue(windows_process_ended(pid, 10), 'the grandchild survived the timeout')
            elif pid:
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass

    def test_a_quick_helper_returns_its_text_output(self):
        done = memory_db.run_quiet([sys.executable, '-c', 'import sys; print("out"); '
                                    'print("err", file=sys.stderr); sys.exit(3)'], timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip(), done.stderr.strip()), (3, 'out', 'err'))

    def test_a_missing_program_raises_oserror_for_the_callers(self):
        with self.assertRaises(OSError):
            memory_db.run_quiet(['pm-no-such-program-' + str(os.getpid())], timeout=5)
        self.assertIsNone(memory_db._run_git(str(PACKAGE), 'rev-parse', '--definitely-not-an-option'))

    def test_every_engine_process_launch_sets_its_own_stdin(self):
        missing = []
        for folder in (SCRIPTS, SERVER):
            for path in sorted(folder.glob('*.py')):
                tree = ast.parse(path.read_text(encoding='utf-8'))
                for node in ast.walk(tree):
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and node.func.attr in {'run', 'Popen', 'check_output', 'call', 'check_call'}
                            and ast.unparse(node.func.value).endswith('subprocess')
                            and not {k.arg for k in node.keywords} & {'stdin', 'input'}):
                        missing.append('%s/%s:%d' % (folder.name, path.name, node.lineno))
        self.assertEqual(missing, [])

    def test_the_checkpoint_snapshot_and_git_helper_use_the_quiet_runner(self):
        v61 = (SCRIPTS / 'memory_v61.py').read_text(encoding='utf-8')
        start = v61.index('def _workspace_snapshot')
        body = v61[start:v61.index('def _reconcile_workspace', start)]
        self.assertIn('self.L.run_quiet(', body)
        db = (SCRIPTS / 'memory_db.py').read_text(encoding='utf-8')
        start = db.index('def _run_git')
        self.assertIn('run_quiet(', db[start:db.index('def workspace_snapshot', start)])


if __name__ == '__main__':
    unittest.main()
