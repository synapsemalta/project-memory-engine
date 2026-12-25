# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Search vectors for one project (6.6.7: F47 and the F28 safe switch), in Setup's private Python.

Setup runs:  python -I -B -u <app>/pmsetup/search_vectors.py --worker --project <folder>
                 [--model M] [--seconds N] [--setup-cutoff X] {status|prepare|switch}
and reads one JSON object per line: progress events, then {"event": "result", ...} or
{"event": "error", ...}. The engine is the installed release's (the project's own version).

- status: how many saved notes search by meaning can find with the project's model (or --model).
- prepare: give every saved note a vector from --model (default: the project's own model), newest
  first, for at most --seconds. The project keeps searching with its own model meanwhile.
- switch: prepare for --model; only when every note has one, name --model in the project's
  settings (the previous file is kept in upgrade-audits/), with a cut-off calibrated against the
  0.6B model's (the person's own cut-off is kept), then fill the few notes saved meanwhile.
  Stopped or out of time before that, the project stays on its previous model; the next run
  continues where this one stopped.
- 6.6.8 (F51): prepare and switch first leave a plan for the project's background chores
  (runtime/background/search-vectors-plan.json in the project's own engine: model names, counts
  and times only) and remove it once every note is ready. Stopped, out of time, or closed, the
  rest is prepared in the background while the project is in use, a little at a time, and a
  switch happens there exactly as here. While this worker runs it holds the chores' lock, so the
  two never prepare the same notes at once.

Counts, model names and times only are printed; note text goes only to the local model.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import signal
import sys
import threading
import time

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pmsetup import ENGINE_VERSION
from pmsetup.search_model import DEFAULT_MODEL, project_cutoff, project_model, set_project_model
from pmsetup.system import SetupError, plain

BASE_CUTOFF = 0.45   # the 0.6B model's cut-off (memory_db.MODEL_PROFILES)
SWITCH_SLACK = 10    # notes saved during the preparation that the catch-up after the switch embeds


def release_package(release=None):
    release = release or Path(__file__).resolve().parents[2]
    packages = list((release / 'package').glob('*'))
    if len(packages) != 1:
        raise SetupError('PACKAGE_MISSING', 'The verified release package was not found.',
                         'Reopen Project Memory Setup and run diagnostics.')
    return packages[0]


class Project:
    """One project's store, opened with the installed engine (as activate.core_for does)."""

    def __init__(self, package, folder):
        self.package = Path(package)
        self.folder = plain(Path(folder))
        self.memory = self.folder / 'project_memory'
        if not (self.memory / 'memory.sqlite').is_file():
            raise SetupError('PROJECT_NOT_SET_UP', f'{self.folder.name} has no Project Memory store yet.',
                             'Set the project up first; search vectors come after.')
        import activate
        activate.admit_project_storage(self.package, self.memory)
        self._activate = activate
        scripts = self.package / 'codex-skills-folder/project-memory/scripts'
        self.fill = activate.load('pm_setup_vector_fill', scripts / 'memory_v65_vector_fill.py')
        # 6.6.8 (F51): the project's engine hands unfinished work to its background chores.
        plan_path = scripts / 'memory_v65_search_plan.py'
        self.plans = activate.load('pm_setup_search_plan', plan_path) if plan_path.is_file() else None
        background_path = scripts / 'memory_v65_background.py'
        self.background = activate.load('pm_setup_background', background_path) if background_path.is_file() else None
        self._core = None

    def core(self):
        # One engine for the whole run; each step re-reads the project's settings itself.
        if self._core is None:
            self._core = self._activate.core_for(self.package, self.memory)
        return self._core


def status(project, model=None):
    return project.fill.coverage(project.core(), model=model)


def prepare(project, *, model=None, seconds=600, emit=None, stop=None):
    return project.fill.fill(project.core(), model=model, seconds=seconds, progress=emit, stop=stop)


