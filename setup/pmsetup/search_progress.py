# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.1 (W29): how far a project's notes are with search by meaning, shown while Setup is open.

Setup prepares notes for search by meaning while it runs. What it cannot finish it hands to the
project's background chores (6.6.8, F51), which prepare a few notes at a time while the project
is in use. Until now nothing showed how far they had got.

This reads the two small files the chores keep in the project's notebook folder:
runtime/background/search-vectors-plan.json (there only while notes are still to prepare) and
runtime/background/status.json (the last background run). Both hold counts, model names and
times only. It never opens the project's store, so Setup can read it every few seconds while
chats are saving. Anything missing, too large, linked or not understood reads as "not known".
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time

FOLDER = ('project_memory', 'runtime', 'background')
PLAN, STATUS = 'search-vectors-plan.json', 'status.json'
MAX_PLAN_BYTES, MAX_STATUS_BYTES = 4096, 65536
ACTIONS = ('prepare', 'switch')
CODE = re.compile(r'^[A-Za-z0-9_]{1,64}$')
UNFINISHED = ('preparing', 'switching', 'waits_for_setup', 'model_unavailable', 'needs_setup')
STOPPED_WORDS = {
    'stopped': 'stopped; what was done is kept',
    'too_slow': 'the search model took too long to answer; what was done is kept',
    'time_up': 'out of time here; the rest carries on in the background',
    'model_unavailable': 'the search model stopped answering; what was done is kept',
    'storage_busy': 'the project was busy saving; try again in a minute',
    'configuration_changed': "the project's search settings changed meanwhile; try again",
}


def _model_name(value):
    return isinstance(value, str) and 0 < len(value) <= 200 and value.strip() == value and '\n' not in value


def _count(value):
    return value if type(value) is int and 0 <= value <= 10 ** 9 else None


def _time(value):
    return float(value) if type(value) in (int, float) and 0 < value < 10 ** 11 else None


def _read_json(path, limit):
    """A small JSON object from `path`, or None. Never follows a link."""
    try:
        if path.is_symlink():
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0))
        with os.fdopen(fd, 'rb') as stream:
            raw = stream.read(limit + 1)
    except OSError:
        return None
    if len(raw) > limit:
        return None
    try:
        value = json.loads(raw.decode('utf-8'))
    except ValueError:
        return None
    return value if type(value) is dict else None


def _search_off(memory):
    """True when the project's settings turn search by meaning off (mode: off)."""
    try:
        text = (memory / 'config.yaml').read_text(encoding='utf-8')
    except (OSError, ValueError):
        return False
    block = re.search(r'^embeddings:\s*\n((?:[ \t]+.*\n?)*)', text, re.M)
    found = block and re.search(r'^[ \t]+mode:\s*["\']?([A-Za-z]+)', block.group(1), re.M)
    return bool(found) and found.group(1).lower() == 'off'


def _plan(folder):
    plan = _read_json(folder / PLAN, MAX_PLAN_BYTES)
    if plan is None or plan.get('format') != 1 or plan.get('action') not in ACTIONS or not _model_name(plan.get('model')):
        return None
    previous = plan.get('previous_model')
    cutoff = plan.get('setup_cutoff')
    return {'action': plan['action'], 'model': plan['model'],
            'previous_model': previous if _model_name(previous) else None,
            'setup_cutoff': float(cutoff) if type(cutoff) in (int, float) and -1.0 <= cutoff <= 1.0 else None,
            'ready': _count(plan.get('ready')), 'records': _count(plan.get('records')),
            'created_at': _time(plan.get('created_at')), 'updated_at': _time(plan.get('updated_at')),
            'switched_at': _time(plan.get('switched_at')), 'steps': _count(plan.get('steps')),
            'too_long_count': _count(plan.get('too_long_count')),
            'last_state': plan['last_state'] if isinstance(plan.get('last_state'), str) and CODE.match(plan['last_state']) else None}


def _status(folder):
    status = _read_json(folder / STATUS, MAX_STATUS_BYTES)
    if status is None or status.get('format') != 1:
        return None
    vectors = status.get('search_vectors') if type(status.get('search_vectors')) is dict else {}

    def code(value):
        return value if isinstance(value, str) and CODE.match(value) else None
    finished = status.get('finished_at_ms')
    interval = status.get('interval_seconds')
    return {'result': code(status.get('result')), 'reason': code(status.get('reason')),
            'error_code': code(status.get('error_code')),
            'finished_at': finished / 1000 if type(finished) is int and finished > 0 else None,
            'interval_seconds': interval if type(interval) is int and 0 < interval <= 86400 else None,
            'vectors_state': code(vectors.get('state')), 'vectors_error': code(vectors.get('error_code'))}


