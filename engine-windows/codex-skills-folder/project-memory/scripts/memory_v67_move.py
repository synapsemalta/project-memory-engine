# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.5: move a project's memory to another computer: Move out, Move in, Cancel.

Project Memory Setup runs these, never an agent: with the project's apps closed (the caller is
quiesced, as for an update) and MEMORY_DIRECT_IO=1.

Move out (old computer): both stores are marked moved-out in one reservation of each (the engine
then refuses every write: memory_v67_location), the open mutation contexts are revoked, and a
standalone copy of each store goes into one move file (.pmmove, a zip): the two stores, the
migration record, the project's settings, a README and MOVE-MANIFEST.json. The manifest lists every
member's SHA-256 and size, and its own seal (SHA-256 of the manifest without the seal) is checked
before anything is used. A seal proves the file is complete and unchanged; it is not a signature.
Make the file again writes it again from the frozen stores. Undo the move removes the marks here, after Setup
has warned that a memory already moved in elsewhere would then save in two places.

Move in (new computer): the file is checked, the stores are unpacked into a private staging folder
beside project_memory, checked again (SQLite integrity, project, epoch pair, migration record) and
given their new identity: this folder, this computer and a new epoch. As a restore does, every
mutation context is revoked, task runs need their request captured again, request bindings are kept
as history only, task leases are fenced and unfinished jobs of the old epoch are cancelled. Main
worktree registrations follow the project to its new folder (Mac and Windows paths alike). Only then
is the staging folder renamed to project_memory; a project_memory already there (a copy) is first
renamed aside, never deleted. Use this copy here does the same from the copy in the folder.

8.0.0: the project's own copy of its chats (runtime/chat-copy.sqlite, memory_v80_chat_copy) goes along in the same
file unless the person unticks it in Setup. A file without it is written exactly as before (format version 1), so an
earlier Setup still reads it; a file with it says format version 2 and names its numbers (chats, exchanges, dates,
never text) in the manifest. Whether chats are kept is the person's own switch on each computer and never travels:
the other computer asks its own question once. Use this copy here takes a chat copy in the folder along too.

Nothing here opens a network connection, and no memory content leaves the computer except in the
move file the person asked for.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import uuid
import zipfile
import zlib

VERSION = '8.3.1'
FORMAT = 'project-memory-move'
FORMAT_VERSION = 1
SUFFIX = '.pmmove'
BACKUP_SUFFIX = '.pmbackup'
MANIFEST = 'MOVE-MANIFEST.json'
README = 'README.txt'
MEMBERS = {'memory/memory.sqlite': ('durable', 4 * 1024 ** 3),
           'memory/runtime/continuity.sqlite': ('continuity', 4 * 1024 ** 3),
           'memory/runtime/migration-v8.json': ('migration', 64 * 1024 ** 2),
           'memory/config.yaml': ('config', 1024 ** 2)}
TARGETS = {'memory/memory.sqlite': ('memory.sqlite',),
           'memory/runtime/continuity.sqlite': ('runtime', 'continuity.sqlite'),
           'memory/runtime/migration-v8.json': ('runtime', 'migration-v8.json'),
           'memory/config.yaml': ('config.yaml',)}
CHATS_FORMAT_VERSION = 2          # 8.0.0: a move file that also carries the project's own copy of its chats
BACKUP_FORMAT = 'project-memory-backup'       # 8.3.0: a daily backup (memory_v830_backup) has the same parts under its own name
BACKUP_MANIFEST = 'BACKUP-MANIFEST.json'
CHAT_MEMBER = 'memory/runtime/chat-copy.sqlite'
OPTIONAL = {CHAT_MEMBER: ('chat_copy', 6 * 1024 ** 3)}
OPTIONAL_TARGETS = {CHAT_MEMBER: ('runtime', 'chat-copy.sqlite')}
MAX_MANIFEST = 1024 ** 2
MAX_README = 64 * 1024
OUT_JOURNAL = ('runtime', 'move-out.json')
IN_JOURNAL = ('runtime', 'move-in.json')
STAGING_PREFIX = '.project_memory-moving-in-'
UNFINISHED_JOBS = ('queued', 'running', 'retry_wait', 'blocked')
HISTORY_LIMIT = 20
HERE = Path(__file__).resolve().parent


class MoveError(ValueError):
    """A refusal Setup shows as it is: what happened (message) and what to do (remedy)."""

    def __init__(self, code, message, remedy='', **details):
        super().__init__(message)
        self.code, self.remedy, self.details = code, remedy, details

    def public(self):
        return {'ok': False, 'code': self.code, 'message': str(self), 'remedy': self.remedy,
                **({'details': self.details} if self.details else {})}


# ---- small helpers -------------------------------------------------------------------------------

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else canonical(value).encode('utf-8')).hexdigest()


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate key')
            result[key] = value
        return result
    return json.loads(raw.decode('utf-8') if isinstance(raw, bytes) else raw, object_pairs_hook=pairs,
                      parse_constant=lambda name: (_ for _ in ()).throw(ValueError(name)))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MODULES = {}


def _module(key, filename):
    if key not in _MODULES:
        _MODULES[key] = _load('pm67_move_' + key, filename)
    return _MODULES[key]


def location_module():
    return _module('location', 'memory_v67_location.py')


def legacy():
    return _module('legacy', 'memory_db.py')


def windows_fs():
    return _module('fs', 'memory_v62_fs.py') if os.name == 'nt' else None


def plain(path):
    """Absolute, with no link or junction anywhere on the way (as the updater requires)."""
    path = Path(os.path.abspath(str(path)))
    for node in (path, *path.parents):
        if node.is_symlink() or (hasattr(node, 'is_junction') and node.is_junction()):
            raise MoveError('LINKED_FOLDER', 'Project Memory does not move a memory through a linked folder (' +
                            node.name + ').', 'Choose the real folder instead of a link or shortcut to it.')
    return path


def now_ms(clock=time.time):
    return int(clock() * 1000)


def stores(memory):
    return memory / 'memory.sqlite', memory / 'runtime' / 'continuity.sqlite'


def require_direct_io():
    if os.environ.get('MEMORY_DIRECT_IO') != '1':
        raise MoveError('DIRECT_IO_REQUIRED', 'MEMORY_DIRECT_IO=1 is required to move a memory.',
                        'Run the move from Project Memory Setup.')


def admit(paths):
    """Live stores only on local storage (the engine's own admission)."""
    storage = _module('storage', 'memory_v65_storage.py')
    fs = windows_fs()
    try:
        storage.assert_local_storage([Path(p) for p in paths], windows_validator=fs.validate_prefix if fs else None)
    except OSError as error:
        raise MoveError(getattr(error, 'code', 'STORAGE_LOCATION_UNVERIFIED'),
                        'This folder is not on this computer\'s own storage (' + str(error)[:160] + ').',
                        'Project Memory keeps a memory on the computer itself: choose a folder on this computer, '
                        'not on a network or cloud drive that is only mounted here.') from error


@contextlib.contextmanager
def storage_context(root, seconds=600):
    """The engine's Windows storage context (deadlines and fault routing); nothing elsewhere."""
    if os.name != 'nt':
        yield
        return
    deadline = time.monotonic() + seconds
    operation = getattr(legacy(), '_windows_operation', None)
    if operation is None:
        yield
        return
    with operation(str(root), lambda: max(0.001, deadline - time.monotonic()), lambda *args, **kwargs: None):
        yield


