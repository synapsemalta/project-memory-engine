# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Owned status-line processes; Windows uses a pre-execution job launcher.

The caller owns a private kill-on-close job. Its isolated launcher joins that job
before it can execute the exact argv. A private record and an unbuffered gate separate refusal
before execution from an unknown outcome after dispatch. Only the former permits
the previous user command's explicitly uncontained compatibility fallback.
Optional memory collectors require containment and never take that fallback.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

WINDOWS = os.name == 'nt'
# A cold or busy Windows machine can take more than a second to start the
# launcher interpreter. Nothing runs before the gate token, so a longer wait
# only delays the refusal; it never repeats or uncontains a command (6.6.5).
READY_SECONDS = 5.0
MAX_DESCRIPTOR = 131072
BOOTSTRAP = ('import sys;sys.path.insert(0,sys.argv[1]);'
             'from memory_v65_process import worker_entry;worker_entry(sys.argv[2:])')


class ContainmentUnavailable(RuntimeError):
    pass


class WindowsProcess:
    """Keep the job in the caller and release it when the launcher exits.

The reaper also closes the job while communicate is draining inherited pipes;
otherwise an orphaned descendant retaining stdout could prevent EOF forever.
Abrupt caller termination closes its OS handle even without Python cleanup.
"""
    def __init__(self, process, job):
        self._process = process; self._job = job
        threading.Thread(target=self._reap, daemon=True, name='pm-statusline-job-reaper').start()

    def _reap(self):
        try:
            self._process.wait()
        finally:
            self._job.close()

    def poll(self):
        result = self._process.poll()
        if result is not None:
            self._job.close()
        return result

    def wait(self, timeout=None):
        result = self._process.wait(timeout=timeout)
        self._job.close()
        return result

    def communicate(self, *args, **kwargs):
        try:
            return self._process.communicate(*args, **kwargs)
        finally:
            if self._process.poll() is not None:
                self._job.close()

    def __getattr__(self, name):
        return getattr(self._process, name)

    def kill(self):
        self._job.close()
        self._process.kill()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return self._process.__exit__(*args)


def _job_handoff():
    if __package__:
        from .memory_v65_windows_job import ParentJob
    else:
        from memory_v65_windows_job import ParentJob
    job = ParentJob()
    try:
        handle = job.inheritable_copy()
        startup = subprocess.STARTUPINFO()
        startup.lpAttributeList = {'handle_list': [handle]}
        return job, handle, startup
    except BaseException:
        job.close()
        raise


def checked_argv(argv):
    if (type(argv) is not list or not 1 <= len(argv) <= 32 or not argv[0] or
            any(type(x) is not str or '\0' in x or len(x) > 16384 for x in argv)):
        raise ValueError('Explicit bounded command argv required.')
    return list(argv)


def bounded_json(path, limit):
    with Path(path).open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Process control record exceeds its limit.')
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError('Duplicate process control field.')
            out[key] = value
        return out
    return raw, json.loads(raw.decode('utf-8'), object_pairs_hook=pairs)


def stop(child):
    # Reaping a POSIX group leader does not release ownership of its children.
    # WindowsProcess.poll closes its private job even after the launcher exits.
    if WINDOWS and child.poll() is not None:
        return
    try:
        if WINDOWS:
            # WindowsProcess closes the caller-owned job before killing its
            # launcher. An explicitly degraded fallback has no job.
            child.kill()
        else:
            os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    child.wait()


def _direct(argv, env, stdout, stderr, mode):
    child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                             env=env, start_new_session=not WINDOWS)
    child.pm_containment = mode
    return child


def _windows_launcher_image(api=None):
    """Use the actual interpreter image, never a venv's redirector process.

The readiness PID must belong to Popen's direct child. A Windows venv's
sys.executable can instead start another interpreter and retain inherited handles.
Only the isolated bootstrap uses this image; the requested target is unchanged.
"""
    import ctypes
    import ntpath
    if api is None:
        api = ctypes.WinDLL('kernel32', use_last_error=True)
    get_image = api.GetModuleFileNameW
    get_image.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar), ctypes.c_uint32]
    get_image.restype = ctypes.c_uint32
    capacity = 32768
    buffer = ctypes.create_unicode_buffer(capacity)
    length = get_image(None, buffer, capacity)
    if not 0 < length < capacity or not ntpath.isabs(buffer.value):
        raise ContainmentUnavailable('launcher_image_unavailable')
    return buffer.value


def _launcher_command(descriptor, digest):
    executable = _windows_launcher_image() if WINDOWS else sys.executable
    return [executable, '-I', '-B', '-c', BOOTSTRAP,
            str(Path(__file__).resolve().parent), str(descriptor), digest]


