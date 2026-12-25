# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The person's standing per-project grant: "OpenClaw may save without asking".

The same rules as Claude Code's switch (claude_grant.py) and Cowork's (cowork_grant.py), with a field of its own, so
one app's grant never covers another app's chats:

- Recorded only here, in Setup's private state file in the person's home folder, never in a project folder (an
  OpenClaw agent can edit files in its workspace).
- The connector OpenClaw starts for memory reads it again on every call: turning it off takes effect on the next call
  and deletes nothing already saved. OpenClaw's memory calls carry no verified chat identity, so without this switch
  OpenClaw can capture and checkpoint but cannot save.
- It covers chats whose key starts with "openclaw:" only, claims no human confirmation, and never approves accepting
  or changing decisions and rules: those still need the person's approval.
- Setup turns it on by default for the projects it sets up for OpenClaw, unless the person switched it off for that
  project before (their choice stands). Nothing here ever turns it off by itself.
"""
from __future__ import annotations
from pathlib import Path
import os
import time
import uuid

from .project_links import project_name
from .system import SetupError, plain, read_json, setup_lock, write_json

HOST = 'openclaw'
FIELD = 'openclaw_grant'
HISTORY = 'openclaw_grant_history'
MAX_HISTORY = 50
CHAT_PREFIX = 'openclaw:'                   # the only chats this grant covers (the engine checks it on every save)


def _entry(state, project):
    named = os.path.normcase(str(plain(Path(project))))
    matches = [(key, entry) for key, entry in state.get('projects', {}).items()
               if os.path.normcase(key) == named and isinstance(entry, dict)]
    if len(matches) != 1 or HOST not in matches[0][1].get('hosts', []):
        raise SetupError('OPENCLAW_NOT_ACTIVATED', 'This project is not set up for OpenClaw yet.',
                         'Set the project up with OpenClaw selected first; existing memories are preserved.')
    return matches[0]


def active(entry):
    grant = (entry or {}).get(FIELD)
    return isinstance(grant, dict) and grant.get('state') == 'active'


def openclaw_projects(state):
    """OpenClaw projects and whether each may save without asking."""
    rows = []
    for key, entry in sorted(state.get('projects', {}).items()):
        if isinstance(entry, dict) and HOST in entry.get('hosts', []):
            on = active(entry)
            rows.append({'project': key, 'name': project_name(state, key), 'allowed': on,
                         'granted_ms': entry[FIELD].get('granted_ms') if on else None})
    return rows


def _new_grant(stamp, by):
    # A new identity each time: a save prepared under an older grant is refused.
    return {'state': 'active', 'grant_id': str(uuid.uuid4()), 'granted_ms': stamp, 'granted_by': by}


def set_grant(loc, project, allowed, *, now=None):
    """Turn "OpenClaw may save without asking" on or off for one project."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        key, entry = _entry(state, project)
        current = entry.get(FIELD)
        on = active(entry)
        stamp = int((now if now is not None else time.time()) * 1000)
        if allowed and not on:
            entry[FIELD] = _new_grant(stamp, 'project_memory_setup')
        elif not allowed and on:
            history = entry.setdefault(HISTORY, [])
            history.append({'grant_id': current.get('grant_id'), 'granted_ms': current.get('granted_ms'), 'revoked_ms': stamp})
            del history[:-MAX_HISTORY]
            entry.pop(FIELD)
        else:
            return {'project': key, 'allowed': on, 'changed': False}
        state['projects'][key] = entry
        write_json(loc.state_file, state)
        return {'project': key, 'allowed': bool(allowed), 'changed': True}


def apply_defaults(loc, projects, *, now=None):
    """On by default where no choice was ever made, for projects already set up for OpenClaw. A project the person
    switched off keeps that choice, and nothing is ever turned off here."""
    turned_on = []
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        stamp = int((now if now is not None else time.time()) * 1000)
        for project in projects:
            try:
                key, entry = _entry(state, project)
            except SetupError:
                continue
            if active(entry) or entry.get(HISTORY):
                continue
            entry[FIELD] = _new_grant(stamp, 'setup_default')
            state['projects'][key] = entry
            turned_on.append(key)
        if turned_on:
            write_json(loc.state_file, state)
    return turned_on
