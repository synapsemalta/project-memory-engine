# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Local project discovery. Reads location metadata and version files, never chats or DBs."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
import hashlib
import json
import os
from pathlib import Path
import re
import tomllib

from . import ENGINE_VERSION
from .system import SetupError, plain

MAX_METADATA_BYTES = 8 * 1024 * 1024
MAX_PROJECTS = 300
VERSION_RE = re.compile(r'^\d+\.\d+\.\d+$')


@dataclass
class Project:
    path: str
    name: str
    version: str | None
    action: str
    sources: list[str] = field(default_factory=list)
    hosts: list[str] = field(default_factory=list)
    detail: str = ''
    selectable: bool = True
    recommended: bool = False
    identity: str = ''

    def json(self):
        return asdict(self)


def read_metadata(path: Path):
    path = plain(path)
    if not path.is_file():
        return None
    if path.stat().st_size > MAX_METADATA_BYTES:
        raise ValueError('Location metadata exceeds the supported size.')
    text = path.read_text(encoding='utf-8-sig')
    value = tomllib.loads(text) if path.suffix == '.toml' else json.loads(text)
    if not isinstance(value, dict):
        raise ValueError('Location metadata is not an object.')
    return value


def inspect_project(path: Path, *, name=None, sources=(), hosts=()):
    """Version evidence is cross-checked; existing code is never imported or executed."""
    path = Path(path)
    title = name[:160] if isinstance(name,str) and name else path.name or str(path)
    row = Project(str(path), title, None, 'Review', list(sources), list(hosts))
    try:
        if not path.is_absolute():
            raise ValueError('The project location is not an absolute local path.')
        path = plain(path)
        row.path = str(path)
        if not path.is_dir():
            raise ValueError('Project folder is unavailable. Connect its drive or choose its new location.')
        stat = path.stat()
        evidence = [str(path), str(stat.st_dev), str(stat.st_ino)]
        memory = plain(path / 'project_memory')
        evidence.append('memory-present' if memory.exists() else 'memory-absent')
        if not memory.exists():
            row.action, row.detail = 'Install', 'No Project Memory installation found.'
        elif not memory.is_dir():
            raise ValueError('The project_memory location is not a folder.')
        else:
            versions = set()
            scope_path = memory / 'RELEASE-SCOPE.json'
            scope = read_metadata(scope_path)
            if scope is not None:
                evidence.append(scope_path.read_text(encoding='utf-8-sig'))
                value = scope.get('release_version')
                if isinstance(value, str) and VERSION_RE.fullmatch(value):
                    versions.add(value)
            script = plain(memory / 'scripts/memory_v62.py')
            if script.is_file():
                if script.stat().st_size > MAX_METADATA_BYTES:
                    raise ValueError('Installed version file is unexpectedly large.')
                text = script.read_text(encoding='utf-8')
                match = re.search(r'''^VERSION\s*=\s*['"](\d+\.\d+\.\d+)['"]''', text, re.M)
                if match:
                    versions.add(match[1])
                    evidence.append(match[0])
            if not versions:
                for filename in ('BOOT.md', 'SKILL.md'):
                    candidate = plain(memory / filename)
                    if candidate.is_file() and candidate.stat().st_size <= MAX_METADATA_BYTES:
                        text = candidate.read_text(encoding='utf-8')
                        match = re.search(r'^# Project Memory (\d+(?:\.\d+){0,2})\b', text, re.M)
                        if match:
                            versions.add(match[1]); evidence.append(match[0])
                            break
            if len(versions) > 1:
                raise ValueError('Installed version files disagree. Review this project before upgrading.')
            moved = moved_here_or_away(path, memory)
            if moved:
                # 6.7.5: moved out of this computer, or copied here without Move in: the
                # Move tab handles it; Install / update would only stop on it.
                row.version = next(iter(versions), None)
                row.action, row.detail, row.selectable = moved
                row.identity = hashlib.sha256('\n'.join(evidence + [row.action]).encode()).hexdigest()
                return row
            row.version = next(iter(versions), None)
            if row.version and VERSION_RE.fullmatch(row.version):
                installed = tuple(map(int, row.version.split('.')))
                target = tuple(map(int, ENGINE_VERSION.split('.')))
                if installed > target:
                    raise ValueError('A newer Project Memory version is installed. Downgrades are not supported.')
                row.action = 'Check setup' if installed == target else 'Update'
                row.recommended = installed < target
                row.detail = 'Current version; connections and files will be checked.' if installed == target else 'Back up and update this project.'
            else:
                row.action = 'Inspect and update'
                row.detail = 'Older or unlabelled installation. Its stored format must pass migration checks.'
        row.identity = hashlib.sha256('\n'.join(evidence).encode()).hexdigest()
    except (OSError, ValueError, SetupError) as error:
        row.action, row.detail, row.selectable = 'Needs attention', str(error), False
    return row


def moved_here_or_away(path, memory):
    """6.7.5: (action, detail, selectable) for a memory moved out of this computer, or copied
    here from another folder or computer without Move in; None otherwise. Reads small files only (the
    migration record, the computer note and Move out's note), never the store, with the engine's own
    location module (a byte copy); the engine decides for itself on every write.

    The folder and the computer come first: a copy of a moved-out memory on the new computer is a
    copy to move in there, never "Moved out" with Undo the move."""
    import time
    from .memory_v67_location import file_location
    try:
        state, note = file_location(plain(memory))
    except (OSError, ValueError):
        return None
    if state == 'copied':
        return ('Move in', "This memory was copied here from another folder or computer and hasn't been moved in, so "
                "it can't save. Open the Move tab and use Move in.", False)
    if state == 'other_computer':
        return ('Move in', "This memory came from another computer (a copied folder or a cloned disk) and hasn't been "
                "moved in, so it can't save. Open the Move tab and use Move in.", False)
    if state == 'moved_out':
        at = (note or {}).get('moved_out_at_ms')
        when = time.strftime('%d %b %Y', time.localtime(at / 1000)).lstrip('0') if type(at) is int else 'an earlier date'
        return ('Moved out', f'Moved to another computer on {when}. This computer can still read its memory. '
                'To use it here again, choose Undo the move on the Move tab.', False)
    return None


