# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0: the person's family choices, made in Setup or the control panel, under Setup's lock.

- A child switched to separate, or back to sharing with its family.
- 7.8.0: a project linked under a parent by hand on the control panel, or that link undone. A move never brings a
  link along: it brings restrictions only (private, kept separate), and the run says when a link stayed behind.
- A read outside the family allowed once (the next search, within a day) or always for that pair, or taken back; an
  ask dismissed (No).
- Tidying up (rule 6): a copy, or a memory Setup does not know, retired into Setup's archive folder after a backup,
  only on the person's click and never deleted. (Set up adds the folder to Setup's list; Move is the Move tab.)
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import time
import zipfile

from . import families
from .system import SetupError, plain, read_json, setup_lock, write_json

ARCHIVE = 'Retired memories'
RETIRE_BACKUPS = 'backups/retired'
BUSY_MS = 10 * 60 * 1000
# 7.8.0: what a move says on the project's line of the run's results
CARRIED = 'restrictions_carried_from'      # in a project's entry in Setup's state: the old folder they were brought from
LINKS_STAY = ('{name} was linked by hand at its old folder. Links do not move with a project: link it again on its page '
              'in the control panel if you still want it.')
PRIVATE_KEPT = '{name} is private here too, as it was at its old folder.'
SEPARATE_KEPT = '{name} is kept separate from its family here too, as it was at its old folder.'
NOT_KEPT = ('{name} was {what} at its old folder, but Setup could not set that here: {why} Run Install / update again, '
            'or set it yourself ({where} in Setup).')


def _change(loc, change):
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        try:
            result = change(state)
        except ValueError as error:
            raise SetupError('FAMILY_CHOICE_REFUSED', str(error), 'Choose projects from the list.') from error
        write_json(loc.state_file, state)
        return result


def set_separate(loc, project, separate):
    return {'changed': _change(loc, lambda state: families.set_separate(state, project, separate))}


def link(loc, child, parent):
    """7.8.0: link `child` under `parent` by hand (the control panel's Family card). Refusals come back as
    FAMILY_CHOICE_REFUSED with the plain reason. Returns what families.link says ('changed', 'separate_cleared',
    'removed') with the two folders ('child', 'parent')."""
    return dict(_change(loc, lambda state: families.link(state, child, parent)), child=str(child), parent=str(parent))


def unlink(loc, project, other=None, *, token=None):
    """7.8.0: undo the link made by hand between `project` and another project: every link stored between the two,
    either way round, counting or on hold (families.unlink). The other project is given by its folder, or the link by
    its token (families.link_token), which is how a link to a project the control panel does not list is undone; a
    token must name a link `project` is part of. Nothing to undo is not an error: the answer says nothing changed.
    Returns {'changed', 'removed': [{'child', 'parent', 'state'}], 'other': the other project's folder or None,
    'still_family'}: still_family is True when the two still read each other after it (a link that was on hold counts
    again, or folders join them), so no text ever says otherwise."""
    def change(state):
        partner = other
        if token is not None:
            found = families.link_by_token(state, token)
            if found is None:
                return {'changed': False, 'removed': [], 'other': None, 'still_family': False}
            ends = [families._key(folder) for folder in found]
            if families._key(project) not in ends:
                raise ValueError('That link is between two other projects, so it is not undone from this one.')
            partner = found[1 - ends.index(families._key(project))]
        if partner is None:
            raise ValueError('Choose the link to undo.')
        removed = families.unlink(state, project, partner)
        return {'changed': bool(removed), 'removed': removed, 'other': str(partner),
                'still_family': bool(removed) and families.decision(state, project, partner) == 'family'}
    return _change(loc, change)


def _carried(state, new, old, separate):
    """With Setup's lock held: keep `new` separate when its old folder was, and remember whose restrictions it was
    given. Returns (the switch was set now, the project has a parent for it to matter)."""
    entry = (state.get('projects') or {}).get(new)
    if not isinstance(entry, dict):
        raise ValueError('That folder is not a project set up here.')
    changed = families.set_separate(state, new, True) if separate else False
    entry[CARRIED] = families._key(old)
    return changed, families.tree(state)[new]['parent'] is not None


