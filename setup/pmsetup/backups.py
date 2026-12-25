# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: the daily backups of every project's memory (the engine's memory_v830_backup.py makes each file).

Off until the person chooses a folder: another disk, a cloud drive, any folder. Then the watcher makes one backup a day of
every project whose memory changed, one project at a time and behind everything else, the first time after three in the
morning that the computer is on. A folder that is not there (a disk that is not connected) is waited for without a word;
after a week the watcher says so. A folder the system does not let it write to is tried once a day, never in a row.

Two small files in the watcher's folder: the person's choice, and what was done (times, sizes, the last problem). No memory
is opened here: a file's size and time tell that a memory changed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

from . import hook_outcomes, watcher
from .quiet_work import VERSION_FILE, scripts_of
from .system import digest

CHOICE, DONE = 'backup-folder.json', 'backups.json'
FORMAT = 1
SCRIPT = 'memory_v830_backup.py'
HOUR_MS, DAY_MS = 3600 * 1000, 86400 * 1000
FROM_HOUR = 3                      # a new day of backups begins at three in the morning
AGAIN_MS = HOUR_MS                 # after one that failed
LONGEST_S = 45 * 60                # a backup that takes longer is stopped: something is wrong with the disk
SAY_AFTER_MS = 7 * DAY_MS
ONCE_A_DAY = {'BACKUP_NO_ACCESS', 'BACKUP_NO_ROOM', 'BAD_FOLDER'}
CLOUDS = ('Mobile Documents', 'CloudStorage', 'iCloudDrive', 'iCloud Drive', 'OneDrive', 'Dropbox', 'Google Drive', 'My Drive')
NO_WINDOW = 0x08000000


# ---------------------------------------------------------------- the choice and what was done
def _file(data, name):
    value = watcher._read(watcher.folder(data) / name, watcher.STATE_MAX_BYTES, {}) or {}
    return value if isinstance(value, dict) and value.get('format') == FORMAT else {}


def chosen(data):
    """The folder the person chose, or None."""
    folder = _file(data, CHOICE).get('folder')
    return folder if isinstance(folder, str) and folder and os.path.isabs(folder) else None


def choose(data, folder, now_ms=None):
    """Keep the person's choice (None turns the daily backups off; the files made so far stay where they are)."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    watcher._write(watcher.folder(data) / CHOICE, {'format': FORMAT, 'folder': str(folder) if folder else None, 'at_ms': now_ms})
    saved = read(data)
    saved.pop('missing_since_ms', None)
    for item in saved['projects'].values():      # another folder begins with a backup of everything
        for key in ('day', 'signature', 'tried_ms', 'failing_since_ms', 'code', 'message', 'remedy'):
            item.pop(key, None)
    write(data, saved)


def read(data):
    value = _file(data, DONE)
    projects = value.get('projects') if isinstance(value.get('projects'), dict) else {}
    return dict(value, format=FORMAT, projects={k: dict(v) for k, v in projects.items() if isinstance(v, dict)})


def write(data, value):
    watcher._write(watcher.folder(data) / DONE, dict(value, format=FORMAT))


def synced(folder):
    """True when the folder is one of a cloud drive: what is put there leaves this computer."""
    parts = Path(folder).parts
    return any(part == cloud or part.startswith(cloud + ' ') or part.startswith(cloud + '-') for part in parts for cloud in CLOUDS)


def name_of(root):
    return watcher.project_digest(hook_outcomes.project_key(root))


def day_of(now_ms):
    return time.strftime('%Y-%m-%d', time.localtime(now_ms / 1000 - FROM_HOUR * 3600))


def signature(root):
    """What tells that a memory changed: size and time of its files, never their content."""
    memory, found = Path(root) / 'project_memory', []
    for parts in (('memory.sqlite',), ('runtime', 'continuity.sqlite'), ('runtime', 'chat-copy.sqlite'), ('config.yaml',)):
        for suffix in ('', '-wal'):
            try:
                stat = os.stat(str(memory.joinpath(*parts)) + suffix)
            except OSError:
                continue
            if stat.st_size:
                found.append('%s:%d:%d' % (parts[-1] + suffix, stat.st_size, stat.st_mtime_ns))
    return '|'.join(found)


def here(state, version):
    """The projects of this release, each folder once."""
    out = []
    for root, entry in ((state or {}).get('projects') or {}).items():
        known = entry.get('engine_scripts') if isinstance(entry, dict) and isinstance(entry.get('engine_scripts'), dict) else {}
        if version is None or known.get(VERSION_FILE) == version:
            out.append(root)
    return sorted(out)


def due(saved, roots, now_ms):
    """The project whose turn it is, or None: not done today, changed since its last backup, and not just tried."""
    today, waiting = day_of(now_ms), []
    for root in roots:
        item = saved['projects'].get(name_of(root)) or {}
        tried = item.get('tried_ms') if type(item.get('tried_ms')) is int and item['tried_ms'] <= now_ms else 0
        if item.get('day') == today:
            continue
        rest = DAY_MS if item.get('code') in ONCE_A_DAY else AGAIN_MS
        if tried and item.get('code') and now_ms - tried < rest:
            continue
        waiting.append((tried, root))
    return min(waiting)[1] if waiting else None


# ---------------------------------------------------------------- one backup
def command(scripts, root, folder, python=None):
    return [str(python or sys.executable), '-B', str(Path(scripts) / SCRIPT), 'write', '--project', str(root), '--folder', str(folder)]


def _options():
    env = dict(os.environ, MEMORY_DIRECT_IO='1', PYTHONDONTWRITEBYTECODE='1')
    return dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                **({'creationflags': NO_WINDOW} if os.name == 'nt' else {}))


def answer(raw):
    """The one line the engine's program prints, or a plain failure."""
    try:
        value = json.loads((raw or b'').decode('utf-8').strip().splitlines()[-1])
    except (ValueError, IndexError, UnicodeError):
        value = None
    return value if isinstance(value, dict) and 'ok' in value else {'ok': False, 'code': 'BACKUP_FAILED', 'message': 'The backup did not finish.',
                                                  'remedy': 'It is tried again. The memory itself was only read.'}


