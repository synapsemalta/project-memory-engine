# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.2: one copy of Project Memory Setup at a time behind macOS's folder permission (Mac only).

macOS keeps its permission for the Desktop, Documents and Downloads folders per app, tied to the exact copy that
asked: Setup carries no publisher's signature, so every built copy counts as another app with the same name. The
watcher and the control panel are started by Setup and count as the copy that started them (macOS charges a
program's file access to the app that started it), also after that copy has quit. When two copies take turns, the
one that asks does not match the stored permission, macOS asks the person, and the answer replaces the stored
permission with the asker's; then the other one does not match. With an earlier copy's watcher and panel still
running, opening another copy made macOS ask without end, whatever was clicked.

So, on a Mac:
- Setup tells the programs it starts which copy started them (two environment variables, set once when the window
  program starts). The watcher and the panel write that into their own state files (started_by, started_from). One
  started at login or from the desktop icon has neither: to macOS it is not Setup.
- When Setup opens, before it looks into any project, it stops every control panel and watcher of this installation
  that another copy started (or an earlier version, which wrote no starter), waits until they have ended, and starts
  the watcher again once its first look into the projects is over.
- A second, different copy of Setup does not open while one is open: it names the copy to close.
- A watcher or panel that Setup started steps back while a copy of Setup from another place is open (an earlier
  version does not stop them itself): the watcher skips its checks, the panel stops.
Nothing here opens a memory, a project folder or a chat: it reads Setup's own small state files and the list of
running programs. On other systems nothing changes.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

ENV_BY = 'PROJECT_MEMORY_STARTED_BY'        # which copy of Setup started this program (copy_id)
ENV_FROM = 'PROJECT_MEMORY_STARTED_FROM'    # where that copy runs from (setup_copy.running_copy)
SCRIPTS = (('panel', 'panel.py'), ('watcher', 'watch_service.py'))
STOP_WAIT_S = 4.0       # a panel leaves within a second of being asked; a watcher at once
END_WAIT_S = 2.0


def applies(system):
    return system == 'Darwin' and sys.platform == 'darwin'


def copy_id(loc):
    """A short name for this exact built copy of Setup: the digest of its program, its sealed list of files and its
    Info.plist, read from Setup's own bundle (what macOS's fingerprint of an app covers). Run from source, the folder."""
    from .setup_copy import running_copy
    where = running_copy(loc)
    if not getattr(sys, 'frozen', False):
        return 'source:' + hashlib.sha256(where.encode('utf-8', 'surrogatepass')).hexdigest()[:24]
    digest = hashlib.sha256()
    app = Path(where)
    for part in (Path(sys.executable), app / 'Contents/_CodeSignature/CodeResources', app / 'Contents/Info.plist'):
        try:
            with open(part, 'rb') as stream:
                for block in iter(lambda: stream.read(1 << 20), b''):
                    digest.update(block)
        except OSError:
            digest.update(b'?')
        digest.update(b'\0')
    return 'app:' + digest.hexdigest()[:24]


def starter(loc):
    from .setup_copy import running_copy
    return {ENV_BY: copy_id(loc), ENV_FROM: running_copy(loc)}


def for_opened_apps(environ=None):
    """8.3.1: what an app that the person opens from Setup may inherit. macOS hands Setup's own environment on to an app that
    "open" starts, and that app to every program a chat in it starts. So it goes without Setup's two marks (a helper that is
    started from that app later is not Setup's) and without what Setup's package sets for its window toolkit (another program
    with the same toolkit would look for its parts inside Setup and stop)."""
    environ = os.environ if environ is None else environ
    return {name: value for name, value in environ.items()
            if name not in (ENV_BY, ENV_FROM) and not name.startswith(('QT_', 'QML', 'PYSIDE', '_PYI'))}


def mark_children(loc, environ=None):
    """Setup's window program calls this once, before it starts anything: every program it starts from now on
    knows which copy started it. Returns what it set ({} on other systems)."""
    if not applies(loc.system):
        return {}
    values = starter(loc)
    (os.environ if environ is None else environ).update(values)
    return values


def started(environ=None):
    """In a watcher or a panel: what Setup said when it started this program, None each when Setup did not."""
    environ = os.environ if environ is None else environ
    return {'started_by': environ.get(ENV_BY) or None, 'started_from': environ.get(ENV_FROM) or None}


# ---------------------------------------------------------------- the running programs
def processes():
    """[(pid, command line parts)] of the running programs this account may look at."""
    try:
        import psutil
    except ImportError:
        psutil = None
    out = []
    if psutil is not None:
        for process in psutil.process_iter(['pid', 'cmdline']):
            command = process.info.get('cmdline')
            if command:
                out.append((process.info['pid'], [str(part) for part in command]))
        return out
    try:
        listing = subprocess.run(['/bin/ps', '-axww', '-o', 'pid=,command='], capture_output=True, text=True,
                                 timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return out
    for row in listing.splitlines():
        pid, _, command = row.strip().partition(' ')
        if pid.isdigit() and command.strip():
            out.append((int(pid), [command.strip()]))
    return out


def command_of(pid, table=None):
    """The command line of one running program, None when it has ended (or may not be looked at)."""
    if table is not None:
        return next((command for other, command in table if other == pid), None)
    try:
        import psutil
    except ImportError:
        return next((command for other, command in processes() if other == pid), None)
    try:
        return [str(part) for part in psutil.Process(pid).cmdline()] or None
    except Exception:  # noqa: BLE001 - ended, or not this account's
        return None


def helper_kind(command, data):
    """'panel' or 'watcher' when this command line is the control panel or the background watcher of the
    installation in `data` (of any installed version), else None."""
    text = ' '.join(command)
    releases = str(data).rstrip('/') + '/releases/'
    if releases not in text:
        return None
    for kind, script in SCRIPTS:
        if re.search(re.escape(releases) + r'[^/\s]+/app/' + re.escape(script) + r'(\s|$)', text):
            return kind
    return None


def helpers(data, *, table=None, me=None):
    """Every running control panel and background watcher of this installation:
    [{'kind', 'pid', 'recorded', 'started_by', 'started_from'}]. started_by is what the helper wrote into its own
    state file; `recorded` is False for one that wrote none (an earlier version): its starter is not known."""
    data = Path(data)
    me = os.getpid() if me is None else me
    notes = {}
    for kind, path in (('panel', data / 'panel' / 'panel.json'), ('watcher', data / 'watch' / 'service.json')):
        try:
            info = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(info, dict) and type(info.get('pid')) is int:
            notes[(kind, info['pid'])] = info
    found = []
    for pid, command in (processes() if table is None else table):
        kind = helper_kind(command, data)
        if kind is None or pid == me:
            continue
        info = notes.get((kind, pid))
        recorded = isinstance(info, dict) and 'started_by' in info
        found.append({'kind': kind, 'pid': pid, 'recorded': recorded,
                      'started_by': info.get('started_by') if recorded else None,
                      'started_from': info.get('started_from') if recorded else None})
    return found


def foreign(helper, copy):
    """True when macOS may count this helper as another copy of Setup than `copy`: a different copy started it, or
    it wrote no starter (an earlier version, so it is not known). One that wrote that Setup did not start it (the
    login item, the desktop icon) is never Setup's to macOS and is left alone."""
    if not helper['recorded']:
        return True
    return helper['started_by'] is not None and helper['started_by'] != copy


def _alive(pid):
    """False once the program has ended. One that has ended but whose starter has not yet taken note of it still has
    its number for a while: it runs nothing any more, so it counts as ended."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    try:
        import psutil
    except ImportError:
        psutil = None
    try:
        if psutil is not None:
            return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
        state = subprocess.run(['/bin/ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True, timeout=5).stdout
        return bool(state.strip()) and not state.strip().startswith('Z')
    except Exception:  # noqa: BLE001 - it ended between the two looks, or cannot be looked at: the signal said it runs
        return _still(pid)


def _still(pid):
    try:
        os.kill(pid, 0)
    except OSError as error:
        return isinstance(error, PermissionError)
    return True


def stop(found, *, wait_s=STOP_WAIT_S, end_wait_s=END_WAIT_S, kill=os.kill, alive=_alive, sleep=time.sleep,
         clock=time.monotonic):
    """Ask each helper to stop (the panel leaves cleanly on that), wait until they have ended, and end the ones that
    have not after `wait_s`. Returns the ones still running after all that (normally none)."""
    left = []
    for helper in found:
        try:
            kill(helper['pid'], signal.SIGTERM)
            left.append(helper)
        except ProcessLookupError:
            pass                     # ended by itself
        except OSError:
            left.append(helper)
    for patience, last in ((wait_s, False), (end_wait_s, True)):
        deadline = clock() + patience
        while left and clock() < deadline:
            left = [helper for helper in left if alive(helper['pid'])]
            if left:
                sleep(0.05)
        left = [helper for helper in left if alive(helper['pid'])]
        if not left or last:
            break
        for helper in left:
            try:
                kill(helper['pid'], getattr(signal, 'SIGKILL', signal.SIGTERM))
            except OSError:
                pass
    return left


def _note_watcher_stopped(data, pids):
    """A watcher that was stopped leaves its last heartbeat saying it runs; say that it stopped, so the next start
    is not skipped as already running. Only its own record (the same process number)."""
    from . import watcher
    path = Path(data) / 'watch' / 'service.json'
    info = watcher._read(path, 16 * 1024)
    if isinstance(info, dict) and info.get('pid') in pids and info.get('state') == 'running':
        watcher._write(path, dict(info, state='stopped', reason='another_copy'))


def stop_foreign(loc, *, table=None, copy=None, **how):
    """Setup, before it looks into any project: stop the control panels and watchers another copy of Setup started.
    Returns {'stopped': [kinds], 'left': [kinds still running], 'watcher': a watcher was stopped}; never raises."""
    out = {'stopped': [], 'left': [], 'watcher': False}
    if not applies(loc.system):
        return out
    try:
        copy = copy_id(loc) if copy is None else copy
        found = [helper for helper in helpers(loc.data, table=table) if foreign(helper, copy)]
        if not found:
            return out
        left = stop(found, **how)
        gone = [helper for helper in found if helper not in left]
        out['stopped'] = sorted(helper['kind'] for helper in gone)
        out['left'] = sorted(helper['kind'] for helper in left)
        watchers = {helper['pid'] for helper in gone if helper['kind'] == 'watcher'}
        out['watcher'] = bool(watchers)
        if watchers:
            _note_watcher_stopped(loc.data, watchers)
    except Exception:  # noqa: BLE001 - never keeps Setup from opening
        pass
    return out


def stopped_note(report):
    """What the first screen says after helpers were stopped (None when the person has nothing to do or know)."""
    if 'panel' in report.get('left', ()) or 'watcher' in report.get('left', ()):
        return ('A control panel or watcher that another copy of Project Memory Setup started is still running and '
                'could not be stopped. If macOS keeps asking for your folders, restart this computer, then open '
                'this copy of Setup again.')
    if 'panel' in report.get('stopped', ()):
        return ('Setup closed the control panel that another copy of Project Memory Setup had started: macOS gives '
                'its permission for your folders to one copy of Setup at a time. Open it again with the Control '
                'panel button.')
    return None


# ---------------------------------------------------------------- a second copy of Setup
def blocking_copy(loc):
    """What the copy of Setup that is open now wrote about itself, when it is another copy than this one ({} when it
    wrote nothing readable); None when no other copy is open, or it is this same copy. Takes the window lock for a
    moment and gives it back: the window claims it again when it opens."""
    if not applies(loc.system):
        return None
    from .setup_copy import WindowLock, running_copy
    lock = WindowLock(loc)
    other = lock.claim()
    lock.release()
    if other is None:
        return None
    if isinstance(other.get('path'), str) and other['path'] == running_copy(loc):
        return None
    return other


def blocked_text(other):
    """(message, details) for a copy that does not open because another copy of Setup is open."""
    from .setup_copy import describe
    if other.get('path') or other.get('version'):
        who = describe(other) + (f' (process {other["pid"]})' if type(other.get('pid')) is int else '')
    else:
        who = 'Project Memory Setup (it wrote nothing more about itself)'
    return ('Another copy of Project Memory Setup is open.',
            f'The open copy: {who}.\n\n'
            'Close that copy first (click its icon in the Dock and choose Quit), then open this one again.\n\n'
            'macOS gives its permission for your Desktop, Documents and Downloads folders to one copy of Setup at a '
            'time. With two different copies open it would ask you for them again and again.')


# ---------------------------------------------------------------- the helper's own side
def foreign_window(data, *, environ=None, table=None):
    """In a watcher or panel that Setup started: what the open Setup window wrote about itself, when that window is a
    copy from another place than the one that started this helper; else None. Setup writes that small file when its
    window opens (every version since 6.6.8) and it outlives the window, so it counts only while that program still
    runs from that place. A helper Setup did not start never steps back: to macOS it is not Setup."""
    if sys.platform != 'darwin':
        return None
    mine = started(environ)['started_from']
    if not mine:
        return None
    try:
        info = json.loads((Path(data) / 'setup-window.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or type(info.get('pid')) is not int or not isinstance(info.get('path'), str):
        return None
    if not info['path'] or info['path'] == mine:
        return None
    command = command_of(info['pid'], table)
    if not command or info['path'] not in ' '.join(command):
        return None
    return info
