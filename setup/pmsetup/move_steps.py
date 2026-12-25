# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.5: the Move tab's words and its calls to the move helper (app/move.py).

The helper runs the packaged engine with Setup's private Python, like the activation helper; this
module only starts it and turns its one JSON answer into a result or a SetupError with plain words.
Item 36 (Setup remembers its last results after it is closed) keeps its small record here too.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time

from . import VERSION
from .system import SetupError, read_json, run, setup_lock, write_json

SUFFIX = '.pmmove'
FILTER = 'Project Memory move file (*.pmmove)'
OPEN_FILTER = 'Move file or daily backup (*.pmmove *.pmbackup)'          # 8.3.0: a backup comes back the same way
REMEMBERED_DAYS = 30


def helper(loc, *args, runner=run, timeout=1800):
    """Run app/move.py with these arguments; its result, or SetupError with its words."""
    result = runner([loc.interpreter, loc.release / 'app/move.py', *args], timeout=timeout,
                    env=dict(os.environ, MEMORY_DIRECT_IO='1', PYTHONDONTWRITEBYTECODE='1'))
    try:
        value = json.loads((result.stdout or '').strip().splitlines()[-1])
    except (ValueError, IndexError, AttributeError) as error:
        raise SetupError('MOVE_RESPONSE', 'The move helper did not return a complete answer.',
                         'Nothing else was changed. Try again; if it happens again, open Diagnostics and keep the '
                         'report.') from error
    if not isinstance(value, dict):
        raise SetupError('MOVE_RESPONSE', 'The move helper returned an answer Setup cannot read.',
                         'Nothing else was changed. Open Diagnostics and keep the report.')
    if value.get('ok') is not True:
        raise SetupError(str(value.get('code') or 'MOVE_FAILED'), str(value.get('message') or 'The move did not finish.'),
                         str(value.get('remedy') or 'Nothing else was changed. Try again.'))
    return value


def day(ms):
    """28 Oct 2026, from milliseconds (local time)."""
    if type(ms) is not int:
        return 'an earlier date'
    local = time.localtime(ms / 1000)
    return f'{local.tm_mday} {time.strftime("%b %Y", local)}'


def moment(ms):
    """28 Oct 2026 at 13:05."""
    if type(ms) is not int:
        return 'an earlier date'
    return day(ms) + ' at ' + time.strftime('%H:%M', time.localtime(ms / 1000))


def size(count):
    if type(count) is not int or count < 0:
        return 'unknown size'
    if count < 1024 * 1024:
        return f'{max(1, round(count / 1024))} KB'
    return f'{count / (1024 * 1024):.1f} MB'


def system_words(name):
    return {'Mac': 'a Mac', 'Windows': 'a Windows PC', 'Linux': 'a Linux computer'}.get(name, 'another computer')


def safe_name(name):
    """A project name as part of a file name on Mac and Windows."""
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', ' ', name or 'Project').strip(' .')
    return re.sub(r'\s+', ' ', text)[:80] or 'Project'


def file_name(name, at_ms=None):
    """'Website Redesign, moved out 28 Oct 2026.pmmove'."""
    at_ms = int(time.time() * 1000) if at_ms is None else at_ms
    return f'{safe_name(name)}, moved out {day(at_ms)}{SUFFIX}'


def default_folder(home):
    desktop = Path(home) / 'Desktop'
    return desktop if desktop.is_dir() else Path(home)


def memory_words(counts, file_bytes=None):
    """'214 notes and decisions (3.2 MB), with search data'."""
    counts = counts if isinstance(counts, dict) else {}
    records = counts.get('records')
    text = (f'{records} note{"s" if records != 1 else ""} and decisions' if type(records) is int else 'Its notes and decisions')
    if type(file_bytes) is int:
        text += f' ({size(file_bytes)})'
    if type(counts.get('vectors')) is int and counts['vectors'] > 0:
        text += ', with search data'
    return text


CHAT_COPY = ('project_memory', 'runtime', 'chat-copy.sqlite')


def keeps_chats(folder):
    """8.0.0: whether this project keeps its own copy of its chats: the file is there and not empty. Told from the
    folder alone; nothing of the copy is opened or read."""
    try:
        path = Path(folder).joinpath(*CHAT_COPY)
        return path.is_file() and not path.is_symlink() and path.stat().st_size > 0
    except (OSError, ValueError, TypeError):
        return False