def one(scripts, root, folder, *, python=None, runner=subprocess.run):
    """Make one backup now and wait for it (Setup's "Back up now")."""
    try:
        done = runner(command(scripts, root, folder, python), timeout=LONGEST_S, **_options())
    except (OSError, subprocess.SubprocessError):
        return answer(b'')
    return answer(done.stdout)


def note(saved, root, result, before, now_ms):
    """Write down how one backup ended."""
    item = saved['projects'].setdefault(name_of(root), {})
    item['tried_ms'] = now_ms
    if result.get('ok') is True:
        for key in ('failing_since_ms', 'code', 'message', 'remedy'):
            item.pop(key, None)
        item['day'] = day_of(now_ms)
        if result.get('state') == 'made':
            item.update(at_ms=result.get('at_ms') or now_ms, bytes=result.get('bytes'), file=result.get('file'),
                        name=result.get('name'), signature=before)
    else:
        item.setdefault('failing_since_ms', now_ms)
        item.update({key: str(result.get(key) or '')[:300] for key in ('code', 'message', 'remedy')})
    return item


# ---------------------------------------------------------------- the watcher's part
class Backups:
    """One step a round: follow the backup that runs, or start the next one."""

    def __init__(self, *, starter=subprocess.Popen, scripts=None, version=None):
        self.starter, self.scripts, self.version = starter, scripts, version
        self.run = None

    def _ready(self):
        if self.scripts is None:
            self.scripts = scripts_of()
        if self.version is None and self.scripts is not None:
            self.version = digest(Path(self.scripts) / VERSION_FILE)
        return self.scripts is not None

    def step(self, data, state, now_ms=None):
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        if self.run is not None:
            return self._follow(data, now_ms)
        folder = chosen(data)
        if folder is None or not self._ready():
            return None
        saved = read(data)
        if not Path(folder).is_dir():
            if type(saved.get('missing_since_ms')) is not int:
                write(data, dict(saved, missing_since_ms=now_ms))
            return 'folder_missing'
        if saved.pop('missing_since_ms', None) is not None:
            write(data, saved)
        while True:
            root = due(saved, here(state, self.version), now_ms)
            if root is None:
                return None
            before = signature(root)
            item = saved['projects'].setdefault(name_of(root), {})
            if not before or (before == item.get('signature') and item.get('file') and Path(item['file']).is_file()):
                item.update(day=day_of(now_ms), tried_ms=now_ms)          # nothing new since the last one
                for key in ('failing_since_ms', 'code', 'message', 'remedy'):
                    item.pop(key, None)
                write(data, saved)
                continue
            try:
                process = self.starter(command(self.scripts, root, folder), **_options())
            except OSError:
                note(saved, root, answer(b''), before, now_ms)
                write(data, saved)
                return 'failed'
            self.run = {'process': process, 'root': root, 'before': before, 'started_ms': now_ms}
            return 'started'

    def _follow(self, data, now_ms):
        run = self.run
        if run['process'].poll() is None:
            if now_ms - run['started_ms'] < LONGEST_S * 1000:
                return 'running'
            run['process'].kill()
        raw = b''
        try:
            raw = run['process'].communicate(timeout=10)[0]
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        self.run = None
        saved, result = read(data), answer(raw)
        note(saved, run['root'], result, run['before'], now_ms)
        write(data, saved)
        if result.get('ok') is not True:
            watcher.log(data, {'change': 'backup', 'kind': 'failed', 'project': name_of(run['root']), 'code': str(result.get('code'))[:64]})
            return 'failed'
        return 'made'

    def close(self):
        """The watcher stops: a backup that runs is stopped with it (its half file is removed by the next one)."""
        if self.run is not None:
            try:
                self.run['process'].terminate()
            except OSError:
                pass
            self.run = None


