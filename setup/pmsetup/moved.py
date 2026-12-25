# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: a chat whose project folder was moved away is told once where it went.

A Codex chat once moved two projects out of Downloads. The chat itself still ran in the
old folder, so from then on its hooks found no project and stood down without a word: nothing more was saved from it,
and neither the chat nor the person was told. Now the hook dispatcher (hook.py) asks here when a chat's folder holds no
project: if a project set up in Setup was moved in from that folder (the engine's own Move in record), the chat is told
once, at its next message, where the project is now and that it should start a new chat there.
Reads Setup's project list and each project's Move in record only; never a memory database.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

TOLD_FILE = ('watch', 'moved-notices.json')
TOLD_MAX = 200
EVENTS = ('SessionStart', 'UserPromptSubmit')


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def moved_to(state, cwd):
    """(new root, old root) when cwd is, or is inside, a folder a set-up project was moved in from; else None.
    The most specific old folder wins (a child moved out of its parent's old folder)."""
    from .claude_connection import moved_from
    here = _norm(cwd)
    best = None
    for root in (state.get('projects') or {}):
        if not Path(root).is_dir():
            continue
        origin = moved_from(root)
        if not origin:
            continue
        old = _norm(origin[0])
        if (here == old or here.startswith(old.rstrip(os.sep) + os.sep)) and (best is None or len(old) > len(best[1])):
            best = (root, old)
    return best


def notice(data, host, cwd, event):
    """The text to hand the chat once, or None. Remembers which chats were told (by a fingerprint only)."""
    from .system import read_json, write_json
    name = (event or {}).get('hook_event_name', '')
    if name not in EVENTS or Path(cwd).is_dir() and (Path(cwd) / 'project_memory').is_dir():
        return None
    data = Path(data)
    state = read_json(data / 'installation.json', {}) or {}
    found = moved_to(state, cwd)
    if found is None:
        return None
    root, old = found
    session = str(event.get('session_id') or event.get('thread_id') or '')
    key = hashlib.sha256('\n'.join((host, session, old)).encode()).hexdigest()[:16]
    told_file = data.joinpath(*TOLD_FILE)
    told = read_json(told_file, {}) if told_file.is_file() else {}
    seen = [k for k in (told.get('told') or []) if isinstance(k, str)]
    if key in seen:
        return None
    seen.append(key)
    told_file.parent.mkdir(parents=True, exist_ok=True)
    write_json(told_file, {'format': 1, 'told': seen[-TOLD_MAX:]})
    return (f'Project Memory: this project moved to {root}. Nothing from this chat is saved any more, because its '
            'folder is no longer here. Tell the person once, and suggest starting a new chat in the new folder to '
            'keep using its memory.')


def hook_output(event_name, text):
    """The same model-visible form the engine's own hook uses (continuity_hook._additional_context)."""
    return {'hookSpecificOutput': {'hookEventName': event_name, 'additionalContext': text}}