def chat_words(kept):
    """'14 messages and replies from 2 chats', from the numbers a move gives; '' when no chats came along."""
    if not isinstance(kept, dict) or type(kept.get('exchanges')) is not int or kept['exchanges'] <= 0:
        return ''
    count, chats = kept['exchanges'], kept.get('chats')
    text = f'{count} message{"s" if count != 1 else ""} and replies'
    if type(chats) is int and chats > 0:
        text += f' from {chats} chat{"s" if chats != 1 else ""}'
    return text


def check_rows(summary, folder, apps):
    """The rows of 'Ready to move in': (label, value, good)."""
    backup = summary.get('kind') == 'backup'
    when = summary.get('backed_up_at_ms') if backup else summary.get('moved_out_at_ms')
    rows = [('Backed up' if backup else 'Moved out', f'{moment(when)}, on {system_words(summary.get("from_system"))}', False),
            ('Memory', memory_words(summary.get('counts'), summary.get('bytes')), False),
            ('File check', '✓ Complete and unchanged', True),
            ('Goes into', str(folder), False)]
    if chat_words(summary.get('chat_copy')):
        rows.insert(2, ('Chats', chat_words(summary.get('chat_copy')) + ', word for word', False))
    names = [a for a in apps if a]
    joined = ', '.join(names[:-1]) + ' and ' + names[-1] if len(names) > 1 else names[0] if names else ''
    then = f'Setup connects {joined}, then gets search ready.' if names else 'Setup sets the project up on this computer.'
    rows.append(('Then', then, False))
    return rows


def folder_note(found, summary=None):
    """What the chosen folder already holds, for 'Ready to move in': (title, text, blocking) or None."""
    state = (found or {}).get('state')
    if state in (None, 'none'):
        return None
    if summary is not None and found.get('project_id') and found['project_id'] != summary.get('project_id'):
        return ('This folder has another project\'s memory',
                'Its Project Memory belongs to a different project, so Setup will not replace it. Choose this '
                'project\'s own folder, or an empty folder for it.', True)
    stamp = time.strftime('%d-%b-%Y', time.localtime())
    if summary is not None and summary.get('kind') == 'backup' and state == 'here':
        return ('This project has a memory now',
                f'Setup renames it to project_memory-before-restore-{stamp} (nothing is deleted) and puts the memory of '
                f'{moment(summary.get("backed_up_at_ms"))} in its place. What was saved, changed or deleted after that moment is '
                'then as it was before.', False)
    if state in ('copied', 'other_computer', 'moved_out'):
        return ('This folder already has a copy of this memory',
                'It came from another computer without being moved in, so it can\'t save. Setup renames it to '
                f'project_memory-copied-{stamp} (nothing is deleted) and uses your move file instead.', False)
    if state == 'here':
        return ('This folder already has this project\'s memory',
                'It is already in use on this computer. Setup renames it to '
                f'project_memory-before-move-in-{stamp} (nothing is deleted) and uses your move file instead.', False)
    return ('This folder already has a Project Memory folder',
            f'Setup renames it to project_memory-before-move-in-{stamp} (nothing is deleted) and uses your move file.',
            False)


def copy_words(found):
    """The line under Move in when the chosen folder holds a copy that was never moved in."""
    came = (found or {}).get('came_from') or {}
    if (found or {}).get('state') == 'other_computer':
        where = 'another computer'
    elif came.get('system') and came.get('system') != current_system():
        where = system_words(came['system'])
    elif (found or {}).get('original_still_there'):
        where = 'another folder on this computer, where the original still is'
    else:
        where = 'another folder or computer'
    return f'This folder has a copy of this project\'s memory from {where}. It can\'t save until it is moved in.'


