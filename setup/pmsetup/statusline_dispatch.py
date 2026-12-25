# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Route observations to an activated project's verified collector, then chain.

Status-line JSON supplies observations only. It cannot choose a command, grant
project activation, change settings or open a memory database in this dispatcher.
The previous argv is an explicit installer-owned, hash-pinned configuration.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
from .system import SetupError, plain
from .memory_v65_process import spawn, stop as stop_owned

MAX_INPUT_BYTES = 65536
MAX_STATE_BYTES = 8 * 1024 * 1024
MAX_ARGV_BYTES = 65536
MAX_SCRIPTS = 256
MAX_SCRIPT_BYTES = 8 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024
COLLECTOR_SECONDS = 2
REQUIRED = {'pm_statusline.py', 'memory_v65_claude_statusline.py'}


def parse(raw):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError('Duplicate JSON field.')
            out[key] = value
        return out
    def constant(_):
        raise ValueError('Nonfinite JSON number.')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_constant=constant)


def bounded_file(path, limit):
    path = plain(path)
    if not path.is_file():
        raise ValueError('A regular local file is required.')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('File exceeds its read allowance.')
    return raw


def previous_argv(path, expected):
    if path is None and expected is None:
        return []
    if path is None or not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected):
        raise ValueError('Previous-command configuration needs its exact digest.')
    raw = bounded_file(path, MAX_ARGV_BYTES)
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('Previous-command configuration changed.')
    argv = parse(raw)
    if (type(argv) is not list or len(argv) > 32 or
            any(type(x) is not str or '\0' in x or len(x) > 16384 for x in argv) or
            (argv and (not argv[0] or not Path(argv[0]).is_absolute()))):
        raise ValueError('An explicit bounded argv with an absolute executable is required.')
    return argv


def _bodies(scripts, inventory):
    if type(inventory) is not dict or not 1 <= len(inventory) <= MAX_SCRIPTS or not REQUIRED <= inventory.keys():
        return None
    bodies = {}; total = 0
    for name, expected in inventory.items():
        if (not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*\.py', name) or
                type(expected) is not str or not re.fullmatch('[0-9a-f]{64}', expected)):
            return None
        try:
            body = bounded_file(scripts / name, MAX_SCRIPT_BYTES)
        except (OSError, ValueError, SetupError):
            return None
        total += len(body)
        if total > MAX_SNAPSHOT_BYTES or hashlib.sha256(body).hexdigest() != expected:
            return None
        bodies[name] = body
    return bodies


def selected_scripts(data, raw, release=None):
    if len(raw) > MAX_INPUT_BYTES:
        return None
    payload = parse(raw)
    if type(payload) is not dict or type(payload.get('workspace')) is not dict:
        return None
    named = payload['workspace'].get('project_dir')
    if type(named) is not str or not Path(named).is_absolute():
        return None
    root = plain(Path(named))
    state = parse(bounded_file(data / 'installation.json', MAX_STATE_BYTES))
    if type(state) is not dict or type(state.get('projects')) is not dict:
        return None
    matches = [entry for key, entry in state['projects'].items()
               if os.path.normcase(key) == os.path.normcase(str(root))]
    if (len(matches) != 1 or type(matches[0]) is not dict or
            type(matches[0].get('hosts')) is not list or 'claude-code' not in matches[0]['hosts']):
        return None
    scripts = plain(root / 'project_memory/scripts')
    bodies = _bodies(scripts, matches[0].get('engine_scripts'))
    if bodies is None and release is not None:
        # A verified upgrade after activation: exactly this installed release's
        # helpers. Only those snapshot bytes are importable by the collector.
        from .engine_trust import release_inventory
        bodies = _bodies(scripts, release_inventory(release))
    if bodies is None:
        return None
    return root, bodies


def collect(data, raw, release=None):
    selected = selected_scripts(data, raw, release)
    if selected is None:
        return False
    root, bodies = selected
    # Execute the bytes that were actually hashed, with no project PYTHONPATH,
    # unchecked sibling imports, or pre-existing project bytecode caches.
    cache = plain(data / 'statusline-runtime')
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix='collector-', dir=cache) as name:
        snapshot = Path(name)
        for filename, body in bodies.items():
            (snapshot / filename).write_bytes(body)
        bootstrap = ('import sys;sys.path.insert(0,sys.argv[1]);'
                     'from memory_v65_claude_statusline import run_statusline;'
                     'sys.exit(run_statusline(sys.argv[2]))')
        with spawn([sys.executable, '-I', '-B', '-c', bootstrap, str(snapshot), str(root)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, require_containment=True,
                   env=dict(os.environ, MEMORY_DIRECT_IO='1', PYTHONDONTWRITEBYTECODE='1')) as child:
            try:
                child.communicate(input=raw, timeout=COLLECTOR_SECONDS)
            except BaseException:
                stop_owned(child)
                raise
    return child.returncode == 0


def memory_light(data, raw):
    """7.5.0: the watcher's short "Memory" light for this chat's project, one line printed
    before the person's own status line ("Memory: 1 amber", "Memory: 2 red"). Nothing while all is well, so the
    status line stays as the person set it; None too when the watcher is off, the project is not set up for
    Claude Code, or anything is unexpected. Reads flag files only."""
    try:
        if len(raw) > MAX_INPUT_BYTES:
            return None
        payload = parse(raw)
        named = payload.get('workspace', {}).get('project_dir') if type(payload) is dict and type(payload.get('workspace')) is dict else None
        if type(named) is not str or not Path(named).is_absolute():
            return None
        state = parse(bounded_file(data / 'installation.json', MAX_STATE_BYTES))
        projects = state.get('projects') if type(state) is dict else None
        keys = [key for key in (projects or {}) if os.path.normcase(key) == os.path.normcase(str(Path(named)))]
        if len(keys) != 1 or 'claude-code' not in (projects[keys[0]].get('hosts') or []):
            return None
        from . import watcher
        from .hook_outcomes import project_key
        key = project_key(keys[0])
        if not watcher.active(watcher.settings(data), key):
            return None
        counts = watcher.summary(data, 'claude-code', key)
        return watcher.light(data, 'claude-code', key) if counts['red'] or counts['amber'] else None
    except Exception:  # noqa: BLE001 - the light never stops the status line
        return None


def chain(stream, prefix, argv):
    if not argv:
        return 0
    child = spawn(argv)
    try:
        try:
            child.stdin.write(prefix)
            while True:
                block = stream.read(65536)
                if not block:
                    break
                child.stdin.write(block)
            child.stdin.close()
        except BrokenPipeError:
            try:
                child.stdin.close()
            except BrokenPipeError:
                pass
        return child.wait()
    except BaseException:
        stop_owned(child)
        raise


def dispatch(data, *, argv_path=None, argv_sha256=None, input_stream=None, release=None):
    data = plain(data)
    argv = previous_argv(argv_path, argv_sha256)
    stream = input_stream or sys.stdin.buffer
    handlers = {}
    def cancelled(signum, _frame):
        raise SystemExit(128 + signum)
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGINT, signal.SIGTERM):
            handlers[signum] = signal.getsignal(signum)
            signal.signal(signum, cancelled)
    try:
        raw = stream.read(MAX_INPUT_BYTES + 1)
        try:
            collect(data, raw, release)
        except Exception:
            pass  # Collection cannot suppress or replace the configured command.
        line = memory_light(data, raw)
        if line:
            try:
                sys.stdout.write(line + '\n')
                sys.stdout.flush()
            except (OSError, ValueError):
                pass
        return chain(stream, raw, argv)
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)
