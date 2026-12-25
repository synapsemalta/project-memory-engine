# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the watcher, always on.

Until 7.5 the watcher checked only at hook calls, when Setup opened and when the control panel opened, so silence
showed only at the next event. Now one small background program per person, "Project Memory Watcher", started at
login, runs the same checks every minute (watcher.check_all). It reads only the content-free files the watcher reads
(the projects' watch facts and background status, the hook records, chat file sizes and times, the read log,
installation.json): it never opens a memory database, never reads chat text, uses no network. 8.3.0: it also starts a
project's own background run when work was left there and no chat came back for it (quiet_work.py), sorts notes with the
person's own app in the hours they chose (evening.py) and makes the daily backups in the folder they chose (backups.py);
both are off until the person turns them on.

- Mac: a LaunchAgent (com.projectmemory.watcher) that starts <data>/bin/project-memory-watcher.sh, a launcher every
  Install / update rewrites (the login item itself never names a version); launchd restarts it if it crashes.
- Windows: an HKCU Run entry that names the release's own pythonw (no window), as the search service's entry does;
  Install / update and Go back re-point it.
- Linux: the Mac's launcher, started by a systemd user service (project-memory-watcher), or by an autostart entry
  where systemd does not run (linux_login.py); the service manager restarts it if it crashes.