def spawn(argv, *, env=None, stdout=None, stderr=None, require_containment=False):
    """Return a binary-stdin Popen without altering the target's argv or I/O.

No command has run before the complete gate token is flushed. After that point
there is no retry or uncontained fallback, even if the launcher exits or its
reply is lost. Failure of optional observation cannot suppress the user's prior
command; that command's pre-execution fallback is labelled on the Popen result.
"""
    argv = checked_argv(argv)
    if not WINDOWS:
        return _direct(argv, env, stdout, stderr, 'posix_owned_group')
    reason = 'launcher_unavailable'
    with tempfile.TemporaryDirectory(prefix='pm-statusline-job-') as name:
        directory = Path(name); descriptor = directory / 'command.json'
        token = uuid.uuid4().hex
        child = None; job = None; dispatched = False
        try:
            job, handle, startup = _job_handoff()
            raw = json.dumps({'format': 1, 'token': token, 'argv': argv, 'job_handle': handle},
                             ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            if len(raw) > MAX_DESCRIPTOR:
                raise ValueError('Command descriptor exceeds its limit.')
            descriptor.write_bytes(raw); digest = hashlib.sha256(raw).hexdigest()
            child = WindowsProcess(subprocess.Popen(_launcher_command(descriptor, digest),
                stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, env=env,
                startupinfo=startup, close_fds=True), job)
            job.close_inheritable()
            deadline = time.monotonic() + READY_SECONDS
            while child.poll() is None and time.monotonic() < deadline:
                try:
                    _, status = bounded_json(directory / 'ready.json', 4096)
                except (FileNotFoundError, PermissionError):
                    # Not published yet, or Windows briefly refusing the read while
                    # the launcher's atomic publication replaces it.
                    time.sleep(.01)
                    continue
                if (type(status) is not dict or status.get('token') != token or
                        status.get('descriptor_sha256') != digest):
                    reason = 'launcher_readiness_invalid'
                    raise ContainmentUnavailable(reason)
                if type(status.get('pid')) is not int or status['pid'] != child.pid:
                    reason = 'launcher_pid_mismatch'
                    raise ContainmentUnavailable(reason)
                if status.get('state') != 'ready':
                    reason = 'windows_job_unavailable'
                    break
                # Mark the boundary before writing: a partial/failed flush may
                # already have delivered the whole token. Never replay then.
                dispatched = True
                child.stdin.write(token.encode('ascii') + b'\n'); child.stdin.flush()
                child.pm_containment = 'windows_private_job'
                return child
            else:
                reason = 'launcher_not_ready'
        except Exception as error:
            if isinstance(error, ContainmentUnavailable) and str(error) == 'launcher_image_unavailable':
                reason = 'launcher_image_unavailable'
            elif reason == 'launcher_unavailable':
                # Name the failure class (never its message) so a refusal is diagnosable.
                reason = 'launcher_unavailable:' + type(error).__name__
            if child is not None:
                stop(child)
                try:
                    child.stdin.close()
                except (OSError, ValueError):
                    pass
            if dispatched:
                raise
        except BaseException:
            if child is not None:
                stop(child)
            raise
        finally:
            if child is not None and not dispatched:
                stop(child)
                if child.stdin is not None:
                    child.stdin.close()
            if job is not None and not dispatched:
                job.close()
        if require_containment:
            raise ContainmentUnavailable(reason)
    child = _direct(argv, env, stdout, stderr, 'windows_unavailable_fallback')
    child.pm_containment_reason = reason
    return child


def _publish(directory, token, digest, state):
    target = directory / 'ready.json'; temporary = directory / 'ready.tmp'
    temporary.write_text(json.dumps({'token': token, 'descriptor_sha256': digest,
                                    'pid': os.getpid(), 'state': state}), encoding='utf-8')
    os.replace(temporary, target)


def _gate(stream_fd, token):
    expected = token.encode('ascii') + b'\n'; received = b''
    while len(received) < len(expected):
        block = os.read(stream_fd, len(expected) - len(received))
        if not block:
            return False
        received += block
    return received == expected


def worker(descriptor, digest, *, isolated=False, contain=None):
    """Internal entry; the optional callable is a test seam, never an argument."""
    if not isolated:
        raise ContainmentUnavailable('isolated_launcher_required')
    descriptor = Path(descriptor)
    raw, value = bounded_json(descriptor, MAX_DESCRIPTOR)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ContainmentUnavailable('descriptor_changed')
    if (type(value) is not dict or set(value) != {'format', 'token', 'argv', 'job_handle'} or
            type(value['format']) is not int or value['format'] != 1 or
            type(value['job_handle']) is not int or not 0 < value['job_handle'] < 2**64 or
            type(value['token']) is not str or
            len(value['token']) != 32 or any(c not in '0123456789abcdef' for c in value['token'])):
        raise ContainmentUnavailable('invalid_descriptor')
    argv = checked_argv(value['argv']); token = value['token']
    if contain is None:
        from memory_v65_windows_job import join_inherited_job
        contain = join_inherited_job
    try:
        contain(value['job_handle'])
    except Exception:
        _publish(descriptor.parent, token, digest, 'unavailable')
        return 125
    if WINDOWS:
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
    _publish(descriptor.parent, token, digest, 'ready')
    if not _gate(sys.stdin.fileno(), token):
        return 125
    # No buffered reads consumed bytes from the user's actual input. Only the
    # three standard handles are forwarded; its temporary job handle is closed.
    child = subprocess.Popen(argv, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr)
    return child.wait()


def worker_entry(arguments):
    if len(arguments) != 2:
        os._exit(125)
    try:
        result = worker(arguments[0], arguments[1], isolated=True)
    except BaseException:
        result = 125
    # Keep every DWORD exit bit, including native Windows error exit codes.
    if WINDOWS and result > 0x7fffffff:
        result -= 0x100000000
    os._exit(result)
