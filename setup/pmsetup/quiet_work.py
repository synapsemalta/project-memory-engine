# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: background work for projects nobody is working in.

A project's background run (search vectors for its checkpoint texts, INDEX updates, notes of chats that ended) starts after
a hook or a memory call of that project. A project nobody opened again stopped in the middle: of 1,776 checkpoint texts the
search model had read 138, so a search by meaning was nearly blind to the rest, and nothing ever went on with them.

The watcher looks at every project once a minute anyway. Now it also starts the project's own background run when its last
report says that work is left and no chat came back for it:
- one project a minute, the one that waited longest;
- only after the project's own time for it has passed by WAIT_MS, so a project in use is left to its chats;
- a run that got something done is followed by the next one, a run that did not by a rest of REST_MS;
- only a project on this release, with this release's own engine files, the way the control panel's button does it.
Every rule of a background run still applies: its switches, its lock, its low priority, no lease and no request taken, and
the search model is asked only while it is loaded anyway. The watcher itself still opens no memory: it reads the run's
report (counts and times) and starts the engine's program.
"""
from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

from . import watcher
from .system import digest

REASON = 'watcher_quiet'          # who started the run, in its report
WAIT_MS = 10 * 60 * 1000          # past the project's own due time: no chat of it came back
REST_MS = 30 * 60 * 1000          # after a run that got nothing done (the search model was not loaded, a chat's turn)
VERSION_FILE = 'memory_v62.py'    # the engine file that names the version: every release has its own
_ENGINE = {}


def scripts_of(app=None):
    """This release's engine scripts (<release>/package/<one>/...), or None."""
    release = Path(app or Path(__file__).resolve().parents[1]).parent
    packages = [p for p in (release / 'package').glob('*') if p.is_dir()]
    scripts = packages[0] / 'codex-skills-folder/project-memory/scripts' if len(packages) == 1 else None
    return scripts if scripts is not None and (scripts / 'memory_v65_background.py').is_file() else None


def engine(scripts):
    """(the engine's background module, the fingerprint of its version file), loaded once."""
    key = str(scripts)
    if key not in _ENGINE:
        spec = importlib.util.spec_from_file_location('pm_quiet_background', Path(scripts) / 'memory_v65_background.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _ENGINE[key] = (module, digest(Path(scripts) / VERSION_FILE))
    return _ENGINE[key]


def _count(value):
    return value if type(value) is int and value > 0 else 0


def left(report):
    """How much the last report says is still to do (0: nothing, or nothing a run can do)."""
    if not isinstance(report, dict) or report.get('result') not in ('done', 'busy', 'error'):
        return 0
    search = report.get('checkpoint_search') if isinstance(report.get('checkpoint_search'), dict) else {}
    vectors = 0 if search.get('meaning') in ('off', 'not_local') else _count(search.get('vectors_left'))
    return _count(report.get('left')) + vectors or int(report.get('again_soon') is True)


def progressed(report):
    """True when the last run got something done."""
    def part(name, *keys):
        found = report.get(name) if isinstance(report.get(name), dict) else {}
        return sum(_count(found.get(key)) for key in keys)
    return bool(part('tidy_up', 'closed_runs', 'retired_jobs') + part('index', 'done', 'retired_covered')
                + part('deliveries', 'done') + part('embeddings', 'done') + part('search_vectors', 'published')
                + part('checkpoint_search', 'added', 'removed', 'vectors_added') + _count(report.get('reclaimed')))


def due_ms(report):
    """When the watcher may start the next run, or None when nothing is left."""
    if not left(report):
        return None
    finished = report.get('finished_at_ms')
    if type(finished) is not int:
        return None
    if report.get('kicked_by') == REASON:
        return finished if progressed(report) else finished + REST_MS
    own = report.get('next_due_at_ms')
    return (own if type(own) is int else finished) + WAIT_MS


def step(data, state, now_ms=None, *, scripts=None):
    """One round of the watcher: starts at most one project's background run. Returns the project's folder, or None."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    waiting = []
    for root, entry in ((state or {}).get('projects') or {}).items():
        report = watcher.background(root) if isinstance(entry, dict) else None
        when = due_ms(report)
        # A clock that jumped back leaves times ahead of now: such a report waits like any other, at most a day.
        if when is not None and (when <= now_ms or when > now_ms + watcher.DAY):
            waiting.append((report['finished_at_ms'], root, entry))
    if not waiting:
        return None
    scripts = scripts or scripts_of()
    if scripts is None:
        return None
    background, version = engine(scripts)
    for _, root, entry in sorted(waiting, key=lambda item: (item[0], item[1])):
        known = entry.get('engine_scripts') if isinstance(entry.get('engine_scripts'), dict) else {}
        if known.get(VERSION_FILE) != version:
            continue                      # still on another release: its own chats do its work
        if background.run_now(str(Path(root) / 'project_memory'), REASON):
            return root
    return None


if __name__ == '__main__':
    sys.exit('This is a part of the Project Memory watcher.')