def private_dir(path):
    fs = windows_fs()
    if fs is not None:
        fs.private_directory(path)
    else:
        path.mkdir(mode=0o700, parents=False, exist_ok=False)
    return path


def private_write(path, raw, *, exclusive=True):
    fs = windows_fs()
    if fs is not None:
        fs.write_bytes(path, raw, exclusive=exclusive)
        return
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())


def sync_dir(path):
    if os.name == 'nt':
        fs = windows_fs()
        if fs is not None and hasattr(fs, 'sync_directory'):
            try:
                fs.sync_directory(path)
            except OSError:
                pass
        return
    fd = os.open(str(path), os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def flush_file(path, *, windows=None):
    """Push a finished file's bytes to the disk before it is checked and published.

    Windows (7.3.0 Windows build, W34): Windows flushes a file only through a handle that may write to it, so
    os.fsync through a read-only handle fails there with [Errno 9] Bad file descriptor (Move out stopped at its last
    step, a hosted test run). There the file is opened for update ('r+b': nothing is truncated, moved or written), as
    memory_db does for its staged copy; other systems open it read-only, as before."""
    windows = os.name == 'nt' if windows is None else windows
    with open(path, 'r+b' if windows else 'rb') as handle:
        os.fsync(handle.fileno())


def rename(source, target):
    """A folder or file rename, retried briefly (Windows scanners hold new files for a moment)."""
    delays = (0.05, 0.1, 0.2, 0.4, 0.8, 1.6)
    for attempt in range(len(delays) + 1):
        try:
            os.rename(source, target)
            return
        except PermissionError:
            if os.name != 'nt' or attempt == len(delays):
                raise
            time.sleep(delays[attempt])


def remove_tree(path):
    """Remove a staging folder this module made (never anything else)."""
    if path.name.startswith((STAGING_PREFIX, '.move-out-')) and path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)


def read_json_file(path, limit=64 * 1024 ** 2):
    if not path.is_file() or path.stat().st_size > limit:
        return None
    try:
        value = strict_json(path.read_bytes())
    except (ValueError, UnicodeError):
        return None
    return value if isinstance(value, dict) else None


def write_json_file(path, value):
    raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')
    fs = windows_fs()
    if fs is not None:
        fs.write_bytes(path, raw)
        return
    fd, staged = tempfile.mkstemp(prefix='.' + path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staged, path)
        sync_dir(path.parent)
    finally:
        if os.path.exists(staged):
            os.unlink(staged)


def project_name(memory, fallback):
    config = memory / 'config.yaml'
    try:
        for line in config.read_text(encoding='utf-8').splitlines()[:40]:
            match = re.match(r'^project_name:\s*(.+?)\s*$', line)
            if match:
                value = match.group(1)
                try:
                    value = json.loads(value) if value.startswith('"') else value.strip("'")
                except ValueError:
                    pass
                if isinstance(value, str) and value.strip():
                    return value.strip()[:160]
    except (OSError, UnicodeError):
        pass
    return fallback


def search_model(memory):
    try:
        text = (memory / 'config.yaml').read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return None
    match = re.search(r'^embeddings:\s*\n(?:[ \t]+.*\n)*?[ \t]+model:\s*"?([^"\n]+)"?', text, re.M)
    return match.group(1).strip() if match else None


# ---- SQLite ------------------------------------------------------------------------------------------

def connect(path, *, write=False, timeout=15):
    uri = Path(path).as_uri() + ('?mode=rw' if write else '?mode=ro')
    conn = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=' + str(int(timeout * 1000)))
    if write:
        # The engine's write guards (triggers) ask these. This module is Setup's administrative
        # path, like a migration or a restore: authorized by the person's Move choice in Setup.
        conn.create_function('pm_write_authorized', 0, lambda: 1)
        conn.create_function('pm_writer_api_version', 0, lambda: 2)
        conn.create_function('pm_maintenance_authorized', 0, lambda: 1)
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA synchronous=FULL')
    return conn


def meta(conn, plane):
    table = 'meta' if plane == 'durable' else 'continuity_meta'
    return {row[0]: row[1] for row in conn.execute('SELECT key,value FROM ' + table)}


