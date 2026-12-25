# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3: Setup builds each project's checkpoint search (the words part) during Install / update.

A project's checkpoint index (project_memory/runtime/checkpoint-index.sqlite, the engine's
memory_v72_checkpoint_index since 7.2) was filled only by the project's background chores, and those run
only while Codex, Claude Code or Cowork save in that project. Until then search by words reached only the
newest checkpoints, and a project only ever searched through a read-only connection (another app's search,
Cowork without its saving grant) never got an index at all. So right after a project is installed or
updated, Setup runs the same engine code the chores run (memory_v72_checkpoint_index.sync), for the words
part only: search by words reaches every checkpoint as soon as the update finishes. Search by meaning still
fills in later, from the chores, while the search model is loaded: this never loads or asks a search model.

Setup (project_setup.ProjectSetup.apply) runs, in its private Python, for one project at a time:
    python -I -B <app>/pmsetup/checkpoint_search.py --worker --project <folder> --package <engine>
           --seconds N --lock-wait W
and reads one line of JSON: counts, states, codes and times only, never checkpoint text.

The worker keeps the chores' own rules (memory_v65_background._run, _chores and _checkpoint_search), with
the installed release's engine (the project's own engine once it is updated and checked):
- a project the chores could not prepare either is left alone and said so (memory_v72_checkpoint_index.
  blocked: chores off, jobs off, an offline-copy store, which is never opened in place), and so is one with
  checkpoint search switched off (sync says so before it opens anything);
- it holds the chores' own lock for the project (runtime/background/drain.lock, memory_v65_background._lock)
  while it works, so a background step never builds the same index at the same moment. When a background
  step holds it, it waits up to W seconds, then leaves the index to the chores;
- before anything else it checks the store exactly as an API-2 call does (Foundation.background_drain with
  no jobs: migrated, not copied or moved, no restore unfinished, this project and store epoch);
- it reads the continuity store only through the engine's own storage guards (a chat's save waits a moment
  at most, and a read waits for a save in progress) and writes only the index file, in short transactions;
- it stops within N seconds; what is left the chores add later, newest first.
Setup never fails Install / update because of it: whatever happens is one state on the project's line.

row_note() and log_text() say the outcome on the finish page's project line and in the setup log.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

LOCK_WAIT = 10.0          # the most the worker waits for a background step that holds the chores' lock
LOCK_POLL = 0.25
STEPS = 3                 # sync calls at most: a damaged index started again, or one held a moment, is retried
# What Setup keeps from the worker's answer (pmsetup.project_setup keeps the same list): counts, states and codes.
STATES = ('ready', 'building', 'busy', 'blocked', 'switched_off', 'later', 'error')
REASONS = {'chores_off': "its background chores are switched off",
           'jobs_off': "its background jobs are switched off",
           'offline_copy': "its memory is kept as an offline copy, which is never opened in place"}


def _code(error):
    code = str(getattr(error, 'code', None) or type(error).__name__)
    return code if re.fullmatch(r'[A-Za-z0-9_]{1,40}', code) else 'ERROR'


