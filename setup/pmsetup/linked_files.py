# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: files an update would change that also have a second name (a hard link).

The update of a project once stopped with "Setup hit an unexpected problem while updating this project
(ValueError: Upgrade files must be regular and have no hard-link aliases.)". Five of its memory files had been
attached to a Claude Cowork chat, and the Claude app keeps such uploads as hard links (the same file under a second
name in its own folder), not copies. The engine is right to refuse: changing a shared file would change the other
name too. So Setup now finds these files before it changes anything, says which ones in plain words, and offers to
give the project its own copy of each ("Make separate copies"). The other name keeps its own copy, unchanged.

Only plain files are touched, never a memory database. The file list is the engine's own (memory_v65_upgrade_files:
the files an update owns and the protected ones it reads).
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
from pathlib import Path

OWNED = ('AGENTS.md', '.codex/config.toml', 'project_memory/BOOT.md', 'project_memory/SKILL.md',
         'project_memory/RELEASE-SCOPE.json')
PROTECTED = ('project_memory/config.yaml', '.codex/hooks.json', '.mcp.json', '.claude/settings.json',
             '.claude/settings.local.json', '.claude/hooks.json', 'CLAUDE.md')
FOLDERS = ('project_memory/scripts', 'project_memory/references', 'project_memory/mcp-server')
SUFFIXES = {'.py', '.sh', '.ps1', '.md', '.json', '.toml', '.txt'}
SHOWN = 3


def candidates(project):
    """Relative paths an update may change or read, as the engine's own rules list them."""
    project = Path(project)
    yield from OWNED
    yield from PROTECTED
    for folder in FOLDERS:
        base = project / folder
        if not base.is_dir() or base.is_symlink():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith('.'))
            for name in sorted(filenames):
                if name.startswith('.') or Path(name).suffix not in SUFFIXES:
                    continue
                yield (Path(dirpath) / name).relative_to(project).as_posix()


def linked_files(project):
    """Sorted relative paths of plain files with more than one name (hard links)."""
    project = Path(project)
    found = []
    for relative in dict.fromkeys(candidates(project)):
        try:
            info = (project / relative).lstat()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            found.append(relative)
    return sorted(found)


def names(relatives):
    shown = [Path(r).name for r in relatives[:SHOWN]]
    more = len(relatives) - len(shown)
    if more > 0:
        return ', '.join(shown) + f' and {more} more'
    if len(shown) > 1:
        return ', '.join(shown[:-1]) + ' and ' + shown[-1]
    return shown[0] if shown else ''


def refusal(relatives):
    """(message, remedy) for Setup's error box and the project's row on What's left."""
    one = len(relatives) == 1
    message = (f"{names(relatives)} in this project {'is' if one else 'are'} also stored under another name on this "
               "computer (a hard link: the same file in two places, for example a file attached to a Claude chat). "
               "Setup does not change a file shared like this, so nothing was changed.")
    remedy = ("Choose Make separate copies on What's left: this project gets its own copy of "
              + ('that file' if one else 'each file') + "; the other copy stays as it is. Then choose Run Setup again.")
    return message, remedy


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def separate(project, relatives=None):
    """Give each linked file its own copy: a copy beside it, checked, synced, then swapped in. Returns the
    relative paths changed. The content never changes; only the link to the other name ends."""
    project = Path(project)
    done = []
    for relative in (linked_files(project) if relatives is None else relatives):
        path = project / relative
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink < 2:
            continue
        before = _sha256(path)
        handle, temporary = tempfile.mkstemp(prefix='.pm-separate-', dir=path.parent)
        try:
            with os.fdopen(handle, 'wb') as out, open(path, 'rb') as source:
                shutil.copyfileobj(source, out)
                out.flush()
                os.fsync(out.fileno())
            shutil.copystat(path, temporary)
            copy = Path(temporary).lstat()
            if copy.st_nlink != 1 or copy.st_size != info.st_size or _sha256(temporary) != before:
                raise OSError(f'The separate copy of {relative} did not match; nothing was changed.')
            os.replace(temporary, path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        after = path.lstat()
        if after.st_nlink != 1 or _sha256(path) != before:
            raise OSError(f'{relative} did not end up as its own copy.')
        done.append(relative)
    return done