def switch(project, model, *, seconds=1800, emit=None, stop=None, setup_cutoff=None, stamp=None):
    """Prepare `model`'s vectors, then switch the project's settings to it when all are ready."""
    emit = emit or (lambda value: None)
    started = time.monotonic()
    previous = project_model(project.memory)
    if previous == model:
        result = prepare(project, model=None, seconds=seconds, emit=emit, stop=stop)
        return {'state': 'already_using', 'model': model, 'previous_model': previous, 'prepare': result}
    ahead = prepare(project, model=model, seconds=seconds, emit=emit, stop=stop)
    ready = status(project, model)
    # Notes saved while this ran were embedded with the current model; a handful are caught up
    # right after the switch, so they never hold it back while the person keeps working.
    if ahead['state'] not in ('complete',) or ready['missing'] > max(SWITCH_SLACK, ready['records'] // 50):
        return {'state': 'not_switched', 'model': model, 'previous_model': previous, 'prepare': ahead,
                'ready': ready['searchable'], 'records': ready['records'],
                'line': (f'{ready["searchable"]} of {ready["records"]} notes are ready for {model}; the project keeps '
                         f'{previous} until the rest are, which are prepared in the background while the project is in use.')}
    # A cut-off the person set stays; Setup's own (marked in the file, or the value Setup
    # recorded) is replaced by one calibrated for the new model.
    own, owner = project_cutoff(project.memory, owner=True)
    keep_own = owner == 'person' and (setup_cutoff is None or abs(own - setup_cutoff) > 1e-6)
    calibration = None
    cutoff = BASE_CUTOFF if model == DEFAULT_MODEL else None
    if not keep_own and model != DEFAULT_MODEL:
        base = project.fill.identity(project.core(), model=DEFAULT_MODEL)
        calibration = project.fill.calibrate_cutoff(project.core(), base, BASE_CUTOFF, model=model)
        cutoff = calibration['cutoff'] if calibration else None
    stamp = stamp or time.strftime('%Y%m%d-%H%M%S')
    written = set_project_model(project.memory, model, None if keep_own else cutoff,
                                backup_dir=project.memory / 'upgrade-audits' / f'{ENGINE_VERSION}-search-model-{stamp}',
                                stamp=stamp)
    left = max(30.0, seconds - (time.monotonic() - started))
    catch_up = prepare(project, model=None, seconds=left, emit=emit, stop=stop)
    after = status(project)
    return {'state': 'switched', 'model': model, 'previous_model': previous, 'prepare': ahead,
            'catch_up': catch_up, 'settings': written, 'cutoff': None if keep_own else cutoff,
            'own_cutoff_kept': own if keep_own else None, 'calibration': calibration,
            'searchable': after['searchable'], 'records': after['records'], 'line': after['line']}


class WorkerFailed(SetupError):
    pass


def finished(action, result):
    """True when every note is ready for the project's (new) model: nothing to hand over."""
    state = result.get('state')
    if action == 'prepare':
        return state in ('complete', 'off') and result.get('to_fill', 0) == result.get('published', 0) + result.get('skipped', 0) \
            and not result.get('skipped')
    if state == 'already_using':
        return finished('prepare', result.get('prepare') or {})
    if state == 'switched':
        catch_up = result.get('catch_up') or {}
        return catch_up.get('state') in ('complete', 'off') and result.get('searchable') == result.get('records')
    return False


def result_counts(result):
    """6.7.1 (W29): (ready, records) for the plan's model that a worker result shows, or None."""
    state = result.get('state')
    if state == 'already_using':
        return result_counts(result.get('prepare') or {})
    if state == 'not_switched':
        ready, records = result.get('ready'), result.get('records')
    elif state == 'switched':
        ready, records = result.get('searchable'), result.get('records')
    elif 'already_searchable' in result:
        ready, records = result.get('already_searchable', 0) + result.get('published', 0), result.get('records')
    else:
        return None
    if type(ready) is int and type(records) is int and 0 <= ready:
        return min(ready, records), records
    return None


def note_counts(plans, memory, counts, when=None):
    """6.7.1 (W29): write how many notes are ready into the plan, so Setup's progress card shows
    numbers straight away instead of waiting for the first background step. Counts only."""
    if plans is None or counts is None:
        return
    try:
        plan = plans.read(memory)
        if plan is not None:
            plan.update(ready=counts[0], records=counts[1], updated_at=round(time.time() if when is None else when, 3))
            plans.write(memory, plan)
    except (OSError, ValueError):
        pass


@contextlib.contextmanager
def handed_over(project, action, model, setup_cutoff):
    """6.6.8 (F51): leave the background chores a plan before the work starts (so a Setup that is
    closed or stopped mid-way still hands the rest over), hold the chores' lock while this runs,
    and remove the plan once every note is ready. Yields hand_over(result).
    6.7.1 (W29): the plan keeps the counts it had (same model) and gets this run's at the end."""
    plans, memory = project.plans, project.memory
    held = None
    outcome = {}
    if plans is not None:
        current = project_model(memory)
        target = model or current
        try:
            old = plans.read(memory)
        except (OSError, ValueError):
            old = None
        try:
            if action in ('switch', 'plan') and target != current:
                plans.leave(memory, action='switch', model=target, previous_model=current, setup_cutoff=setup_cutoff)
            else:
                plans.leave(memory, action='prepare', model=current)
        except (OSError, ValueError):
            plans = None              # no plan, no harm: Setup's next run continues as in 6.6.7
        if plans is not None and old is not None and old.get('model') == target and \
                type(old.get('ready')) is int and type(old.get('records')) is int:
            note_counts(plans, memory, (old['ready'], old['records']), old.get('updated_at'))
        if project.background is not None:
            try:
                folder = memory / 'runtime' / 'background'
                folder.mkdir(parents=True, exist_ok=True)
                held = project.background._lock(str(folder))
            except OSError:
                held = None

    def hand_over(result):
        outcome['result'] = result
    try:
        yield hand_over
    finally:
        if held is not None:
            project.background._unlock(held)
        if plans is not None and 'result' in outcome:
            result = outcome['result']
            try:
                if finished(action, result):
                    plans.clear(memory)
                elif result.get('state') == 'switched':
                    # Switched; only notes saved meanwhile are left: the chores catch them up.
                    plans.leave(memory, action='prepare', model=project_model(memory))
                    note_counts(plans, memory, result_counts(result))
                else:
                    note_counts(plans, memory, result_counts(result))
            except (OSError, ValueError):
                pass


def run_worker(loc, project, action, *, model=None, seconds=600, setup_cutoff=None, on_event=None, cancel=None,
               popen=None, limit=None, package=None):
    """Run the worker for one project in Setup's private Python; stream its events to on_event.
    Cancelling asks the worker to stop after the batch in hand (its work so far is kept)."""
    import queue
    import subprocess
    python = loc.interpreter
    worker = loc.release / 'app/pmsetup/search_vectors.py'
    import tempfile
    stop_file = Path(tempfile.gettempdir()) / f'pm-search-vectors-stop-{os.getpid()}-{threading.get_ident()}-{time.time_ns()}'
    command = [str(python), '-I', '-B', '-u', str(worker), '--worker', '--project', str(project),
               '--package', str(package or release_package(loc.release)), '--seconds', str(int(seconds)),
               '--stop-file', str(stop_file)]
    if model:
        command += ['--model', model]
    if setup_cutoff is not None:
        command += ['--setup-cutoff', repr(float(setup_cutoff))]
    command.append(action)
    process = (popen or subprocess.Popen)(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding='utf-8', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    events = queue.Queue()
    hint = []

    def read_out():
        try:
            for line in process.stdout:
                if len(line) > 65536:
                    events.put({'event': 'protocol_error'}); break
                try:
                    events.put(json.loads(line))
                except ValueError:
                    events.put({'event': 'protocol_error'}); break
        finally:
            events.put(None)

    def read_err():
        for line in process.stderr:
            if sum(len(x) for x in hint) < 4096:
                hint.append(line[:1024])
    readers = [threading.Thread(target=read_out, daemon=True), threading.Thread(target=read_err, daemon=True)]
    for reader in readers:
        reader.start()
    deadline = time.monotonic() + seconds + (limit or 600)
    asked_to_stop = False
    result = failure = None
    try:
        while True:
            if cancel is not None and cancel.is_set() and not asked_to_stop:
                # The worker finishes the batch in hand, keeps it and reports (on Windows too,
                # where terminating a process gives it no chance to finish its write).
                asked_to_stop = True
                stop_file.write_text('stop', encoding='utf-8')
            if time.monotonic() > deadline:
                raise WorkerFailed('SEARCH_VECTORS_TIMEOUT', 'Preparing search vectors took longer than expected.',
                                   'Your notes are unchanged; the rest are prepared in the background while the project is in use.')
            try:
                packet = events.get(timeout=.2)
            except Exception:  # queue.Empty
                continue
            if packet is None:
                break
            if not isinstance(packet, dict) or packet.get('event') == 'protocol_error':
                raise WorkerFailed('SEARCH_VECTORS_RESPONSE', 'The search vector helper answered unexpectedly.')
            if packet.get('event') == 'result':
                result = packet.get('result')
            elif packet.get('event') == 'error':
                failure = packet
            elif on_event is not None:
                on_event(packet)
        process.wait(timeout=30)
        if failure:
            raise WorkerFailed(failure.get('code', 'SEARCH_VECTORS'), failure.get('message', 'Search vectors failed.'),
                               failure.get('remedy', 'Run diagnostics; the project and its notes are unchanged.'))
        if not isinstance(result, dict):
            raise WorkerFailed('SEARCH_VECTORS_FAILED', 'The search vector helper stopped without a result.',
                               'Run diagnostics. ' + (''.join(hint)[-300:] if hint else ''))
        return result
    finally:
        try:
            stop_file.unlink()
        except OSError:
            pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except Exception:  # subprocess.TimeoutExpired
                process.kill(); process.wait(timeout=5)
        for reader in readers:
            reader.join(timeout=1)


def summary(result):
    """What the finish page says about one project's search vectors."""
    state = result.get('state')
    if state in ('switched', 'already_using'):
        inner = result.get('prepare') or {}
        records = result.get('records', inner.get('records'))
        searchable = result.get('searchable')
        if searchable is None:
            searchable = inner.get('already_searchable', 0) + inner.get('published', 0)
        return {'state': 'ready' if records is not None and searchable >= records else 'partly_ready',
                'model': result['model'], 'switched': state == 'switched', 'records': records, 'ready': searchable,
                'cutoff': result.get('cutoff'), 'own_cutoff_kept': result.get('own_cutoff_kept')}
    if state == 'not_switched':
        return {'state': 'switch_pending', 'model': result['model'], 'previous_model': result['previous_model'],
                'records': result.get('records'), 'ready': result.get('ready')}
    records = result.get('records', 0)
    ready = result.get('already_searchable', 0) + result.get('published', 0)
    return {'state': 'ready' if state == 'complete' else 'off' if state == 'off' else 'partly_ready',
            'model': result.get('model'), 'records': records, 'ready': ready, 'stopped': state}


# 7.8.0: Install / update never waits for the notes. It prepares here for at most this long in all (each project a
# share, at least MIN_SHARE_SECONDS), then hands the rest to each project's background chores: search by keywords
# works meanwhile, the progress card shows each project's count and time left, and Finish now does the rest here at
# full speed. On a computer without a capable graphics card preparing takes about a second per note, so a big
# project would otherwise hold the install for most of an hour.
INSTALL_BUDGET_SECONDS = 60
MIN_SHARE_SECONDS = 15
INSTALL_WORKER_LIMIT_SECONDS = 120   # past its share, a helper that has not stopped (a hung model) is stopped
SPEED_MIN_NOTES = 8          # a speed is kept only from at least one full batch (the engine sends eight at a time)
# What the run says once notes are left for later. Nothing prepares them for a project nobody opens: the background
# step runs only while a chat uses the project.
HANDED_OVER = ('The rest of the notes get ready a little at a time while each project is used (not while it stays '
               'closed), and search by keywords works meanwhile. Finish now does them all at once.')
STOPPED_NOTES = ('Stopped: the notes prepared so far are kept. The rest get ready a little at a time while each '
                 'project is used, or all at once with Finish now.')


def notes_prepared(outcome):
    """How many notes a worker run gave vectors to (a switch counts its catch-up too)."""
    outcome = outcome if isinstance(outcome, dict) else {}
    count = 0
    for part in (outcome, outcome.get('prepare'), outcome.get('catch_up')):
        if isinstance(part, dict) and type(part.get('published')) is int and part.get('published') > 0:
            count += part['published']
    return count


def recent_rate(outcome):
    """(seconds per note, the notes it comes from) for one worker run, or None. It is the engine's own figure for the
    part of the run that prepared the most notes: the time the search model took per note in its latest batches. The
    helper's start-up and its first look at the store are not in it (counting them made a 12-note run read as six
    times slower than it was). Kept only from a part that prepared at least one full batch."""
    outcome = outcome if isinstance(outcome, dict) else {}
    best = None
    for part in (outcome, outcome.get('prepare'), outcome.get('catch_up')):
        if not isinstance(part, dict):
            continue
        notes, rate = part.get('published'), part.get('seconds_per_note')
        if type(notes) is int and notes >= SPEED_MIN_NOTES and type(rate) in (int, float) and 0 < rate < 600:
            if best is None or notes > best[1]:
                best = (float(rate), notes)
    return best


def computer_speed(state, model):
    """Seconds per note on this computer for `model`, from Setup's own records: the last Install / update's
    preparation (each project's recent rate, weighted by the notes it comes from, so a handful of notes never
    outweighs a big project) or the picker's measurement on this computer; None when neither is known."""
    seconds = notes = 0.0
    for result in (state or {}).get('project_results') or []:
        vectors = result.get('search_vectors') if isinstance(result, dict) else None
        if isinstance(vectors, dict) and vectors.get('model') == model:
            value, weight = vectors.get('seconds_per_note'), vectors.get('notes_timed')
            if type(value) in (int, float) and 0 < value < 600:
                weight = weight if type(weight) is int and weight > 0 else SPEED_MIN_NOTES
                seconds += float(value) * weight
                notes += weight
    if notes:
        return round(seconds / notes, 4)
    measured = (((state or {}).get('search_model') or {}).get('measurements') or {}).get(model) or {}
    value = measured.get('seconds_per_note') if isinstance(measured, dict) else None
    return float(value) if type(value) in (int, float) and 0 < value < 600 else None


def _amount(seconds):
    if seconds < 45:
        return 'less than a minute'
    if seconds < 90:
        return 'about a minute'
    if seconds < 5400:
        return f'about {int(round(seconds / 60))} minutes'
    return f'about {round(seconds / 1800) / 2:g} hours'      # to the nearest half hour, from 1.5 up


def time_left_text(ready, records, seconds_per_note):
    """'About 40 minutes of preparing left with Finish now; otherwise ...' for the notes still to prepare, or None
    when the counts or this computer's speed are not known. It says how the rest gets done without Finish now: a
    little at a time, and only while the project is used."""
    if type(ready) is not int or type(records) is not int or records <= ready or not seconds_per_note:
        return None
    amount = _amount((records - ready) * seconds_per_note)
    return (amount[0].upper() + amount[1:] + ' of preparing left with Finish now; otherwise the notes get ready a '
            'little at a time, only while this project is used.')


def live_left_text(done, total, seconds_so_far):
    """While Finish now runs: 'Preparing now: about 12 minutes left.' from the speed so far, else 'Preparing now.'"""
    if type(done) is not int or type(total) is not int or done <= 0 or total <= done or not seconds_so_far:
        return 'Preparing now.'
    return f'Preparing now: {_amount((total - done) * seconds_so_far / done)} left.'


def prepare_projects(loc, results, model, emit, cancel, *, budget=INSTALL_BUDGET_SECONDS, runner=None,
                     clock=time.monotonic):
    """6.6.7 (F47, F28): after the projects are set up, every note gets a vector from `model`;
    a project on another model switches to it once all its notes are ready. Shares `budget`
    seconds between the projects; what is left the project's background chores prepare while
    the project is in use (6.6.8, F51), or Finish now, or the next Install / update.
    7.8.0: the budget is about a minute (INSTALL_BUDGET_SECONDS), so the install never waits for the notes; each
    project's speed is kept (seconds_per_note, from notes_timed notes) for the time left the progress card shows.
    A stop keeps what was prepared and hands every project not finished to its background chores, exactly as running
    out of time does (a stop used to leave the remaining projects with no notes and no plan, and said nothing)."""
    from pmsetup.search_model import project_model, BY_ID
    if runner is None:
        def runner(*args, **kwargs):
            return run_worker(*args, limit=INSTALL_WORKER_LIMIT_SECONDS, **kwargs)
    projects = [r for r in results if r.get('state') == 'installed']
    started = clock()
    name = BY_ID.get(model, {}).get('name', model)

    def stop_asked():
        return cancel is not None and cancel.is_set()

    def hand_over(item):
        # 6.6.8 (F51): nothing more is prepared here; the plan left in the project makes its background chores
        # prepare its notes. A plan that could not be left is said, never passed off as handed over.
        current = project_model(Path(item['project']) / 'project_memory')
        try:
            runner(loc, item['project'], 'plan', model=model if current != model else None, seconds=10,
                   on_event=None, cancel=None)
            item['search_vectors'] = {'state': 'later', 'model': model}
        except SetupError as error:
            item['search_vectors'] = {'state': 'needs_attention', 'model': model, 'code': error.code,
                                      'message': str(error)}
    for index, item in enumerate(projects):
        label = item.get('name') or Path(item['project']).name
        left = budget - (clock() - started)
        if stop_asked() or left < MIN_SHARE_SECONDS:
            if stop_asked():
                emit('vectors', f'Stopping: leaving the notes of {label} for later', round(100 * index / len(projects)))
            hand_over(item)
            continue
        share = max(float(MIN_SHARE_SECONDS), left / (len(projects) - index))
        current = project_model(Path(item['project']) / 'project_memory')
        action = 'prepare' if current == model else 'switch'

        def on_event(packet, label=label, index=index):
            total, done = packet.get('total') or 0, packet.get('done') or 0
            if packet.get('state') == 'starting' and not total:
                return
            text = (f'{label}: {done:,} of {total:,} notes prepared for {name}' if total else
                    f'{label}: every note is ready for search by meaning')
            part = done / total if total else 1.0
            emit('vectors', text, round(100 * (index + part) / len(projects)))
        emit('vectors', f'{label}: checking which notes search by meaning can find', round(100 * index / len(projects)))
        try:
            outcome = runner(loc, item['project'], action, model=model if action == 'switch' else None,
                             seconds=share, on_event=on_event, cancel=cancel)
            item['search_vectors'] = summary(outcome)
            rate = recent_rate(outcome)
            if rate:
                item['search_vectors'].update(seconds_per_note=round(rate[0], 4), notes_timed=rate[1])
        except SetupError as error:
            item['search_vectors'] = {'state': 'needs_attention', 'model': model, 'code': error.code,
                                      'message': str(error)}
    if any((r.get('search_vectors') or {}).get('state') in ('later', 'partly_ready', 'switch_pending') for r in projects):
        emit('vectors', STOPPED_NOTES if stop_asked() else HANDED_OVER, 100)
    return results


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--worker', action='store_true', required=True)
    parser.add_argument('--project', required=True)
    parser.add_argument('--package')
    parser.add_argument('--model')
    parser.add_argument('--seconds', type=float, default=600)
    parser.add_argument('--setup-cutoff', type=float)
    parser.add_argument('--stop-file')
    parser.add_argument('action', choices=('status', 'prepare', 'switch', 'plan'))
    args = parser.parse_args(argv)
    stopping = threading.Event()

    def emit(value):
        print(json.dumps(value), flush=True)

    def stop_now(*_):
        stopping.set()
    for name in ('SIGTERM', 'SIGINT', 'SIGBREAK'):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), stop_now)
            except (OSError, ValueError):
                pass

    def stop():
        return stopping.is_set() or bool(args.stop_file and Path(args.stop_file).exists())
    try:
        project = Project(args.package or release_package(), args.project)
        if args.action == 'status':
            result = status(project, args.model)
        else:
            if args.action == 'switch' and not args.model:
                raise SetupError('MODEL_REQUIRED', 'Name the search model to switch to.')
            with handed_over(project, args.action, args.model, args.setup_cutoff) as hand_over:
                if args.action == 'plan':
                    # 6.6.8 (F51): no time left here; the background chores do it all.
                    result = {'state': 'handed_over', 'model': args.model or project_model(project.memory)}
                elif args.action == 'prepare':
                    result = prepare(project, model=args.model, seconds=args.seconds, emit=emit, stop=stop)
                else:
                    result = switch(project, args.model, seconds=args.seconds, emit=emit, stop=stop,
                                    setup_cutoff=args.setup_cutoff)
                hand_over(result)
        emit({'event': 'result', 'result': result})
        return 0
    except Exception as error:  # noqa: BLE001 - reported to Setup as one plain error
        emit({'event': 'error', 'code': getattr(error, 'code', 'SEARCH_VECTORS'), 'message': str(error)[:500],
              'remedy': getattr(error, 'remedy', 'Run diagnostics; the project and its notes are unchanged.')})
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
