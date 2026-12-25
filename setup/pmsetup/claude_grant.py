# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The person's standing per-project grant: "Claude Code may save without asking" (6.6.2).

Recorded only here, in Setup's private state file in the person's home folder, never
in a project folder (Claude Code can edit project files). The project's own memory
server rereads it on every call: turning it off takes effect on the next call and
deletes nothing already saved. Claude Code's memory calls carry no verified chat
identity, so without this switch Claude Code can capture and checkpoint but cannot
save. The grant never approves accepting or changing decisions and rules; those
still need the person's approval.

Setup turns it on by default for the projects it sets up for Claude Code, unless
the person switched it off for that project before (their choice stands). This
mirrors the Cowork switch (cowork_grant.py) with its own field, so one host's
grant never covers the other's chats.
"""
from __future__ import annotations
from pathlib import Path
import os
import time
import uuid

from .project_links import project_name
from .system import SetupError, plain, read_json, setup_lock, write_json

HOST = 'claude-code'
FIELD = 'claude_code_grant'
HISTORY = 'claude_code_grant_history'
MAX_HISTORY = 50


def _entry(state, project):
    named = os.path.normcase(str(plain(Path(project))))
    matches = [(key, entry) for key, entry in state.get('projects', {}).items()
               if os.path.normcase(key) == named and isinstance(entry, dict)]
    if len(matches) != 1 or HOST not in matches[0][1].get('hosts', []):
        raise SetupError('CLAUDE_CODE_NOT_ACTIVATED', 'This project is not set up for Claude Code yet.',
                         'Set the project up with Claude Code selected first; existing memories are preserved.')
    return matches[0]


def active(entry):
    grant = (entry or {}).get(FIELD)
    return isinstance(grant, dict) and grant.get('state') == 'active'


def claude_projects(state):
    """Claude Code projects and whether each may save without asking."""
    rows = []
    for key, entry in sorted(state.get('projects', {}).items()):
        if isinstance(entry, dict) and HOST in entry.get('hosts', []):
            on = active(entry)
            # 6.7.4: named as everywhere else in Setup (the setup log's name), not only by its folder.
            rows.append({'project': key, 'name': project_name(state, key), 'allowed': on,
                         'granted_ms': entry[FIELD].get('granted_ms') if on else None})
    return rows


def _new_grant(stamp, by):
    # A new identity each time: a save prepared under an older grant is refused.
    return {'state': 'active', 'grant_id': str(uuid.uuid4()), 'granted_ms': stamp, 'granted_by': by}


def set_grant(loc, project, allowed, *, now=None):
    """Turn "Claude Code may save without asking" on or off for one project."""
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
    """Default on (6.6.2): grant Claude Code saving where no choice was ever made.

    Only projects already set up for Claude Code are touched. A project the person
    switched off keeps that choice, and nothing is ever turned off here.
    """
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
