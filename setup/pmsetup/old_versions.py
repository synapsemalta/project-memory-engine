# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: old versions of Project Memory on this computer, kept to the last few, the rest to the Trash after a confirm.

Every update puts the new version beside the earlier ones in Setup's data folder (releases/<version>: the program, its
own Python and the package it installs from, about 150 MB each), so that Go back works. Nothing ever removed them: 45
versions, 6.6 GB, on one Mac. The older ones now go to the Trash, only after the person confirms.

What stays:
- the installed version, and any that is newer than it;
- the two versions before it that can still run (Go back uses the newest of them: rollback.previous_release);
- every version something still names: the apps' settings, a project's own connection files (a project that was not
  updated yet runs from its version), Setup's record and the small starters in its data folder, the programs that start
  with the computer, the Cowork plugin Claude has (its connector reads the version it was made with);
- every version a program is running from right now.
When one of those files cannot be read, or the running programs cannot be seen, nothing is offered at all.
Everything here reads folder names, sizes and small settings files; no memory is opened.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .upgrade_backups import SHOW_FROM_BYTES, folder_bytes, gigabytes  # noqa: F401 - for the window's wording

KEEP_EARLIER = 2
FOLDER = re.compile(r'(\d{1,4})\.(\d{1,4})\.(\d{1,4})(-[A-Za-z0-9][\w.-]{0,60})?')
NAMED = re.compile(rb'releases(?:[\\/]|%5[cC]|%2[fF])+(\d{1,4}\.\d{1,4}\.\d{1,4}(?:-[A-Za-z0-9][\w.-]{0,60})?)')
MOST_BYTES = 64 * 1024 ** 2
PROJECT_FILES = ('.mcp.json', '.codex/config.toml', '.codex/hooks.json', '.claude/settings.json', '.claude/settings.local.json',
                 '.cursor/mcp.json', 'opencode.json')


class CannotTell(Exception):
    """A file or the list of running programs could not be read, so no version is called unused."""


def _key(name):
    match = FOLDER.fullmatch(str(name))
    return tuple(int(part) for part in match.groups()[:3]) if match else None


def settings_files(loc, state):
    """Every file that may name a version: the apps' own, Setup's own, the login programs', each project's."""
    home, data = Path(loc.home), Path(loc.data)
    claude = Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude')
    codex = Path(os.environ.get('CODEX_HOME') or home / '.codex')
    files = [claude / 'settings.json', claude / 'settings.local.json', home / '.claude.json', codex / 'config.toml',
             codex / 'hooks.json', home / '.openclaw' / 'openclaw.json', loc.state_file, data / 'settings.json']
    if loc.system == 'Windows':
        files.append(Path(os.environ.get('APPDATA') or home / 'AppData/Roaming') / 'Claude' / 'claude_desktop_config.json')
    else:
        files.append(home / 'Library/Application Support/Claude/claude_desktop_config.json')
        files += sorted((home / 'Library/LaunchAgents').glob('com.projectmemory.*.plist'))
        files += sorted((home / '.config/systemd/user').glob('project-memory*'))
    files += [p for p in sorted((data / 'bin').rglob('*')) if p.is_file()] if (data / 'bin').is_dir() else []
    for root in (state.get('projects') or {}):
        files += [Path(root) / name for name in PROJECT_FILES]
    return files


def named(loc, state):
    """The versions those files name. A file that is there and cannot be read: CannotTell."""
    names = set()
    for path in settings_files(loc, state):
        try:
            if not path.is_file():
                continue
            if path.stat().st_size > MOST_BYTES:
                raise CannotTell(str(path))
            names.update(match.decode('ascii') for match in NAMED.findall(path.read_bytes()))
        except OSError as error:
            raise CannotTell(str(path)) from error
    from .finish_steps import claude_plugin_versions
    return names | set(claude_plugin_versions(loc))


def running(loc, *, processes=None):
    """The versions a program of this person runs from now (its file, its command line or its folder names one)."""
    import psutil
    names = set()
    try:
        source = processes if processes is not None else psutil.process_iter(['exe', 'cmdline', 'cwd'])
        for process in source:
            info = process if isinstance(process, dict) else process.info
            words = [info.get('exe'), info.get('cwd'), *(info.get('cmdline') or [])]
            for word in words:
                if isinstance(word, str) and 'releases' in word:
                    names.update(match.decode('ascii') for match in NAMED.findall(word.encode('utf-8', 'replace')))
    except (psutil.Error, OSError) as error:
        raise CannotTell('the running programs') from error
    return names


def _whole(folder, system):
    from .rollback import release_package, release_python
    return (folder / 'app/activate.py').is_file() and release_python(folder, system).is_file() and release_package(folder) is not None


def survey(loc, state, *, keep=KEEP_EARLIER, processes=None, sizes=True):
    """{'installed', 'keep': [names], 'remove': [{'name', 'path', 'bytes'}], 'free_bytes'}, newest first. Nothing to
    remove when Setup's record does not say which version is installed, or when something could not be read."""
    installed = state.get('product_version')
    nothing = {'installed': installed, 'keep': [], 'remove': [], 'free_bytes': 0}
    base = Path(loc.data) / 'releases'
    if _key(installed) is None or not (base / installed).is_dir() or base.is_symlink():
        return nothing
    folders = []
    for entry in base.iterdir():
        key = _key(entry.name)
        if key is not None and entry.is_dir() and not entry.is_symlink():
            folders.append((key, entry.name == '.'.join(map(str, key)), entry))
    folders.sort(key=lambda item: (item[0], item[1], item[2].name), reverse=True)
    try:
        used = named(loc, state) | running(loc, processes=processes)
    except CannotTell:
        return dict(nothing, keep=[entry.name for _, _, entry in folders], unsure=True)
    kept, remove, earlier = [], [], 0
    for key, clean, entry in folders:
        stays = key > _key(installed) or entry.name == installed or entry.name in used
        if not stays and clean and earlier < keep and _whole(entry, loc.system):
            stays, earlier = True, earlier + 1
        if stays:
            kept.append(entry.name)
        else:
            remove.append({'name': entry.name, 'path': str(entry), 'bytes': folder_bytes(entry) if sizes else 0})
    return {'installed': installed, 'keep': kept, 'remove': remove, 'free_bytes': sum(item['bytes'] for item in remove)}


def move_to_trash(items, loc, state, trash, *, processes=None):
    """Each of these versions to the Trash, if nothing has begun to use it since the list was made. (moved, problems).
    `trash(path)` is the Setup window's (gui.trash_path), as in upgrade_backups.move_to_trash."""
    unused = {item['path'] for item in survey(loc, state, processes=processes, sizes=False)['remove']}
    moved, problems = [], []
    for item in items:
        path = Path(item['path'])
        if item['path'] not in unused:
            problems.append(f'{path.name}: in use, so it stays')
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
