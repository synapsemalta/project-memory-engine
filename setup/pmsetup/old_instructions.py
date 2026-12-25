# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Older Project Memory instructions left inside a project (6.6.7, F41).

Project Memory 6.0 to 6.2 put a project-level Codex skill in
`<project>/.agents/skills/project-memory/`, and the AI wrote notes about that version
into AGENTS.md outside Setup's managed block ("use 6.2.1", "read API-6.2.1.md",
"task_bind", "six hooks in .codex/hooks.json"). Since 6.5 the skill is installed once per
user and the managed block holds the current rules, so those leftovers contradict it:
a Codex chat in a real project read the old 6.2.1 manual first.

Setup moves an old project skill folder into the project's own audit folder (nothing is
deleted; CHANGES.txt says how to undo). Notes in AGENTS.md or CLAUDE.md are free text the
person may have edited, so they are only found here and removed after the person has
seen exactly which lines go; the managed block itself tells the AI to ignore them.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import time

from .system import SetupError, atomic_write, plain

SKILL_FOLDERS = ('.agents/skills/project-memory', '.codex/skills/project-memory', '.claude/skills/project-memory')
INSTRUCTION_FILES = ('AGENTS.md', 'CLAUDE.md')
MARKER = re.compile(rb'^# (BEGIN|END) PROJECT MEMORY ([0-9]+\.[0-9]+\.[0-9]+)[ \t]*(?=\r?$)', re.M)
ANY_MARKER = re.compile(rb'^# (?:BEGIN|END) PROJECT MEMORY[^\r\n]*', re.M)
HEADING = re.compile(r'^(#{1,6})\s')
MENTIONS = re.compile(r'project[ _]memory', re.I)
# What only an older Project Memory wrote: its versions, manuals, skill folder, calls,
# hook file and labels. Matched only inside a part of the file that names Project Memory.
OLD = [re.compile(pattern, re.I) for pattern in (
    r'project memory\W{0,6}6\.[0-5]\b', r'\bapi-6\.[0-5]', r'\.agents/skills/project-memory',
    r'\btask_bind\b', r'\.codex/hooks\.json', r'continuity_hook', r'\bproject-memory-6[0-5]\d\b',
    r'upgrade-audits/6\.[0-5]', r'(?<![\w.])6\.[0-5]\.\d+(?![\w.])', r'\breview-r\d+\b')]


def _skill(folder):
    skill = folder / 'SKILL.md'
    try:
        head = skill.read_text(encoding='utf-8', errors='replace')[:2000]
    except OSError:
        return False
    return bool(re.search(r'^name:\s*["\']?project-memory["\']?\s*$', head, re.M))


def old_skill_folders(loc, project):
    """Project-level Project Memory skill folders (never the person's global skill)."""
    root = plain(Path(project))
    if os.path.normcase(str(root)) == os.path.normcase(str(plain(loc.home))):
        return []
    found = []
    for relative in SKILL_FOLDERS:
        folder = root / relative
        if folder.is_dir() and not folder.is_symlink() and _skill(folder):
            found.append(folder)
    return found


def _segments(lines):
    """Paragraph blocks: (first, last) line indexes; headings are blocks of their own."""
    blocks, start = [], None
    for index, line in enumerate(lines):
        text = line.rstrip('\r\n')
        if not text.strip() or HEADING.match(text):
            if start is not None:
                blocks.append((start, index - 1)); start = None
            if text.strip():
                blocks.append((index, index))
        elif start is None:
            start = index
    if start is not None:
        blocks.append((start, len(lines) - 1))
    return blocks


