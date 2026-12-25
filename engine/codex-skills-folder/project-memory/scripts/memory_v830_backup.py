# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: a daily copy of a project's memory, in a folder the person chose.

One file for each project and day (.pmbackup): both stores, the project's settings, the record of its conversion and, when
the project keeps them, its chats. Each store is a coherent, checked snapshot; the memory itself is only read. The file is
built like a move file (memory_v67_move): every part with its SHA-256 under one seal, written under a hidden name, read back
as a whole and only then given its name. What can be made again from the memory (the checkpoint search index) stays out.

The last 7 days and the last 4 weeks are kept for each project; an older file is removed only when its own description says
that it is a backup of this very project. Bringing one back is Move in with that file: the memory that is there now goes
aside, renamed, and nothing is deleted.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time
import uuid
import zipfile
import zlib

DAYS, WEEKS = 7, 4
FOLDER = 'Project Memory Backups'
_NAME = re.compile(r'^(?P<title>.+) (?P<day>\d{4}-\d{2}-\d{2}) \[(?P<id>[0-9a-f]{8})\]\.pmbackup$')
_MOVE = []


def move():
    """memory_v67_move of this folder: the format, the checks and the snapshots are its own."""
    if not _MOVE:
        path = Path(__file__).resolve().parent / 'memory_v67_move.py'
        spec = importlib.util.spec_from_file_location('pm830_backup_move', path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _MOVE.append(module)
    return _MOVE[0]


def safe_name(name):
    """A project's name as part of a file name on every system."""
    text = re.sub(r'[\\/:*?"<>|\[\]\x00-\x1f]+', ' ', str(name or 'Project')).strip(' .')
    return re.sub(r'\s+', ' ', text)[:80].strip(' .') or 'Project'


def file_name(name, project_id, day):
    return f'{safe_name(name)} {day} [{str(project_id)[:8].lower()}].pmbackup'


def backup_folder(chosen):
    """The folder the files go into: "Project Memory Backups" inside the chosen one, or the chosen one when it is that."""
    chosen = Path(chosen)
    return chosen if chosen.name == FOLDER else chosen / FOLDER


def write(project, chosen, *, clock=time.time, name=None):
    """Make today's backup of one project. Returns {'ok', 'state': 'made', 'file', 'bytes', ...} or raises MoveError.
    A memory that is not at home here (a copy, moved out, an older format) is not backed up: 'state' says which."""
    M = move()
    M.require_direct_io()
    project = M.plain(project)
    memory = project / 'project_memory'
    found = M.inspect_project(project)
    if found.get('state') != 'here':
        return {'ok': True, 'state': 'skipped', 'why': found.get('state'), 'project': str(project), 'name': found.get('name')}
    chosen = Path(chosen).expanduser()
    if not chosen.is_dir():
        raise M.MoveError('NO_FOLDER', 'The backup folder is not there.', 'Connect the disk, or choose another folder.')
    target = backup_folder(chosen)
    inside = Path(os.path.realpath(target))
    if inside == Path(os.path.realpath(memory)) or Path(os.path.realpath(memory)) in inside.parents:
        raise M.MoveError('BAD_FOLDER', 'This folder is inside a project\'s own memory.', 'Choose another folder for the backups.')
    try:
        target.mkdir(exist_ok=True)
    except OSError as error:
        raise _no_access(M, error) from error
    title = name or found.get('name') or project.name
    at = M.now_ms(clock)
    day = time.strftime('%Y-%m-%d', time.localtime(at / 1000))
    staging = memory / 'runtime' / ('.move-out-' + uuid.uuid4().hex)          # the prefix remove_tree knows
    destination = target / file_name(title, found['project_id'], day)
    partial = target / ('.' + destination.name + '.partial-' + uuid.uuid4().hex[:8])
    with M.storage_context(project):
        return _write(M, project, memory, target, destination, partial, staging, title, at, day)


def _write(M, project, memory, target, destination, partial, staging, title, at, day):
    M.private_dir(staging)
    try:
        images, pair, numbers = _snapshots(M, memory, staging)
        durable_meta = pair['durable']
        chats = M.chat_copy_numbers(M.chat_copy_file(memory), durable_meta['pm_project_id'], check=False)
        if chats and chats['exchanges']:
            images[M.CHAT_MEMBER] = staging / 'chat-copy.sqlite'
            M.chat_copy_image(M.chat_copy_file(memory), images[M.CHAT_MEMBER])
            chats = M.chat_copy_numbers(images[M.CHAT_MEMBER], durable_meta['pm_project_id'])
            if chats is None:
                raise _incomplete(M, "the copy of its chats did not read back as it was copied")
        else:
            chats = None
        raw = {'memory/runtime/migration-v8.json': (memory / 'runtime' / 'migration-v8.json').read_bytes(),
               'memory/config.yaml': (memory / 'config.yaml').read_bytes() if (memory / 'config.yaml').is_file() else b''}
        manifest = _describe(M, project, memory, title, at, durable_meta, images, raw, numbers, chats)
        try:
            _pack(M, partial, manifest, images, raw, at)
        except OSError as error:
            raise _no_access(M, error) from error
        summary = M.inspect_file(partial)                 # the file as written, read back and checked
        if summary['seal_sha256'] != manifest['seal_sha256'] or summary.get('kind') != 'backup':
            raise _incomplete(M, 'the file did not read back as it was written')
        os.replace(partial, destination)                  # a second backup on the same day takes the first one's place
        M.sync_dir(target)
        return {'ok': True, 'state': 'made', 'project': str(project), 'name': title, 'project_id': durable_meta['pm_project_id'],
                'file': str(destination), 'folder': str(target), 'bytes': destination.stat().st_size, 'at_ms': at, 'day': day,
                'counts': numbers, 'chat_copy': chats, 'removed': rotate(target, durable_meta['pm_project_id'])}
    finally:
        with contextlib.suppress(OSError):
            partial.unlink()
        M.remove_tree(staging)


def _image(M, source, destination):
    """A standalone copy of one store, made by SQLite's own backup in one read: whole, and no chat waits for it."""
    M.private_write(destination, b'')
    with contextlib.closing(M.connect(source)) as conn, \
            contextlib.closing(sqlite3.connect(str(destination), isolation_level=None)) as image:
        conn.backup(image)
        image.execute('PRAGMA journal_mode=DELETE')       # one file, without the live store's sidecar files


def _snapshots(M, memory, staging):
    """Coherent copies of both stores. A chat may save in between, so the durable store is copied last: it may then hold
    a save the other copy has not heard of, the normal state after an interruption. The other way round, that copy would
    point at a save that does not exist."""
    durable, continuity = M.stores(memory)
    images = {'memory/memory.sqlite': staging / 'memory.sqlite',
              'memory/runtime/continuity.sqlite': staging / 'continuity.sqlite'}
    _image(M, continuity, images['memory/runtime/continuity.sqlite'])
    _image(M, durable, images['memory/memory.sqlite'])
    pair, numbers = {}, {}
    for member, path in images.items():
        plane = M.MEMBERS[member][0]
        values, found = M.check_store(path, plane)
        pair[plane] = values
        numbers.update(found)
    if any(pair['durable'].get(key) != pair['continuity'].get(key) for key in ('pm_project_id', 'pm_store_epoch')):
        raise _incomplete(M, 'the two parts of the memory do not belong together')
    return images, pair, numbers


def _describe(M, project, memory, title, at, durable_meta, images, raw, numbers, chats):
    members = {member: {'sha256': M.file_sha(path), 'bytes': path.stat().st_size} for member, path in images.items()}
    members.update({member: {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)} for member, data in raw.items()})
    place = M.location_module()
    body = {'format': M.BACKUP_FORMAT, 'format_version': M.CHATS_FORMAT_VERSION if chats else M.FORMAT_VERSION,
            'engine_version': M.VERSION, 'created_at_ms': at,
            'project': {'name': title, 'project_id': durable_meta['pm_project_id'], 'store_epoch': durable_meta['pm_store_epoch'],
                        'migration_v8_id': durable_meta.get('pm_migration_v8_id')},
            'from': {'system': place.system_name(), 'project_root': str(project), 'store_path': durable_meta.get('pm_store_path'),
                     'computer': place.computer_id()},
            'members': members, 'counts': numbers, 'search': {'model': M.search_model(memory)}}
    if chats:
        body['chat_copy'] = chats
    return dict(body, seal_sha256=M.digest(body))