# ------------------------------------------------------------------------------------------------- the worker
def _engine_module(scripts, name):
    """One of the release engine's own modules, loaded by path from its scripts folder as Setup loads the engine
    elsewhere (activate.load), and under its own name, so the engine's own later imports of it find this one."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, os.path.join(scripts, name + '.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _lock(background, folder, wait):
    """The chores' own per-project lock (released by the system if this process ends), waiting at most `wait`
    seconds for a background step that holds it. None when it is still held."""
    ends = time.monotonic() + wait
    while True:
        held = background._lock(folder)
        if held is not None or time.monotonic() >= ends:
            return held
        time.sleep(LOCK_POLL)


def _steps(background, legacy, module, index, memory, ends, out):
    """The chores' checkpoint step (memory_v65_background._checkpoint_search), words only, until `ends`."""
    core = module.Core(legacy, os.path.join(memory, 'memory.sqlite'), direct_io=True)
    core._embedding_warm_up_if_cold = lambda: False        # never a model load from here
    foundation = module.load_module('pm62_foundation', 'memory_v62.py').Foundation(core, vars(module))
    core.deadline = ends
    # The store is checked exactly as an API-2 call checks it, as the chores do first (no job is run).
    with background._storage(core):
        foundation.background_drain([], maximum=1, seconds=max(0.1, ends - time.monotonic()))
    request = {key: foundation.request[key] for key in ('project_id', 'store_epoch')}
    step = None
    for _ in range(STEPS):
        left = ends - time.monotonic()
        if left < index.MIN_STEP_SECONDS:
            break
        reader = foundation._internal_core(left + 2.0)
        reader.request = dict(request)
        reader._embedding_warm_up_if_cold = lambda: False
        with background._storage(reader):
            # model_loaded False: the words part only; vectors stay for the chores while the model is loaded.
            step = index.sync(reader, memory, seconds=left, model_loaded=False)
        out['added'] += step.get('added') or 0
        out['removed'] += step.get('removed') or 0
        if step.get('state') == 'reset':
            continue                        # a damaged index was started again: it is built now
        if step.get('state') == 'busy':
            time.sleep(max(0.0, min(0.5, ends - time.monotonic() - index.MIN_STEP_SECONDS)))
            continue
        break
    if step is None:
        out['state'] = 'later'
        return
    state, code = step.get('state'), step.get('error_code')
    out['checkpoints'] = step.get('checkpoints')
    out['meaning'] = step.get('meaning')
    if state == 'switched_off':
        out['state'] = 'switched_off'
        return
    if state in ('ready', 'building'):
        out['state'] = state
    elif state == 'busy' or code in ('STORAGE_BUSY', 'INDEX_BUSY'):
        out.update(state='busy', error_code=code or 'INDEX_BUSY')
    else:
        out.update(state='error', error_code=code or 'INDEX_ERROR')
    identity = core._provider_identity() if (core.embedding_config or {}).get('mode') != 'off' else None
    found = index.status(memory, identity, request['project_id'], request['store_epoch'])
    if isinstance(found, dict) and 'checkpoints_indexed' in found:
        out.update(indexed=found['checkpoints_indexed'], texts=found['texts'],
                   texts_with_meaning=found.get('texts_with_meaning'))


def build(project, package, seconds, *, lock_wait=LOCK_WAIT):
    """The words part of one project's checkpoint index, for at most about `seconds`. Never raises."""
    started = time.monotonic()
    ends = started + seconds
    out = {'state': 'error', 'checkpoints': None, 'indexed': None, 'added': 0, 'removed': 0, 'texts': None,
           'texts_with_meaning': None, 'meaning': None, 'reason': None, 'error_code': None}
    memory = os.path.join(os.path.abspath(os.fspath(project)), 'project_memory')
    try:
        scripts = os.path.join(os.path.abspath(os.fspath(package)), 'codex-skills-folder', 'project-memory', 'scripts')
        if not os.path.isfile(os.path.join(memory, 'memory.sqlite')):
            out['error_code'] = 'NO_STORE'
        elif not os.path.isfile(os.path.join(scripts, 'memory_v72_checkpoint_index.py')):
            out['error_code'] = 'NO_CHECKPOINT_SEARCH'      # an engine older than 7.2
        else:
            if sys.path[:1] != [scripts]:
                sys.path.insert(0, scripts)                   # the engine finds its own modules, as for the chores
            background = _engine_module(scripts, 'memory_v65_background')
            legacy, module = background._engine()
            index = module.load_module('pm720_checkpoint_index', 'memory_v72_checkpoint_index.py')
            reason = index.blocked(memory, module.read_interface)
            if reason:
                out.update(state='blocked', reason=reason)
            else:
                folder = background._folder(memory)
                os.makedirs(folder, mode=0o700, exist_ok=True)
                held = _lock(background, folder, max(0.0, min(lock_wait, ends - time.monotonic() - 1.0)))
                if held is None:
                    out.update(state='busy', error_code='CHORES_RUNNING')
                else:
                    try:
                        _steps(background, legacy, module, index, memory, ends, out)
                    finally:
                        background._unlock(held)
    except Exception as error:  # noqa: BLE001 - one state and a code; the chores carry on
        code = _code(error)
        out.update(state='busy' if code == 'STORAGE_BUSY' else 'error', error_code=code)
    out['seconds'] = round(time.monotonic() - started, 3)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description="Project Memory Setup: one project's checkpoint search (words).")
    parser.add_argument('--worker', action='store_true', required=True)
    parser.add_argument('--project', required=True)
    parser.add_argument('--package', required=True)
    parser.add_argument('--seconds', type=float, default=20.0)
    parser.add_argument('--lock-wait', type=float, default=LOCK_WAIT)
    args = parser.parse_args(argv)
    seconds = max(0.5, min(args.seconds, 600.0))
    result = build(args.project, args.package, seconds, lock_wait=max(0.0, min(args.lock_wait, seconds)))
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0


