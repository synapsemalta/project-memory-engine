# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.5.0: the two size limits Project Memory's watcher may raise by itself.

When a read runs out of room, Project Memory Setup's watcher raises that project's limit one step, at most two steps a
day, never past a hard maximum, with Undo in the control panel. Two limits qualify:
- catch_up_max_bytes: the most a prepare_context or resume_task reply may give its must-haves (6.7.4's smart budget,
  7.0's catch-up size); 262,144 bytes, then 327,680, then 393,216 at most.
- must_have_floor_bytes: the room a complete recovery read always has after a compaction when no fresh reading of
  the chat's size exists (the Claude Code desktop app runs no status line); 32,768, then 49,152, then 65,536 at most.

The watcher keeps its raises in its own file next to Setup's installation.json (watch/limits.json), never in the
project folder, so an AI editing project files can't change them, and an engine before 7.5 never reads it (a
rollback keeps that engine's own limits). This module only reads the file. It never raises: no Setup, no file, or
anything odd in it gives no raise. A catch-up size the person set in the control panel (or config.yaml) is never
overridden; the watcher only tells them.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

FORMAT = 1
FILE_NAME = 'limits.json'
MAX_BYTES = 256 * 1024
MAX_PROJECTS = 1000
# name -> (default, hard maximum, the steps a raise may take)
LIMITS = {
    'catch_up_max_bytes': (262144, 393216, (262144, 327680, 393216)),
    'must_have_floor_bytes': (32768, 65536, (32768, 49152, 65536)),
}
_CACHE = {}


def _module(name, filename):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def limits_file():
    """Setup's watch/limits.json for this account, or None where Setup does not run (Linux)."""
    state = _module('pm750_limits_grants', 'memory_v651_standing_grant.py').setup_state_file()
    return None if state is None else Path(state).parent / 'watch' / FILE_NAME


def _validate(state):
    if type(state) is not dict or state.get('format') != FORMAT or type(state.get('projects')) is not dict:
        raise ValueError('Not a watch limits file.')
    if len(state['projects']) > MAX_PROJECTS:
        raise ValueError('Too many projects.')
    out = {}
    for key, entry in state['projects'].items():
        if type(key) is not str or not os.path.isabs(key) or type(entry) is not dict:
            raise ValueError('Invalid project entry.')
        values = {}
        for name, item in entry.items():
            spec = LIMITS.get(name)
            value = item.get('value') if type(item) is dict else None
            # A value the watcher never writes is ignored, alone: the other limit still counts.
            if spec is not None and type(value) is int and value in spec[2] and value > spec[0]:
                values[name] = value
        out[os.path.normcase(key)] = values
    return out


def _load(path):
    try:
        before = os.lstat(path)
    except OSError:
        return None
    identity = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    cached = _CACHE.get(os.fspath(path))
    # 7.5.0 Windows build (W37): on Windows a file rewritten within one clock tick can keep its size and its time
    # (a hosted test run), so the copy read before is used only for a file last written over 2 seconds ago.
    if cached is not None and cached[0] == identity and time.time_ns() - before.st_mtime_ns > 2_000_000_000:
        return cached[1]
    try:
        if before.st_size > MAX_BYTES:
            raise ValueError('Watch limits file too large.')
        grants = _module('pm750_limits_reader', 'memory_v651_standing_grant.py')
        state = _validate(grants._strict_json(grants._read_private(path)))
    except Exception:  # noqa: BLE001 - an odd file means no raise, never an error
        state = None
    _CACHE.clear()
    _CACHE[os.fspath(path)] = (identity, state)
    return state


def raised(project_root, name, path=None):
    """The watcher's raised value of `name` for this project, or None (no raise, or anything odd)."""
    try:
        if name not in LIMITS:
            return None
        path = limits_file() if path is None else Path(path)
        if path is None:
            return None
        state = _load(path)
        if not state:
            return None
        entry = state.get(os.path.normcase(os.path.realpath(os.fspath(project_root))))
        return entry.get(name) if entry else None
    except Exception:  # noqa: BLE001
        return None


def catch_up_ceiling(project_root, raw_block, configured, path=None):
    """The catch-up ceiling for this project: the person's value when they set one (raw_block names it),
    else the default raised by the watcher, never past the hard maximum."""
    default, maximum, _ = LIMITS['catch_up_max_bytes']
    if 'catch_up_max_bytes' in (raw_block or {}):
        return min(default, configured)
    value = raised(project_root, 'catch_up_max_bytes', path)
    return min(maximum, max(default, value or default))


def must_have_floor(project_root, path=None):
    default, maximum, _ = LIMITS['must_have_floor_bytes']
    value = raised(project_root, 'must_have_floor_bytes', path)
    return min(maximum, max(default, value or default))
