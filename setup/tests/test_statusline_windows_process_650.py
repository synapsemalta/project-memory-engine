# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Labelled WinAPI/gate contracts plus separate native Windows process proofs."""
import ctypes as ct
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import venv

import psutil
import pytest
from pmsetup import memory_v65_process as process
from pmsetup import memory_v65_windows_job as jobs


@pytest.mark.parametrize('result,image,accepted', [
    (27, r'C:\Python313\python.exe', True),
    (0, '', False),
    (32768, r'C:\truncated', False),
    (10, 'python.exe', False),
])
def test_windows_bootstrap_image_is_absolute_and_complete(result, image, accepted):
    def get_image(module, buffer, capacity):
        assert module is None and capacity == 32768
        buffer.value = image
        return result
    api = type('ImageAPI', (), {})()
    api.GetModuleFileNameW = get_image
    if accepted:
        assert process._windows_launcher_image(api) == image
    else:
        with pytest.raises(process.ContainmentUnavailable, match='launcher_image_unavailable'):
            process._windows_launcher_image(api)
    assert get_image.argtypes == [ct.c_void_p, ct.POINTER(ct.c_wchar), ct.c_uint32]
    assert get_image.restype == ct.c_uint32


def test_windows_bootstrap_uses_native_image_without_changing_target_descriptor(tmp_path, monkeypatch):
    path, digest = descriptor(tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(process, 'WINDOWS', True)
    monkeypatch.setattr(process, '_windows_launcher_image', lambda: r'C:\Python313\python.exe')
    command = process._launcher_command(path, digest)
    assert command[:5] == [r'C:\Python313\python.exe', '-I', '-B', '-c', process.BOOTSTRAP]
    assert command[-2:] == [str(path), digest]
    assert path.read_bytes() == before


class Kernel:
    def __init__(self, fail=None):
        self.fail = fail; self.calls = []
    def CreateJobObjectW(self, security, name):
        self.calls.append(('create', security, name)); return 0 if self.fail == 'create' else 123
    def SetInformationJobObject(self, handle, kind, value, size):
        expected = jobs.ExtendedLimits(); expected.basic.flags = 0x2000
        assert ct.string_at(value, size) == bytes(expected)
        self.calls.append(('limits', handle, kind, size)); return self.fail != 'limits'
    def GetCurrentProcess(self):
        return 456
    def DuplicateHandle(self, source_process, handle, target_process, output, access, inherited, options):
        self.calls.append(('duplicate', source_process, handle, target_process, access, inherited, options))
        ct.cast(output, ct.POINTER(ct.c_void_p))[0] = 789
        return self.fail != 'duplicate'
    def AssignProcessToJobObject(self, handle, current):
        self.calls.append(('assign', handle, current)); return self.fail != 'assign'
    def CloseHandle(self, handle):
        self.calls.append(('close', handle)); return True


def test_parent_job_is_unnamed_and_only_its_explicit_duplicate_is_inheritable():
    api = Kernel(); job = jobs.ParentJob(api=api)
    assert ct.sizeof(jobs.ExtendedLimits) == 144
    assert api.calls == [('create', None, None), ('limits', 123, 9, 144)]
    assert job.inheritable_copy() == 789
    assert api.calls[-1] == ('duplicate', 456, 123, 456, 0, True, 2)
    job.close_inheritable(); assert job.handle == 123
    assert not any(call[0] == 'assign' for call in api.calls), 'The caller itself must never join this job.'
    threads = [threading.Thread(target=job.close) for _ in range(4)]
    for thread in threads: thread.start()
    for thread in threads: thread.join()
    assert [call for call in api.calls if call[0] == 'close'] == [('close', 789), ('close', 123)]


@pytest.mark.parametrize('stage', ['create', 'limits', 'duplicate'])
def test_failed_parent_handoff_releases_only_owned_handles(stage):
    api = Kernel(stage); job = None
    try:
        with pytest.raises(jobs.JobUnavailable):
            job = jobs.ParentJob(api=api); job.inheritable_copy()
    finally:
        if job is not None: job.close()
    assert [x for x in api.calls if x[0] == 'close'] == ([] if stage == 'create' else [('close', 123)])


@pytest.mark.parametrize('failure', [False, True])
def test_launcher_joins_only_itself_then_relinquishes_its_inherited_handle(failure):
    api = Kernel('assign' if failure else None)
    if failure:
        with pytest.raises(jobs.JobUnavailable): jobs.join_inherited_job(789, api=api)
    else:
        jobs.join_inherited_job(789, api=api)
    assert api.calls == [('assign', 789, 456), ('close', 789)]


def descriptor(tmp_path):
    path = tmp_path / 'command.json'
    body = {'format': 1, 'token': 'a' * 32, 'argv': [sys.executable, '-c', 'raise AssertionError("not dispatched")'], 'job_handle': 789}
    raw = json.dumps(body).encode(); path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest()


def test_worker_cannot_execute_before_job_join_and_complete_gate(tmp_path, monkeypatch):
    path, digest = descriptor(tmp_path); order = []
    monkeypatch.setattr(process, 'WINDOWS', False)  # Labelled control-flow test, no WinAPI call.
    monkeypatch.setattr(process, '_publish', lambda *a: order.append('ready'))
    monkeypatch.setattr(process, '_gate', lambda *a: order.append('gate') or False)
    monkeypatch.setattr(process.subprocess, 'Popen', lambda *a, **k: pytest.fail('Command ran before gate.'))
    monkeypatch.setattr(process.sys, 'stdin', type('Input', (), {'fileno': lambda self: 0})())
    assert process.worker(path, digest, isolated=True, contain=lambda handle: order.append(('join', handle))) == 125
    assert order == [('join', 789), 'ready', 'gate']


def test_worker_refuses_changed_descriptor_and_nonisolated_call(tmp_path):
    path, digest = descriptor(tmp_path)
    with pytest.raises(process.ContainmentUnavailable, match='isolated'):
        process.worker(path, digest)
    path.write_bytes(path.read_bytes() + b' ')
    with pytest.raises(process.ContainmentUnavailable, match='descriptor_changed'):
        process.worker(path, digest, isolated=True, contain=lambda h: pytest.fail('Join ran on changed data.'))


class JobDouble:
    def __init__(self): self.closed = threading.Event(); self.inherited_closed = False
    def close(self): self.closed.set()
    def close_inheritable(self): self.inherited_closed = True


def test_handoff_uses_only_the_explicit_handle_allowlist(monkeypatch):
    job = JobDouble(); job.inheritable_copy = lambda: 789
    class Startup: pass
    monkeypatch.setattr(jobs, 'ParentJob', lambda: job)
    monkeypatch.setattr(process.subprocess, 'STARTUPINFO', Startup, raising=False)
    returned, handle, startup = process._job_handoff()
    assert returned is job and handle == 789 and startup.lpAttributeList == {'handle_list': [789]}
    assert not job.closed.is_set()
    job.close()


def test_reaper_releases_the_job_before_descendant_held_pipe_eof():
    job = JobDouble(); root_exit = threading.Event()
    class Child:
        returncode = None
        def wait(self, timeout=None):
            assert root_exit.wait(1)
            self.returncode = 7
            return 7
        def poll(self): return self.returncode
        def communicate(self):
            root_exit.set()
            assert job.closed.wait(1), 'Waiting for pipe EOF before closing the job would deadlock.'
            return b'kept', b''
    child = process.WindowsProcess(Child(), job)
    assert child.communicate() == (b'kept', b'')
    assert child.wait() == 7 and job.closed.is_set()


def synthetic_launcher(monkeypatch, mode='ready'):
    """Actual subprocess/pipe test with a labelled job double; not native proof."""
    job = JobDouble()
    monkeypatch.setattr(process, 'WINDOWS', True)
    monkeypatch.setattr(process, '_job_handoff', lambda: (job, 789, None))
    directory = str(Path(process.__file__).parent)
    # The launcher must be Popen's direct child (its readiness names its own PID). On
    # native Windows a venv's python.exe is a redirector that starts the interpreter
    # as another process, so use the real image, exactly as the product does.
    image = process._windows_launcher_image() if sys.platform == 'win32' else sys.executable
    def command(path, digest):
        if mode == 'timeout':
            return [image, '-I', '-B', '-c', 'import time;time.sleep(60)']
        contain = '(lambda handle:None)' if mode == 'ready' else '(lambda handle:(_ for _ in ()).throw(RuntimeError("fixture unavailable")))'
        code = ('import sys;sys.path.insert(0,sys.argv[1]);from memory_v65_process import worker;'
                'raise SystemExit(worker(sys.argv[2],sys.argv[3],isolated=True,contain=' + contain + '))')
        return [image, '-I', '-B', '-c', code, directory, str(path), digest]
    monkeypatch.setattr(process, '_launcher_command', command)
    if mode == 'timeout': monkeypatch.setattr(process, 'READY_SECONDS', .05)
    return job


@pytest.mark.parametrize('mode', ['ready', 'refused', 'timeout'])
def test_gate_and_preexecution_fallback_keep_exact_io_environment_cwd_and_single_execution(tmp_path, monkeypatch, mode):
    job = synthetic_launcher(monkeypatch, mode); marker = tmp_path / 'executions'
    code = ('import os,sys;from pathlib import Path;'
            'p=Path(sys.argv[1]);p.write_text(p.read_text()+"one\\n" if p.exists() else "one\\n");'
            'sys.stdout.buffer.write(sys.stdin.buffer.read());'
            'print(os.getcwd()+"|"+os.environ["PM_TEST_ENV"],file=sys.stderr);sys.exit(7)')
    child = process.spawn([sys.executable, '-I', '-B', '-c', code, str(marker)], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=dict(os.environ, PM_TEST_ENV='preserved'))
    raw = b'\x00\xff\r\n' * 70000
    try:
        out, err = child.communicate(raw, timeout=8)
        assert child.returncode == 7 and out == raw
        assert err.decode().strip() == os.getcwd() + '|preserved'
        assert marker.read_text() == 'one\n'
        assert child.pm_containment == ('windows_private_job' if mode == 'ready' else 'windows_unavailable_fallback'), \
            getattr(child, 'pm_containment_reason', None)
        assert job.closed.wait(1)
    finally:
        if child.poll() is None: process.stop(child)


def test_optional_collector_never_uses_an_uncontained_fallback(tmp_path, monkeypatch):
    job = synthetic_launcher(monkeypatch, 'refused'); marker = tmp_path / 'must-not-run'
    with pytest.raises(process.ContainmentUnavailable):
        process.spawn([sys.executable, '-c', 'from pathlib import Path;Path('+repr(str(marker))+').touch()'], require_containment=True)
    assert not marker.exists() and job.closed.is_set()


def test_wrong_launcher_pid_still_refuses_before_execution(tmp_path, monkeypatch):
    job = synthetic_launcher(monkeypatch)
    original = process.bounded_json
    marker = tmp_path / 'must-not-run'
    def mismatched(path, limit):
        raw, value = original(path, limit)
        if path.name == 'ready.json':
            value['pid'] += 1
        return raw, value
    monkeypatch.setattr(process, 'bounded_json', mismatched)
    with pytest.raises(process.ContainmentUnavailable, match='launcher_pid_mismatch'):
        process.spawn([sys.executable, '-c', 'from pathlib import Path;Path('+repr(str(marker))+').touch()'],
                      require_containment=True)
    assert not marker.exists() and job.closed.is_set()


def test_a_failed_gate_write_never_replays_the_target_command(tmp_path, monkeypatch):
    job = JobDouble(); exited = threading.Event(); calls = []
    class Input:
        closed = False
        def write(self, value): raise BrokenPipeError('Simulated ambiguous delivery.')
        def flush(self): pass
        def close(self): self.closed = True
    class Child:
        pid = 7391; stdin = Input(); returncode = None
        def poll(self): return 125 if exited.is_set() else None
        def kill(self): self.returncode = 125; exited.set()
        def wait(self, timeout=None): exited.wait(timeout); return self.poll()
    child = Child(); original = process.bounded_json
    def ready(path, limit):
        raw, value = original(path.parent / 'command.json', process.MAX_DESCRIPTOR)
        return b'', {'pid': child.pid, 'token': value['token'], 'descriptor_sha256': hashlib.sha256(raw).hexdigest(), 'state': 'ready'}
    monkeypatch.setattr(process, 'WINDOWS', True)
    monkeypatch.setattr(process, '_job_handoff', lambda: (job, 789, None))
    monkeypatch.setattr(process, 'bounded_json', ready)
    monkeypatch.setattr(process, '_windows_launcher_image', lambda: sys.executable)
    monkeypatch.setattr(process.subprocess, 'Popen', lambda *a, **kw: calls.append(a) or child)
    with pytest.raises(BrokenPipeError): process.spawn([sys.executable, '-c', 'pass'])
    assert len(calls) == 1 and job.closed.is_set() and child.stdin.closed


def gone(pid):
    try:
        child = psutil.Process(pid)
        return not child.is_running() or child.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def clean_pid(marker):
    if marker.exists():
        pid = int(marker.read_text())
        if not gone(pid):
            child = psutil.Process(pid); child.kill(); child.wait(timeout=5)


@pytest.mark.skipif(os.name != 'nt', reason='Real Windows job ownership and pipe EOF need native Windows evidence')
def test_native_windows_normal_exit_closes_descendant_held_stdout_and_preserves_exit(tmp_path):
    marker = tmp_path / 'descendant.pid'
    grandchild = 'import os,time;from pathlib import Path;Path('+repr(str(marker))+').write_text(str(os.getpid()));time.sleep(60)'
    parent = ('import subprocess,sys,time;from pathlib import Path;'
              'subprocess.Popen([sys.executable,"-c",'+repr(grandchild)+']);'
              'p=Path('+repr(str(marker))+');'
              '\nwhile not p.exists():time.sleep(.01)\n'
              'sys.stdout.buffer.write(sys.stdin.buffer.read());sys.exit(7)')
    child = process.spawn([sys.executable, '-c', parent], stdout=subprocess.PIPE, stderr=subprocess.PIPE, require_containment=True)
    try:
        out, error = child.communicate(b'\x00\xff\r\n', timeout=8)
        assert child.pm_containment == 'windows_private_job' and child.returncode == 7
        assert out == b'\x00\xff\r\n' and error == b''
        assert gone(int(marker.read_text()))
    finally:
        if child.poll() is None: process.stop(child)
        clean_pid(marker)


@pytest.mark.skipif(os.name != 'nt', reason='Caller TerminateProcess must close its Windows job without Python cleanup')
def test_native_windows_abrupt_caller_exit_stops_the_launcher_and_target(tmp_path):
    marker = tmp_path / 'target.pid'; launcher = tmp_path / 'launcher.pid'
    target = 'import os,time;from pathlib import Path;Path('+repr(str(marker))+').write_text(str(os.getpid()));time.sleep(60)'
    code = ('import sys,time;from pathlib import Path;sys.path.insert(0,sys.argv[1]);'
            'from memory_v65_process import spawn;'
            'p=spawn([sys.executable,"-c",'+repr(target)+'],require_containment=True);'
            'Path('+repr(str(launcher))+').write_text(str(p.pid));time.sleep(60)')
    caller = subprocess.Popen([sys.executable, '-I', '-B', '-c', code, str(Path(process.__file__).parent)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 8
        while not marker.exists() and caller.poll() is None and time.monotonic() < until: time.sleep(.01)
        assert marker.exists() and launcher.exists()
        caller.kill(); caller.wait(timeout=5)
        until = time.monotonic() + 3
        while time.monotonic() < until and not all(gone(int(p.read_text())) for p in (marker, launcher)): time.sleep(.01)
        assert all(gone(int(p.read_text())) for p in (marker, launcher))
    finally:
        if caller.poll() is None: caller.kill(); caller.wait(timeout=5)
        clean_pid(marker); clean_pid(launcher)


@pytest.mark.skipif(os.name != 'nt', reason='Windows venv redirector and nested job proof need Windows')
@pytest.mark.parametrize('abrupt', [False, True])
def test_native_windows_nested_venv_launch_preserves_target_and_owned_descendants(tmp_path, abrupt):
    runtime = tmp_path / 'venv'
    venv.EnvBuilder(with_pip=False).create(runtime)
    target_python = runtime / 'Scripts/python.exe'
    directory = str(Path(process.__file__).parent)
    markers = [tmp_path / (name + '.pid') for name in ('outer', 'middle', 'inner', 'leaf')]
    leaf = ('import os,sys,time;from pathlib import Path;'
            'assert Path(sys.prefix)==Path('+repr(str(runtime))+');'
            'assert Path(sys.executable)==Path('+repr(str(target_python))+');'
            'Path('+repr(str(markers[3]))+').write_text(str(os.getpid()));'
            + ('time.sleep(60)' if abrupt else
               'sys.stdout.buffer.write(sys.stdin.buffer.read());sys.exit(7)'))
    middle = ('import os,sys,subprocess;from pathlib import Path;sys.path.insert(0,'+repr(directory)+');'
              'from memory_v65_process import spawn;'
              'Path('+repr(str(markers[1]))+').write_text(str(os.getpid()));'
              'p=spawn(['+repr(str(target_python))+',"-I","-B","-c",'+repr(leaf)+'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,require_containment=True);'
              'assert p.pm_containment=="windows_private_job";'
              'Path('+repr(str(markers[2]))+').write_text(str(p.pid));'
              'out,err=p.communicate(sys.stdin.buffer.read(),timeout=60);'
              'sys.stdout.buffer.write(out);sys.stderr.buffer.write(err);sys.exit(p.returncode)')
    caller_code = ('import sys,subprocess,time;from pathlib import Path;sys.path.insert(0,'+repr(directory)+');'
                   'from memory_v65_process import spawn;'
                   'p=spawn(['+repr(str(target_python))+',"-I","-B","-c",'+repr(middle)+'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,require_containment=True);'
                   'assert p.pm_containment=="windows_private_job";'
                   'Path('+repr(str(markers[0]))+').write_text(str(p.pid));'
                   + ('p.stdin.close();time.sleep(60)' if abrupt else
                      'out,err=p.communicate(b"\\x00\\xff\\r\\n",timeout=20);sys.stdout.buffer.write(out);sys.stderr.buffer.write(err);sys.exit(p.returncode)'))
    caller = subprocess.Popen([process._windows_launcher_image(), '-I', '-B', '-c', caller_code],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        if not abrupt:
            out, error = caller.communicate(timeout=30)
            assert caller.returncode == 7 and out == b'\x00\xff\r\n' and error == b''
            assert all(marker.exists() and gone(int(marker.read_text())) for marker in markers)
        else:
            until = time.monotonic() + 20
            while not all(marker.exists() for marker in markers) and caller.poll() is None and time.monotonic() < until:
                time.sleep(.01)
            assert all(marker.exists() for marker in markers)
            assert caller.poll() is None
            assert all(not gone(int(marker.read_text())) for marker in markers)
            caller.kill(); caller.wait(timeout=5)
            until = time.monotonic() + 5
            while time.monotonic() < until and not all(gone(int(marker.read_text())) for marker in markers):
                time.sleep(.01)
            assert all(gone(int(marker.read_text())) for marker in markers)
    finally:
        if caller.poll() is None:
            caller.kill(); caller.wait(timeout=5)
        for marker in markers:
            clean_pid(marker)
