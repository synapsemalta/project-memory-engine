# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F52): which copy of Project Memory Setup is running, which copy installed this
version, and whether two copies are open at the same time.

About twenty copies of "Project Memory Setup.app" on one Mac share one bundle id, so macOS
can open an older one: the old v3 copy of 6.6.7 once stopped with "The installed
setup source does not match its release and recorded adapter repair" (nothing was changed).
Setup now says plainly that it is a different copy, names this copy and the installed one,
and warns when another copy is open. Each open window holds a lock on a small file in
Setup's data folder and writes its version, place and process number beside it. The system
lets go of the lock when that process ends, however it ends, so a closed or crashed copy
never leaves a false warning behind (stale-safe).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time

from . import VERSION, build_label
from .system import SetupError, atomic_write, plain

LOCK_NAME = 'setup-window.lock'
INFO_NAME = 'setup-window.json'


def running_copy(loc):
    """Where this copy runs from: the .app on a Mac, the program on Windows, the start script on Linux, else
    Setup's folder."""
    if getattr(sys, 'frozen', False):
        program = Path(sys.executable).resolve()
        if loc.system == 'Darwin':
            app = next((parent for parent in program.parents if parent.suffix == '.app'), None)
            if app is not None:
                return str(app)
        if loc.system == 'Linux':
            # Linux: the start script at the top of the unpacked download (<top>/<chip>/Project Memory Setup/<program>),
            # which picks the build for this computer's chip, when it is there.
            start = program.parent.parent.parent / 'project-memory-setup'
            if start.is_file():
                return str(start)
        return str(program)
    return str(loc.bundle)


def this_copy(loc):
    return {'version': VERSION, 'build': build_label(loc.system), 'path': running_copy(loc)}


def describe(copy):
    """'Project Memory Setup 6.6.8 at /Applications/Project Memory Setup.app'."""
    copy = copy if isinstance(copy, dict) else {}
    text = 'Project Memory Setup ' + (copy.get('version') if isinstance(copy.get('version'), str) else 'of an unknown version')
    if isinstance(copy.get('build'), str) and copy['build']:
        text += f' ({copy["build"]})'
    if isinstance(copy.get('path'), str) and copy['path']:
        text += ' at ' + copy['path']
    return text


def record_installer(loc, state):
    """Remember which copy installed or updated this release; another copy names it later."""
    state['setup_copy'] = dict(this_copy(loc), at=round(time.time()))


def installed_by(state):
    value = state.get('setup_copy') if isinstance(state, dict) else None
    return value if isinstance(value, dict) and isinstance(value.get('path'), str) else None


def installed_text(loc, state):
    """'Project Memory 6.6.8, installed by Project Memory Setup 6.6.8 at <path> on 21 Oct 2026'."""
    text = f'Project Memory {VERSION}'
    by = installed_by(state)
    if by is None:
        return text + ' (the copy of Setup that installed it was not recorded)'
    when = by.get('at')
    day = time.strftime(' on %d %b %Y', time.localtime(when)) if type(when) in (int, float) else ''
    return text + ', installed by ' + describe(by) + day


def different_copy(loc, state):
    """(message, remedy) when this copy's own files differ from the installed release of its version."""
    message = (f'This is a different copy of Project Memory Setup than the one that installed Project Memory '
               f'{VERSION} on this computer, probably an older one. Nothing was changed.')
    remedy = (f'This copy: {describe(this_copy(loc))}. On this computer: {installed_text(loc, state)}. Quit this '
              'copy and open the copy that installed it, or get the newest Project Memory Setup and use that one.')
    return message, remedy


def differs_from_installed(loc):
    """True when this version is installed and this copy's own files differ from it (an older or
    other build of the same version). Anything else (no release, a changed installation) is
    left to Install / update, which explains it."""
    try:
        if not (loc.release / 'installed-bundle.json').is_file():
            return False
        from .adapter_inventory import DifferentSetupCopy, verify_application
        try:
            verify_application(loc)
        except DifferentSetupCopy:
            return True
        except (OSError, ValueError, SetupError):
            return False
    except (OSError, ValueError, SetupError):
        return False
    return False


def _lock(stream):
    # The same lock call as system.setup_lock, held for the whole window instead of one step.
    if os.name == 'nt':
        import msvcrt
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b'0'); stream.flush()
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(stream):
    if os.name == 'nt':
        import msvcrt
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_UN)


def alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    try:
        import psutil
        return psutil.pid_exists(pid)
    except ImportError:
        pass
    if os.name == 'nt':
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class WindowLock:
    """Held while a Setup window is open. Only a warning: the operations keep their own lock."""

    def __init__(self, loc):
        self.loc = loc
        self.stream = None

    def claim(self):
        """None when no other copy is open; else what it wrote about itself ({} when unknown).
        Never raises: a folder that cannot hold the lock just means no warning."""
        try:
            data = plain(self.loc.data)
            data.mkdir(parents=True, exist_ok=True, mode=0o700)
            stream = (data / LOCK_NAME).open('a+b')
        except (OSError, SetupError):
            return None
        try:
            _lock(stream)
        except OSError:
            stream.close()
            return self.other()
        self.stream = stream
        try:
            record = dict(this_copy(self.loc), pid=os.getpid(), started=round(time.time()))
            atomic_write(data / INFO_NAME, json.dumps(record).encode())
        except (OSError, SetupError):
            pass
        return None

    def other(self):
        try:
            info = json.loads((self.loc.data / INFO_NAME).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        if not isinstance(info, dict):
            return {}
        if info.get('pid') == os.getpid():
            return None   # a second window of this same program (tests), not another copy
        if not alive(info.get('pid')):
            return {}     # the details are from a copy that has ended; the lock holder wrote none yet
        return {key: info.get(key) for key in ('version', 'build', 'path', 'pid')}

    def release(self):
        if self.stream is None:
            return
        try:
            _unlock(self.stream)
        except OSError:
            pass
        try:
            self.stream.close()
        except OSError:
            pass
        self.stream = None


def other_copy_warning(other):
    if other is None:
        return None
    if other.get('path') or other.get('version'):
        process = f' (process {other["pid"]})' if type(other.get('pid')) is int else ''
        who = describe(other) + process
    else:
        who = 'Project Memory Setup'
    return (f'Another copy is open: {who}. Close one of them so they do not get in each other\'s way; '
            'Setup lets only one of them make changes at a time.')


def different_copy_warning(loc, state):
    return (f'This copy of Project Memory Setup is not the one that installed Project Memory {VERSION} here; it is '
            f'probably an older one, and Install / update would stop. On this computer: {installed_text(loc, state)}. '
            f'This copy: {running_copy(loc)}.')