def _plan_part(lines, at_end=True):
    """Indexes of lines to remove from one part of the file outside the managed block."""
    heads = []
    for index, line in enumerate(lines):
        match = HEADING.match(line.rstrip('\r\n'))
        if match:
            heads.append((index, len(match.group(1))))
    starts = [i for i, _ in heads]
    level = dict(heads)

    def owner(index):
        found = None
        for start in starts:
            if start > index:
                break
            found = start
        return found

    def region(head):
        begin = 0 if head is None else head
        end = next((s for s in starts if s > begin), len(lines)) if head is not None else (starts[0] if starts else len(lines))
        return begin, end

    def ancestors(head):
        chain, current = [], head
        while current is not None:
            chain.append(current)
            current = next((s for s in reversed(starts) if s < current and level[s] < level[current]), None)
        return chain

    def mentions(head):
        begin, end = region(head)
        if any(MENTIONS.search(line) for line in lines[begin:end]):
            return True
        return any(MENTIONS.search(lines[h]) for h in ancestors(head)[1:])

    remove = set()
    for first, last in _segments(lines):
        if first in level:
            continue
        text = ''.join(lines[first:last + 1])
        if any(p.search(text) for p in OLD) and mentions(owner(first)):
            remove.update(range(first, last + 1))
    # A heading naming Project Memory goes too when everything under it went.
    for start, depth in sorted(heads, key=lambda h: -h[1]):
        end = next((s for s in starts if s > start and level[s] <= depth), len(lines))
        body = [i for i in range(start + 1, end) if lines[i].strip()]
        if MENTIONS.search(lines[start]) and body and all(i in remove for i in body):
            remove.add(start)
    # One blank line after each removed run goes with it; a run that then reaches the end
    # of this part takes the blank line before it instead.
    for run in _runs(remove):
        if run[-1] + 1 < len(lines) and not lines[run[-1] + 1].strip():
            remove.add(run[-1] + 1)
    for run in _runs(remove) if at_end else ():
        if run[-1] + 1 >= len(lines) and run[0] - 1 >= 0 and not lines[run[0] - 1].strip():
            remove.add(run[0] - 1)
    return remove


def _runs(indexes):
    runs, current = [], []
    for index in sorted(indexes):
        if current and index != current[-1] + 1:
            runs.append(current); current = []
        current.append(index)
    if current:
        runs.append(current)
    return runs


def _split(raw):
    """(prefix, block, lead, suffix): the managed block keeps its own line ending in lead."""
    markers = list(MARKER.finditer(raw))
    if len(ANY_MARKER.findall(raw)) != len(markers) or len(markers) not in (0, 2):
        raise ValueError('malformed managed block')
    if not markers:
        return raw, b'', b'', b''
    first, last = markers
    if first[1] != b'BEGIN' or last[1] != b'END' or first[2] != last[2]:
        raise ValueError('malformed managed block')
    suffix = raw[last.end():]
    lead = re.match(rb'\r?\n', suffix)
    lead = lead.group(0) if lead else b''
    return raw[:first.start()], raw[first.start():last.end()], lead, suffix[len(lead):]


def _plan_file(path):
    raw = path.read_bytes()
    prefix, block, lead, suffix = _split(raw)
    before = len(prefix.decode('utf-8').splitlines()) + (block.count(b'\n') + 1 if block else 0)
    parts, found = [], []
    for part, base, at_end in ((prefix, 0, not block), (suffix, before, True)):
        lines = part.decode('utf-8').splitlines(keepends=True)
        remove = _plan_part(lines, at_end)
        parts.append((lines, remove))
        run = []
        for index in sorted(remove) + [None]:
            if run and (index is None or index != run[-1] + 1):
                text = [lines[i].rstrip('\r\n') for i in run if lines[i].strip()]
                if text:
                    found.append({'first_line': base + run[0] + 1, 'last_line': base + run[-1] + 1, 'lines': text})
                run = []
            if index is not None:
                run.append(index)
    return raw, block, lead, parts, found