def memories_inside(folder, *, depth=6, budget=20000):
    """7.6.0: the folders inside this one that hold a Project Memory, nearest first.

    After a folder is moved in Finder, its memory and every memory inside it (a parent and its children) are copies
    that were never moved in. Folder names only, never a memory store; set-aside copies, backups and rehearsals are
    not projects; the walk is bounded like the families scan, so a big folder never stalls Setup."""
    from .families import SKIP, _copy_folder
    found, remaining = [], [budget]

    def walk(path, level, parts):
        if level > depth or remaining[0] <= 0:
            return
        try:
            entries = sorted(os.scandir(path), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            remaining[0] -= 1
            if remaining[0] <= 0:
                return
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            name = entry.name
            if name in SKIP or name.startswith('.') or name.startswith('project_memory') or _copy_folder(parts + [name]):
                continue
            child = Path(entry.path)
            if (child / 'project_memory').is_dir():
                found.append((level, str(child)))
            walk(child, level + 1, parts + [name])
    walk(Path(folder), 1, [])
    return [path for level, path in sorted(found, key=lambda item: item[0])]


def backup_words(found, said=None):
    """8.3.0: the lines under the folder on the Daily backups card (backups.view, and what Back up now just did)."""
    if not found.get('folder'):
        return []
    lines = []
    if not found['there']:
        lines.append('This folder is not there now. When it is back, the backups go on by themselves.')
    elif found['last_ms'] is None:
        lines.append('No backup yet.')
    else:
        lines.append(f'Last backup: {moment(found["last_ms"])}, {found["done"]} project{"s" if found["done"] != 1 else ""}, '
                     f'{size(found["bytes"])} together.')
    troubles = (said or {}).get('failed') or found.get('problems') or []
    lines += [' '.join(x for x in (f'{item["name"]}: {item["message"]}', item.get('remedy')) if x) for item in troubles[:3]]
    if len(troubles) > 3:
        lines.append(f'And {len(troubles) - 3} more.')
    if found.get('synced'):
        lines.append('This is a cloud folder: what is in it leaves this computer.')
    if not found.get('watching'):
        lines.append('The Watcher is off, so a backup is made only when you press Back up now. Turn the Watcher on in the '
                     'control panel, under Settings, for one every day.')
    return lines


COPY_STATES = ('copied', 'other_computer', 'moved_out')


def copies_words(copies, folder):
    """7.6.0: the line under Move in when the chosen folder, or folders inside it, hold copies never moved in."""
    if len(copies) == 1:
        copy = copies[0]
        inside = copy.get('project') and Path(copy['project']) != Path(folder)
        return (f"{copy.get('name') or Path(copy['project']).name} (a folder inside this one): " if inside else '') + \
            copy_words(copy)
    names = ', '.join(c.get('name') or Path(c.get('project') or folder).name for c in copies)
    return (f'{len(copies)} memories here are copies that were never moved in: {names}. They can\'t save until they '
            'are moved in. Setup can move them all in, one after the other.')


def current_system():
    import platform
    return {'Darwin': 'Mac', 'Windows': 'Windows'}.get(platform.system(), 'Linux')


# ---- 6.7.5: the last run's results, kept after Setup is closed ----------------------------------

def remember_run(loc, apps, projects, started, finished, shown=False):
    with setup_lock(loc.data):
        state = read_json(loc.state_file, {})
        state['last_run'] = {'format': 1, 'version': VERSION, 'apps': list(apps), 'projects': [{'path': p.path, 'name': p.name} for p in projects],
                             'started': started, 'finished': finished, 'new_version_shown': bool(shown)}
        write_json(loc.state_file, state)


def forget_run(loc):
    with setup_lock(loc.data):
        state = read_json(loc.state_file, {})
        if state.pop('last_run', None) is not None:
            write_json(loc.state_file, state)


def remembered_run(state, now=None):
    """The last run kept in Setup's state, when it is usable: apps, project folders that still exist
    and its times. Older than REMEMBERED_DAYS, or unreadable: None (Setup opens on its first page).
    7.0.1: a run made by another Setup version is not shown either (6.7.5 kept no version): its
    results describe what that version did, and the new Setup opened straight on them, worded as its own."""
    now = time.time() if now is None else now
    value = (state or {}).get('last_run')
    if not isinstance(value, dict) or value.get('format') != 1 or value.get('version') != VERSION:
        return None
    finished = value.get('finished')
    started = value.get('started')
    if type(finished) not in (int, float) or now - finished > REMEMBERED_DAYS * 86400 or finished > now + 60:
        return None
    apps = [a for a in value.get('apps') or [] if a in ('codex', 'claude-code', 'cowork')]
    projects = [p for p in value.get('projects') or [] if isinstance(p, dict) and isinstance(p.get('path'), str)
                and Path(p['path']).is_absolute() and Path(p['path']).is_dir()]
    if not apps and not projects:
        return None
    return {'apps': apps, 'projects': projects, 'started': started if type(started) in (int, float) else finished,
            'finished': finished, 'new_version_shown': value.get('new_version_shown') is True}


def results_line(finished):
    return f'Results of the setup run on {moment(int(finished * 1000))}.' if type(finished) in (int, float) else ''