def progress(project):
    """How far `project`'s notes are with search by meaning, or None when it has no notebook.

    state: 'ready' (nothing left from Setup), 'off', 'preparing', 'switching', 'waits_for_setup'
    or 'model_unavailable'; with the plan's model names and counts when known."""
    project = Path(project)
    memory = project / 'project_memory'
    try:
        if memory.is_symlink() or not (memory / 'memory.sqlite').is_file():
            return None
    except OSError:
        return None
    folder = project.joinpath(*FOLDER)
    plan = _plan(folder)
    status = _status(folder)
    if plan is None:
        state = 'off' if _search_off(memory) else 'ready'
        return {'state': state, 'project': str(project), 'status': status}
    if plan['last_state'] == 'waits_for_setup':
        state = 'waits_for_setup'
    elif plan['last_state'] == 'model_unavailable':
        state = 'model_unavailable'
    elif plan['last_state'] == 'needs_setup':
        state = 'needs_setup'      # 6.7.1 (W33): only notes too long for the background are left
    elif plan['action'] == 'switch':
        state = 'switching'
    else:
        state = 'preparing'
    return dict(plan, state=state, project=str(project), status=status)


def unfinished(entry):
    return bool(entry) and entry.get('state') in UNFINISHED


def model_name(model):
    from .search_model import BY_ID
    return BY_ID.get(model, {}).get('name', model)


def ago(when, now=None):
    """'just now', '3 min ago', '2 h ago', 'yesterday', '4 days ago'."""
    if when is None:
        return None
    seconds = max(0.0, (time.time() if now is None else now) - when)
    if seconds < 60:
        return 'just now'
    if seconds < 3600:
        return f'{int(seconds // 60)} min ago'
    if seconds < 86400:
        return f'{int(seconds // 3600)} h ago'
    days = int(seconds // 86400)
    return 'yesterday' if days == 1 else f'{days} days ago'


def counts_text(entry):
    """The short line beside the progress bar."""
    ready, records = entry.get('ready'), entry.get('records')
    if ready is None or records is None:
        return 'Waiting for the first step'
    return f'{min(ready, records):,} of {records:,} notes ready'


def fraction(entry):
    ready, records = entry.get('ready'), entry.get('records')
    if ready is None or not records:
        return None
    return max(0.0, min(1.0, ready / records))


GENERAL = ('Setup hands over the notes it could not finish. They get ready a little at a time, every couple of '
           'minutes while you use the project in Codex, Claude Code or Cowork. Finish now does the rest here, at full '
           'speed.')
RUNNING = 'Preparing here now. You can keep working; Stop keeps what is done and the rest carries on in the background.'


def detail_text(entry, now=None):
    """What is particular to this project, under its bar (GENERAL says what moves every project on)."""
    state = entry.get('state')
    status = entry.get('status') or {}
    lines = []
    if state == 'switching':
        lines.append(f'Switching search to {model_name(entry["model"])}. Until every note is ready this project keeps '
                     f'searching with {model_name(entry.get("previous_model") or "its current model")}.')
    if state == 'waits_for_setup':
        lines.append('This computer has not got enough free memory to switch search models in the background. '
                     'Finish now does it here.')
    elif state == 'model_unavailable':
        lines.append('Paused: the search model was not running at the last step. Finish now starts it and carries on.')
    elif state == 'needs_setup':
        lines.append('The notes left are too long to prepare in the background on this computer. '
                     'Finish now does them here.')
    elif status.get('result') == 'skipped' and status.get('reason') in ('switched_off', 'jobs_disabled'):
        lines.append('Background work is switched off for this project, so only Finish now moves this on.')
    elif status.get('vectors_state') == 'error' or status.get('result') == 'error':
        code = status.get('vectors_error') or status.get('error_code')
        lines.append('The last background step hit a problem' + (f' ({code})' if code else '') +
                     '; it tries again later. Finish now may get further.')
    elif (status.get('interval_seconds') or 120) > 180:
        lines.append(f'In this project it moves on about every {round(status["interval_seconds"] / 60)} minutes '
                     'while the project is in use.')
    long_notes = entry.get('too_long_count')
    if long_notes and state != 'needs_setup':
        lines.append(f'{long_notes:,} {"note is" if long_notes == 1 else "notes are"} too long for the background on '
                     'this computer; Finish now does them here.')
    last = ago(entry.get('updated_at'), now)
    if last:
        lines.append(f'Last step {last}.')
    return ' '.join(lines)


def finished_text(name, outcome):
    """What Finish now says for one project afterwards (outcome: search_vectors.summary)."""
    state = outcome.get('state')
    ready, records = outcome.get('ready'), outcome.get('records')
    counts = f'{ready:,} of {records:,} notes ready' if type(ready) is int and type(records) is int else None
    if state == 'ready':
        return f'{name}: every note is ready for search by meaning.'
    if state == 'off':
        return f'{name}: search by meaning is off for this project.'
    if state == 'switch_pending':
        return f'{name}: {counts or "not all notes ready"} for {model_name(outcome.get("model"))}; it keeps its current model until all are.'
    why = STOPPED_WORDS.get(outcome.get('stopped'), 'not finished; the rest carries on in the background')
    return f'{name}: {counts + ", " if counts else ""}{why}.'
