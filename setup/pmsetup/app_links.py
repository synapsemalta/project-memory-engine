# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: Codex's trust entry for a moved project, carried to the new place.

After a folder move Codex's settings (~/.codex/config.toml) kept a [projects."<old folder>"] entry (the
folder's trust level) for each old place, and the new places had none. Codex keeps an entry for every folder it
opens, so Setup touches only the old places of projects Setup itself moved in (the engine's Move in record names
them), only when the old folder no longer holds a Project Memory, and only after the person confirms:
- the new place has no entry of its own: the old entry moves to the new place, as it is (the person's own choice);
- the new place has one already: the old entry is removed.
The file is backed up first, and the edit is checked: the settings afterwards must equal the settings before with
exactly those entries moved or removed, or nothing is written. Codex's own app state (its list of projects) and its
hook approvals are not Setup's to edit: Codex asks once at the new place.
"""
from __future__ import annotations

import copy
import json
import os
import re
import stat
import time
import tomllib
from pathlib import Path

from .system import SetupError, atomic_write, plain

HEADER = re.compile(r'^\s*\[\s*projects\s*\.')


def codex_settings(loc):
    return loc.home / '.codex' / 'config.toml'


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def _projects(doc):
    known = doc.get('projects')
    return known if isinstance(known, dict) else {}


def old_places(loc, state):
    """[{'project', 'name', 'old', 'carry'}]: moved-in projects whose old folder Codex's settings still name.

    `carry` is True when the new place has no entry of its own (the old entry moves there)."""
    from .claude_connection import moved_from
    path = codex_settings(loc)
    try:
        if path.is_symlink() or not path.is_file():
            return []
        known = _projects(tomllib.loads(path.read_text(encoding='utf-8')))
    except (OSError, ValueError, UnicodeError):
        return []
    named = {_norm(key): key for key in known}
    out = []
    for root, entry in sorted(((state or {}).get('projects') or {}).items()):
        origin = moved_from(root) if Path(root).is_dir() else None
        if not origin:
            continue
        key = named.get(_norm(origin[0]))
        if key is None or _norm(key) == _norm(root) or (Path(key) / 'project_memory').exists():
            continue
        out.append({'project': root, 'name': (entry or {}).get('name') or Path(root).name, 'old': key,
                    'carry': _norm(root) not in named})
    return out


def _is_header_for(line, key):
    if not HEADER.match(line):
        return False
    try:
        probe = tomllib.loads(line + '\n__pm_probe__ = true\n')
    except tomllib.TOMLDecodeError:
        return False
    table = probe.get('projects')
    table = table.get(key) if isinstance(table, dict) else None
    return isinstance(table, dict) and table.get('__pm_probe__') is True


def _table_span(lines, key):
    """(start, end) of the lines of the [projects."<key>"] table, or None. Headers are read by TOML itself.

    Comment and blank lines just before the next table stay with it."""
    start = None
    for i, line in enumerate(lines):
        if not line.lstrip().startswith('['):
            continue
        if start is not None:
            end = i
            while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith('#')):
                end -= 1
            return start, end
        if _is_header_for(line, key):
            start = i
    return (start, len(lines)) if start is not None else None


def _header(key):
    return '[projects.' + json.dumps(key, ensure_ascii=False) + ']'


def update_old_places(loc, places):
    """Move or remove these old places' entries in Codex's settings, after a backup. Returns the backup path."""
    path = codex_settings(loc)
    if path.is_symlink() or not path.is_file():
        raise SetupError('CODEX_SETTINGS_MISSING', "Codex's settings file is not there any more.", 'Nothing was changed.')
    original = path.read_bytes()
    mode = stat.S_IMODE(path.stat().st_mode)
    text = original.decode('utf-8')
    before = tomllib.loads(text)
    expected = copy.deepcopy(before)
    lines = text.splitlines(keepends=True)
    for place in places:
        old, new = place['old'], place['project']
        span = _table_span(lines, old)
        if span is None:
            raise SetupError('CODEX_SETTINGS_FORMAT', "This entry in Codex's settings is written in a way Setup does "
                             'not change by itself.', 'Nothing was changed. You can change it in the file yourself.')
        table = _projects(expected)
        if place.get('carry') and new not in table:
            ending = lines[span[0]][len(lines[span[0]].rstrip('\r\n')):] or '\n'
            lines[span[0]] = _header(new) + ending
            table[new] = table.pop(old)
        else:
            del lines[span[0]:span[1]]
            table.pop(old, None)
    result = ''.join(lines)
    try:
        after = tomllib.loads(result)
    except tomllib.TOMLDecodeError as error:
        raise SetupError('CODEX_SETTINGS_FORMAT', "The change would break Codex's settings.", 'Nothing was changed.') from error
    if after != expected:
        raise SetupError('CODEX_SETTINGS_FORMAT', 'The change would touch other Codex settings.', 'Nothing was changed.')
    backup = loc.data / 'backups' / 'codex-old-places' / time.strftime('%Y%m%d-%H%M%S') / 'config.toml'
    atomic_write(backup, original)
    target = plain(path)
    atomic_write(target, result.encode('utf-8'))
    try:
        os.chmod(target, mode)
    except OSError:
        pass
    return backup
