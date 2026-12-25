# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The person's standing per-project grant: "Cowork may save without asking".

Recorded only here, in Setup's private activation registry on the host. The Cowork
VM can write project files, so the grant never lives in a project folder. The
Cowork connector rereads it on every call: turning it off takes effect on the next
call and deletes nothing already saved. The grant never approves accepting or
changing decisions and constraints; those still need the person's approval.

From 6.5.7 Setup turns it on by default for the projects it sets up for Cowork,
unless the person switched it off for that project before (their choice stands).
"""
from __future__ import annotations
from pathlib import Path
import os
import time
import uuid

from .project_links import project_name
from .system import SetupError, plain, read_json, setup_lock, write_json

MAX_HISTORY = 50


def _entry(state, project):
    named = os.path.normcase(str(plain(Path(project))))
    matches = [(key, entry) for key, entry in state.get('projects', {}).items()
               if os.path.normcase(key) == named and isinstance(entry, dict)]
    if len(matches) != 1 or 'cowork' not in matches[0][1].get('hosts', []):
        raise SetupError('COWORK_NOT_ACTIVATED', 'This project is not set up for Cowork yet.',
                         'Set the project up with Claude Cowork selected first; existing memories are preserved.')
    return matches[0]


def cowork_projects(state):
    """Cowork-activated projects and whether each may save without asking."""
    rows = []
    for key, entry in sorted(state.get('projects', {}).items()):
        if isinstance(entry, dict) and 'cowork' in entry.get('hosts', []):
            grant = entry.get('cowork_grant')
            active = isinstance(grant, dict) and grant.get('state') == 'active'
            # 6.7.4: named as everywhere else in Setup (the setup log's name), not only by its folder.
            rows.append({'project': key, 'name': project_name(state, key), 'allowed': active,
                         'granted_ms': grant.get('granted_ms') if active else None})
    return rows


def set_grant(loc, project, allowed, *, now=None):
    """Turn "Cowork may save without asking" on or off for one project."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        key, entry = _entry(state, project)
        current = entry.get('cowork_grant')
        active = isinstance(current, dict) and current.get('state') == 'active'
        stamp = int((now if now is not None else time.time()) * 1000)
        if allowed and not active:
            # A new identity each time: a save prepared under an older grant is refused.
            entry['cowork_grant'] = {'state': 'active', 'grant_id': str(uuid.uuid4()), 'granted_ms': stamp,
                                     'granted_by': 'project_memory_setup'}
        elif not allowed and active:
            history = entry.setdefault('cowork_grant_history', [])
            history.append({'grant_id': current.get('grant_id'), 'granted_ms': current.get('granted_ms'), 'revoked_ms': stamp})
            del history[:-MAX_HISTORY]
            entry.pop('cowork_grant')
        else:
            return {'project': key, 'allowed': active, 'changed': False}
        state['projects'][key] = entry
        write_json(loc.state_file, state)
        return {'project': key, 'allowed': bool(allowed), 'changed': True}


def apply_defaults(loc, projects, *, now=None):
    """Default on (6.5.7): grant Cowork saving where no choice was ever made.

    Only projects already set up for Cowork are touched. A project the person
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
            current = entry.get('cowork_grant')
            if (isinstance(current, dict) and current.get('state') == 'active') or entry.get('cowork_grant_history'):
                continue
            entry['cowork_grant'] = {'state': 'active', 'grant_id': str(uuid.uuid4()), 'granted_ms': stamp,
                                     'granted_by': 'setup_default'}
            state['projects'][key] = entry
            turned_on.append(key)
        if turned_on:
            write_json(loc.state_file, state)
    return turned_on