- Install / update writes both and starts it at once. It stops by itself when this computer moves to another
  version, when no project is left, or when its switch is off (the control panel's Watcher tab, "Watch in the
  background", on by default, as the watcher itself). Uninstall with no project left removes it; Go back to a release
  without it removes it.
- One at a time (watch/service.lock). Its heartbeat is watch/service.json; Setup and the panel read it.
"""
from __future__ import annotations

import contextlib
import os
import plistlib
import shlex
import subprocess
import sys
import time
from pathlib import Path

from . import VERSION
from .system import atomic_write, read_json

LABEL = 'com.projectmemory.watcher'
RUN_NAME = 'Project Memory Watcher'
LINUX_NAME = 'project-memory-watcher'
LAUNCHER = 'bin/project-memory-watcher.sh'
SCRIPT = 'watch_service.py'
INTERVAL_S = 60
HANDOVER_WAIT_S = 150          # a new watcher waits this long for the one it replaces to see the new version
FIRST = '7.6.0'                # the first release with a background watcher


def _key(version):
    try:
        return tuple(int(part) for part in str(version).split('.'))
    except ValueError:
        return ()


def launch_agent(loc):
    return loc.home / 'Library/LaunchAgents' / f'{LABEL}.plist'


def launcher_path(loc):
    return loc.data / LAUNCHER


def launcher_script(loc):
    return ('#!/bin/sh\n'
            f'# Project Memory Setup {VERSION}: the background watcher (it reads codes and times, never a memory).\n'
            '# Install / update rewrites this file, so the login item keeps starting the installed release.\n'
            'exec ' + ' '.join(shlex.quote(str(part)) for part in
                               (loc.interpreter, '-B', loc.release / 'app' / SCRIPT, '--data', loc.data)) + ' "$@"\n'
            ).encode()


def plist_value(loc):
    return {'Label': LABEL, 'ProgramArguments': ['/bin/sh', str(launcher_path(loc))], 'RunAtLoad': True,
            'KeepAlive': {'SuccessfulExit': False}, 'ThrottleInterval': 60, 'ProcessType': 'Background',
            'LowPriorityIO': True, 'Nice': 10, 'StandardOutPath': '/dev/null', 'StandardErrorPath': '/dev/null'}


def windows_command(loc, release=None):
    release = Path(release) if release is not None else loc.release
    return subprocess.list2cmdline([str(release / 'python/pythonw.exe'), '-B', str(release / 'app' / SCRIPT),
                                    '--data', str(loc.data)])


def _plist(path):
    try:
        value = plistlib.loads(Path(path).read_bytes())
    except Exception:  # noqa: BLE001 - an unreadable file is never treated as Setup's
        return None
    return value if isinstance(value, dict) else None


def _ours_on_mac(loc, value):
    program = value.get('ProgramArguments') if isinstance(value, dict) else None
    return (isinstance(value, dict) and value.get('Label') == LABEL and isinstance(program, list) and len(program) == 2
            and program[0] == '/bin/sh' and Path(str(program[1])) == launcher_path(loc))


def _ours_on_windows(loc, command, record):
    return isinstance(command, str) and (command == (record or {}).get('command')
                                         or (SCRIPT in command and str(loc.data) in command))


def switched_on(data):
    from . import watcher
    config = watcher.settings(data)
    return bool(config['enabled'] and config.get('background', True))


# ---------------------------------------------------------------- Setup's side
def install(loc, state, *, spawn=None):
    """Install / update: the login item (and on a Mac its launcher), then the watcher starts now for this login.
    Never raises: a problem is a line in the record, never a failed Install / update."""
    record = state.get('watch_service') if isinstance(state.get('watch_service'), dict) else {}
    if os.environ.get('PROJECT_MEMORY_BACKGROUND_WATCH', '').strip().lower() in ('0', 'off', 'false', 'no'):
        return {'status': 'off', 'reason': 'environment'}      # test runs: no login item, no process
    try:
        if loc.system == 'Linux':
            from . import linux_login
            launcher = launcher_path(loc)
            atomic_write(launcher, launcher_script(loc))
            os.chmod(launcher, 0o755)
            done = linux_login.write(loc, LINUX_NAME, 'Project Memory Watcher', command_args(loc), restart=True,
                                     background=True)
            if done['status'] == 'conflict':
                return {'status': 'needs_attention', 'reason': 'another_login_item', 'path': done['path']}
            out = {'status': 'configured', 'scope': 'current_user', 'path': done['path'], 'kind': done['kind'],
                   'version': VERSION}
        elif loc.system == 'Darwin':
            launcher = launcher_path(loc)
            atomic_write(launcher, launcher_script(loc))
            os.chmod(launcher, 0o755)
            agent, value = launch_agent(loc), plist_value(loc)
            current = _plist(agent) if agent.exists() else None
            if agent.exists() and not _ours_on_mac(loc, current):
                return {'status': 'needs_attention', 'reason': 'another_login_item', 'path': str(agent)}
            if current != value:
                atomic_write(agent, plistlib.dumps(value))
            out = {'status': 'configured', 'scope': 'current_user', 'path': str(agent), 'version': VERSION}
        else:
            from .startup import RunEntries
            command = windows_command(loc)
            with RunEntries() as entries:
                previous = entries.get(RUN_NAME)
                if previous and not _ours_on_windows(loc, previous, record):
                    return {'status': 'needs_attention', 'reason': 'another_login_item'}
                if previous != command:
                    entries.set(RUN_NAME, command)
            out = {'status': 'configured', 'scope': 'current_user', 'command': command, 'version': VERSION}
        out['started'] = start(loc, spawn=spawn) if switched_on(loc.data) else False
        return out
    except Exception as error:  # noqa: BLE001
        return {'status': 'needs_attention', 'reason': type(error).__name__[:64]}


def command_args(loc):
    if loc.system in ('Darwin', 'Linux'):
        return ['/bin/sh', str(launcher_path(loc))]
    return [str(loc.release / 'python/pythonw.exe'), '-B', str(loc.release / 'app' / SCRIPT), '--data', str(loc.data)]


def _spawn(args):
    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    if os.name == 'nt':
        options['creationflags'] = (getattr(subprocess, 'DETACHED_PROCESS', 0x8)
                                    | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200)
                                    | getattr(subprocess, 'CREATE_NO_WINDOW', 0x8000000))
    else:
        options['start_new_session'] = True
    subprocess.Popen(args, **options)
    return True


def start(loc, *, spawn=None):
    """Start it now (the login item starts it at the next login). Nothing to do when this version's watcher already
    runs; a watcher of another version hands over (the new one waits for it to stop). Returns True when started."""
    if os.environ.get('PROJECT_MEMORY_BACKGROUND_WATCH', '').strip().lower() in ('0', 'off', 'false', 'no'):
        return False
    args = command_args(loc)
    needed = [args[1]] if loc.system in ('Darwin', 'Linux') else [args[0], args[2]]
    if not all(Path(path).is_file() for path in needed):
        return False                 # not installed here (yet): Install / update writes these first
    seen = status(loc.data)
    if seen['state'] == 'running' and seen.get('version') == VERSION:
        return False
    try:
        return bool((spawn if spawn is not None else _spawn)(command_args(loc) + ['--wait', str(HANDOVER_WAIT_S)]))
    except OSError:
        return False


def remove(loc, state):
    """Uninstall with no project left, or Go back to a release without it: remove Setup's own login item (and the
    launcher). The running watcher stops by itself at its next check. Never raises; returns a line or None."""
    record = state.get('watch_service') if isinstance(state.get('watch_service'), dict) else None
    removed = False
    try:
        if loc.system == 'Linux':
            from . import linux_login
            outcome = linux_login.remove(loc, LINUX_NAME)
            if isinstance(outcome, tuple):
                return f'Kept the login item {Path(outcome[1]).name}: it is not the one Setup made.'
            removed = outcome == 'removed'
            launcher = launcher_path(loc)
            if launcher.is_file() and not launcher.is_symlink():
                launcher.unlink()
        elif loc.system == 'Darwin':
            agent = launch_agent(loc)
            if agent.exists():
                if not _ours_on_mac(loc, _plist(agent)):
                    return f'Kept the login item {agent.name}: it is not the one Setup made.'
                agent.unlink()
                removed = True
            launcher = launcher_path(loc)
            if launcher.is_file() and not launcher.is_symlink():
                launcher.unlink()
        else:
            from .startup import RunEntries
            with RunEntries() as entries:
                current = entries.get(RUN_NAME)
                if current and not _ours_on_windows(loc, current, record):
                    return f'Kept the login item "{RUN_NAME}": it was changed outside Setup.'
                if current:
                    entries.delete(RUN_NAME)
                    removed = True
    except (OSError, ImportError) as error:
        return f'The background watcher\'s login item could not be removed ({error}). It only watches.'
    state.pop('watch_service', None)
    return 'Removed the background watcher (it stops at its next check).' if removed or record else None


def repoint(loc, state, release, target):
    """Go back: a release without the background watcher (before 7.6.0) removes it; a later one on Windows names
    the earlier release. Never raises; returns a line or None."""
    if _key(target) < _key(FIRST):
        return remove(loc, state)
    record = state.get('watch_service')
    if loc.system in ('Darwin', 'Linux') or not isinstance(record, dict) or not record.get('command'):
        return None
    try:
        from .startup import RunEntries
        command = windows_command(loc, release)
        with RunEntries() as entries:
            if entries.get(RUN_NAME) == record['command'] != command:
                entries.set(RUN_NAME, command)
                record['command'] = command
    except (OSError, ImportError) as error:
        return f'The background watcher\'s login item still names the newer version ({error}).'
    return None


def status(data, now_ms=None):
    """{'state': 'running' | 'stopped' | 'not_started', 'last_check_ms', 'version', 'reason'}: running only when its
    heartbeat is fresh (three minutes)."""
    from . import watcher
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    raw = watcher._read(Path(data) / 'watch' / 'service.json', 16 * 1024)
    if not raw:
        return {'state': 'not_started'}
    out = {k: raw.get(k) for k in ('version', 'reason', 'last_check_ms', 'started_ms', 'checks')}
    fresh = isinstance(raw.get('last_check_ms'), int) and now_ms - raw['last_check_ms'] <= 3 * INTERVAL_S * 1000
    out['state'] = 'running' if raw.get('state') == 'running' and fresh else 'stopped'
    return out


# ---------------------------------------------------------------- the watcher's own side
@contextlib.contextmanager
def _only_one(path, wait_s):
    """Held for the watcher's whole life, so a second one (a login and Setup both starting it) stops at once."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    stream = open(path, 'a+b')
    held = False
    try:
        deadline = time.monotonic() + max(wait_s, 0)
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    if stream.seek(0, 2) == 0:
                        stream.write(b'0'); stream.flush()
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(1.0 if wait_s > 5 else 0.05)
        yield held
    finally:
        stream.close()


