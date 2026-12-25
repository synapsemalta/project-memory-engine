# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: memory copies a move set aside, offered to the Trash once the person has checked.

When a move puts a memory into a folder that already had one, the one already there is renamed beside it, never
deleted: project_memory-copied-<date-time>, project_memory-before-move-in-<date-time> or, 8.3.0,
project_memory-before-restore-<date-time>
(memory_v67_move.publish). After one move such a copy took 1.1 GB in a project folder, with nothing
in Setup that said so. What's left now lists them with their sizes, and moves them to the Trash only after the
person confirms (each can be put back until the Trash is emptied). Only folders with that exact name pattern, beside
a project Setup set up, are ever offered; no memory database is opened.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from .upgrade_backups import folder_bytes, gigabytes  # noqa: F401 - gigabytes for the window's wording

PATTERN = re.compile(r'^project_memory-([a-z][a-z-]{0,40})-(\d{4})-(\d{2})-(\d{2})-(\d{2})(\d{2})(\d{2})$')
KIND_WORDS = {'copied': 'a copy found when moving in', 'before-move-in': 'the memory this folder had before a move in',
              'before-restore': 'the memory this folder had before a backup came back'}


def survey(project):
    """[{'name', 'path', 'bytes', 'kind', 'made'}] for one project folder, newest first."""
    found = []
    try:
        entries = list(Path(project).iterdir())
    except OSError:
        return found
    for entry in entries:
        match = PATTERN.fullmatch(entry.name)
        if not match or entry.is_symlink() or not entry.is_dir():
            continue
        try:
            made = time.mktime(time.strptime('-'.join(match.groups()[1:]), '%Y-%m-%d-%H-%M-%S'))
        except (ValueError, OverflowError):
            made = None
        found.append({'name': entry.name, 'path': str(entry), 'bytes': folder_bytes(entry), 'kind': match[1],
                      'made': made})
    return sorted(found, key=lambda item: -(item['made'] or 0))


def move_to_trash(items, projects, trash):
    """Each set-aside folder to the Trash, only beside a project in `projects`. Returns (moved, problems).
    `trash(path)` is the Setup window's (gui.trash_path), as in upgrade_backups.move_to_trash."""
    allowed = {str(Path(p)) for p in projects}
    moved, problems = [], []
    for item in items:
        path = Path(item['path'])
        if not PATTERN.fullmatch(path.name) or str(path.parent) not in allowed or path.is_symlink():
            problems.append(f'{path.name}: not a copy a move set aside')
            continue
        try:
            ok = trash(str(path))
        except OSError as error:
            problems.append(f'{path.name}: {error}')
            continue
        if ok:
            moved.append(item)
        else:
            problems.append(f'{path.name}: could not be moved to the Trash')
    return moved, problems
