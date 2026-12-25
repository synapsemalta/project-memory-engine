# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.1: Codex reads the whole of each project's AGENTS.md.

Codex reads at most project_doc_max_bytes of a project's AGENTS.md files: 32 KiB unless it is set. A project's own
instructions and Project Memory's part of AGENTS.md can be more than that together, and then the end of Project
Memory's part (how to save) never reached Codex. When Setup sets up Codex it sets project_doc_max_bytes = 65536 at
the top of Codex's settings (~/.codex/config.toml), only when the setting is missing or smaller. The file is backed up
first and the edit is checked: the settings afterwards must equal the settings before with only that one setting added
or raised, or nothing is written. Setup records what it did (the value before, if any); removing Codex from Setup puts
that back, only while the value is still the one Setup set. Going back to an earlier release keeps it (it only lets
Codex read more). This never fails setup: a problem is recorded, said once, and Codex keeps its own setting.
"""
from __future__ import annotations

import copy
import os
import re
import stat
import time
import tomllib
from pathlib import Path

from .system import SetupError, atomic_write, plain

KEY = 'project_doc_max_bytes'
LIMIT = 65536
COMMENT = "# Project Memory Setup: let Codex read the whole of each project's AGENTS.md (it reads 32 KiB unless set).\n"
HEADER = re.compile(r'^\[')
SETTING = re.compile(r'^' + KEY + r'\s*=')
STATE = 'codex_doc_limit'


def settings(loc):
    """Codex's settings file for the person Setup runs for."""
    configured = os.environ.get('CODEX_HOME')
    home = Path(configured) if configured else loc.home / '.codex'
    return home / 'config.toml'


def _number(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _read(path):
    if path.is_symlink():
        raise SetupError('CODEX_SETTINGS_LINKED', "Codex's settings file is a link.", 'Nothing was changed.')
    if not path.exists():
        return b'', '', {}, 0o600
    original = path.read_bytes()
    text = original.decode('utf-8')
    return original, text, tomllib.loads(text), stat.S_IMODE(path.stat().st_mode)


def _write(loc, path, original, result, expected, mode, folder):
    try:
        after = tomllib.loads(result)
    except tomllib.TOMLDecodeError as error:
        raise SetupError('CODEX_SETTINGS_FORMAT', "The change would break Codex's settings.", 'Nothing was changed.') from error
    if after != expected:
        raise SetupError('CODEX_SETTINGS_FORMAT', 'The change would touch other Codex settings.', 'Nothing was changed.')
    backup = None
    if original:
        backup = loc.data / 'backups' / folder / time.strftime('%Y%m%d-%H%M%S') / 'config.toml'
        atomic_write(backup, original)
    target = plain(path)
    atomic_write(target, result.encode('utf-8'))
    try:
        os.chmod(target, mode)
    except OSError:
        pass
    return backup


def _top_level_lines(lines):
    """Indexes of this setting's own lines before the first table, or None when it is written another way."""
    first_table = next((i for i, line in enumerate(lines) if HEADER.match(line)), len(lines))
    found = [i for i, line in enumerate(lines[:first_table]) if SETTING.match(line)]
    return found if len(found) == 1 else None


def ensure(loc, state):
    """Let Codex read at least LIMIT bytes of AGENTS.md. Returns what happened (also kept in state[STATE])."""
    path = settings(loc)
    record = dict(state.get(STATE) or {})
    try:
        original, text, before, mode = _read(path)
        current = before.get(KEY)
        if _number(current) and current >= LIMIT:
            if record.get('set_by_setup') and current == record.get('value'):
                return record
            outcome = {'state': 'already_enough', 'value': current}
            state[STATE] = outcome
            return outcome
        expected = copy.deepcopy(before)
        expected[KEY] = LIMIT
        lines = text.splitlines(keepends=True)
        if current is None:
            result = COMMENT + f'{KEY} = {LIMIT}\n' + text
        else:
            found = _top_level_lines(lines)
            if found is None:
                raise SetupError('CODEX_SETTINGS_FORMAT', 'This Codex setting is written in a way Setup does not change '
                                 'by itself.', 'Nothing was changed.')
            ending = lines[found[0]][len(lines[found[0]].rstrip('\r\n')):] or '\n'
            lines[found[0]] = f'{KEY} = {LIMIT}' + ending
            result = ''.join(lines)
        backup = _write(loc, path, original, result, expected, mode, 'codex-doc-limit')
        outcome = {'state': 'set', 'set_by_setup': True, 'before': current, 'value': LIMIT,
                   'backup': str(backup) if backup else None, 'at_ms': int(time.time() * 1000)}
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, SetupError) as error:
        outcome = {'state': 'not_changed', 'error_code': getattr(error, 'code', None) or type(error).__name__}
        if record.get('set_by_setup'):
            outcome.update({k: record[k] for k in ('set_by_setup', 'before', 'value') if k in record})
    state[STATE] = outcome
    return outcome


def restore(loc, state):
    """Removing Codex: put back what Setup changed, while the value is still Setup's. One plain line, or None."""
    record = state.get(STATE) or {}
    if not record.get('set_by_setup'):
        state.pop(STATE, None)
        return None
    path = settings(loc)
    try:
        original, text, before, mode = _read(path)
        if before.get(KEY) != record.get('value'):
            state.pop(STATE, None)
            return ("Codex's setting for how much of AGENTS.md it reads was changed since Project Memory Setup set "
                    'it, so it was kept.')
        lines = text.splitlines(keepends=True)
        found = _top_level_lines(lines)
        if found is None:
            raise SetupError('CODEX_SETTINGS_FORMAT', 'This Codex setting is written in a way Setup does not change '
                             'by itself.', 'Nothing was changed.')
        expected = copy.deepcopy(before)
        earlier = record.get('before')
        if _number(earlier):
            ending = lines[found[0]][len(lines[found[0]].rstrip('\r\n')):] or '\n'
            lines[found[0]] = f'{KEY} = {earlier}' + ending
            expected[KEY] = earlier
        else:
            index = found[0]
            del lines[index]
            if index > 0 and lines[index - 1] == COMMENT:
                del lines[index - 1]
            expected.pop(KEY, None)
        _write(loc, path, original, ''.join(lines), expected, mode, 'codex-doc-limit-removed')
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, SetupError):
        return ("Codex's setting for how much of AGENTS.md it reads could not be put back; it is still "
                f'{KEY} = {record.get("value")} in ~/.codex/config.toml, which is safe to keep or remove.')
    state.pop(STATE, None)
    return "Put back Codex's own setting for how much of AGENTS.md it reads."


def summary(state):
    """One plain line for the finish page, or None."""
    record = state.get(STATE) or {}
    if record.get('state') == 'set':
        return 'Codex now reads the whole of each project\'s AGENTS.md (up to 64 KB; it read 32 KB before).'
    if record.get('state') == 'not_changed' and not record.get('set_by_setup'):
        return ("Setup could not let Codex read more of AGENTS.md (it reads 32 KB). You can add the line "
                f'{KEY} = {LIMIT} at the top of ~/.codex/config.toml yourself.')
    return None
