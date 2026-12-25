# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.1.1: keep Claude Code's chat logs longer, from Setup.

Claude Code deletes its local chat logs (~/.claude/projects/**/*.jsonl) once they are older than its
cleanupPeriodDays setting (default 30, minimum 1). Kept longer, older chats stay on this computer.
Setup recommends one year and writes only that one key of ~/.claude/settings.json, through the settings
fragment journal Setup already uses for the Claude Code status line: a backup first, the original value
kept, nothing else in the file touched, a change made meanwhile refused.

Rules:
- A longer period the person set is never lowered; a shorter one is raised and remembered.
- A value an organization manages (a managed settings file or drop-in, the macOS managed preferences
  domain com.anthropic.claudecode, or the Windows HKLM/HKCU policy key) is left alone. A policy delivered
  from the claude.ai console cannot be seen from here; it wins in Claude Code whatever this file says.
- The fragment's owner is 'claude-code-logs', not 'claude-code': removing the Claude Code integration or
  uninstalling keeps the person's choice (Claude Code would otherwise delete older logs at its next start).
  Change back puts back exactly what was there, and only if nobody changed the value since.
- Reading the logs' sizes reads file names, sizes and dates only, never their contents.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import time

from . import settings_fragments as fragments
from .ownership import Ownership
from .system import SetupError, plain, read_json, setup_lock

OWNER = 'claude-code-logs'
FRAGMENT = 'claude-code-log-retention'
KEY = 'cleanupPeriodDays'
DEFAULT_DAYS = 30
RECOMMENDED_DAYS = 365
MAX_LOG_FILES = 50000          # a bound for the size count, never for what Claude Code keeps
LOG_SCAN_SECONDS = 2.0

CHECKBOX = 'Keep Claude Code’s chat logs for a year (recommended)'

# Where Claude Code reads managed settings files (code.claude.com/docs/en/managed-settings).
MANAGED_DIRS = {
    'Darwin': [Path('/Library/Application Support/ClaudeCode')],
    'Windows': [Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'ClaudeCode'],
    'Linux': [Path('/etc/claude-code')],
}
MANAGED_PLISTS = [Path('/Library/Managed Preferences/com.anthropic.claudecode.plist')]
POLICY_KEY = r'SOFTWARE\Policies\ClaudeCode'


def settings_path(loc):
    return plain(loc.home / '.claude/settings.json')


def _days(value):
    return value if type(value) is int and value >= 1 else None


def _from_document(doc):
    if isinstance(doc, dict) and KEY in doc:
        return doc[KEY]
    return None


def _managed_files(system):
    for folder in MANAGED_DIRS.get(system, []):
        yield folder / 'managed-settings.json'
        drop_ins = folder / 'managed-settings.d'
        try:
            names = sorted(p for p in drop_ins.glob('*.json') if not p.name.startswith('.'))
        except OSError:
            names = []
        yield from names


def _registry_values():
    try:
        import winreg
    except ImportError:
        return
    for hive, name in ((getattr(winreg, 'HKEY_LOCAL_MACHINE', None), 'HKLM'), (getattr(winreg, 'HKEY_CURRENT_USER', None), 'HKCU')):
        if hive is None:
            continue
        try:
            with winreg.OpenKey(hive, POLICY_KEY) as key:
                value, _ = winreg.QueryValueEx(key, 'Settings')
        except OSError:
            continue
        if isinstance(value, str):
            yield name, value


def managed_value(loc):
    """{'days', 'source'} when an organization's policy on this computer sets the key, else None.

    Unreadable sources are skipped: Claude Code reports those itself. A managed value that is not a
    whole number of days still counts as managed (Setup leaves it alone)."""
    found = None
    for path in _managed_files(loc.system):
        try:
            if not path.is_file():
                continue
            value = _from_document(json.loads(path.read_text(encoding='utf-8-sig')))
        except (OSError, ValueError, UnicodeError):
            continue
        if value is not None:
            found = {'days': _days(value), 'source': 'a managed settings file (' + path.name + ')'}
    if loc.system == 'Darwin':
        for path in MANAGED_PLISTS:
            try:
                if path.is_file():
                    with path.open('rb') as stream:
                        value = _from_document(plistlib.load(stream))
                    if value is not None:
                        found = found or {'days': _days(value), 'source': 'a managed profile (com.anthropic.claudecode)'}
            except (OSError, ValueError, plistlib.InvalidFileException):
                continue
    if loc.system == 'Windows':
        for hive, raw in _registry_values():
            try:
                value = _from_document(json.loads(raw))
            except ValueError:
                continue
            if value is not None and (found is None or hive == 'HKLM'):
                found = {'days': _days(value), 'source': 'a ' + hive + ' policy'}
    return found