def _heartbeat(data, **fields):
    from . import helper_guard, watcher
    # 8.0.2: which copy of Setup started this watcher (None each when the login item did): Setup stops a watcher
    # another copy started before it looks into a project (helper_guard.py)
    watcher._write(Path(data) / 'watch' / 'service.json', {'format': 1, 'version': VERSION, 'pid': os.getpid(),
                                                           **helper_guard.started(), **fields})


def run(data, *, wait_s=0.0, interval=INTERVAL_S, rounds=None, sleep=time.sleep, clock=time.time):
    """Check every project every minute until something says stop. Returns why it stopped."""
    from . import watcher
    data = Path(data)
    with _only_one(data / 'watch' / 'service.lock', wait_s) as held:
        if not held:
            return 'already_running'
        started = int(clock() * 1000)
        checks, reason = 0, None
        # 8.0.2: said at once, so Setup knows from the first moment which copy started this watcher
        _heartbeat(data, state='running', started_ms=started, last_check_ms=started, checks=0)
        from .evening import Evening
        evening = Evening()
        from .backups import Backups
        daily = Backups()
        while rounds is None or checks < rounds:
            if not (data / 'installation.json').is_file():
                reason = 'no_setup'      # Setup's folder is gone
                break
            try:
                state = read_json(data / 'installation.json', {}) or {}
            except Exception:  # noqa: BLE001 - Setup may be writing it; look again next minute
                state = None
            if state is not None:
                if state.get('product_version') != VERSION:
                    reason = 'other_version'
                    break
                if not state.get('projects'):
                    reason = 'no_projects'
                    break
                if not switched_on(data):
                    reason = 'switched_off'
                    break
                # 8.0.2 (Mac): while a copy of Setup from another place than the one that started this watcher is
                # open, this round looks into no project: the two would take macOS's folder permission from each
                # other in turn, and macOS would ask the person each time (helper_guard.py)
                from . import helper_guard
                paused = helper_guard.foreign_window(data) is not None
                if not paused:
                    try:
                        watcher.check_all(data, state)
                    except Exception as error:  # noqa: BLE001 - one bad minute never stops the watcher
                        watcher.log(data, {'change': 'watcher_error', 'error': type(error).__name__[:64]})
                    try:
                        from . import quiet_work
                        quiet_work.step(data, state)
                    except Exception as error:  # noqa: BLE001 - work that waits, waits one more minute
                        watcher.log(data, {'change': 'watcher_error', 'part': 'quiet_work', 'error': type(error).__name__[:64]})
                    try:
                        daily.step(data, state)
                    except Exception as error:  # noqa: BLE001 - a backup that cannot start waits for the next round
                        watcher.log(data, {'change': 'watcher_error', 'part': 'backups', 'error': type(error).__name__[:64]})
                try:
                    evening.step(data, state) if not paused else evening.close(data)
                except Exception as error:  # noqa: BLE001 - an evening that cannot start waits
                    watcher.log(data, {'change': 'watcher_error', 'part': 'evening', 'error': type(error).__name__[:64]})
                checks += 1
                _heartbeat(data, state='running', started_ms=started, last_check_ms=int(clock() * 1000),
                           checks=checks, **({'paused': 'another_copy_open'} if paused else {}))
            if rounds is not None and checks >= rounds:
                break
            sleep(interval)
        with contextlib.suppress(Exception):       # 8.3.0: no sorting chat is left running behind a watcher that stops
            evening.close(data)
        with contextlib.suppress(Exception):
            daily.close()
        _heartbeat(data, state='stopped', reason=reason or 'done', started_ms=started,
                   last_check_ms=int(clock() * 1000), checks=checks)
        return reason or 'done'


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Project Memory background watcher')
    parser.add_argument('--data', required=True)
    parser.add_argument('--wait', type=float, default=0.0)
    args = parser.parse_args(argv)
    try:
        run(Path(args.data), wait_s=args.wait)
    except Exception:  # noqa: BLE001 - exit non-zero so launchd starts it again (at most once a minute)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