def carry_restrictions(loc, projects):
    """7.8.0: what a move brings to a project's new folder: restrictions only, never a link.

    For each project (folder) set up by this run whose own record of a finished Move in names an old folder that is
    still in Setup's list: when the old project was private the new one becomes private, and when the old one was
    kept separate the new one is kept separate. That record sits in the project folder, where a chat or a copy of
    the project can write one, so it is only ever let narrow what is shared. A link made by hand stays with the old
    folder: the person links again, and the project's line in the results says so. Done once for each old folder a
    project names (Setup's own state remembers it, in the project's entry), so what the person chooses later at the
    new place stands. Private and separate are set through their own functions, each under Setup's lock; one that
    could not be set is said on the project's line and tried again at the next run.
    Returns one row for each such project: {'project', 'from', 'private', 'separate', 'links', 'notes'} (private and
    separate: set by this call; links: the old folder has links made by hand; notes: plain lines for the results)."""
    from . import project_access
    from .claude_connection import moved_from
    from .project_links import project_name
    state = read_json(loc.state_file)        # Setup replaces this file whole: read without the lock, it is complete
    entries = state.get('projects') if isinstance(state.get('projects'), dict) else {}
    by_key = {families._key(key): key for key, entry in entries.items() if isinstance(key, str) and isinstance(entry, dict)}
    kept_separate = {families._key(key) for key in families.settings(state)[families.SEPARATE]}
    rows = []
    for project in projects:
        new = by_key.get(families._key(project))
        origin = moved_from(new) if new else None
        old = by_key.get(families._key(origin[0])) if origin else None
        if old is None or old == new or entries[new].get(CARRIED) == families._key(old):
            continue
        name = project_name(state, new)
        wanted = {'private': project_access.is_private(entries[old]), 'separate': families._key(old) in kept_separate}
        row = {'project': new, 'from': old, 'private': False, 'separate': False,
               'links': families.has_links(state, old), 'notes': []}
        try:
            if wanted['private']:
                row['private'] = project_access.set_private(loc, new, True)['changed']
                wanted['private'] = False
                if row['private']:
                    row['notes'].append(PRIVATE_KEPT.format(name=name))
            row['separate'], has_parent = _change(loc, lambda now: _carried(now, new, old, wanted['separate']))
            wanted['separate'] = False
            if row['separate'] and has_parent:
                row['notes'].append(SEPARATE_KEPT.format(name=name))
        except SetupError as error:
            missing = [kind for kind in ('private', 'separate') if wanted[kind]]
            if missing:
                why = str(error).strip()
                row['notes'].append(NOT_KEPT.format(
                    name=name, why=why if why.endswith(('.', '!', '?')) else why + '.',
                    what=' and '.join({'private': 'private', 'separate': 'kept separate from its family'}[k] for k in missing),
                    where=' and '.join({'private': 'Private projects…', 'separate': 'Families…'}[k] for k in missing)))
        if row['links']:
            row['notes'].append(LINKS_STAY.format(name=name))
        rows.append(row)
    return rows


def note_results(results, carried):
    """Put what carry_restrictions has to say on each project's line of the run's results ('family_note', which the
    results page shows after the line's own note). Returns True when a line was added."""
    notes = {families._key(row['project']): ' '.join(row['notes']) for row in carried if row['notes']}
    added = False
    for result in results or []:
        folder = result.get('project') if isinstance(result, dict) else None
        note = notes.get(families._key(folder)) if isinstance(folder, str) and folder else None
        if note:
            result['family_note'] = note
            added = True
    return added


def allow(loc, reader, target, mode):
    """Allow `reader`'s chats to read `target`: once or always. The ask it answers is dismissed."""
    pair = _change(loc, lambda state: families.allow(state, reader, target, mode))
    families.forget_ask(loc.data, reader, target)
    return {'pair': pair, 'mode': mode}


def revoke(loc, reader, target):
    return {'changed': _change(loc, lambda state: families.revoke(state, reader, target))}


def dismiss(loc, reader, target):
    """No: the ask is dismissed; nothing is allowed. A later ask shows again."""
    return {'changed': families.forget_ask(loc.data, reader, target)}


def overview(loc, *, scan=True):
    """What Setup's Families window and the control panel show (folder names and small files only)."""
    from .memory_v67_location import file_location
    state = read_json(loc.state_file)
    locate = (lambda memory: file_location(memory)[0]) if scan else None
    return families.overview(state, loc.data, locate=locate, scanned=None if scan else [])


def _found(loc, folder):
    """The other memory the person chose, if it really is one the scan finds (never a project set up here)."""
    state = read_json(loc.state_file)
    from .memory_v67_location import file_location
    wanted = os.path.normcase(os.path.abspath(str(folder)))
    for row in families.scan(state, locate=lambda memory: file_location(memory)[0]):
        if os.path.normcase(os.path.abspath(row['path'])) == wanted:
            return row
    raise SetupError('NOT_AN_OTHER_MEMORY', 'That folder is not one of the other memories inside your projects.',
                     'Refresh the list and choose again.')


def retire(loc, folder, *, now=None):
    """Retire a copy or a memory Setup does not know: back up its project_memory folder (a zip in Setup's backups),
    then move it into Setup's archive folder, Retired memories/<name> <date>/. Nothing is deleted; the project folder
    itself and everything else in it stay. Refused while it looks in use (written in the last ten minutes)."""
    row = _found(loc, folder)
    now_ms = int((time.time() if now is None else now) * 1000)
    if type(row.get('last_used_ms')) is int and now_ms - row['last_used_ms'] < BUSY_MS:
        raise SetupError('MEMORY_IN_USE', 'This memory was written in the last ten minutes, so it may be in use.',
                         'Close any app using that folder, then try again.')
    memory = plain(Path(row['path']) / 'project_memory')
    if not memory.is_dir() or memory.is_symlink():
        raise SetupError('NOT_AN_OTHER_MEMORY', 'That memory folder is not there any more.', 'Refresh the list.')
    stamp = time.strftime('%Y-%m-%d %H.%M', time.localtime(now_ms / 1000))
    name = Path(row['path']).name or 'memory'
    backups = plain(Path(loc.data) / RETIRE_BACKUPS)
    backups.mkdir(parents=True, exist_ok=True)
    backup = backups / f'{name} {stamp}.zip'
    with zipfile.ZipFile(backup, 'x', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(memory.rglob('*')):
            if path.is_file() and not path.is_symlink():
                archive.write(path, Path('project_memory') / path.relative_to(memory))
    target = plain(Path(loc.data) / ARCHIVE / f'{name} {stamp}')
    if target.exists():
        raise SetupError('ARCHIVE_EXISTS', 'An archive folder of that name is already there.', 'Try again in a minute.')
    target.mkdir(parents=True)
    (target / 'FROM.txt').write_text(f'Retired by Project Memory Setup from:\n{row["path"]}\nBackup: {backup}\n', encoding='utf-8')
    shutil.move(str(memory), str(target / 'project_memory'))
    return {'retired': row['path'], 'archive': str(target), 'backup': str(backup), 'kind': row['kind']}