def log_stats(loc, *, now=None, budget=LOG_SCAN_SECONDS):
    """How many chat logs Claude Code keeps now and how big they are: names, sizes and dates only."""
    root = loc.home / '.claude/projects'
    count = size = 0
    oldest = newest = None
    complete = True
    started = time.monotonic()
    try:
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if not name.endswith('.jsonl'):
                    continue
                if count >= MAX_LOG_FILES or time.monotonic() - started > budget:
                    complete = False
                    break
                try:
                    info = os.stat(os.path.join(dirpath, name))
                except OSError:
                    continue
                count += 1
                size += info.st_size
                oldest = info.st_mtime if oldest is None else min(oldest, info.st_mtime)
                newest = info.st_mtime if newest is None else max(newest, info.st_mtime)
            if not complete:
                break
    except OSError:
        pass
    monthly = None
    if count and oldest is not None:
        span = max(1.0, ((now or time.time()) - oldest) / 86400)
        if span >= 7:
            monthly = int(size / span * 30)
    return {'count': count, 'bytes': size, 'oldest': oldest, 'newest': newest,
            'monthly_bytes': monthly, 'complete': complete}


def _record(state):
    records = state.get('settings_fragments') if isinstance(state, dict) else None
    return records.get(FRAGMENT) if isinstance(records, dict) else None


def has_record(state):
    """Setup set Claude Code's chat-log period at some point (and has not put it back)."""
    return bool(_record(state))


def status(loc, state, *, with_logs=True):
    """What Claude Code does with its chat logs now, and whether Setup should offer a year.

    'offer'    below a year and Setup may change it (the default 30 days, or a shorter value)
    'done'     Setup set it, and it still holds what Setup wrote
    'longer'   a year or more, chosen by the person (or Setup's value changed to another long one)
    'changed'  Setup set it once and the person changed it since to something shorter: their choice stands
    'managed'  an organization's policy on this computer sets it
    'error'    the settings file cannot be read safely (not valid JSON, a link, too big)
    'invalid'  the key holds something that is not a whole number of days: left for Claude Code to report
    """
    out = {'path': str(loc.home / '.claude/settings.json'), 'days': DEFAULT_DAYS, 'set_in_file': False,
           'managed': None, 'set_by_setup': False, 'original_days': None, 'error': None, 'state': 'offer'}
    if with_logs:
        out['logs'] = log_stats(loc)
    record = _record(state)
    if record:
        before = (record.get('original') or {})
        out['original_days'] = _days(before.get('value')) if before.get('present') else None
    managed = managed_value(loc)
    if managed:
        out.update(managed=managed, days=managed['days'], state='managed')
        return out
    try:
        doc, _ = fragments.document(settings_path(loc))
    except SetupError as error:
        out.update(state='error', error={'code': error.code, 'message': str(error), 'remedy': getattr(error, 'remedy', None)})
        return out
    if KEY in doc:
        out['set_in_file'] = True
        days = _days(doc[KEY])
        if days is None:
            out.update(days=None, state='invalid')
            return out
        out['days'] = days
    installed = (record or {}).get('installed') or {}
    if record and installed.get('present') and doc.get(KEY) == installed.get('value') and not record.get('removing'):
        out.update(set_by_setup=True, state='done')
    elif out['days'] >= RECOMMENDED_DAYS:
        out['state'] = 'longer'
    elif record:
        out['state'] = 'changed'
    return out


def megabytes(n):
    if n is None:
        return None
    mb = n / (1024 * 1024)
    return f'{mb:.0f} MB' if mb >= 10 else f'{mb:.1f} MB'


def offer_note(st):
    """The one line under the first page's checkbox."""
    logs = st.get('logs') or {}
    now = 'after 30 days' if st['days'] == DEFAULT_DAYS and not st['set_in_file'] else f'after {st["days"]} days'
    line = f'Claude Code deletes them {now}. Kept for a year, your older chats can still be opened.'
    monthly = megabytes(logs.get('monthly_bytes'))
    if monthly:
        line += f' About {monthly} a month here, kept on this computer.'
    else:
        line += ' They stay on this computer.'
    return line