def set_meta(conn, plane, key, value):
    table = 'meta' if plane == 'durable' else 'continuity_meta'
    if value is None:
        conn.execute('DELETE FROM ' + table + ' WHERE key=?', (key,))
    else:
        conn.execute('INSERT INTO ' + table + '(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     (key, value if isinstance(value, str) else canonical(value)))


def history(values, event):
    try:
        events = json.loads(values.get('pm_move_history') or '[]')
    except ValueError:
        events = []
    events = [e for e in events if isinstance(e, dict)] if isinstance(events, list) else []
    return (events + [event])[-HISTORY_LIMIT:]


def table_exists(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def counts(conn):
    result = {}
    if table_exists(conn, 'pm_records'):
        result['records'] = conn.execute('SELECT COUNT(*) FROM pm_records WHERE deleted_at_ms IS NULL').fetchone()[0]
        result['decisions'] = conn.execute("SELECT COUNT(*) FROM pm_records WHERE kind='decision' AND deleted_at_ms IS NULL").fetchone()[0]
    if table_exists(conn, 'pm_vectors'):
        result['vectors'] = conn.execute('SELECT COUNT(*) FROM pm_vectors').fetchone()[0]
    return result


def check_store(path, plane):
    """A standalone store image: SQLite integrity, the 8/3 schema and its identity."""
    try:
        with contextlib.closing(connect(path)) as conn:
            if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise MoveError('MOVE_FILE_DAMAGED', 'A memory store in this move is damaged (its integrity check failed).',
                                'On the computer it came from, use Make the file again (Move tab), copy the new file over and try again.')
            values = meta(conn, plane)
            numbers = counts(conn) if plane == 'durable' else {}
    except sqlite3.DatabaseError as error:
        raise MoveError('MOVE_FILE_DAMAGED', 'A memory store in this move could not be read (' + str(error)[:120] + ').',
                        'On the computer it came from, use Make the file again (Move tab), copy the new file over and try again.') from error
    expected = '8' if plane == 'durable' else '3'
    if values.get('schema_version') != expected:
        newer = values.get('schema_version', '0').isdigit() and int(values.get('schema_version', '0')) > int(expected)
        raise MoveError('MOVE_FILE_VERSION', 'This memory was made by ' + ('a newer' if newer else 'another') +
                        ' version of Project Memory than this computer has.',
                        'Update Project Memory Setup on this computer to the version on the other computer, then '
                        'move in again.' if newer else 'Update both computers to the same Project Memory version.')
    return values, numbers


# ---- the project's own copy of its chats (8.0.0) ---------------------------------------------------

def chat_copy_module():
    return _module('chat_copy', 'memory_v80_chat_copy.py')


def chat_copy_file(memory):
    return memory / 'runtime' / 'chat-copy.sqlite'


def chat_copy_numbers(path, project_id, *, check=True):
    """A chat copy, or a standalone image of one, as numbers (chats, exchanges, the first and the last date):
    never text. None when there is none, or when it cannot be used for this project (another project's, another
    format, damaged). check=False skips SQLite's own integrity check (Setup's project list reads many)."""
    path = Path(path)
    if not project_id or not path.is_file() or path.is_symlink():
        return None
    try:
        with contextlib.closing(connect(path)) as conn:
            if check and conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                return None
            values = {row[0]: row[1] for row in conn.execute('SELECT key,value FROM meta')}
            if values.get('format') != str(chat_copy_module().FORMAT) or values.get('project_id') != str(project_id):
                return None
            row = conn.execute('SELECT COUNT(*),MIN(at_ms),MAX(at_ms) FROM exchanges').fetchone()
            return {'chats': conn.execute('SELECT COUNT(*) FROM chats').fetchone()[0], 'exchanges': row[0],
                    'from_ms': row[1], 'to_ms': row[2]}
    except sqlite3.Error:
        return None


def chat_copy_image(source, destination):
    """A standalone image of a chat copy, made by SQLite's own backup: whole, whatever a chat was writing."""
    private_write(destination, b'')
    with contextlib.closing(connect(source)) as conn, \
            contextlib.closing(sqlite3.connect(str(destination), isolation_level=None)) as image:
        conn.backup(image)


def settle_chat_copy(memory, target, project_id):
    """Move in, once the stores are in the staging folder. A chat copy that came in the move file is checked: it
    must be whole and this project's. Without one, a chat copy of the same project already in this folder is taken
    along (Use this copy here; a move in over an earlier memory of this project), so no kept chat stays behind in
    the folder that goes aside. Returns what the new memory holds, as numbers, or None."""
    arrived = chat_copy_file(target)
    if arrived.is_file():
        numbers, source = chat_copy_numbers(arrived, project_id), 'move_file'
        if numbers is None:
            raise damaged('its chats cannot be read or belong to another project')
    else:
        here = chat_copy_file(memory)
        numbers, source = chat_copy_numbers(here, project_id, check=False), 'this_folder'
        if not numbers or not numbers['exchanges']:
            return None
        chat_copy_image(here, arrived)
        numbers = chat_copy_numbers(arrived, project_id)
        if numbers is None:
            for suffix in ('', '-wal', '-shm'):
                with contextlib.suppress(OSError):
                    Path(str(arrived) + suffix).unlink()
            return None
    chat_copy_module()._ignore_file(str(arrived.parent))
    return dict(numbers, source=source)


# ---- where a project's memory is -------------------------------------------------------------------

def inspect_project(project):
    """What Setup needs to know about one project folder; reads only, never a write."""
    project = plain(project)
    memory = project / 'project_memory'
    durable, continuity = stores(memory)
    result = {'project': str(project), 'name': project_name(memory, project.name)}
    if not memory.exists():
        return dict(result, state='none')
    if not (durable.is_file() and continuity.is_file()):
        return dict(result, state='no_memory')
    try:
        with contextlib.closing(connect(durable)) as conn:
            values = meta(conn, 'durable')
            numbers = counts(conn)
    except sqlite3.DatabaseError as error:
        return dict(result, state='unreadable', error=str(error)[:120])
    if values.get('schema_version') != '8' or not values.get('pm_project_id'):
        return dict(result, state='older_format', schema=values.get('schema_version'))
    place = location_module().location(values, str(memory / 'memory.sqlite'))
    result.update(place, project_id=values['pm_project_id'], counts=numbers)
    kept = chat_copy_numbers(chat_copy_file(memory), values['pm_project_id'], check=False)
    if kept and kept['exchanges']:
        result['chat_copy'] = dict(kept, bytes=chat_copy_file(memory).stat().st_size)
    recorded = values.get('pm_store_path')
    if place['state'] in ('copied', 'other_computer') and isinstance(recorded, str):
        root = recorded_root(recorded)
        result['came_from'] = {'folder': root, 'system': guess_system(recorded)}
        if place['state'] == 'copied' and root and isinstance(pure(recorded), PureWindowsPath) == (os.name == 'nt'):
            # A path of this kind of computer: was the folder renamed or moved, or is the original still there?
            try:
                result['original_still_there'] = Path(root, 'project_memory', 'memory.sqlite').is_file()
            except (OSError, ValueError):
                result['original_still_there'] = None
    journal = read_json_file(memory.joinpath(*OUT_JOURNAL))
    if journal is not None and journal.get('state') not in ('complete', 'cancelled'):
        result['unfinished_move_out'] = journal.get('state')
    return result


def guess_system(recorded):
    if re.match(r'^(?:[A-Za-z]:[\\/]|\\\\)', recorded or ''):
        return 'Windows'
    return 'Mac' if (recorded or '').startswith(('/Users/', '/Volumes/')) else 'Linux'


def pure(recorded):
    return PureWindowsPath(recorded) if re.match(r'^(?:[A-Za-z]:[\\/]|\\\\)', recorded or '') else PurePosixPath(recorded)


def recorded_root(store_path):
    """The project folder a store recorded: .../<project>/project_memory/memory.sqlite."""
    path = pure(store_path)
    return str(path.parent.parent) if path.name == 'memory.sqlite' and path.parent.name == 'project_memory' else None


def translate(old_root, recorded, new_root):
    """A folder of the old project on this computer, or None when it was outside the project."""
    if not old_root or not isinstance(recorded, str):
        return None
    old, item = pure(old_root), pure(recorded)
    try:
        relative = item.relative_to(old)
    except ValueError:
        return None
    return str(Path(new_root).joinpath(*relative.parts))


def check_no_open_work(memory):
    """No restore, migration or update may be half done in a memory that moves."""
    runtime = memory / 'runtime'
    restore = read_json_file(runtime / 'restore-v8.json')
    if restore is not None and restore.get('stage') != 6:
        raise MoveError('OPEN_RESTORE', 'This memory has a restore that has not finished.',
                        'Finish it first (send the Diagnostics report if you need help), then move the project.')
    migration = read_json_file(runtime / 'migration-v8.json')
    if migration is None or migration.get('stage') != 6:
        raise MoveError('OPEN_MIGRATION', 'This memory has not finished its update to the current format.',
                        'Run Install / update for this project first, then move it.')
    for path in sorted(runtime.glob('upgrade-*.json')) + sorted(runtime.glob('rollback-*.json')):
        value = read_json_file(path)
        if path.name.endswith('-paths.json'):
            continue
        if value is not None and value.get('state') not in (None, 'complete'):
            raise MoveError('OPEN_UPDATE', 'An update of this project has not finished (' + path.name + ').',
                            'Run Install / update for this project first, then move it.')


# ---- Move out ----------------------------------------------------------------------------------------

def move_out(project, destination, *, again=False, overwrite=False, name=None, clock=time.time, chats=None):
    """Mark the memory moved out (read-only here) and write the move file; or write it again.

    chats (8.0.0): whether the project's own copy of its chats goes into the file. None: yes, or, when the file is
    made again, what was chosen when the project moved out."""
    require_direct_io()
    project = plain(project)
    memory = project / 'project_memory'
    durable, continuity = stores(memory)
    if not (durable.is_file() and continuity.is_file()):
        raise MoveError('NO_MEMORY', 'This project has no Project Memory to move.', 'Choose a project that uses Project Memory.')
    admit([durable, continuity])
    state = inspect_project(project)
    title = (name or state.get('name') or project.name)[:160]
    if state.get('state') == 'moved_out':
        if not again:
            raise MoveError('ALREADY_MOVED_OUT', 'This project was already moved out of this computer.',
                            'Use Make the file again if you need the file again, or Undo the move.')
    elif again:
        raise MoveError('NOT_MOVED_OUT', 'This project has not been moved out of this computer.',
                        'Use Move out to move it.')
    elif state.get('state') != 'here':
        raise MoveError('NOT_HERE', 'This memory is a copy that was never moved in on this computer, so it cannot be moved out from here.',
                        'Move it in here first (Move tab, Use this copy here), or move it out from the computer it came from.')
    destination = plain(destination)
    if destination.suffix.lower() != SUFFIX:
        destination = destination.with_name(destination.name + SUFFIX)
    if not destination.parent.is_dir():
        raise MoveError('NO_FOLDER', 'The folder for the move file does not exist.', 'Choose another place to save it.')
    if memory == destination.parent or memory in destination.parents or destination.parent == project:
        raise MoveError('INSIDE_PROJECT', 'The move file cannot be saved inside the project\'s memory folder.',
                        'Choose another place, for example your Desktop or a USB stick.')
    if destination.exists() and not overwrite:
        raise MoveError('FILE_EXISTS', 'A file with that name is already there.', 'Choose another name, or replace it.')
    journal_path = memory.joinpath(*OUT_JOURNAL)
    journal = read_json_file(journal_path) or {}
    if chats is None:
        chats = journal.get('chats') is not False if again else True
    kept = chat_copy_file(memory)
    if chats and kept.exists() and chat_copy_numbers(kept, state.get('project_id')) is None:
        # Said before anything is marked moved out: the person chooses, nothing is left out silently.
        raise MoveError('CHATS_UNREADABLE', "This project's copy of its chats cannot be read, so it cannot go into the move file.",
                        'Untick "Take the chats along" and move out again: the memory itself moves as usual, and the '
                        'chat copy stays on this computer.')
    with storage_context(memory):
        if not again:
            check_no_open_work(memory)
            at = now_ms(clock)
            operation = str(uuid.uuid4())
            journal = {'format': 1, 'operation_id': operation, 'state': 'locking', 'moved_out_at_ms': at,
                       'engine': VERSION, 'files': journal.get('files', []) if journal.get('state') == 'cancelled' else []}
            journal['chats'] = bool(chats)      # the person's choice, kept from the first step for Make the file again
            write_json_file(journal_path, journal)
            marker = {'format': 1, 'operation_id': operation, 'at_ms': at, 'engine': VERSION}
            lock(durable, continuity, marker, at)
            note = {'format': 1, 'moved_out_at_ms': at, 'operation_id': operation, 'project_name': title}
            if location_module().computer_id() is not None:
                note['computer'] = location_module().computer_id()      # a copy elsewhere is told apart
            write_json_file(memory.joinpath(*location_module().MARKER),
                            {**note,
                             'note': 'This project\'s memory was moved to another computer with Project Memory Setup '
                                     '(Move out). It is read-only here. To use it here again, choose Undo the move on '
                                     'the Move tab of Project Memory Setup.'})
            journal['state'] = 'locked'
            write_json_file(journal_path, journal)
        else:
            marker = location_module().parse(read_meta(durable, 'durable').get('pm_moved_out')) or {}
            operation, at = marker.get('operation_id'), marker.get('at_ms')
            if not isinstance(operation, str) or type(at) is not int:
                raise MoveError('MOVED_OUT_UNREADABLE', 'This project\'s move-out record cannot be read.',
                                'Send the Diagnostics report; nothing was changed.')
        package = write_package(project, memory, destination, marker, title, overwrite=overwrite, clock=clock,
                                chats=bool(chats))
        journal.update(state='complete', operation_id=operation, moved_out_at_ms=at, chats=bool(chats))
        journal.setdefault('files', []).append({'name': destination.name, 'sha256': package['sha256'],
                                                'bytes': package['bytes'], 'saved_at_ms': now_ms(clock)})
        journal['files'] = journal['files'][-HISTORY_LIMIT:]
        write_json_file(journal_path, journal)
    return {'ok': True, 'state': 'moved_out', 'again': again, 'project': str(project), 'name': title,
            'moved_out_at_ms': at, 'operation_id': operation, 'file': str(destination),
            'sha256': package['sha256'], 'bytes': package['bytes'], 'counts': package['counts'],
            'chat_copy': package.get('chat_copy')}


def read_meta(path, plane):
    with contextlib.closing(connect(path)) as conn:
        return meta(conn, plane)


def lock(durable, continuity, marker, at):
    """Both stores marked moved-out while both are reserved: no write lands in between."""
    connections = []
    try:
        for path in (durable, continuity):
            conn = connect(path, write=True)
            connections.append(conn)
            conn.execute('BEGIN IMMEDIATE')
        for conn, plane in zip(connections, ('durable', 'continuity')):
            values = meta(conn, plane)
            if values.get('pm_moved_out'):
                continue        # a retry after an interruption: already marked
            if plane == 'durable' and table_exists(conn, 'pm_contexts'):
                # Open mutation contexts end here; a cancelled move starts from fresh contexts.
                conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE revoked_at_ms IS NULL', (at,))
            set_meta(conn, plane, 'pm_moved_out', marker)
            set_meta(conn, plane, 'pm_move_history', history(values, {'event': 'moved_out', 'at_ms': at,
                                                                       'operation_id': marker['operation_id']}))
        connections[1].execute('COMMIT')
        connections[0].execute('COMMIT')
    finally:
        for conn in connections:
            with contextlib.suppress(sqlite3.Error):
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
            conn.close()


def write_package(project, memory, destination, marker, title, *, overwrite=False, clock=time.time, chats=False):
    durable, continuity = stores(memory)
    staging = memory / 'runtime' / ('.move-out-' + uuid.uuid4().hex)
    private_dir(staging)
    partial = destination.with_name('.' + destination.name + '.partial-' + uuid.uuid4().hex[:8])
    try:
        images = {'memory/memory.sqlite': staging / 'memory.sqlite',
                  'memory/runtime/continuity.sqlite': staging / 'continuity.sqlite'}
        legacy()._sqlite_snapshot(str(durable), str(images['memory/memory.sqlite']))
        legacy()._sqlite_snapshot(str(continuity), str(images['memory/runtime/continuity.sqlite']))
        pair = {}
        numbers = {}
        for member, path in images.items():
            plane = MEMBERS[member][0]
            values, found = check_store(path, plane)
            if location_module().parse(values.get('pm_moved_out')) is None:
                raise MoveError('MOVE_OUT_INCOMPLETE', 'The memory changed while the move file was made.',
                                'Close the apps that use this project, then move it out again.')
            pair[plane] = values
            numbers.update(found)
        durable_meta, continuity_meta = pair['durable'], pair['continuity']
        if any(durable_meta.get(k) != continuity_meta.get(k) for k in ('pm_project_id', 'pm_store_epoch')):
            raise MoveError('MOVE_OUT_INCOMPLETE', 'The two parts of this memory do not belong together.',
                            'Send the Diagnostics report; nothing was moved.')
        chat_numbers = chat_copy_numbers(chat_copy_file(memory), durable_meta['pm_project_id'], check=False) if chats else None
        if chat_numbers and chat_numbers['exchanges']:
            images[CHAT_MEMBER] = staging / 'chat-copy.sqlite'
            chat_copy_image(chat_copy_file(memory), images[CHAT_MEMBER])
            chat_numbers = chat_copy_numbers(images[CHAT_MEMBER], durable_meta['pm_project_id'])
            if chat_numbers is None:
                raise MoveError('MOVE_OUT_INCOMPLETE', "The copy of this project's chats did not read back as it was copied.",
                                'Make the file again (Move tab); if it happens again, make it without the chats.')
        else:
            chat_numbers = None           # no chat copy, or an empty one: the file is exactly an earlier version's
        migration = (memory / 'runtime' / 'migration-v8.json').read_bytes()
        config = (memory / 'config.yaml').read_bytes() if (memory / 'config.yaml').is_file() else b''
        payload = {member: path for member, path in images.items()}
        raw_members = {'memory/runtime/migration-v8.json': migration, 'memory/config.yaml': config}
        members = {}
        for member, path in payload.items():
            members[member] = {'sha256': file_sha(path), 'bytes': path.stat().st_size}
        for member, raw in raw_members.items():
            members[member] = {'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}
        root = str(project)
        body = {'format': FORMAT, 'format_version': CHATS_FORMAT_VERSION if chat_numbers else FORMAT_VERSION,
                'engine_version': VERSION, 'created_at_ms': now_ms(clock),
                'project': {'name': title, 'project_id': durable_meta['pm_project_id'],
                            'store_epoch': durable_meta['pm_store_epoch'],
                            'migration_v8_id': durable_meta.get('pm_migration_v8_id')},
                'moved_out': {'at_ms': marker['at_ms'], 'operation_id': marker['operation_id']},
                'from': {'system': location_module().system_name(), 'project_root': root,
                         'store_path': durable_meta.get('pm_store_path'), 'computer': location_module().computer_id()},
                'members': members, 'counts': numbers, 'search': {'model': search_model(memory)}}
        if chat_numbers:
            body['chat_copy'] = chat_numbers
        manifest = dict(body, seal_sha256=digest(body))
        when = time.strftime('%d %b %Y', time.localtime(marker['at_ms'] / 1000))
        readme = ('Project Memory move file\n\nThis file holds the memory of the project "' + title + '", moved out of '
                  'a ' + location_module().system_name() + ' on ' + when + '.\n\nTo use it on another computer, open '
                  'Project Memory Setup there, choose the Move tab, then Move in, and choose this file and the '
                  "project's folder on that computer.\n\nKeep this file until the move in has finished. It holds the "
                  "project's saved notes and decisions, so keep it private. Do not unpack or change it: Setup "
                  'checks that it is complete and unchanged before it uses it.\n').encode('utf-8')
        if chat_numbers:
            readme += ("\nIt also holds the project's own copy of its chats: what was said, word for word. It needs "
                       'Project Memory 8.0 or newer on the other computer.\n').encode('utf-8')
        with zipfile.ZipFile(partial, 'x', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            stamp = time.localtime(marker['at_ms'] / 1000)[:6]
            def add(name, *, data=None, source=None):
                info = zipfile.ZipInfo(name, date_time=max(stamp, (1980, 1, 1, 0, 0, 0)))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100600 << 16
                if source is not None:
                    with source.open('rb') as handle, archive.open(info, 'w', force_zip64=True) as out:
                        shutil.copyfileobj(handle, out, 1024 * 1024)
                else:
                    archive.writestr(info, data)
            add(MANIFEST, data=(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8'))
            add(README, data=readme)
            for member, path in payload.items():
                add(member, source=path)
            for member, raw in raw_members.items():
                add(member, data=raw)
        flush_file(partial)                      # W34 (7.3.0 Windows build): through a handle Windows can flush
        if os.name != 'nt':
            os.chmod(partial, 0o600)
        summary = inspect_file(partial)          # the file as written, read back and checked
        if summary['seal_sha256'] != manifest['seal_sha256']:
            raise MoveError('MOVE_OUT_INCOMPLETE', 'The move file did not read back as written.',
                            'Try again, or save it somewhere else.')
        if overwrite:
            os.replace(partial, destination)
        else:
            if destination.exists():
                raise MoveError('FILE_EXISTS', 'A file with that name is already there.', 'Choose another name, or replace it.')
            rename(partial, destination)
        sync_dir(destination.parent)
        return {'sha256': file_sha(destination), 'bytes': destination.stat().st_size, 'counts': numbers,
                'seal_sha256': manifest['seal_sha256'], 'chat_copy': chat_numbers}
    finally:
        with contextlib.suppress(OSError):
            if partial.exists():
                partial.unlink()
        remove_tree(staging)


def file_sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


# ---- Cancel ------------------------------------------------------------------------------------------

def cancel_move_out(project, *, clock=time.time):
    """Make the memory here writable again (Setup has warned about a move already moved in)."""
    require_direct_io()
    project = plain(project)
    memory = project / 'project_memory'
    durable, continuity = stores(memory)
    admit([durable, continuity])
    state = inspect_project(project)
    if state.get('state') in ('copied', 'other_computer'):
        # A copy (another folder, or a cloned disk) of a moved-out memory: Undo belongs to the original.
        raise MoveError('NOT_HERE', 'This is a copy of a moved-out memory, not the one moved out from here.',
                        'Use Move in on the Move tab instead (Use this copy here).')
    if state.get('state') != 'moved_out':
        raise MoveError('NOT_MOVED_OUT', 'This project is not moved out, so there is nothing to cancel.', '')
    values = read_meta(durable, 'durable')
    if not location_module().same_path(values.get('pm_store_path'), durable):
        raise MoveError('NOT_HERE', 'This is a copy of a moved-out memory, not the one moved out from here.',
                        'Use Move in on the Move tab instead (Use this copy here).')
    at = now_ms(clock)
    connections = []
    with storage_context(memory):
        try:
            for path in (durable, continuity):
                conn = connect(path, write=True)
                connections.append(conn)
                conn.execute('BEGIN IMMEDIATE')
            for conn, plane in zip(connections, ('durable', 'continuity')):
                current = meta(conn, plane)
                moved = location_module().parse(current.get('pm_moved_out')) or {}
                set_meta(conn, plane, 'pm_moved_out', None)
                set_meta(conn, plane, 'pm_move_history', history(current, {'event': 'move_cancelled', 'at_ms': at,
                                                                            'operation_id': moved.get('operation_id')}))
            connections[1].execute('COMMIT')
            connections[0].execute('COMMIT')
        finally:
            for conn in connections:
                with contextlib.suppress(sqlite3.Error):
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
                conn.close()
        marker = memory.joinpath(*location_module().MARKER)
        if marker.exists():
            rename(marker, marker.with_name('moved-out-cancelled-' + time.strftime('%Y%m%d-%H%M%S') + '.json'))
        journal_path = memory.joinpath(*OUT_JOURNAL)
        journal = read_json_file(journal_path) or {}
        journal.update(state='cancelled', cancelled_at_ms=at)
        write_json_file(journal_path, journal)
    return {'ok': True, 'state': 'here', 'project': str(project), 'cancelled_at_ms': at}


# ---- The move file -----------------------------------------------------------------------------------

def damaged(reason, kind='move'):
    if kind == 'backup':
        return MoveError('BACKUP_DAMAGED', 'This backup is incomplete or was changed after it was made (' + reason + '), so Setup '
                         'will not use it.', 'Choose the backup of another day. Nothing was changed.')
    return MoveError('MOVE_FILE_DAMAGED', 'This move file is incomplete or was changed after Move out (' + reason + '), '
                     'so Setup will not use it.',
                     'On the computer it came from, use Make the file again on the Move tab, copy the new file over, '
                     'and move in again.')


def inspect_file(path):
    """Check a move file, or a daily backup (8.3.0), completely (seal, every member's SHA-256 and size); return its summary."""
    path = Path(path)
    kind = 'backup' if path.suffix.lower() == BACKUP_SUFFIX else 'move'
    if not path.is_file():
        raise MoveError('NO_FILE', 'The move file was not found.', 'Choose the .pmmove file again.') if kind == 'move' else \
            MoveError('NO_FILE', 'The backup was not found.', 'Choose the .pmbackup file again.')
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as error:
        raise damaged('it is not a complete ' + ('backup' if kind == 'backup' else 'move file'), kind) from error
    with archive:
        infos = {info.filename: info for info in archive.infolist()}
        kind = 'backup' if BACKUP_MANIFEST in infos else 'move'
        described = BACKUP_MANIFEST if kind == 'backup' else MANIFEST
        expected = {described, README, *MEMBERS}
        extra = set(infos) & set(OPTIONAL)            # 8.0.0: the chats, when they came along
        if set(infos) - extra != expected or len(infos) != len(archive.infolist()):
            raise damaged('its contents differ', kind)
        if infos[described].file_size > MAX_MANIFEST or infos[README].file_size > MAX_README:
            raise damaged('its description is too large', kind)
        try:
            manifest = strict_json(archive.read(described))
        except (ValueError, UnicodeError, EOFError, zlib.error, zipfile.BadZipFile) as error:
            raise damaged('its description cannot be read', kind) from error
        if not isinstance(manifest, dict) or manifest.get('format') != (BACKUP_FORMAT if kind == 'backup' else FORMAT):
            raise damaged('it is not a Project Memory ' + ('backup' if kind == 'backup' else 'move file'), kind)
        if manifest.get('format_version') not in (FORMAT_VERSION, CHATS_FORMAT_VERSION):
            raise MoveError('MOVE_FILE_VERSION', ('This backup' if kind == 'backup' else 'This move file') +
                            ' was made by a newer version of Project Memory.',
                            'Update Project Memory Setup on this computer, then move in again.')
        body = {k: v for k, v in manifest.items() if k != 'seal_sha256'}
        if manifest.get('seal_sha256') != digest(body):
            raise damaged('its seal does not match', kind)
        members = manifest.get('members')
        carried = {**MEMBERS, **{name: OPTIONAL[name] for name in extra}}
        if (not isinstance(members, dict) or set(members) != set(carried)
                or bool(extra) != (manifest.get('format_version') == CHATS_FORMAT_VERSION)):
            raise damaged('its list of contents differs', kind)
        for name, (_, limit) in carried.items():
            item = members[name]
            if (not isinstance(item, dict) or type(item.get('bytes')) is not int or item['bytes'] != infos[name].file_size
                    or item['bytes'] > limit or not isinstance(item.get('sha256'), str)):
                raise damaged('a part has the wrong size', kind)
            h = hashlib.sha256()
            size = 0
            try:
                with archive.open(infos[name]) as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b''):
                        size += len(block)
                        if size > limit:
                            raise damaged('a part is too large', kind)
                        h.update(block)
            except (zipfile.BadZipFile, OSError, EOFError, zlib.error) as error:     # 8.3.0: changed inside a packed part
                raise damaged('a part cannot be read', kind) from error
            if size != item['bytes'] or h.hexdigest() != item['sha256']:
                raise damaged('a part was changed', kind)
    project = manifest.get('project') if isinstance(manifest.get('project'), dict) else {}
    moved = manifest.get('moved_out') if isinstance(manifest.get('moved_out'), dict) else {}
    origin = manifest.get('from') if isinstance(manifest.get('from'), dict) else {}
    if not all(isinstance(project.get(k), str) and project[k] for k in ('project_id', 'store_epoch', 'name')):
        raise damaged('its project is not named', kind)
    kept = manifest.get('chat_copy') if extra else None
    if extra and not (isinstance(kept, dict) and all(type(kept.get(k)) is int for k in ('chats', 'exchanges'))):
        raise damaged('its chats are not described', kind)
    return {'ok': True, 'kind': kind, 'backed_up_at_ms': manifest.get('created_at_ms') if kind == 'backup' else None, 'file': str(path), 'seal_sha256': manifest['seal_sha256'], 'bytes': path.stat().st_size,
            'engine_version': manifest.get('engine_version'), 'name': project['name'], 'project_id': project['project_id'],
            'store_epoch': project['store_epoch'], 'moved_out_at_ms': moved.get('at_ms'),
            'operation_id': moved.get('operation_id'), 'from_system': origin.get('system'),
            'from_root': origin.get('project_root'), 'from_computer': origin.get('computer'),
            'counts': manifest.get('counts') or {}, 'search_model': (manifest.get('search') or {}).get('model'),
            'chat_copy': ({k: kept.get(k) for k in ('chats', 'exchanges', 'from_ms', 'to_ms')} if kept else None),
            'manifest': manifest}


# ---- Move in -----------------------------------------------------------------------------------------

def move_in(project, source=None, *, existing='refuse', clock=time.time):
    """Bring a moved memory into this project folder (source: a .pmmove file, or None for the copy here)."""
    require_direct_io()
    if existing not in ('refuse', 'set_aside'):
        raise ValueError('existing must be refuse or set_aside')
    project = plain(project)
    if not project.is_dir():
        raise MoveError('NO_FOLDER', 'The project folder was not found.', 'Choose the project\'s folder on this computer.')
    memory = project / 'project_memory'
    admit([memory / 'memory.sqlite', memory / 'runtime' / 'continuity.sqlite'])
    for leftover in sorted(project.glob(STAGING_PREFIX + '*')):
        finished = finish_interrupted(project, leftover)
        if finished is not None:
            return finished
    current = inspect_project(project)
    summary = None
    if source is not None:
        summary = inspect_file(source)
        if current['state'] not in ('none',):
            if current.get('project_id') and current['project_id'] != summary['project_id']:
                raise MoveError('OTHER_PROJECT', 'This folder already has the memory of a different project.',
                                'Choose the folder of this project instead, or an empty folder for it.')
            # The same backup may come back a second time: what was saved since then is what the person gives up again.
            if summary['kind'] == 'move' and current['state'] == 'here' and moved_in_from(memory, summary):
                return {'ok': True, 'state': 'already_moved_in', 'project': str(project), 'name': summary['name']}
            if existing != 'set_aside':
                raise MoveError('MEMORY_EXISTS', 'This folder already has a Project Memory folder.',
                                'Setup can put it aside (renamed, nothing is deleted) and use the move file.',
                                state=current['state'])
    else:
        existing = 'set_aside'      # the copy itself goes aside once its memory is in place
        if current['state'] not in ('copied', 'other_computer', 'moved_out'):
            raise MoveError('NOTHING_TO_USE', 'There is no copied memory in this folder to use here.' if current['state'] != 'here'
                            else 'This project\'s memory already belongs here.', '')
    operation = str(uuid.uuid4())
    at = now_ms(clock)
    staging = project / (STAGING_PREFIX + operation)
    with storage_context(project):
        private_dir(staging)
        try:
            target = staging / 'memory'
            private_dir(target)
            private_dir(target / 'runtime')
            if summary is not None:
                unpack(source, summary, target)
                origin = {'kind': 'move_file' if summary['kind'] == 'move' else 'backup',
                          'backed_up_at_ms': summary.get('backed_up_at_ms'),
                          'file_name': Path(source).name, 'seal_sha256': summary['seal_sha256'],
                          'moved_out_at_ms': summary.get('moved_out_at_ms'), 'from_system': summary.get('from_system'),
                          'from_computer': summary.get('from_computer'), 'from_root': summary.get('from_root'),
                          'operation_id': summary.get('operation_id')}
                old_root = summary.get('from_root')
            else:
                durable, continuity = stores(memory)
                legacy()._sqlite_snapshot(str(durable), str(target / 'memory.sqlite'))
                legacy()._sqlite_snapshot(str(continuity), str(target / 'runtime' / 'continuity.sqlite'))
                for parts in (('runtime', 'migration-v8.json'), ('config.yaml',)):
                    if memory.joinpath(*parts).is_file():
                        private_write(target.joinpath(*parts), memory.joinpath(*parts).read_bytes())
                values = read_meta(durable, 'durable')
                old_root = recorded_root(values.get('pm_store_path') or '')
                origin = {'kind': 'copy_here', 'from_root': old_root, 'from_system': guess_system(values.get('pm_store_path')),
                          'previous_state': current['state']}
            final_db = str(memory / 'memory.sqlite')
            result = reidentify(target, final_db, project, old_root, operation, at, origin,
                                expected=summary)
            result['chat_copy'] = settle_chat_copy(memory, target, (summary or current).get('project_id'))
            write_json_file(staging / 'MOVE-IN-STATE.json', {'state': 'ready', 'operation_id': operation, 'at_ms': at,
                                                            'existing': existing, 'origin': origin})
            aside = publish(project, staging, existing=existing, label='copied' if source is None or
                            current['state'] in ('copied', 'other_computer', 'moved_out') else
                            'before-restore' if summary['kind'] == 'backup' else 'before-move-in')
        except BaseException:
            if (staging / 'MOVE-IN-STATE.json').is_file() and not memory.exists():
                raise          # ready to publish: kept for the next try to finish
            remove_tree(staging)
            raise
        write_json_file(memory.joinpath(*IN_JOURNAL), {'format': 1, 'state': 'complete', 'operation_id': operation,
                                                       'at_ms': at, 'engine': VERSION, 'origin': origin,
                                                       'new_epoch': result['new_epoch'], 'set_aside': aside})
    return {'ok': True, 'state': 'moved_in', 'project': str(project), 'name': (summary or current).get('name'),
            'operation_id': operation, 'new_epoch': result['new_epoch'], 'set_aside': aside,
            'worktrees': result['worktrees'], 'counts': result['counts'], 'origin': origin,
            'chat_copy': result.get('chat_copy')}


def moved_in_from(memory, summary):
    journal = read_json_file(memory.joinpath(*IN_JOURNAL)) or {}
    origin = journal.get('origin') or {}
    return journal.get('state') == 'complete' and origin.get('seal_sha256') == summary['seal_sha256']


def unpack(source, summary, target):
    """The members, checked again while they are written (a file can change after it was checked)."""
    with zipfile.ZipFile(source) as archive:
        came = {name: parts for name, parts in OPTIONAL_TARGETS.items() if name in summary['manifest']['members']}
        for name, parts in {**TARGETS, **came}.items():
            item = summary['manifest']['members'][name]
            path = target.joinpath(*parts)
            h = hashlib.sha256()
            size = 0
            fs = windows_fs()
            if fs is not None:
                raw = archive.read(name)
                size, h = len(raw), hashlib.sha256(raw)
                if size == item['bytes'] and h.hexdigest() == item['sha256']:
                    fs.write_bytes(path, raw, exclusive=True)
            else:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'wb') as out, archive.open(name) as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b''):
                        size += len(block)
                        if size > (MEMBERS.get(name) or OPTIONAL[name])[1]:
                            raise damaged('a part is too large')
                        h.update(block)
                        out.write(block)
                    out.flush()
                    os.fsync(out.fileno())
            if size != item['bytes'] or h.hexdigest() != item['sha256']:
                raise damaged('a part changed while it was unpacked')


def reidentify(target, final_db, project, old_root, operation, at, origin, *, expected=None):
    """This folder, this computer, a new epoch; everything that authorized work elsewhere ends."""
    durable, continuity = stores(target)
    durable_meta, numbers = check_store(durable, 'durable')
    continuity_meta, _ = check_store(continuity, 'continuity')
    for key in ('pm_project_id', 'pm_store_epoch'):
        if durable_meta.get(key) != continuity_meta.get(key):
            raise MoveError('MOVE_FILE_DAMAGED', 'The two parts of this memory do not belong together.',
                            'On the computer it came from, use Make the file again (Move tab), copy the new file over and try again.')
    if expected is not None and (durable_meta.get('pm_project_id') != expected['project_id']
                                 or durable_meta.get('pm_store_epoch') != expected['store_epoch']):
        raise damaged('its stores belong to another project')
    migration_path = target / 'runtime' / 'migration-v8.json'
    migration = read_json_file(migration_path)
    if (migration is None or migration.get('stage') != 6 or migration.get('migration_id') != durable_meta.get('pm_migration_v8_id')
            or migration.get('store_epoch') != durable_meta.get('pm_store_epoch')
            or durable_meta.get('pm_migration_state') != 'foundation_only'):
        raise MoveError('MOVE_FILE_DAMAGED', 'This memory\'s migration record does not match its stores.',
                        'On the computer it came from, use Make the file again (Move tab), copy the new file over and try again.')
    integrity = migration.get('integrity_sha256')
    if integrity != digest({k: v for k, v in migration.items() if k != 'integrity_sha256'}):
        raise MoveError('MOVE_FILE_DAMAGED', 'This memory\'s migration record was changed.',
                        'On the computer it came from, use Make the file again (Move tab), copy the new file over and try again.')
    new_epoch = str(uuid.uuid4())
    here = location_module().computer_id()
    rebound = {'followed': 0, 'retired': 0}
    connections = []
    try:
        for path in (durable, continuity):
            conn = connect(path, write=True)
            connections.append(conn)
            conn.execute('BEGIN IMMEDIATE')
        conn, plane = connections[0], 'durable'
        values = meta(conn, plane)
        conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE revoked_at_ms IS NULL', (at,))
        conn.execute("UPDATE pm_task_runs SET context_generation=context_generation+1,input_revision=input_revision+1,"
                     "baseline_required=1,request_mode='restored_unbound',request_recovered_generation=NULL,request_recovery_hash=NULL")
        if table_exists(conn, 'pm_request_bindings'):
            bindings = [dict(row) for row in conn.execute('SELECT * FROM pm_request_bindings ORDER BY task_run_id,active_request_id')]
            record = {'format_version': 1, 'project_id': values['pm_project_id'], 'source_epoch': values['pm_store_epoch'],
                      'moved_epoch': new_epoch, 'move_operation_id': operation, 'bindings': bindings}
            # Kept as history only: a moved epoch needs newly captured requests, as a restored one does.
            set_meta(conn, plane, 'pm67_moved_bindings_' + operation, record)
            conn.execute('DELETE FROM pm_request_bindings')
        conn.execute('UPDATE pm_leases SET owner_task_run_id=NULL,fence=fence+1,expires_at_ms=NULL,updated_at_ms=?', (at,))
        conn.execute("UPDATE pm_jobs SET state='cancelled',claim_token=NULL,claim_owner=NULL,claim_expires_at_ms=NULL,"
                     'updated_at_ms=? WHERE store_epoch!=? AND state IN (' + ','.join('?' * len(UNFINISHED_JOBS)) + ')',
                     (at, new_epoch, *UNFINISHED_JOBS))
        new_root = str(project)
        for row in conn.execute('SELECT worktree_id,canonical_root,active FROM pm_worktrees').fetchall():
            moved = translate(old_root, row['canonical_root'], new_root)
            if moved is not None and moved != row['canonical_root']:
                conn.execute('UPDATE pm_worktrees SET canonical_root=? WHERE worktree_id=?', (moved, row['worktree_id']))
                rebound['followed'] += 1
            elif moved is None and row['active']:
                # A worktree outside the project stays on the old computer.
                conn.execute('UPDATE pm_worktrees SET active=0 WHERE worktree_id=?', (row['worktree_id'],))
                rebound['retired'] += 1
        event = {'event': 'moved_in', 'at_ms': at, 'operation_id': operation, 'from': {
            k: origin.get(k) for k in ('kind', 'from_system', 'from_root', 'from_computer', 'seal_sha256') if origin.get(k)}}
        for key, value in {'pm_store_path': final_db, 'pm_store_epoch': new_epoch, 'pm_cursor_secret': secrets.token_hex(32),
                           'pm_store_host': here, 'pm_moved_out': None,
                           'pm_move_history': history(values, event)}.items():
            set_meta(conn, plane, key, value)
        conn, plane = connections[1], 'continuity'
        values = meta(conn, plane)
        conn.execute('UPDATE pm_task_state SET store_epoch=?,context_generation=context_generation+1,'
                     'compaction_generation=compaction_generation+1,resume_required=1,resume_read_generation=NULL,'
                     'recovered_generation=NULL,updated_at_ms=?', (new_epoch, at))
        for key, value in {'pm_store_epoch': new_epoch, 'pm_store_host': here, 'pm_moved_out': None,
                           'pm_move_history': history(values, event)}.items():
            set_meta(conn, plane, key, value)
        connections[1].execute('COMMIT')
        connections[0].execute('COMMIT')
        for conn in connections:
            if conn.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() != 'wal':
                raise MoveError('STORAGE_PROFILE_MISMATCH', 'This folder cannot hold a Project Memory store (WAL mode).',
                                'Choose a folder on this computer\'s own disk.')
            if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise MoveError('MOVE_IN_FAILED', 'The moved memory failed its check after it was prepared.',
                                'Nothing was changed in the project. Send the Diagnostics report.')
    finally:
        for conn in connections:
            with contextlib.suppress(sqlite3.Error):
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
            conn.close()
    note_computer(target, here)
    body = {k: v for k, v in migration.items() if k != 'integrity_sha256'}
    body.update(store_epoch=new_epoch, store_path=final_db,
                move_origin={'operation_id': operation, 'previous_epoch': durable_meta['pm_store_epoch'], 'at_ms': at})
    body['integrity_sha256'] = digest({k: v for k, v in body.items()})
    raw = (canonical(body) + '\n').encode('utf-8')
    replacement = migration_path.with_name('.migration-v8.json.' + uuid.uuid4().hex)
    private_write(replacement, raw)
    os.replace(replacement, migration_path)
    return {'new_epoch': new_epoch, 'worktrees': rebound, 'counts': numbers}


def publish(project, staging, *, existing, label):
    """Rename the prepared memory into place; a project_memory already there goes aside first."""
    memory = project / 'project_memory'
    aside = None
    if memory.exists():
        if existing != 'set_aside':
            raise MoveError('MEMORY_EXISTS', 'This folder already has a Project Memory folder.',
                            'Setup can put it aside (renamed, nothing is deleted) and use the move file.')
        aside = 'project_memory-' + label + '-' + time.strftime('%Y-%m-%d-%H%M%S')
        rename(memory, project / aside)
    rename(staging / 'memory', memory)
    sync_dir(project)
    state = staging / 'MOVE-IN-STATE.json'
    with contextlib.suppress(OSError):
        state.unlink()
    remove_tree(staging)
    return aside


def finish_interrupted(project, staging):
    """A move in stopped after its memory was ready: finish the rename; any other leftover goes."""
    state = read_json_file(staging / 'MOVE-IN-STATE.json')
    memory = project / 'project_memory'
    if state is None or state.get('state') != 'ready' or not (staging / 'memory' / 'memory.sqlite').is_file():
        remove_tree(staging)
        return None
    if memory.exists():
        remove_tree(staging)     # the earlier try finished its rename; this is only its leftover
        return None
    with storage_context(project):
        rename(staging / 'memory', memory)
        sync_dir(project)
        remove_tree(staging)
        write_json_file(memory.joinpath(*IN_JOURNAL), {'format': 1, 'state': 'complete', 'operation_id': state.get('operation_id'),
                                                       'at_ms': state.get('at_ms'), 'engine': VERSION,
                                                       'origin': state.get('origin'), 'finished_after_interruption': True})
    return {'ok': True, 'state': 'moved_in', 'project': str(project), 'operation_id': state.get('operation_id'),
            'finished_after_interruption': True}


# ---- This computer -----------------------------------------------------------------------------------

def note_computer(memory, host):
    """runtime/computer.json: the computer this memory lives on (the same hashed ID as pm_store_host),
    so hooks and Setup's project list can tell a cloned disk without opening the store."""
    path = Path(memory).joinpath(*location_module().COMPUTER_FILE)
    if not isinstance(host, str) or not host:
        return
    if (read_json_file(path) or {}).get('computer') == host:
        return
    write_json_file(path, {'format': 1, 'computer': host,
                           'note': 'The computer this project\'s memory lives on (a hashed ID, never the raw one). '
                                   'Written by Project Memory Setup; the store keeps its own record.'})


def record_computer(project):
    """After Setup installed or updated a project here: remember this computer once (pm_store_host).

    Only a memory that is where it belongs (its recorded folder) and not moved out; an existing record
    is never replaced (that is Move in's job)."""
    require_direct_io()
    project = plain(project)
    memory = project / 'project_memory'
    durable, continuity = stores(memory)
    here = location_module().computer_id()
    if here is None or not (durable.is_file() and continuity.is_file()):
        return {'recorded': False, 'reason': 'unavailable'}
    connections = []
    try:
        for path in (durable, continuity):
            conn = connect(path, write=True)
            connections.append(conn)
            conn.execute('BEGIN IMMEDIATE')
        values = meta(connections[0], 'durable')
        place = location_module().location(values, str(durable))
        if place['state'] != 'here' or values.get('schema_version') != '8':
            return {'recorded': False, 'reason': place['state']}
        changed = False
        for conn, plane in zip(connections, ('durable', 'continuity')):
            if not meta(conn, plane).get('pm_store_host'):
                set_meta(conn, plane, 'pm_store_host', here)
                changed = True
        recorded = meta(connections[0], 'durable').get('pm_store_host')
        connections[1].execute('COMMIT')
        connections[0].execute('COMMIT')
        note_computer(memory, recorded)
        return {'recorded': changed, 'reason': 'recorded' if changed else 'already_recorded'}
    finally:
        for conn in connections:
            with contextlib.suppress(sqlite3.Error):
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
            conn.close()