def _pack(M, partial, manifest, images, raw, at):
    title = manifest['project']['name']
    when = time.strftime('%d %b %Y at %H:%M', time.localtime(at / 1000))
    readme = ('Project Memory backup\n\nThis file holds the memory of the project "' + title + '" as it was on ' + when + '.\n\n'
              'To bring it back, open Project Memory Setup, choose the Move tab, then Choose file under Move a project in, and '
              "choose this file and the project's folder. The memory that is in the folder then is put aside, renamed; nothing is "
              'deleted.\n\nIt holds the project\'s saved notes and decisions' +
              (', and its chats, word for word' if manifest.get('chat_copy') else '') + ', without a password: keep it private. '
              'Do not unpack or change it: Setup checks that it is complete and unchanged before it uses it.\n').encode('utf-8')
    stamp = max(time.localtime(at / 1000)[:6], (1980, 1, 1, 0, 0, 0))
    with zipfile.ZipFile(partial, 'x', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        def add(name, *, data=None, source=None):
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100600 << 16
            if source is None:
                archive.writestr(info, data)
                return
            with source.open('rb') as handle, archive.open(info, 'w', force_zip64=True) as out:
                shutil.copyfileobj(handle, out, 1024 * 1024)
        add(M.BACKUP_MANIFEST, data=(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8'))
        add(M.README, data=readme)
        for member, path in images.items():
            add(member, source=path)
        for member, data in raw.items():
            add(member, data=data)
    with open(partial, 'rb') as handle:
        os.fsync(handle.fileno())
    if os.name != 'nt':
        with contextlib.suppress(OSError):                # a disk without file permissions (FAT, some network disks)
            os.chmod(partial, 0o600)


def _incomplete(M, reason):
    return M.MoveError('BACKUP_INCOMPLETE', f'The backup was not kept: {reason}.', 'The memory itself was only read. '
                       'It is tried again; if it happens again, open Diagnostics and keep the report.')


def _no_access(M, error):
    if getattr(error, 'errno', None) == 28:
        return M.MoveError('BACKUP_NO_ROOM', 'The backup folder has no room left.', 'Make room there, or choose another folder.')
    return M.MoveError('BACKUP_NO_ACCESS', 'The backup folder cannot be written to (' + type(error).__name__ + ').',
                       'Choose another folder, or allow Project Memory to use this one.')


def described(path):
    """A backup's own description without checking its parts, or None: which project it is of, and when."""
    M = move()
    try:
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo(M.BACKUP_MANIFEST)
            if info.file_size > M.MAX_MANIFEST:
                return None
            value = M.strict_json(archive.read(info))
    except (OSError, KeyError, ValueError, UnicodeError, EOFError, zlib.error, zipfile.BadZipFile):
        return None
    good = isinstance(value, dict) and value.get('format') == M.BACKUP_FORMAT and isinstance(value.get('project'), dict)
    return value if good else None


def of_project(folder, project_id):
    """This project's backups in the folder, newest first: [(day, path)]. The name is only the first look."""
    short, found = str(project_id)[:8].lower(), []
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    for name in names:
        match = _NAME.match(name)
        path = Path(folder) / name
        if match and match.group('id') == short and path.is_file() and not path.is_symlink():
            found.append((match.group('day'), path))
    return sorted(found, key=lambda item: (item[0], item[1].name), reverse=True)


def keep(days):
    """Which days stay, of a list with the newest first: the last 7, and the newest of each of the 4 weeks before them."""
    days = sorted(set(days), reverse=True)
    stay = days[:DAYS]
    weeks = []
    for day in days[DAYS:]:
        try:
            week = time.strftime('%G-%V', time.strptime(day, '%Y-%m-%d'))
        except ValueError:
            stay.append(day)                              # not a date: never removed
            continue
        if week not in weeks and len(weeks) < WEEKS:
            weeks.append(week)
            stay.append(day)
    return set(stay)


def rotate(folder, project_id):
    """Remove what is older than the days and weeks kept. Only a file that says it is a backup of this project goes."""
    files = of_project(folder, project_id)
    stay, removed = keep([day for day, _ in files]), 0
    for day, path in files:
        if day in stay:
            continue
        own = described(path)
        if own is None or own['project'].get('project_id') != project_id:
            continue
        with contextlib.suppress(OSError):
            path.unlink()
            removed += 1
    return removed


def main(argv=None):
    """One JSON line: a backup of one project (write), or what a folder holds for it (list)."""
    import argparse
    parser = argparse.ArgumentParser(description='Project Memory: back up one project.')
    parser.add_argument('command', choices=('write', 'list'))
    parser.add_argument('--project', required=True)
    parser.add_argument('--folder', required=True)
    args = parser.parse_args(argv)
    M = move()
    try:
        if args.command == 'write':
            with contextlib.suppress(AttributeError, OSError):
                os.nice(10)                               # behind everything the person does
            value = write(args.project, args.folder)
        else:
            found = M.inspect_project(M.plain(args.project))
            value = {'ok': True, 'backups': [{'day': day, 'file': str(path), 'bytes': path.stat().st_size} for day, path in
                                             of_project(backup_folder(args.folder), found.get('project_id') or '')]}
    except M.MoveError as error:
        value = error.public()
    except Exception as error:  # noqa: BLE001 - one line of plain words, whatever went wrong
        value = {'ok': False, 'code': 'BACKUP_FAILED', 'message': f'The backup did not finish ({type(error).__name__}).',
                 'remedy': 'The memory itself was only read. It is tried again.'}
    print(json.dumps(value))
    return 0 if value.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