def finish_status(st, *, chosen=None, failed=None):
    """The Claude Code chat logs row on What's left: {'state', 'title', 'detail', 'buttons'}.

    chosen: True when the person ticked the option this run, False when they unticked it.
    failed: the SetupError message when applying it this run failed."""
    days = st.get('days')
    if failed:
        return {'state': 'attention', 'title': 'Claude Code chat logs not changed',
                'detail': failed + ' Nothing else was changed. Fix it, then choose Keep for a year, or Not now.',
                'buttons': ['keep', 'skip']}
    state = st['state']
    if state == 'done':
        return {'state': 'done', 'title': 'Claude Code keeps chat logs for a year',
                'detail': f'Setup set this in Claude Code’s settings ({days} days), so your older chats can '
                          'still be opened. Change back puts back what was there.',
                'buttons': ['change_back']}
    if state == 'longer':
        return {'state': 'done', 'title': 'Claude Code keeps chat logs long enough',
                'detail': f'Claude Code keeps its chat logs for {days} days, as you set it. Nothing to change.',
                'buttons': []}
    if state == 'changed':
        return {'state': 'info', 'title': 'Claude Code chat logs: your choice',
                'detail': f'You changed how long Claude Code keeps chat logs to {days} days since Setup set it. '
                          'Setup leaves your choice.', 'buttons': ['keep']}
    if state == 'managed':
        held = f' ({days} days)' if days else ''
        return {'state': 'info', 'title': 'Claude Code chat logs: set by your organization',
                'detail': f'How long Claude Code keeps chat logs{held} is set by {st["managed"]["source"]}. '
                          'Setup leaves it as it is.', 'buttons': []}
    if state == 'error':
        error = st.get('error') or {}
        return {'state': 'info', 'title': 'Claude Code chat logs: settings not readable',
                'detail': (error.get('message') or 'Claude Code’s settings file cannot be read safely.') + ' '
                          + (error.get('remedy') or 'Nothing was changed.'), 'buttons': []}
    if state == 'invalid':
        return {'state': 'info', 'title': 'Claude Code chat logs',
                'detail': f'Claude Code’s {KEY} setting holds something other than a number of days. Setup leaves '
                          'it; Claude Code reports it when it starts.', 'buttons': []}
    lead = ('Not changed, as you chose. ' if chosen is False else '')
    return {'state': 'info', 'title': 'Claude Code deletes chat logs after ' + str(days) + ' days',
            'detail': lead + 'Keep them for a year so your older chats can still be opened. '
                      'They stay on this computer.', 'buttons': ['keep']}


def apply(loc, days=RECOMMENDED_DAYS):
    """Keep Claude Code's chat logs for `days` (a year). Never lowers a longer period; never touches a
    managed value. Returns {'changed', 'days', 'state'}; raises SetupError when the file cannot be
    changed safely (nothing is changed then)."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file) if loc.state_file.exists() else {}
        st = status(loc, state, with_logs=False)
        if st['state'] == 'managed':
            raise SetupError('CLAUDE_LOGS_MANAGED', 'Your organization decides how long Claude Code keeps chat logs.',
                             'Setup left it as it is.')
        if st['state'] == 'error':
            error = st['error']
            raise SetupError(error['code'], error['message'], error.get('remedy') or 'Nothing was changed.')
        if st['state'] == 'invalid':
            raise SetupError('CLAUDE_LOGS_VALUE', f'Claude Code’s {KEY} setting is not a number of days.',
                             'Fix it in Claude Code’s settings first. Setup changed nothing.')
        if st['state'] in ('done', 'longer') and st['days'] >= days:
            return {'changed': False, 'days': st['days'], 'state': st['state']}
        owner = Ownership(loc.data, state)
        record = _record(state)
        if record and st['state'] == 'changed':
            # Setup set it once and the person changed it since: their value is the new original.
            fragments.validate_journal(owner)
            del state['settings_fragments'][FRAGMENT]
        owner.settings_fragment(FRAGMENT, settings_path(loc), [KEY], days, OWNER)
        return {'changed': True, 'days': days, 'state': 'done'}


def change_back(loc):
    """Put back what was there before Setup set it. Returns the warnings (a value changed since is kept)."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file) if loc.state_file.exists() else {}
        if not _record(state):
            return []
        owner = Ownership(loc.data, state)
        return fragments.remove(owner, OWNER)


def change_back_question(st):
    original = st.get('original_days')
    if original:
        return (f'Change back to {original} days? Claude Code will again delete chat logs older than {original} days '
                'the next time it starts.')
    return ('Change back to Claude Code’s default? It will again delete chat logs older than 30 days the next time '
            'it starts.')


def uninstall_note(loc, state):
    """The line Uninstall adds to what it kept: the person's choice stays (removing Project Memory never makes
    Claude Code delete older chats). None when Setup never set it, or it is no longer Setup's value."""
    try:
        st = status(loc, state, with_logs=False)
    except (OSError, ValueError, SetupError):
        return None
    if st['state'] != 'done':
        return None
    return (f'Kept: Claude Code still keeps its chat logs for {st["days"]} days, as chosen in Setup. To go back, '
            'use Change back on Setup’s results page, or remove cleanupPeriodDays from .claude/settings.json.')