def flags(data, root, now_ms):
    """Rule W25 for one project: backups are on, and for a week none could be made."""
    if chosen(data) is None:
        return []
    saved = read(data)
    item = saved['projects'].get(name_of(root)) or {}
    since = [t for t in (saved.get('missing_since_ms'), item.get('failing_since_ms')) if type(t) is int]
    if not since or now_ms - min(since) < SAY_AFTER_MS:
        return []
    last = item.get('at_ms') if type(item.get('at_ms')) is int else None
    return [{'rule': 'W25', 'level': watcher.AMBER,
             'evidence': dict({'age_ms': now_ms - last} if last else {}, kind='folder_missing' if saved.get('missing_since_ms') else 'failed')}]


# ---------------------------------------------------------------- what Setup shows
def view(data, state, now_ms=None, *, version=None):
    """The card's facts: {'folder', 'there', 'synced', 'watching', 'projects', 'done', 'last_ms', 'bytes', 'problems', 'missing_since_ms'}."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    folder, saved, roots = chosen(data), read(data), here(state, version)
    items = [(root, saved['projects'].get(name_of(root)) or {}) for root in roots]
    made = [item for _, item in items if type(item.get('at_ms')) is int]
    config = watcher.settings(data)
    return {'folder': folder, 'there': bool(folder) and Path(folder).is_dir(), 'synced': bool(folder) and synced(folder),
            'watching': config['enabled'] and config['background'], 'projects': len(roots), 'done': len(made),
            'last_ms': max((item['at_ms'] for item in made), default=None),
            'bytes': sum(item['bytes'] for item in made if type(item.get('bytes')) is int),
            'problems': [{'name': item.get('name') or Path(root).name, 'code': item['code'], 'message': item.get('message') or '',
                          'remedy': item.get('remedy') or ''} for root, item in items if item.get('code')],
            'missing_since_ms': saved.get('missing_since_ms')}


def back_up_now(data, state, scripts, *, python=None, emit=None, cancel=None, runner=subprocess.run, version=None):
    """Every project, one after the other, whether it changed or not. Returns {'made', 'skipped', 'failed': [...], 'bytes'}."""
    folder, out = chosen(data), {'made': 0, 'skipped': 0, 'failed': [], 'bytes': 0}
    roots = here(state, version)
    for number, root in enumerate(roots, 1):
        if cancel is not None and cancel.is_set():
            break
        name = Path(root).name
        if emit is not None:
            emit('backup', f'Backing up {name} ({number} of {len(roots)})…', None)
        now_ms, before = int(time.time() * 1000), signature(root)
        result = one(scripts, root, folder, python=python, runner=runner)
        saved = read(data)
        note(saved, root, result, before, now_ms)
        write(data, saved)
        if result.get('ok') is not True:
            out['failed'].append({'name': name, 'message': str(result.get('message') or ''), 'remedy': str(result.get('remedy') or '')})
        elif result.get('state') == 'made':
            out['made'] += 1
            out['bytes'] += result.get('bytes') or 0
        else:
            out['skipped'] += 1
    return out
