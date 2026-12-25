# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F51): a search-model switch, or a fill of search vectors, that Project Memory Setup
could not finish is finished by the project's background chores, a little at a time.

Before 6.6.8 the notes for a new search model got ready only while Setup was open: closed
early, a project stayed on its previous model until the next Install / update. Setup now
leaves runtime/background/search-vectors-plan.json for each project it could not finish
(model names, counts and times only). Each background run (memory_v65_background) takes one
short step:

- switch, while the project still uses its previous model: give the next few notes a vector
  from the planned model (outside any transaction, as Setup's fill does). Once all but a few
  are ready, name the planned model in the project's settings exactly as Setup does: the
  previous settings file is kept in upgrade-audits/, a cut-off the person set stays, Setup's
  own is calibrated for the new model. The project searches with its previous model until
  then, so search by meaning never gets worse on the way.
- prepare, or after the switch: give the notes saved meanwhile a vector from the project's
  own model; when every note has one the plan is removed.

A plan another Setup run overtook (the project now names a third model) is dropped. A step
that would need both models loaded at once on a computer without room for them waits for
Setup. Never raises for a missing or unreadable plan: it is simply not there.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

FORMAT = 1
FOLDER = ('runtime', 'background')
NAME = 'search-vectors-plan.json'
ACTIONS = ('prepare', 'switch')
MAX_BYTES = 4096
DEFAULT_MODEL = 'qwen3-embedding:0.6b'
BASE_CUTOFF = 0.45            # the 0.6B model's cut-off (memory_db.MODEL_PROFILES)
SWITCH_SLACK = 10             # notes saved meanwhile that the catch-up after the switch embeds
SETUP_MARK = '# set by Project Memory Setup'
STEP_SECONDS = 20.0
LOAD_SECONDS = 120.0          # a cold model's first load, waited for once (a cancelled load starts over)
MEMORY_SHARE = 0.5            # both models loaded at once may use at most this share of memory
CODE = re.compile(r'^[a-z][a-z0-9_]{0,40}$')
KEY = re.compile(r'^[0-9a-f]{12}$')
MAX_TOO_LONG = 150            # notes kept out of background steps, by short key (Finish now does them)
NEEDS_SETUP_RECHECK_SECONDS = 1800   # only such notes left: look again every half hour, not every run


def note_key(kind, record_id, version):
    """6.7.1 (W33): a short, content-free key for one version of one note."""
    return hashlib.sha256(f'{kind}\x1f{record_id}\x1f{version}'.encode('utf-8')).hexdigest()[:12]


def _learned(plan):
    """(seconds per note, keys of notes too long for a background step) the plan remembers."""
    per_note = plan.get('seconds_per_note')
    per_note = float(per_note) if type(per_note) in (int, float) and 0 < per_note < 3600 else None
    keys = plan.get('too_long')
    keys = {k for k in keys if isinstance(k, str) and KEY.match(k)} if isinstance(keys, list) else set()
    return per_note, keys


def _remember(plan, result, keys):
    """Keep what this step learned: the time per note and the notes too long for a step."""
    if type(result.get('seconds_per_note')) in (int, float) and result['seconds_per_note'] > 0:
        plan['seconds_per_note'] = round(float(result['seconds_per_note']), 3)
    added = [note_key(*entry) for entry in result.get('too_long') or ()]
    if added:
        merged = list(dict.fromkeys(sorted(keys) + added))[-MAX_TOO_LONG:]
        plan['too_long'] = merged
        plan['too_long_count'] = len(merged)


def path(memory):
    return os.path.join(os.fspath(memory), *FOLDER, NAME)


def _model_name(value):
    return isinstance(value, str) and 0 < len(value) <= 200 and value.strip() == value and '\n' not in value


def read(memory):
    """The plan, or None (none, unreadable, too large, or not a plan this engine knows)."""
    try:
        target = path(memory)
        if os.path.islink(target) or os.path.getsize(target) > MAX_BYTES:
            return None
        with open(target, encoding='utf-8') as stream:
            plan = json.load(stream)
    except (OSError, ValueError):
        return None
    if type(plan) is not dict or plan.get('format') != FORMAT or plan.get('action') not in ACTIONS:
        return None
    if not _model_name(plan.get('model')):
        return None
    if plan.get('previous_model') is not None and not _model_name(plan.get('previous_model')):
        return None
    cutoff = plan.get('setup_cutoff')
    if cutoff is not None and (type(cutoff) not in (int, float) or not -1.0 <= cutoff <= 1.0):
        return None
    if type(plan.get('created_at')) not in (int, float):
        return None
    return plan


def write(memory, plan):
    """Atomically replace the plan (counts, model names and times only)."""
    target = path(memory)
    folder = os.path.dirname(target)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    clean = {k: plan[k] for k in ('format', 'action', 'model', 'previous_model', 'setup_cutoff', 'created_at',
                                  'created_by', 'updated_at', 'ready', 'records', 'last_state', 'switched_at',
                                  'steps', 'seconds_per_note', 'too_long', 'too_long_count') if k in plan}
    raw = json.dumps(clean, sort_keys=True, separators=(',', ':')).encode('utf-8')
    if len(raw) > MAX_BYTES:
        raise ValueError('search vector plan too large')
    temporary = target + '.' + str(os.getpid()) + '.tmp'
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def leave(memory, *, action, model, previous_model=None, setup_cutoff=None, now=None):
    """Setup: hand an unfinished switch or fill to the background chores."""
    if action not in ACTIONS or not _model_name(model):
        raise ValueError('not a search vector plan')
    now = time.time() if now is None else now
    plan = {'format': FORMAT, 'action': action, 'model': model, 'previous_model': previous_model,
            'setup_cutoff': None if setup_cutoff is None else float(setup_cutoff), 'created_at': round(now, 3),
            'created_by': 'setup', 'steps': 0}
    write(memory, plan)
    return plan


def clear(memory):
    try:
        os.unlink(path(memory))
        return True
    except FileNotFoundError:
        return False


# -- the project's settings, read and written exactly as Setup does (pmsetup/search_model.py)
def _config(memory):
    try:
        with open(os.path.join(os.fspath(memory), 'config.yaml'), encoding='utf-8') as stream:
            return stream.read()
    except OSError:
        return None


def project_model(memory):
    """The search model a project's settings name (the engine's default when none)."""
    text = _config(memory)
    if text is None:
        return DEFAULT_MODEL
    block = re.search(r'^embeddings:\s*\n((?:[ \t]+.*\n?)*)', text, re.M)
    if block:
        found = re.search(r'^[ \t]+model:\s*["\']?([^"\'\n#]+?)["\']?\s*(?:#.*)?$', block.group(1), re.M)
        if found:
            return found.group(1).strip()
    return DEFAULT_MODEL


def project_cutoff(memory, *, owner=False):
    """The cut-off a project's settings name, or None; with owner=True also who set it:
    'setup' (Setup's own line, marked so) or 'person' (anything else is the person's)."""
    text = _config(memory) or ''
    block = re.search(r'^embeddings:\s*\n((?:[ \t]+.*\n?)*)', text, re.M)
    found = block and re.search(r'^[ \t]+vector_min_cos:\s*([0-9.]+)(.*)$', block.group(1), re.M)
    try:
        value = float(found.group(1)) if found else None
    except ValueError:
        value = None
    if not owner:
        return value
    return value, (None if value is None else 'setup' if SETUP_MARK in found.group(2) else 'person')


def set_project_model(memory, model, cutoff=None, *, backup_dir=None, stamp=None):
    """Name `model` (and its cut-off, when given) in the project's settings. Everything else in
    the file is kept byte for byte; the previous file is copied to `backup_dir` first."""
    target = os.path.join(os.fspath(memory), 'config.yaml')
    old = _config(memory) or ''
    lines = old.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if re.match(r'^embeddings:\s*(#.*)?$', line.rstrip('\n'))), None)
    if start is None:
        if lines and not lines[-1].endswith('\n'):
            lines[-1] += '\n'
        lines += ['embeddings:\n', '  mode: auto\n']
        start = len(lines) - 2
    end = start + 1
    while end < len(lines) and (lines[end].startswith((' ', '\t')) or not lines[end].strip()):
        end += 1
    block = lines[start + 1:end]

    def put(key, value):
        rendered = f'  {key}: {value}\n'
        for i, line in enumerate(block):
            if re.match(rf'^[ \t]+{key}:', line):
                block[i] = rendered
                return
        insert = len(block)
        while insert and not block[insert - 1].strip():
            insert -= 1
        block.insert(insert, rendered)
    put('model', json.dumps(model))
    if cutoff is not None:
        put('vector_min_cos', f'{float(cutoff):.3f}  {SETUP_MARK} for {model}')
    new = ''.join(lines[:start + 1] + block + lines[end:])
    if new == old:
        return None
    saved = None
    if backup_dir is not None and old:
        os.makedirs(backup_dir, exist_ok=True)
        saved = os.path.join(os.fspath(backup_dir), f'config-{stamp or time.strftime("%Y%m%d-%H%M%S")}.yaml')
        with open(saved, 'w', encoding='utf-8') as stream:
            stream.write(old)
    temporary = target + '.' + str(os.getpid()) + '.tmp'
    with open(temporary, 'wb') as stream:
        stream.write(new.encode('utf-8'))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, target)
    return {'backup': saved, 'model': model, 'cutoff': cutoff}


