# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.5: where a project's memory lives, and the write gate for a memory that left.

A project's memory belongs to one folder on one computer. The store records its own path
(pm_store_path, since 6.2) and, from 6.7.5, the computer it lives on (pm_store_host, a hashed
computer ID; never the raw ID). Move out (memory_v67_move, run by Setup) marks the memory
pm_moved_out and it turns read-only; Move in on the other computer gives the moved copy its new
folder, computer and epoch.

Every write connection of the engine asks write_refusal() inside its write transaction, so a
moved-out memory, or one that came from another computer without Move in (a copied folder, a
cloned disk), never saves as if nothing happened. Reads are unchanged. When this computer's ID
cannot be read (a sandbox may refuse it) the computer check is skipped: it is a guard against
accidents, and a missing ID must never stop a memory that is where it belongs.

Small and dependency-free: the engine loads it on every write.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import sys

MOVED_OUT_KEY = 'pm_moved_out'
HOST_KEY = 'pm_store_host'
HISTORY_KEY = 'pm_move_history'
MARKER = ('runtime', 'moved-out.json')          # the moved-out note for hooks and Setup (not the gate)
COMPUTER_FILE = ('runtime', 'computer.json')    # the computer it lives on, for hooks and Setup (not the gate)
MIGRATION_FILE = ('runtime', 'migration-v8.json')
_SALT = b'project-memory-computer-v1\x00'
_UNSET = object()
_CACHED = _UNSET

# Fixed texts (no paths, no project content). memory_v65_response_accounting keeps them for
# agents (GUIDANCE), so they must stay matched by its patterns when they change.
MOVED_OUT_TEXT = ("This project's memory was moved to another computer on {date} (Move out in Project Memory "
                  "Setup). This computer can still read it but won't save to it, so nothing was saved. To use it "
                  "here again, choose Undo the move on the Move tab of Project Memory Setup on this computer.")
COPIED_TEXT = ("This project's memory was copied here from another folder or computer without being moved in, so "
               "it can't save here and nothing was saved. Open Project Memory Setup on this computer, go to the "
               "Move tab and use Move in (with the move file, or Use this copy here).")
OTHER_COMPUTER_TEXT = ("This project's memory came from another computer (a copied folder or a cloned disk) without "
                       "being moved in, so it can't save here and nothing was saved. Open Project Memory Setup on "
                       "this computer, go to the Move tab and use Move in (with the move file, or Use this copy here).")
MOVED_OUT_NEXT = 'undo_the_move_in_setup_or_work_on_the_computer_it_moved_to'
COPIED_NEXT = 'move_in_with_project_memory_setup'


def _mac_host_uuid():
    import ctypes
    import uuid
    try:
        libc = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)   # in the shared cache, never slow
    except OSError:
        libc = ctypes.CDLL(None, use_errno=True)

    class _Wait(ctypes.Structure):
        _fields_ = [('tv_sec', ctypes.c_long), ('tv_nsec', ctypes.c_long)]

    buffer = (ctypes.c_ubyte * 16)()
    wait = _Wait(1, 0)
    if libc.gethostuuid(buffer, ctypes.byref(wait)) != 0:
        return None
    value = bytes(buffer)
    return None if value == bytes(16) else str(uuid.UUID(bytes=value))


def _windows_machine_guid():
    import winreg
    flags = winreg.KEY_READ | getattr(winreg, 'KEY_WOW64_64KEY', 0)
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography', 0, flags) as key:
        value, _ = winreg.QueryValueEx(key, 'MachineGuid')
    return value if isinstance(value, str) and value.strip() else None


def _linux_machine_id():
    for path in ('/etc/machine-id', '/var/lib/dbus/machine-id'):
        try:
            with open(path, encoding='ascii') as handle:
                value = handle.read(256).strip()
        except (OSError, UnicodeError):
            continue
        if value:
            return value
    return None


def computer_id(cache=None):
    """This computer's ID, hashed with a fixed salt (32 hex characters), or None if unreadable.

    The engine loads this module afresh for each call; `cache` is a dict that lives as long as the
    process (memory_v61 passes its own), so the ID is read once per process."""
    global _CACHED
    if cache is not None and 'computer_id' in cache:
        return cache['computer_id']
    if _CACHED is not _UNSET:
        return _CACHED
    try:
        if sys.platform == 'darwin':
            raw = _mac_host_uuid()
        elif os.name == 'nt':
            raw = _windows_machine_guid()
        else:
            raw = _linux_machine_id()
    except Exception:
        raw = None
    _CACHED = hashlib.sha256(_SALT + raw.strip().lower().encode('utf-8')).hexdigest()[:32] if raw else None
    if cache is not None:
        cache['computer_id'] = _CACHED
    return _CACHED


def system_name():
    return 'Mac' if sys.platform == 'darwin' else 'Windows' if os.name == 'nt' else 'Linux'


