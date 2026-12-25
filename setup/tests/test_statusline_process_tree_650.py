# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Owned POSIX descendants must stop after status-line cancellation or timeout.

Disposable child processes only. These tests do not qualify a native Claude host
or Windows process containment; each adversarial child is cleaned even on failure.
"""
import io
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import psutil
import pytest
from pmsetup import statusline_dispatch as dispatch
from test_statusline_dispatch_650 import ENTRY, argv_file, configured

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='POSIX signal proof; Windows containment still requires its own implementation and native evidence')
from fixture_paths import engine_root
SCRIPTS = engine_root() / 'codex-skills-folder/project-memory/scripts'


@pytest.mark.parametrize('entry', ['installer', 'engine'])
def test_stop_cleans_an_owned_group_after_its_leader_has_exited(loc,entry):
    if entry=='installer':
        from pmsetup import memory_v65_process as processes
    else:
        spec=importlib.util.spec_from_file_location('pm650_process_fixture',SCRIPTS/'memory_v65_process.py')
        processes=importlib.util.module_from_spec(spec);spec.loader.exec_module(processes)
    marker=loc.home/'exited-statusline-child.pid'
    body=('import subprocess,sys,time\nfrom pathlib import Path\n'
          'child=subprocess.Popen([sys.executable,"-I","-B","-c",'+repr(descendant_code(marker))+'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n'
          'for _ in range(500):\n'
          ' if Path('+repr(str(marker))+').exists():break\n'
          ' time.sleep(.01)\n')
    leader=processes.spawn([sys.executable,'-I','-B','-c',body])
    try:
        assert leader.wait(timeout=6)==0 and marker.exists()
        assert not stopped(psutil.Process(int(marker.read_text())))
        processes.stop(leader)
        assert_stopped(marker)
        processes.stop(leader)  # Repeated cleanup must remain harmless.
    finally:
        if leader.poll() is None:processes.stop(leader)
        finish_child(marker)
        leader.stdin.close()


def descendant_code(marker):
    return ('import os,signal,time\nfrom pathlib import Path\n'
            'signal.signal(signal.SIGTERM,signal.SIG_IGN)\n'
            'Path(' + repr(str(marker)) + ').write_text(str(os.getpid()))\n'
            'time.sleep(60)\n')


def stopped(process):
    try:
        return not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def finish_child(marker):
    if not marker.exists():
        return
    try:
        process = psutil.Process(int(marker.read_text()))
    except psutil.NoSuchProcess:
        return
    if not stopped(process):
        process.kill()
        try:
            process.wait(timeout=5)
        except psutil.TimeoutExpired:
            pass


def assert_stopped(marker):
    assert marker.exists(), 'The adversarial child must have started.'
    try:
        process = psutil.Process(int(marker.read_text()))
    except psutil.NoSuchProcess:
        return
    until = time.monotonic() + 1
    while time.monotonic() < until and not stopped(process):
        time.sleep(.01)
    assert stopped(process), 'Status-line parent stopped but its signal-ignoring child survived.'


@pytest.mark.parametrize('entry', ['installer', 'engine'])
def test_cancelled_chain_stops_a_signal_ignoring_descendant(loc, entry):
    marker = loc.home / 'chain-descendant.pid'
    parent = ('import subprocess,sys\n'
              'p=subprocess.Popen([sys.executable,"-I","-B","-c",' + repr(descendant_code(marker)) +
              '],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n'
              'p.wait()\n')
    path, sha = argv_file(loc, [sys.executable, '-I', '-B', '-c', parent])
    if entry == 'installer':
        command = [sys.executable, '-B', str(ENTRY), '--data-dir', str(loc.data),
                   '--previous-argv-file', str(path), '--previous-argv-sha256', sha]
    else:
        command = [sys.executable, '-B', str(SCRIPTS / 'pm_statusline.py'),
                   '--project-root', str(loc.home), '--previous-argv-file', str(path)]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        process.stdin.write(b'{}'); process.stdin.close()
        until = time.monotonic() + 5
        while not marker.exists() and process.poll() is None and time.monotonic() < until:
            time.sleep(.01)
        assert marker.exists()
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=4) == 128 + signal.SIGTERM
        assert_stopped(marker)
    finally:
        if process.poll() is None:
            process.kill(); process.wait(timeout=5)
        finish_child(marker)
        process.stdout.close(); process.stderr.close()


def test_collector_timeout_stops_its_descendant_and_preserves_the_previous_command(loc, monkeypatch):
    marker = loc.home / 'collector-descendant.pid'
    code = ('import subprocess,sys\n'
            'def run_statusline(root):\n'
            ' p=subprocess.Popen([sys.executable,"-I","-B","-c",' + repr(descendant_code(marker)) +
            '],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n'
            ' p.wait()\n return 0\n')
    _, _, _, raw = configured(loc, code)
    called = []
    monkeypatch.setattr(dispatch, 'COLLECTOR_SECONDS', 1)
    monkeypatch.setattr(dispatch, 'chain', lambda stream, prefix, argv: called.append(prefix) or 13)
    try:
        assert dispatch.dispatch(loc.data, input_stream=io.BytesIO(raw)) == 13
        assert called == [raw]
        assert_stopped(marker)
        assert not list((loc.data / 'statusline-runtime').iterdir())
    finally:
        finish_child(marker)