# -- one background step
def room_for_both(L, previous, model):
    """True unless this computer is known to lack memory for both models loaded at once."""
    total = L.total_memory_bytes() if hasattr(L, 'total_memory_bytes') else None
    profiles = getattr(L, 'MODEL_PROFILES', {})
    sizes = [profiles.get(name, {}).get('loaded_gb') for name in (previous, model)]
    if not total or None in sizes:
        return True
    return sum(sizes) * 1024 ** 3 <= MEMORY_SHARE * total


def _load(core, model):
    """Wait once for a cold model to load (a request that gives up mid-load cancels the load)."""
    L = core.L
    if core.provider or not hasattr(L, 'embedding_model_state'):
        return 'provided'
    config = core.embedding_config
    state, _ = L.embedding_model_state(config['endpoint'], model)
    if state != 'cold':
        return state
    try:
        out = L._http_json(config['endpoint'].rstrip('/') + '/api/embed', L.embed_request(model, []), LOAD_SECONDS)
        return 'loaded' if isinstance(out, dict) and not out.get('error') else 'unavailable'
    except Exception:  # noqa: BLE001 - the fill below reports the model as unavailable
        return 'unavailable'


def _code(value):
    return value if isinstance(value, str) and CODE.fullmatch(value) else None


class _Keys(frozenset):
    """The notes a step leaves out, matched by short key (fill tests membership with (kind, id, version))."""

    def __contains__(self, entry):
        return frozenset.__contains__(self, note_key(*entry) if isinstance(entry, tuple) else entry)