def day(at_ms):
    """28 Oct 2026 (the computer's local date), for the fixed texts."""
    try:
        when = datetime.datetime.fromtimestamp(int(at_ms) / 1000)
    except (TypeError, ValueError, OverflowError, OSError):
        return 'an earlier date'
    return f'{when.day} {when.strftime("%b")} {when.year}'


def parse(value):
    """A stored JSON marker as a dict, or None (missing or unreadable)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = json.loads(value)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def write_refusal(conn, plane='durable', cache=None):
    """None, or (code, message, details) for a write that must not happen in this store.

    Called by Core.connection inside the write transaction, after BEGIN IMMEDIATE, so a Move out
    committed before it is always seen. Both stores carry the marker; each checks its own."""
    table = 'meta' if plane == 'durable' else 'continuity_meta'
    try:
        rows = dict(conn.execute('SELECT key,value FROM ' + table + ' WHERE key IN (?,?)', (MOVED_OUT_KEY, HOST_KEY)))
    except Exception:
        return None          # an older or unprepared store: its own checks apply
    # The computer first: a copy of a moved-out memory on the new computer needs Move in there,
    # not Undo the move (which belongs to the computer it was moved out from).
    host = rows.get(HOST_KEY)
    if isinstance(host, str) and host:
        here = computer_id(cache)
        if here is not None and here != host:
            return 'SCOPE_MISMATCH', OTHER_COMPUTER_TEXT, {'reason': 'memory_from_another_computer',
                                                            'next_step': COPIED_NEXT}
    moved = parse(rows.get(MOVED_OUT_KEY))
    if moved is not None:
        details = {'reason': 'moved_out', 'next_step': MOVED_OUT_NEXT}
        at = moved.get('at_ms')
        if type(at) is int:
            details['moved_out_at_ms'] = at
        return 'MOVED_OUT', MOVED_OUT_TEXT.format(date=day(at)), details
    return None


def same_path(recorded, actual):
    """The same store file, however this computer spells it (case, separators, a moved mount)."""
    if not isinstance(recorded, str) or not recorded:
        return False
    if recorded == str(actual):
        return True
    try:
        if os.path.normcase(os.path.abspath(recorded)) == os.path.normcase(os.path.abspath(str(actual))):
            return True
        return os.path.exists(recorded) and os.path.samefile(recorded, str(actual))
    except (OSError, ValueError):
        return False


def location(meta, db_path):
    """Where this memory is, from its durable metadata, for discover and Setup.

    here: in the folder and on the computer it belongs to. moved_out: Move out was done here.
    copied: its recorded folder is another one. other_computer: same folder, another computer.
    The folder and the computer are asked first: a moved-out memory is only "moved out" where it
    was moved out from; a copy of it anywhere else is a copy, which Move in takes care of."""
    if not same_path(meta.get('pm_store_path'), db_path):
        return {'state': 'copied', 'saving': False, 'next_step': COPIED_NEXT}
    host = meta.get(HOST_KEY)
    here = computer_id()
    if isinstance(host, str) and host and here is not None and here != host:
        return {'state': 'other_computer', 'saving': False, 'next_step': COPIED_NEXT}
    moved = parse(meta.get(MOVED_OUT_KEY))
    if moved is not None:
        result = {'state': 'moved_out', 'saving': False, 'next_step': MOVED_OUT_NEXT}
        if type(moved.get('at_ms')) is int:
            result['moved_out_at_ms'] = moved['at_ms']
        return result
    return {'state': 'here', 'saving': True, 'computer_recorded': bool(isinstance(host, str) and host)}


def _small_json(path, limit=65536):
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > limit:
            return None
        with open(path, encoding='utf-8') as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def read_marker(memory):
    """The moved-out note in project_memory/runtime (for hooks and Setup), or None."""
    return _small_json(os.path.join(str(memory), *MARKER))


def file_location(memory, cache=None):
    """(state, moved-out note) from the memory folder's small files only, never the store: for the
    hooks and Setup's project list. state: copied, other_computer, moved_out, or None (here, or it
    cannot be told from the files; the engine's own checks still decide every write).

    The same order as location(): the folder (the migration record's store path), the computer
    (runtime/computer.json, or the note's), then Move out's note."""
    memory = str(memory)
    recorded = (_small_json(os.path.join(memory, *MIGRATION_FILE), 8 * 1024 * 1024) or {}).get('store_path')
    if isinstance(recorded, str) and recorded and not same_path(recorded, os.path.join(memory, 'memory.sqlite')):
        return 'copied', None
    note = read_marker(memory)
    host = (_small_json(os.path.join(memory, *COMPUTER_FILE)) or {}).get('computer') or (note or {}).get('computer')
    if isinstance(host, str) and host:
        here = computer_id(cache)
        if here is not None and here != host:
            return 'other_computer', note
    if note is not None:
        return 'moved_out', note
    return None, None