BROAD_FOLDER_DETAIL = ('This is your whole user folder or a drive, not a project. Choose a project '
                       'folder inside it with Add a project folder….')


def broad_folder(path, home):
    """The home folder, the folder that holds home folders, or a drive root (6.6.5 Windows build 3, W5).

    A host started in the home folder records it as a "project"; memory activated
    there would cover everything the person owns.
    """
    try:
        real = os.path.normcase(os.path.realpath(path))
        mine = os.path.normcase(os.path.realpath(str(home)))
    except (OSError, ValueError):
        return False
    return real in (mine, os.path.dirname(mine)) or os.path.dirname(real) == real


def discover_projects(loc, state=None, *, extra=(), before_inspect=None):
    """Known local roots only: no disk-wide scan, conversation import, or cloud claim.

    before_inspect(paths), when given, runs once before any project folder is opened (6.6.8, F53:
    Setup asks macOS for folder access there, so the list never waits on an unseen prompt)."""
    entries = {}; warnings = []; broad = set(); found = []

    def add(path, source, host=None, name=None):
        # Collected first: register() looks at the folders, and that waits for the access answer.
        found.append((path, source, host, name))

    def register(path, source, host=None, name=None):
        if not isinstance(path, str) or not Path(path).is_absolute():
            return
        # UNC/network shares require a separate storage profile; do not probe them during discovery.
        if path.startswith(('\\\\', '//')):
            return
        # An existing Project Memory installation stays listed wherever it is, so it can
        # still be updated. A broad folder is never offered; chosen by hand it is shown,
        # with the reason, but cannot be selected.
        if broad_folder(path, loc.home) and not (Path(path) / 'project_memory').exists():
            if source != 'Selected by you':
                return
            broad.add(os.path.normcase(os.path.abspath(path)))
        key = os.path.normcase(os.path.abspath(path))
        if key not in entries:
            if len(entries) >= MAX_PROJECTS:
                return
            entries[key] = {'path': Path(path), 'name': name, 'sources': [], 'hosts': []}
        entry = entries[key]
        if source not in entry['sources']: entry['sources'].append(source)
        if host and host not in entry['hosts']: entry['hosts'].append(host)
        if name and not entry['name']: entry['name'] = name

    def metadata(path, label):
        try:
            return read_metadata(path) or {}
        except (OSError, ValueError, SetupError):
            warnings.append(f'{label} project locations could not be read. Other detected projects are still available.')
            return {}

    saved=(state or {}).get('projects',{})
    for root, entry in saved.items() if isinstance(saved,dict) else ():
        if not isinstance(entry, dict): continue
        for host in entry.get('hosts', []):
            if host in ('codex', 'claude-code', 'cowork'): add(root, 'Project Memory Setup', host)
    # Desktop metadata is a best-effort adapter, not a promised public project API.
    codex_home = loc.home / '.codex'
    if loc.home == Path.home() and os.environ.get('CODEX_HOME'):
        codex_home = Path(os.environ['CODEX_HOME'])
    desktop = metadata(codex_home / '.codex-global-state.json', 'Codex')
    labels = desktop.get('electron-workspace-root-labels', {})
    roots=desktop.get('electron-saved-workspace-roots',[])
    for root in roots if isinstance(roots,list) else ():
        add(root, 'Codex', 'codex', labels.get(root) if isinstance(labels, dict) and isinstance(root, str) else None)
    local = desktop.get('local-projects', {})
    for entry in local.values() if isinstance(local, dict) else ():
        if not isinstance(entry, dict): continue
        for root in entry.get('rootPaths', []) if isinstance(entry.get('rootPaths'), list) else ():
            add(root, 'Codex', 'codex', entry.get('name') if isinstance(entry.get('name'), str) else None)
    config = metadata(codex_home / 'config.toml', 'Codex settings')
    projects = config.get('projects', {})
    for root in projects if isinstance(projects, dict) else ():
        add(root, 'Codex settings', 'codex')
    claude = metadata(loc.home / '.claude.json', 'Claude Code')
    projects = claude.get('projects', {})
    for root in projects if isinstance(projects, dict) else ():
        add(root, 'Claude Code', 'claude-code')
    for root in extra: add(str(root), 'Selected by you')
    if before_inspect is not None:
        before_inspect(list(dict.fromkeys(path for path, *_ in found if isinstance(path, str) and Path(path).is_absolute()
                                          and not path.startswith(('\\\\', '//')))))
    for item in found: register(*item)
    rows = []
    for key, entry in entries.items():
        row = inspect_project(**entry)
        if key in broad:
            row.action, row.detail, row.selectable, row.recommended = 'Choose a folder inside it', BROAD_FOLDER_DETAIL, False, False
        rows.append(row)
    rows.sort(key=lambda p: (not p.selectable, p.name.casefold(), p.path))
    if len(entries) >= MAX_PROJECTS:
        warnings.append('The project list reached its limit. Use Add a project folder… for any additional location.')
    return rows, warnings