def _excluded(keys):
    return _Keys(keys) if keys else None


def _counts(fill, core, result, model=None):
    """Coverage after a step from the fill's own survey, without reading every note again (a full
    survey takes seconds on a slow computer); the full survey only when the fill did not report it."""
    if all(type(result.get(k)) is int for k in ('already_searchable', 'records', 'missing', 'published')):
        searchable = min(result['records'], result['already_searchable'] + result['published'])
        return {'searchable': searchable, 'records': result['records'], 'missing': result['records'] - searchable}
    return fill.coverage(core, model=model) if model else fill.coverage(core)


def step(core, memory, fill, *, seconds=STEP_SECONDS, batch=8, version='engine', stop=None, now=None):
    """One background step of the plan. Returns a counts-only summary, or None without a plan.
    `fill` is this engine's memory_v65_vector_fill module; `core` a Core on this store."""
    plan = read(memory)
    if plan is None:
        return None
    now = time.time() if now is None else now
    current = project_model(memory)
    summary = {'action': plan['action'], 'model': plan['model']}
    if (plan.get('last_state') == 'needs_setup' and type(plan.get('updated_at')) in (int, float)
            and 0 <= now - plan['updated_at'] < NEEDS_SETUP_RECHECK_SECONDS):
        # 6.7.1 (W33): only notes too long for a background step are left; Finish now does them.
        return dict(summary, state='needs_setup')
    plan['steps'] = int(plan.get('steps') or 0) + 1
    fill.ready(core, 5)
    if core.embedding_config.get('mode') == 'off':
        # Search by meaning was switched off for this project since: nothing is left to prepare.
        clear(memory)
        return dict(summary, state='off')
    if plan['action'] == 'switch' and current != plan['model']:
        if plan.get('previous_model') and current != plan['previous_model']:
            # Setup or the person chose another model since: this plan is overtaken.
            clear(memory)
            return dict(summary, state='superseded')
        if not room_for_both(core.L, current, plan['model']):
            plan.update(updated_at=round(now, 3), last_state='waits_for_setup')
            write(memory, plan)
            return dict(summary, state='waits_for_setup')
        loaded = _load(core, plan['model'])
        per_note, keys = _learned(plan)
        result = fill.fill(core, model=plan['model'], seconds=seconds, batch=batch, stop=stop,
                           per_note=per_note, exclude=_excluded(keys))
        _remember(plan, result, keys)
        ready = _counts(fill, core, result, model=plan['model'])
        summary.update(published=result.get('published', 0), ready=ready['searchable'], records=ready['records'],
                       load=loaded)
        if result['state'] == 'complete' and ready['missing'] <= max(SWITCH_SLACK, ready['records'] // 50):
            own, owner = project_cutoff(memory, owner=True)
            setup_cutoff = plan.get('setup_cutoff')
            keep_own = owner == 'person' and (setup_cutoff is None or abs(own - setup_cutoff) > 1e-6)
            cutoff = BASE_CUTOFF if plan['model'] == DEFAULT_MODEL else None
            calibration = None
            if not keep_own and plan['model'] != DEFAULT_MODEL:
                base = fill.identity(core, model=DEFAULT_MODEL)
                calibration = fill.calibrate_cutoff(core, base, BASE_CUTOFF, model=plan['model'])
                cutoff = calibration['cutoff'] if calibration else None
            if project_model(memory) != current:
                # The settings changed while the vectors were made: the next step decides again.
                return dict(summary, state='configuration_changed')
            stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime(now))
            set_project_model(memory, plan['model'], None if keep_own else cutoff,
                              backup_dir=os.path.join(os.fspath(memory), 'upgrade-audits',
                                                      f'{version}-search-model-{stamp}'), stamp=stamp)
            plan.update(action='prepare', previous_model=current, switched_at=round(now, 3),
                        updated_at=round(now, 3), last_state='switched', ready=ready['searchable'],
                        records=ready['records'])
            write(memory, plan)
            return dict(summary, state='switched', cutoff=None if keep_own else cutoff,
                        own_cutoff_kept=own if keep_own else None, calibrated=calibration is not None)
        plan.update(updated_at=round(now, 3), last_state=_code(result.get('state')), ready=ready['searchable'],
                    records=ready['records'])
        write(memory, plan)
        return dict(summary, state=_code(result.get('state')) or 'stopped')
    # prepare (or the catch-up after a switch): the project's own model.
    loaded = _load(core, current)
    per_note, keys = _learned(plan)
    result = fill.fill(core, model=None, seconds=seconds, batch=batch, stop=stop,
                       per_note=per_note, exclude=_excluded(keys))
    _remember(plan, result, keys)
    ready = _counts(fill, core, result)
    summary.update(model=current, published=result.get('published', 0), ready=ready['searchable'],
                   records=ready['records'], load=loaded)
    if result['state'] in ('complete', 'off') and ready['missing'] == 0:
        clear(memory)
        return dict(summary, state='done')
    state = _code(result.get('state'))
    if result['state'] == 'complete' and 0 < ready['missing'] <= len(plan.get('too_long') or ()):
        state = 'needs_setup'      # 6.7.1 (W33): every note left is too long for a step on this computer
    plan.update(updated_at=round(now, 3), last_state=state, ready=ready['searchable'], records=ready['records'])
    write(memory, plan)
    return dict(summary, state=state or 'stopped')