def old_instruction_notes(project):
    """Older Project Memory notes outside the managed block, by file. Read only."""
    root = plain(Path(project)); found = []
    for name in INSTRUCTION_FILES:
        path = root / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            notes = _plan_file(path)[-1]
        except (OSError, ValueError, UnicodeDecodeError):
            found.append({'file': name, 'state': 'unreadable', 'notes': []}); continue
        if notes:
            found.append({'file': name, 'state': 'found', 'notes': notes})
    return found


def _audit(project, version):
    stamp = time.strftime('%Y%m%d-%H%M%S')
    folder = plain(Path(project)) / 'project_memory/upgrade-audits' / f'{version}-instructions-cleanup-{stamp}'
    suffix = 1
    while folder.exists():
        suffix += 1
        folder = folder.with_name(f'{version}-instructions-cleanup-{stamp}-{suffix}')
    folder.mkdir(parents=True)
    return folder


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def move_old_skill_folders(loc, project, version):
    """Move older project-level Project Memory skill folders into the project's audit folder."""
    folders = old_skill_folders(loc, project)
    if not folders:
        return []
    audit = _audit(project, version); moved = []; lines = []
    for folder in folders:
        target = audit / folder.relative_to(plain(Path(project))).as_posix().strip('.').replace('/', '-').strip('-')
        shutil.move(str(folder), str(target))
        moved.append({'from': str(folder), 'to': str(target), 'state': 'moved'})
        lines.append(f'Moved {folder} -> {target}\nUndo: move it back to {folder}\n')
    atomic_write(audit / 'CHANGES.txt', ('Project Memory Setup ' + version + ': older project-level Project Memory '
                 'skill folders moved here (nothing deleted). Since 6.5 the skill is installed once per user.\n\n'
                 + '\n'.join(lines)).encode('utf-8'))
    return moved


def remove_old_notes(loc, project, version, *, expected=None):
    """Remove the older Project Memory notes the person reviewed (backed up first).

    `expected` is what old_instruction_notes() showed the person; if the file changed
    since then, nothing is removed. The managed block stays byte for byte."""
    root = plain(Path(project)); changed = []; audit = None
    shown = {item['file']: item['notes'] for item in (expected or []) if item.get('state') == 'found'}
    for name in INSTRUCTION_FILES:
        path = root / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            raw, block, lead, parts, notes = _plan_file(path)
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if not notes:
            continue
        if expected is not None and shown.get(name) != notes:
            changed.append({'file': name, 'state': 'changed_since_review', 'lines_removed': 0}); continue
        rebuilt = []
        for lines, remove in parts:
            rebuilt.append(''.join(line for i, line in enumerate(lines) if i not in remove).encode('utf-8'))
        after = rebuilt[0] + block + lead + rebuilt[1]
        if block and _split(after)[1] != block:
            raise SetupError('INSTRUCTIONS_BLOCK', 'The managed Project Memory block would have changed.',
                             'Nothing was changed. Save a setup diagnostic report.')
        audit = audit or _audit(project, version)
        atomic_write(audit / (name + '.before'), raw)
        mode = path.stat().st_mode & 0o777
        atomic_write(path, after)
        try: os.chmod(path, mode)
        except OSError: pass
        removed = sum(len(n['lines']) for n in notes)
        changed.append({'file': name, 'state': 'removed', 'lines_removed': removed, 'notes': notes,
                        'backup': str(audit / (name + '.before'))})
        report = [f'{name}: removed {removed} line(s) of older Project Memory notes outside the managed block.',
                  f'sha256 before {_sha(raw)}', f'sha256 after  {_sha(after)}',
                  f'Undo: copy {name}.before from this folder back to {path}.', '']
        for note in notes:
            report.append(f'Lines {note["first_line"]}-{note["last_line"]}:')
            report.extend('  ' + line for line in note['lines'])
        existing = (audit / 'CHANGES.txt').read_text(encoding='utf-8') if (audit / 'CHANGES.txt').exists() else ''
        atomic_write(audit / 'CHANGES.txt', (existing + '\n'.join(report) + '\n').encode('utf-8'))
    return changed