# ------------------------------------------------------------------------------------------------- the words
def _count(value):
    return value if type(value) is int and value >= 0 else None


def _seconds(value):
    if type(value) not in (int, float) or value < 0:
        return ''
    return f' in {value:.1f} s' if value < 10 else f' in {round(value)} s'


def row_note(summary):
    """One sentence for the project's line on the finish page, or '' when there is nothing to say."""
    if not isinstance(summary, dict):
        return ''
    state, total, indexed = summary.get('state'), _count(summary.get('checkpoints')), _count(summary.get('indexed'))
    if state == 'ready':
        if not indexed:
            return ''                       # no checkpoints saved here yet
        what = 'its checkpoint' if indexed == 1 else f'all {indexed:,} of its checkpoints'
        texts, meaning = _count(summary.get('texts')), _count(summary.get('texts_with_meaning'))
        if summary.get('meaning') == 'ready' or (texts and meaning is not None and meaning >= texts):
            return f'Search now reaches {what}, by words and by meaning.'
        if summary.get('meaning') == 'model_not_loaded':
            return f'Search by words now reaches {what}; search by meaning catches up while the project is in use.'
        return f'Search by words now reaches {what}.'
    if state == 'building' and indexed is not None and total:
        return (f'Search by words reaches {indexed:,} of its {total:,} checkpoints so far (the newest); the rest '
                'are added while the project is in use.')
    if state == 'blocked':
        return ('Search does not reach its older checkpoints: '
                + REASONS.get(summary.get('reason'), 'its background chores cannot run') + '.')
    if state in ('building', 'busy', 'later', 'error'):
        return 'Its checkpoints are made searchable in the background while the project is in use.'
    return ''


def log_text(summary):
    """The same outcome for the project's line in the setup log (counts and codes only), or None."""
    if not isinstance(summary, dict) or summary.get('state') not in STATES:
        return None
    state, total, indexed = summary['state'], _count(summary.get('checkpoints')), _count(summary.get('indexed'))
    took = _seconds(summary.get('seconds'))
    code = summary.get('error_code') if isinstance(summary.get('error_code'), str) else None
    if state == 'ready':
        if not indexed:
            return f'checkpoint search ready, no checkpoints yet{took}'
        return f'checkpoint search ready, all {indexed:,} checkpoints by words{took}'
    if state == 'building' and indexed is not None and total:
        return f'checkpoint search {indexed:,} of {total:,} checkpoints by words{took}, the rest in the background'
    if state == 'blocked':
        return f'checkpoint search not prepared ({REASONS.get(summary.get("reason"), "background chores cannot run")})'
    if state == 'switched_off':
        return 'checkpoint search is switched off for this project'
    if state == 'busy':
        return 'checkpoint search left to the background chores (its memory was in use' + (f', {code})' if code else ')')
    if state == 'later':
        return 'checkpoint search left to the background chores (no time left in this run)'
    return 'checkpoint search left to the background chores' + (f' ({code})' if code else '')


if __name__ == '__main__':
    raise SystemExit(main())