HEAL_EVERY_SECONDS = 1800
HEAL_STAMP = 'search-vectors-checked'


def _heal_due(memory, now):
    try:
        when = os.stat(os.path.join(os.fspath(memory), *FOLDER, HEAL_STAMP)).st_mtime
    except OSError:
        return True
    return now - when >= HEAL_EVERY_SECONDS or when - now > 60


def _heal_stamp(memory, now):
    target = os.path.join(os.fspath(memory), *FOLDER, HEAL_STAMP)
    try:
        os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
        with open(target, 'a'):
            pass
        os.utime(target, (now, now))
    except OSError:
        pass


def heal(core, memory, fill, *, seconds=10.0, batch=8, stop=None, now=None):
    """Notes whose own embedding job gave up (the search model was not running when they were
    saved) get their vector later, while the project's model is loaded anyway: it never
    starts a model for this. Looks at most every 30 minutes, and only when such a job exists.
    Returns a counts-only summary, or None when there was nothing to look at."""
    now = time.time() if now is None else now
    if read(memory) is not None or not _heal_due(memory, now):
        return None
    fill.ready(core, 5)
    with fill.storage(core), core.connection(maintenance=True) as conn:
        given_up = conn.execute("SELECT count(*) FROM pm_jobs WHERE kind='embedding' AND state='failed'").fetchone()[0]
    if not given_up:
        _heal_stamp(memory, now)
        return None
    config = core.embedding_config
    if config.get('mode') == 'off':
        _heal_stamp(memory, now)
        return None
    if not core.provider:
        state, _ = core.L.embedding_model_state(config['endpoint'], config['model'])
        if state != 'warm':
            return {'state': 'model_not_loaded', 'given_up_jobs': given_up}
    _heal_stamp(memory, now)
    result = fill.fill(core, seconds=seconds, batch=batch, stop=stop)
    if result['state'] != 'complete':
        # Not finished: look again at the next run rather than in 30 minutes.
        try:
            os.unlink(os.path.join(os.fspath(memory), *FOLDER, HEAL_STAMP))
        except OSError:
            pass
    return {'state': _code(result.get('state')) or 'stopped', 'published': result.get('published', 0),
            'given_up_jobs': given_up, 'model': config['model']}


def describe(memory):
    """One plain line for the health report and Setup, or None without a plan."""
    plan = read(memory)
    if plan is None:
        return None
    ready, records = plan.get('ready'), plan.get('records')
    counts = f'{ready:,} of {records:,} notes ready' if type(ready) is int and type(records) is int else 'notes'
    if plan['action'] == 'switch':
        return (f'Switching search to {plan["model"]}: {counts}; the rest are prepared in the background while '
                f'this project is in use, and the project keeps its current model until they are.')
    return f'Preparing notes for search by meaning in the background: {counts}.'
