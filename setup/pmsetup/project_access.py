# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2.1: each project's memory stays with its project by default.

Two choices the person makes in Setup, recorded only in Setup's private state file (never in a project folder,
which an AI can edit), read again by the connections on every call:

- Private (per project): a private project is never listed or opened by the connections that reach many
  projects: Project Memory search in other AI apps, and the Cowork connector (it cannot tell which project a
  Cowork chat belongs to, so a private project is left out of Cowork altogether). Its own Claude Code and Codex
  chats keep their memory: their connections are already per project.
- Which projects each other app may search (search for other apps): none until the person ticks them.
  One list per app, by the name its connection starts with (`--app`); "other" is the entry copied by hand.

Not a lock: any app running as the person can open the files themselves. This decides what Project Memory's own
connections hand out, so AIs do not mix projects by default.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time

from .project_links import project_name
from .system import SetupError, plain, read_json, setup_lock, write_json

PRIVATE = 'private'
ACCESS_KEY = 'search_access'
OTHER = 'other'
APP_NAMES = {'openclaw': 'OpenClaw', 'cursor': 'Cursor', 'copilot': 'GitHub Copilot CLI', 'gemini': 'Gemini CLI',
             'factory': 'Factory Droid', OTHER: 'Other apps (settings copied by hand)'}
OWN_CHATS = {'codex': 'Codex', 'claude-code': 'Claude Code'}
# The read log (G): written by the connections that reach many projects (cowork-server/project_memory_cowork_dispatch.py,
# record_read); read here for Setup and the control panel. Same folder, file name and 90 days.
READ_LOG = 'read-log'
READ_LOG_DAYS = 90
READERS = {'cowork': 'Cowork', **APP_NAMES}


def is_private(entry):
    return isinstance(entry, dict) and entry.get(PRIVATE) is True


def _entry(state, project):
    named = os.path.normcase(str(plain(Path(project))))
    matches = [(key, entry) for key, entry in (state.get('projects') or {}).items()
               if os.path.normcase(key) == named and isinstance(entry, dict)]
    if len(matches) != 1:
        raise SetupError('PROJECT_NOT_SET_UP', 'This folder is not a project set up with Project Memory here.',
                         'Choose a project from Setup’s list.')
    return matches[0]


def _lists(state):
    part = state.get(ACCESS_KEY)
    return part if isinstance(part, dict) else {}


def allowed(state, app):
    """The project folders `app` may search: those ticked for it that are still set up here and not private."""
    projects = state.get('projects') or {}
    chosen = _lists(state).get(app)
    if not isinstance(chosen, list):
        return []
    return [key for key in chosen if isinstance(key, str) and key in projects and not is_private(projects[key])]


def apps_allowed(state, project):
    """The apps whose list holds `project` (names as Setup shows them)."""
    order = list(APP_NAMES)
    return [APP_NAMES.get(app, app) for app in sorted(_lists(state), key=lambda a: order.index(a) if a in order else len(order))
            if project in allowed(state, app)]


def projects(state):
    """Every project set up here: folder, name, private, its apps, and which other apps may search it."""
    rows = []
    for key, entry in sorted((state.get('projects') or {}).items()):
        if isinstance(entry, dict):
            rows.append({'project': key, 'name': project_name(state, key), 'private': is_private(entry),
                         'hosts': [h for h in entry.get('hosts', []) if isinstance(h, str)],
                         'search_apps': apps_allowed(state, key)})
    return rows


