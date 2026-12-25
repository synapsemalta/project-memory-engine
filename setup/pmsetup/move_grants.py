# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: Move carries "save without asking" (Claude Code and Cowork) to the new place.

Projects moved in at a new folder used to arrive with saving switched off there, and a Codex chat once switched it
back on through Setup's own code. Now, when a moved-in project is set up (Install / update after Move in),
the person's choice at the old place comes along: on stays on (a new grant, so nothing prepared under the old one is
accepted), off stays off (its history, so the default does not switch it on). A choice already made at the new place
always stands. Only Setup's own state file is read and written, under Setup's lock.

7.8.0: "on" comes along only for a real move. The record of a move sits in the project folder, where a copy of the
project has it too and a chat can write one, so it is not enough to switch saving on: when the old folder still holds
a memory that works there (not moved out), the project here is a copy or a different project, and saving stays as it
is at the new place. "Off" still comes along either way: it only ever narrows.
"""
from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

from .system import plain, read_json, setup_lock, write_json

FIELDS = (('claude_code_grant', 'claude_code_grant_history', 'claude-code'),
          ('cowork_grant', 'cowork_grant_history', 'cowork'))
MAX_HISTORY = 50


def still_works(folder):
    """True when `folder` still holds a memory that works there, as far as its small files say. Anything that
    cannot be read counts as working, so a doubt never switches saving on."""
    memory = Path(folder) / 'project_memory'
    try:
        if not memory.is_dir():
            return False
        from .memory_v67_location import file_location
        return file_location(memory)[0] is None       # None: here; moved_out, copied or other_computer: not working
    except Exception:
        return True


def carry(loc, projects, *, now=None):
    """For each project (folder) that was moved in from a place still in Setup's list, carry that place's choice.
    Returns [(project, app, allowed)] for what was carried."""
    from .claude_connection import moved_from
    carried = []
    stamp = int((now if now is not None else time.time()) * 1000)
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        entries = state.get('projects') if isinstance(state.get('projects'), dict) else {}
        by_name = {os.path.normcase(key): key for key in entries}
        for project in projects:
            key = by_name.get(os.path.normcase(str(plain(Path(project)))))
            entry = entries.get(key) if key else None
            origin = moved_from(key) if isinstance(entry, dict) else None
            if not origin:
                continue
            old_key = by_name.get(os.path.normcase(os.path.abspath(origin[0])))
            old = entries.get(old_key) if old_key and old_key != key else None
            if not isinstance(old, dict):
                continue
            copy = still_works(old_key)               # 7.8.0: the old place still works, so this is not a move
            for field, history, host in FIELDS:
                if host not in (entry.get('hosts') or []):
                    continue
                if isinstance(entry.get(field), dict) or entry.get(history):
                    continue                                   # a choice made at the new place stands
                grant = old.get(field)
                if isinstance(grant, dict) and grant.get('state') == 'active':
                    if copy:
                        continue                               # saving is never switched on from a copy's record
                    entry[field] = {'state': 'active', 'grant_id': str(uuid.uuid4()), 'granted_ms': stamp,
                                    'granted_by': 'move', 'moved_from_grant': grant.get('grant_id')}
                    carried.append((key, host, True))
                elif isinstance(old.get(history), list) and old[history]:
                    entry[history] = [dict(h) for h in old[history] if isinstance(h, dict)][-MAX_HISTORY:]
                    carried.append((key, host, False))
        if carried:
            write_json(loc.state_file, state)
    return carried
