# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: old upgrade backups, kept to the last 3 per project, the rest to the Trash after a confirm.

Every update keeps a full copy of both memory stores and every replaced file in project_memory/upgrade-audits, and
nothing ever removed them: about 11 GB on one Mac (40 per project). The older ones now go to the Trash, only after
the person confirms.

What must stay (the engine reads it; UPGRADE.py and memory_v65_upgrade):
- the backups named by the journals of the installed version and of the version before it (an update or Go back of
  those versions reads its own journal's backup; without it a re-run stops with "Completion publication differs");
- the backup of any journal that is not complete, and the backups an interrupted run kept;
- the legacy bridge's backup (runtime/setup-legacy-schema.json);
- the 3 newest backups.
Everything here reads folder names, sizes and small journal files; no memory database is opened.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

KEEP_NEWEST = 3
SHOW_FROM_BYTES = 1024 ** 3      # What's left offers the step when this much can be freed


def _version_key(value):
    try:
        return tuple(int(part) for part in str(value).split('.'))
    except ValueError:
        return ()


def installed_version(memory):
    try:
        text = (Path(memory) / 'scripts' / 'memory_v62.py').read_text(encoding='utf-8')
    except OSError:
        return None
    match = re.search(r'''^VERSION\s*=\s*['"](\d+\.\d+\.\d+)['"]''', text, re.M)
    return match[1] if match else None


def _journal(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeError):
        return None
    return value if isinstance(value, dict) else None


def needed(memory):
    """Names of the backup folders the engine may still read (see the module note)."""
    memory = Path(memory)
    runtime = memory / 'runtime'
    journals = []
    for path in sorted(runtime.glob('upgrade-*.json')) + sorted(runtime.glob('rollback-*.json')):
        version = path.stem.split('-', 1)[1]
        value = _journal(path)
        if value is not None:
            journals.append((version, value))
    installed = installed_version(memory)
    versions = sorted({v for v, _ in journals if _version_key(v)}, key=_version_key)
    earlier = [v for v in versions if installed and _version_key(v) < _version_key(installed)]
    keep_versions = {installed, earlier[-1] if earlier else None}
    names = set()
    for version, value in journals:
        if version in keep_versions or value.get('state') != 'complete':
            for item in [value.get('audit')] + list(value.get('retained_incomplete_audits') or []):
                if isinstance(item, str) and item:
                    names.add(Path(item).name)
    legacy = _journal(runtime / 'setup-legacy-schema.json')
    if legacy and isinstance(legacy.get('audit'), str):
        names.add(Path(legacy['audit']).name)
    return names


def folder_bytes(path):
    total = 0
    for dirpath, dirnames, filenames in os.walk(path):
        for name in filenames:
            try:
                info = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            total += info.st_size
    return total


def survey(project, *, keep=KEEP_NEWEST):
    """{'keep': [...], 'remove': [{'name', 'path', 'bytes'}], 'free_bytes'} for one project (newest first)."""
    memory = Path(project) / 'project_memory'
    base = memory / 'upgrade-audits'
    if not base.is_dir() or base.is_symlink():
        return {'keep': [], 'remove': [], 'free_bytes': 0}
    folders = []
    for entry in base.iterdir():
        if entry.name.startswith('.') or entry.is_symlink() or not entry.is_dir():
            continue
        try:
            folders.append((entry.stat().st_mtime, entry))
        except OSError:
            continue
    folders.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    must = needed(memory)
    kept, remove = [], []
    for rank, (_, entry) in enumerate(folders):
        if rank < keep or entry.name in must:
            kept.append(entry.name)
        else:
            remove.append({'name': entry.name, 'path': str(entry), 'bytes': folder_bytes(entry)})
    return {'keep': kept, 'remove': remove, 'free_bytes': sum(item['bytes'] for item in remove)}


def gigabytes(count):
    return f'{count / 1024 ** 3:.1f} GB' if count >= 1024 ** 3 else f'{max(count, 0) / 1024 ** 2:.0f} MB'


def move_to_trash(items, trash):
    """Move each folder to the Trash (Finder's Trash on a Mac, the Recycle Bin on Windows). Returns (moved, problems).

    `trash(path)` is the Setup window's (gui.trash_path): this module is also read by the scripts Setup's private
    Python runs (the watcher, the hook), which do not carry the window's toolkit (tests/test_runtime_imports_667)."""
    moved, problems = [], []
    for item in items:
        path = Path(item['path'])
        if path.parent.name != 'upgrade-audits' or path.parent.parent.name != 'project_memory':
            problems.append(f'{path.name}: not an upgrade backup folder')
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