def set_private(loc, project, private):
    """Mark one project private (or not). Private also takes it off every app's search list."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        key, entry = _entry(state, project)
        if bool(private) == is_private(entry):
            return {'project': key, 'private': is_private(entry), 'changed': False}
        if private:
            entry[PRIVATE] = True
            lists = _lists(state)
            for app in list(lists):
                if isinstance(lists[app], list) and key in lists[app]:
                    lists[app] = [k for k in lists[app] if k != key]
                if not lists[app]:
                    del lists[app]
            if ACCESS_KEY in state and not lists:
                state.pop(ACCESS_KEY)
        else:
            entry.pop(PRIVATE, None)
        state['projects'][key] = entry
        write_json(loc.state_file, state)
        return {'project': key, 'private': bool(private), 'changed': True}


def set_allowed(loc, app, chosen):
    """Which projects `app` may search (replaces its list). A private project cannot be ticked."""
    if app not in APP_NAMES:
        raise SetupError('SEARCH_APP_UNKNOWN', 'Setup does not know that app.', 'Choose one of the apps listed.')
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        keys = []
        for project in chosen:
            key, entry = _entry(state, project)
            if is_private(entry):
                raise SetupError('PROJECT_PRIVATE', f'{project_name(state, key)} is private, so no other app can search it.',
                                 'Turn Private off for it first (Private projects…).')
            if key not in keys:
                keys.append(key)
        keys.sort()
        before = sorted(allowed(state, app))
        if keys == before and (keys or app not in _lists(state)):
            return {'app': app, 'projects': keys, 'changed': False}
        lists = state.setdefault(ACCESS_KEY, {})
        if keys:
            lists[app] = keys
        else:
            lists.pop(app, None)
            if not lists:
                state.pop(ACCESS_KEY)
        write_json(loc.state_file, state)
        return {'app': app, 'projects': keys, 'changed': True}


def forget_app(state, app):
    """Drop `app`'s list (its search connector was removed): adding it again starts with no projects."""
    lists = _lists(state)
    if app in lists:
        del lists[app]
        if not lists:
            state.pop(ACCESS_KEY, None)


def read_log_path(data, project):
    key = hashlib.sha256(os.path.normcase(os.path.abspath(str(project))).encode('utf-8')).hexdigest()
    return Path(data) / READ_LOG / (key + '.json')


def read_log_summary(data, project, *, now=None):
    """Who read this project through Cowork or other apps' search in the last 90 days: per reader, the calls,
    the chats (by digest, never named) and the last time. Unreadable or missing: nothing read (it is a log)."""
    now_ms = int((time.time() if now is None else now) * 1000)
    try:
        raw = json.loads(read_log_path(data, project).read_text(encoding='utf-8'))
        entries = raw.get('reads') if isinstance(raw, dict) else None
    except (OSError, ValueError):
        entries = None
    cutoff = now_ms - READ_LOG_DAYS * 86400000
    readers, family = {}, {}
    for entry in entries if isinstance(entries, list) else []:
        if not (isinstance(entry, dict) and type(entry.get('at_ms')) is int and entry['at_ms'] >= cutoff
                and isinstance(entry.get('by'), str)):
            continue
        if entry['by'] == 'family' and isinstance(entry.get('from'), str):
            # 7.3.0: a read by another project's chat through the family search, by that project
            row = family.setdefault(entry['from'], {'from': entry['from'], 'calls': 0, 'last_ms': 0})
            row['calls'] += 1
            row['last_ms'] = max(row['last_ms'], entry['at_ms'])
            continue
        seen = readers.setdefault(entry['by'], {'by': entry['by'], 'label': READERS.get(entry['by'], entry['by']),
                                                'calls': 0, 'chats': set(), 'last_ms': 0})
        seen['calls'] += 1
        seen['last_ms'] = max(seen['last_ms'], entry['at_ms'])
        if isinstance(entry.get('chat'), str):
            seen['chats'].add(entry['chat'])
    rows = sorted(({**r, 'chats': len(r['chats'])} for r in readers.values()), key=lambda r: -r['last_ms'])
    return {'days': READ_LOG_DAYS, 'readers': rows, 'calls': sum(r['calls'] for r in rows),
            'family': sorted(family.values(), key=lambda r: -r['last_ms'])}


def who_can_read(state, project):
    """Who can read this project's memory through Project Memory's own connections, in plain words."""
    key, entry = _entry(state, project)
    hosts = [h for h in entry.get('hosts', []) if isinstance(h, str)]
    own = [OWN_CHATS[h] for h in ('codex', 'claude-code') if h in hosts]
    private = is_private(entry)
    cowork = 'cowork' in hosts and not private
    apps = apps_allowed(state, key)
    parts = []
    if own:
        parts.append(' and '.join(own) + ' chats in this folder')
    if cowork:
        parts.append('every Cowork chat (Cowork cannot tell its chats’ projects apart)')
    if apps:
        parts.append('search in ' + ', '.join(apps))
    line = ('Read by: ' + '; '.join(parts) + '.') if parts else 'Read by: no chat or app yet.'
    if private:
        line += ' Private: other apps and Cowork never get it.'
    return {'project': key, 'private': private, 'own_chats': own, 'cowork': cowork, 'search_apps': apps, 'line': line}
