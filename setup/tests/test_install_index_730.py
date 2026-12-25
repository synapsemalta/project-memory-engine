# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3: Setup builds each project's checkpoint search, the words part, during Install / update.

In 7.2 a project's checkpoint index (project_memory/runtime/checkpoint-index.sqlite) was built only by its
background chores, which run while a chat saves in that project: until then search by words reached only the
newest checkpoints. Right after a project is installed or updated, Setup now runs the same engine code the chores
run (memory_v72_checkpoint_index.sync, words only) in its private Python (pmsetup/checkpoint_search.py), bounded
in time, holding the chores' own lock, and never failing the update.

Disposable sample projects only, set up with the real activation helper and the release's engine. Their
checkpoints are written straight into the disposable continuity store (test-only, as the engine's own tests do),
so they stand for checkpoints saved by earlier chats.
"""
import ast
import contextlib
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import threading
import time
from types import SimpleNamespace
from urllib.parse import quote
import uuid

import pytest

from pmsetup import VERSION, ENGINE_VERSION, checkpoint_search, finish_steps, project_setup
from pmsetup.integrations import HOST_NAMES
from pmsetup.project_setup import ProjectSetup
from pmsetup.projects import inspect_project
from pmsetup.setup_log import RunLog
from pmsetup.system import SetupError, read_json, run, write_json

CANARY = 'canary-larkspur-6619'      # checkpoint text that must never reach Setup's state, log or window
DAY = 86400000


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def read_only(path):
    """A read-only SQLite connection, its URI made as the engine makes it (every Windows path form works)."""
    return contextlib.closing(sqlite3.connect('file:' + quote(str(Path(path).resolve()), safe='/') + '?mode=ro', uri=True))


def engine_module(package, name):
    """One of the release engine's own pure-Python modules, loaded under a test name (stdlib imports only)."""
    path = package / 'codex-skills-folder/project-memory/scripts' / (name + '.py')
    spec = importlib.util.spec_from_file_location('pm730_test_' + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def authorized(path):
    """Test-only: a direct write to a disposable fixture store, its write guards satisfied (as the engine's tests do)."""
    conn = sqlite3.connect(str(path))
    for name, value in (('pm_write_authorized', 1), ('pm_maintenance_authorized', 1), ('pm_writer_api_version', 2)):
        conn.create_function(name, 0, lambda value=value: value)
    try:
        yield conn
    finally:
        conn.close()


def add_checkpoints(root, count, *, first=0, days=60):
    """`count` checkpoints over `days` days, oldest first, each with its own word (word0000, word0001, ...)."""
    memory = root / 'project_memory'
    now = int(time.time() * 1000)
    with authorized(memory / 'runtime/continuity.sqlite') as conn:
        project_id = dict(conn.execute('SELECT key, value FROM continuity_meta').fetchall())['pm_project_id']
        for n in range(first, first + count):
            payload = {'payload_version': 3, 'project_id': project_id, 'task_run_id': 'TR-sample',
                       'scope': {'task_id': 'TASK-SAMPLE'}, 'objective': 'Keep the sample project moving',
                       'current_subtask': f'Sample step word{n:04d}', 'exact_next_action': 'Carry on with the next step',
                       'last_completed': f'Finished sample step {n} ({CANARY})', 'user_constraints': [],
                       'evidence': [], 'provisional_hypotheses': [], 'open_questions': [], 'working_files': [],
                       'active_task_ids': [], 'relevant_decision_ids': []}
            stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime((now - days * DAY + n * 60000) / 1000))
            checkpoint = 'CP-' + str(uuid.uuid4())
            conn.execute('INSERT INTO checkpoints(checkpoint_id,host_session_key,agent_id,parent_checkpoint_id,generation,'
                         'trigger,status,payload_json,payload_sha256,last_durable_step_id,created_ts,updated_ts,idempotency_key) '
                         'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (checkpoint, 'codex:sample-chat', 'root', None, 1, 'semantic_change', 'provisional', canonical(payload),
                          hashlib.sha256(canonical(payload).encode()).hexdigest(), None, stamp, stamp, 'test-' + checkpoint))
        conn.commit()


def checkpoint_rows(root):
    with read_only(root / 'project_memory/runtime/continuity.sqlite') as conn:
        return conn.execute('SELECT * FROM checkpoints ORDER BY checkpoint_id').fetchall()


def logical(root):
    values = []
    for name in ('memory.sqlite', 'runtime/continuity.sqlite'):
        with contextlib.closing(sqlite3.connect(str(root / 'project_memory' / name))) as conn:
            values.append(list(conn.iterdump()))
    return values


def index_file(root):
    return root / 'project_memory/runtime/checkpoint-index.sqlite'


def drop_index(root):
    """A project the background chores never prepared: no index yet (test files only)."""
    for suffix in ('', '-wal', '-shm', '-journal'):
        Path(str(index_file(root)) + suffix).unlink(missing_ok=True)


def words_found(root, count, first=0):
    """How many of the checkpoints' own words search by words finds in the index (read-only)."""
    found = 0
    with read_only(index_file(root)) as conn:
        for n in range(first, first + count):
            found += bool(conn.execute('SELECT 1 FROM bodies WHERE bodies MATCH ? LIMIT 1', (f'"word{n:04d}"',)).fetchone())
    return found


def make_older(root, version='7.2.0' if ENGINE_VERSION != '7.2.0' else '7.1.1'):
    """The project as an earlier release left it: its version files say `version` and one engine file differs."""
    memory = root / 'project_memory'
    scope = memory / 'RELEASE-SCOPE.json'
    text = scope.read_text(encoding='utf-8')
    assert f'"release_version": "{ENGINE_VERSION}"' in text
    scope.write_text(text.replace(f'"release_version": "{ENGINE_VERSION}"', f'"release_version": "{version}"'),
                     encoding='utf-8')
    script = memory / 'scripts/memory_v62.py'
    text = script.read_text(encoding='utf-8')
    assert f"VERSION = '{ENGINE_VERSION}'" in text
    script.write_text(text.replace(f"VERSION = '{ENGINE_VERSION}'", f"VERSION = '{version}'", 1), encoding='utf-8')
    assert inspect_project(root).version == version


@pytest.fixture
def release(loc, package, private_python):
    """Setup's installed release as Install / update leaves it: its application folder and verified engine."""
    shutil.copytree(loc.bundle / 'pmsetup', loc.release / 'app/pmsetup', ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy2(loc.bundle / 'activate.py', loc.release / 'app/activate.py')
    shutil.copytree(package, loc.release / 'package' / package.name)
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'projects': {}})
    calls = []

    def runner(args, **kwargs):
        # The prepared private Python stands in for the release's own (as in test_project_setup).
        calls.append([str(a) for a in args])
        return run([private_python, *args[1:]], **kwargs)
    return SimpleNamespace(package=loc.release / 'package' / package.name, runner=runner, calls=calls,
                           python=private_python)


def service(loc, release, events=None, **kwargs):
    emit = (lambda stage, message, percent=None: events.append((stage, message))) if events is not None else None
    return ProjectSetup(loc, emit, idle_probe=lambda *a: [], runner=release.runner, **kwargs)


def set_up(loc, release, name):
    root = loc.home / name
    root.mkdir()
    results = service(loc, release).apply([inspect_project(root)], ['codex'])
    assert results[0]['state'] == 'installed', results
    return root


def helper_calls(release, since=0):
    return [call for call in release.calls[since:] if '--worker' in call]


# ---------------------------------------------------------------------------------------- the real thing

def test_an_update_makes_every_checkpoint_searchable_by_words_at_once(loc, release):
    root = set_up(loc, release, 'Sample Project')
    add_checkpoints(root, 260)                  # more than the 200 the notes tier reads
    drop_index(root)                            # as a 7.2 project whose chores never ran
    make_older(root)
    before = checkpoint_rows(root)
    events = []
    mark = len(release.calls)
    results = service(loc, release, events).apply([inspect_project(root)], ['codex'])
    item = results[0]
    assert item['state'] == 'installed' and item['changed'] is True and item['version'] == ENGINE_VERSION, item
    searched = item['checkpoint_search']
    assert searched['state'] == 'ready', searched
    assert searched['checkpoints'] == 260 and searched['indexed'] == 260 and searched['added'] == 260, searched
    assert searched['meaning'] in ('off', 'not_local', 'model_not_loaded'), 'words only: no search model is asked'
    assert 0 <= searched['seconds'] < project_setup.CHECKPOINT_SEARCH_SECONDS + project_setup.CHECKPOINT_SEARCH_GRACE
    # Search by words reaches every checkpoint, the oldest too, as soon as the update has finished.
    assert words_found(root, 260) == 260
    engine = engine_module(release.package, 'memory_v72_checkpoint_index')
    status = engine.status(root / 'project_memory')
    assert status['complete'] is True and status['checkpoints_indexed'] == 260
    # The checkpoints themselves are as they were; only the index file is new.
    assert checkpoint_rows(root) == before
    # Run after the update and its checks, with the release's engine, bounded in time.
    worker = helper_calls(release, mark)
    assert len(worker) == 1 and worker[0][1:3] == ['-I', '-B']
    assert worker[0][3] == str(loc.release / 'app/pmsetup/checkpoint_search.py')
    assert worker[0][worker[0].index('--project') + 1] == str(root)
    assert worker[0][worker[0].index('--package') + 1] == str(release.package)
    assert float(worker[0][worker[0].index('--seconds') + 1]) == project_setup.CHECKPOINT_SEARCH_SECONDS
    applied = [i for i, call in enumerate(release.calls) if i >= mark and '--apply' in call]
    assert applied and max(applied) < max(i for i, call in enumerate(release.calls) if '--worker' in call)
    assert ('projects', 'Preparing checkpoint search for Sample Project') in events
    # The chores' lock is free again, and the saved result is the one returned.
    background = engine_module(release.package, 'memory_v65_background')
    held = background._lock(str(root / 'project_memory/runtime/background'))
    assert held is not None
    background._unlock(held)
    assert read_json(loc.state_file)['project_results'][0]['checkpoint_search'] == searched
    # Said on the project's line and in the setup log: counts only, never a checkpoint's text.
    outcome, note = finish_steps.result_row(item, HOST_NAMES)
    assert outcome == 'Updated and checked'
    assert note.startswith('Start a fresh chat to load it. Search by words now reaches all 260 of its checkpoints')
    log = RunLog(loc)
    log.finish('Completed', projects=results)
    assert '  Sample Project: done (' + ENGINE_VERSION + '); checkpoint search ready, all 260 checkpoints by words in ' \
        in log.text()
    for said in (json.dumps(item), note, log.text(), json.dumps(read_json(loc.state_file))):
        assert CANARY not in said and 'word0001' not in said


def test_a_project_already_up_to_date_gets_it_too_and_only_new_checkpoints_are_read(loc, release):
    root = set_up(loc, release, 'Current')
    other = set_up(loc, release, 'Not Selected')
    first = helper_calls(release)
    assert len(first) == 2, 'each project set up in a run is prepared after its own setup'
    add_checkpoints(root, 150)
    add_checkpoints(other, 40)
    drop_index(other)
    stores = logical(root)
    mark = len(release.calls)
    results = service(loc, release).apply([inspect_project(root)], ['codex'])
    assert results[0]['state'] == 'installed' and results[0]['changed'] is False
    assert not any('--apply' in call for call in release.calls[mark:]), 'no change needed, none made'
    assert len(helper_calls(release, mark)) == 1
    assert results[0]['checkpoint_search']['state'] == 'ready' and results[0]['checkpoint_search']['indexed'] == 150
    assert words_found(root, 150) == 150
    assert logical(root) == stores, 'both stores unchanged: only the index file is written'
    # A project that is not being installed or updated is never touched.
    assert not index_file(other).exists()
    add_checkpoints(root, 30, first=150)
    again = service(loc, release).apply([inspect_project(root)], ['codex'])[0]['checkpoint_search']
    assert again['state'] == 'ready' and again['checkpoints'] == 180 and again['indexed'] == 180
    assert again['added'] == 30, 'only the checkpoints saved since are read'
    assert words_found(root, 180) == 180
    note = finish_steps.result_row({'state': 'installed', 'changed': False, 'checkpoint_search': again}, HOST_NAMES)[1]
    assert note.startswith('No change needed. Search by words now reaches all 180 of its checkpoints')


def test_a_background_step_in_progress_keeps_the_index_and_the_update_still_succeeds(loc, release, monkeypatch):
    root = set_up(loc, release, 'Busy')
    add_checkpoints(root, 50)
    drop_index(root)
    background = engine_module(release.package, 'memory_v65_background')
    held = background._lock(str(root / 'project_memory/runtime/background'))      # a background step running now
    assert held is not None
    monkeypatch.setattr(project_setup, 'CHECKPOINT_SEARCH_LOCK_WAIT', 0.5)
    try:
        started = time.monotonic()
        results = service(loc, release).apply([inspect_project(root)], ['codex'])
    finally:
        background._unlock(held)
    assert results[0]['state'] == 'installed'
    searched = results[0]['checkpoint_search']
    assert searched['state'] == 'busy' and searched['error_code'] == 'CHORES_RUNNING', searched
    assert not index_file(root).exists(), 'left to the chores: nothing built beside them'
    assert time.monotonic() - started < 60
    assert finish_steps.result_row(results[0], HOST_NAMES)[1].endswith(
        'Its checkpoints are made searchable in the background while the project is in use.')
    assert checkpoint_search.log_text(searched) == \
        'checkpoint search left to the background chores (its memory was in use, CHORES_RUNNING)'
    # Once the step is over, the next Install / update builds it.
    again = service(loc, release).apply([inspect_project(root)], ['codex'])[0]['checkpoint_search']
    assert again['state'] == 'ready' and again['indexed'] == 50


def test_a_project_whose_chores_are_switched_off_is_left_as_the_chores_leave_it(loc, release):
    root = set_up(loc, release, 'Quiet')
    add_checkpoints(root, 20)
    drop_index(root)
    config = root / 'project_memory/config.yaml'
    text = config.read_text(encoding='utf-8')
    if re.search(r'^\s+background_chores_enabled:.*$', text, re.M):
        text = re.sub(r'^(\s+)background_chores_enabled:.*$', r'\1background_chores_enabled: false', text, count=1, flags=re.M)
    elif re.search(r'^continuity:\s*$', text, re.M):
        text = re.sub(r'^continuity:\s*$', 'continuity:\n  background_chores_enabled: false', text, count=1, flags=re.M)
    else:
        text = text.rstrip('\n') + '\ncontinuity:\n  background_chores_enabled: false\n'
    config.write_text(text, encoding='utf-8')
    results = service(loc, release).apply([inspect_project(root)], ['codex'])
    assert results[0]['state'] == 'installed'
    assert results[0]['checkpoint_search'] == {'state': 'blocked', 'reason': 'chores_off', 'added': 0,
                                               'seconds': results[0]['checkpoint_search']['seconds']}
    assert not index_file(root).exists()
    assert finish_steps.result_row(results[0], HOST_NAMES)[1].endswith(
        'Search does not reach its older checkpoints: its background chores are switched off.')


def test_the_worker_answers_with_counts_states_and_codes_only(loc, release):
    root = set_up(loc, release, 'Private Words')
    add_checkpoints(root, 30)
    drop_index(root)
    helper = loc.release / 'app/pmsetup/checkpoint_search.py'
    done = run([release.python, '-I', '-B', helper, '--worker', '--project', root, '--package', release.package,
                '--seconds', '20'], timeout=120)
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout.strip().splitlines()[-1])
    assert set(answer) <= {'state', 'checkpoints', 'indexed', 'added', 'removed', 'texts', 'texts_with_meaning',
                           'meaning', 'reason', 'error_code', 'seconds'}
    assert answer['state'] == 'ready' and answer['indexed'] == 30
    assert CANARY not in done.stdout + done.stderr and 'word00' not in done.stdout + done.stderr
    # The second time nothing is read again.
    again = json.loads(run([release.python, '-I', '-B', helper, '--worker', '--project', root, '--package',
                            release.package, '--seconds', '20'], timeout=120).stdout.strip().splitlines()[-1])
    assert again['state'] == 'ready' and again['added'] == 0 and again['indexed'] == 30


# ---------------------------------------------------------------------------------------- never a failed update

def plain_project(loc, name='Plain'):
    root = loc.home / name
    (root / 'project_memory').mkdir(parents=True)
    (root / 'project_memory/memory.sqlite').write_bytes(b'')       # stands for a store; the helper is faked
    return root


def fake_release(loc):
    (loc.release / 'app/pmsetup').mkdir(parents=True)
    (loc.release / 'app/pmsetup/checkpoint_search.py').write_text('# stand-in\n')
    (loc.release / 'package/MAC_Project_Memory_fixture').mkdir(parents=True)


def fake_runner(answer):
    calls = []

    def runner(args, **kwargs):
        args = [str(a) for a in args]
        calls.append((args, kwargs))
        if '--worker' in args:
            return answer(args, kwargs)
        return SimpleNamespace(returncode=0, stdout='{"ok":true,"state":"already_current"}')
    runner.calls = calls
    return runner


def timed_out(args, kwargs):
    raise SetupError('PROCESS_TIMEOUT', 'python3 did not respond in time.')


def broken(args, kwargs):
    raise RuntimeError('unexpected')


@pytest.mark.parametrize('answer,code', [
    (timed_out, 'PROCESS_TIMEOUT'),
    (lambda a, k: SimpleNamespace(returncode=1, stdout='Traceback (most recent call last):\n', stderr='boom'), 'HELPER_RESPONSE'),
    (lambda a, k: SimpleNamespace(returncode=0, stdout=''), 'HELPER_RESPONSE'),
    (lambda a, k: SimpleNamespace(returncode=0, stdout='{"state": "unheard of"}'), 'HELPER_RESPONSE'),
    (broken, 'RuntimeError'),
])
def test_whatever_happens_to_the_index_the_project_is_installed(loc, answer, code):
    fake_release(loc)
    root = plain_project(loc)
    runner = fake_runner(answer)
    results = ProjectSetup(loc, idle_probe=lambda *a: [], runner=runner).apply([inspect_project(root)], ['codex'])
    assert results[0]['state'] == 'installed'
    assert results[0]['checkpoint_search']['state'] == 'error'
    assert results[0]['checkpoint_search']['error_code'] == code
    assert finish_steps.result_row(results[0], HOST_NAMES)[1] == ('No change needed. Its checkpoints are made searchable '
                                                                   'in the background while the project is in use.')
    assert read_json(loc.state_file)['project_results'] == results


def test_only_known_counts_and_codes_are_kept_from_the_helper(loc):
    fake_release(loc)
    root = plain_project(loc)
    answer = {'state': 'ready', 'checkpoints': 12, 'indexed': 12, 'added': 12, 'texts': 30, 'meaning': 'model_not_loaded',
              'error_code': None, 'note': CANARY, 'reason': 'not a code!', 'texts_with_meaning': -1, 'seconds': 'x'}
    runner = fake_runner(lambda a, k: SimpleNamespace(returncode=0, stdout='engine says hello\n' + json.dumps(answer)))
    searched = ProjectSetup(loc, idle_probe=lambda *a: [], runner=runner).apply([inspect_project(root)], ['codex'])[0][
        'checkpoint_search']
    assert set(searched) == {'state', 'checkpoints', 'indexed', 'added', 'texts', 'meaning', 'seconds'}
    assert searched['indexed'] == 12 and CANARY not in json.dumps(searched)
    assert checkpoint_search.row_note(searched) == ('Search by words now reaches all 12 of its checkpoints; search by '
                                                    'meaning catches up while the project is in use.')


def test_it_is_bounded_in_time_and_skipped_when_paused_or_out_of_time(loc):
    fake_release(loc)
    root = plain_project(loc)
    answer = lambda a, k: SimpleNamespace(returncode=0, stdout='{"state": "ready", "checkpoints": 0, "indexed": 0}')
    runner = fake_runner(answer)
    setup = ProjectSetup(loc, idle_probe=lambda *a: [], runner=runner)
    project = inspect_project(root)
    assert setup.checkpoint_search(project)['state'] == 'ready'
    args, kwargs = runner.calls[-1]
    seconds = project_setup.CHECKPOINT_SEARCH_SECONDS
    assert float(args[args.index('--seconds') + 1]) == seconds
    assert float(args[args.index('--lock-wait') + 1]) <= seconds / 2
    assert kwargs['timeout'] == seconds + project_setup.CHECKPOINT_SEARCH_GRACE
    assert kwargs['env']['MEMORY_DIRECT_IO'] == '1'
    # The run's budget is shared: the last projects get what is left, then none.
    setup.checkpoint_search_spent = project_setup.CHECKPOINT_SEARCH_BUDGET - 8
    setup.checkpoint_search(project)
    args, kwargs = runner.calls[-1]
    assert 7 <= float(args[args.index('--seconds') + 1]) <= 8 and kwargs['timeout'] <= 8 + project_setup.CHECKPOINT_SEARCH_GRACE
    count = len(runner.calls)
    setup.checkpoint_search_spent = project_setup.CHECKPOINT_SEARCH_BUDGET - 1
    assert setup.checkpoint_search(project) == {'state': 'later'}
    paused = ProjectSetup(loc, idle_probe=lambda *a: [], runner=runner, cancel=threading.Event())
    paused.cancel.set()
    assert paused.checkpoint_search(project) == {'state': 'later'}
    assert len(runner.calls) == count, 'no helper started'
    assert checkpoint_search.row_note({'state': 'later'}) == \
        'Its checkpoints are made searchable in the background while the project is in use.'
    assert checkpoint_search.log_text({'state': 'later'}) == \
        'checkpoint search left to the background chores (no time left in this run)'


def test_a_project_without_a_store_or_needing_attention_runs_no_helper(loc):
    fake_release(loc)
    empty = loc.home / 'Empty'
    empty.mkdir()
    runner = fake_runner(lambda a, k: pytest.fail('no store: nothing to search'))
    results = ProjectSetup(loc, idle_probe=lambda *a: [], runner=runner).apply([inspect_project(empty)], ['codex'])
    assert results[0]['state'] == 'installed' and 'checkpoint_search' not in results[0]
    failing = plain_project(loc, 'Failing')

    def refused(args, **kwargs):
        if '--worker' in [str(a) for a in args]:
            pytest.fail('a project that needs attention is not touched')
        return SimpleNamespace(returncode=1, stdout=json.dumps({'ok': False, 'code': 'FIXTURE', 'message': 'refused'}))
    results = ProjectSetup(loc, idle_probe=lambda *a: [], runner=refused).apply([inspect_project(failing)], ['codex'])
    assert results[0]['state'] == 'needs_attention' and 'checkpoint_search' not in results[0]


# ---------------------------------------------------------------------------------------- the words

def test_each_state_is_said_plainly_on_the_line_and_in_the_log():
    assert project_setup.CHECKPOINT_SEARCH_STATES == checkpoint_search.STATES
    cases = {
        'ready': {'state': 'ready', 'checkpoints': 1824, 'indexed': 1824, 'meaning': 'model_not_loaded', 'seconds': 0.9},
        'one': {'state': 'ready', 'checkpoints': 1, 'indexed': 1, 'meaning': 'off'},
        'both': {'state': 'ready', 'checkpoints': 9, 'indexed': 9, 'texts': 20, 'texts_with_meaning': 20, 'meaning': 'ready'},
        'none': {'state': 'ready', 'checkpoints': 0, 'indexed': 0},
        'building': {'state': 'building', 'checkpoints': 40000, 'indexed': 30500, 'seconds': 20.0},
        'blocked': {'state': 'blocked', 'reason': 'offline_copy'},
        'off': {'state': 'switched_off'},
        'busy': {'state': 'busy', 'error_code': 'STORAGE_BUSY'},
        'error': {'state': 'error', 'error_code': 'SCOPE_MISMATCH'},
    }
    notes = {key: checkpoint_search.row_note(value) for key, value in cases.items()}
    logs = {key: checkpoint_search.log_text(value) for key, value in cases.items()}
    assert notes['ready'] == ('Search by words now reaches all 1,824 of its checkpoints; search by meaning catches up '
                              'while the project is in use.')
    assert notes['one'] == 'Search by words now reaches its checkpoint.'
    assert notes['both'] == 'Search now reaches all 9 of its checkpoints, by words and by meaning.'
    assert notes['none'] == '' and notes['off'] == ''
    assert notes['building'] == ('Search by words reaches 30,500 of its 40,000 checkpoints so far (the newest); the '
                                 'rest are added while the project is in use.')
    assert notes['blocked'] == ('Search does not reach its older checkpoints: its memory is kept as an offline copy, '
                                'which is never opened in place.')
    assert notes['busy'] == notes['error'] == ('Its checkpoints are made searchable in the background while the project '
                                               'is in use.')
    assert logs['ready'] == 'checkpoint search ready, all 1,824 checkpoints by words in 0.9 s'
    assert logs['none'] == 'checkpoint search ready, no checkpoints yet'
    assert logs['building'] == 'checkpoint search 30,500 of 40,000 checkpoints by words in 20 s, the rest in the background'
    assert logs['off'] == 'checkpoint search is switched off for this project'
    assert logs['error'] == 'checkpoint search left to the background chores (SCOPE_MISMATCH)'
    assert checkpoint_search.row_note(None) == '' and checkpoint_search.log_text(None) is None
    assert checkpoint_search.log_text({'state': 'what'}) is None
    for said in [*notes.values(), *logs.values()]:
        assert '—' not in said and '–' not in said      # plain English, no dashes


def test_the_log_names_the_outcome_beside_each_project(loc):
    log = RunLog(loc)
    log.finish('Completed', projects=[
        {'name': 'Greenery', 'state': 'installed', 'version': VERSION,
         'checkpoint_search': {'state': 'ready', 'checkpoints': 1824, 'indexed': 1824, 'seconds': 1.2}},
        {'name': 'Arcadia', 'state': 'installed', 'version': VERSION},
        {'name': 'Broken', 'state': 'needs_attention'}])
    text = log.text()
    assert f'  Greenery: done ({VERSION}); checkpoint search ready, all 1,824 checkpoints by words in 1.2 s\n' in text
    assert f'  Arcadia: done ({VERSION})\n' in text and '  Broken: needs attention\n' in text


def test_the_helper_needs_only_what_the_private_python_carries():
    """It runs in the private Python: the standard library, and the engine's own modules loaded by path from the
    release's engine (as activate.load does), nothing else. Setup's project step never imports it, so the
    activation helper's module list (activate.RUNTIME_MODULES) stays as it is."""
    source = Path(checkpoint_search.__file__).read_text(encoding='utf-8')
    tree = ast.parse(source)
    names = {alias.name.split('.')[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    names |= {node.module.split('.')[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert names - set(sys.stdlib_module_names) - {'__future__'} == set()
    assert "_engine_module(scripts, 'memory_v65_background')" in source
    setup = Path(project_setup.__file__).read_text(encoding='utf-8')
    assert 'import checkpoint_search' not in setup and 'from .checkpoint_search' not in setup


def test_the_projects_card_says_search_is_ready():
    from pmsetup.finish_steps import projects_status
    ready = {'state': 'installed', 'name': 'A', 'checkpoint_search': {'state': 'ready', 'checkpoints': 1824}}
    later = {'state': 'installed', 'name': 'B', 'checkpoint_search': {'state': 'building', 'checkpoints': 20000}}
    empty = {'state': 'installed', 'name': 'C', 'checkpoint_search': {'state': 'ready', 'checkpoints': 0}}
    assert projects_status([ready, empty], '7.3.0')['detail'].endswith('Search by words now reaches all its checkpoints.')
    assert 'reaches every checkpoint in 1 of them' in projects_status([ready, later], '7.3.0')['detail']
    assert 'Search by words' not in projects_status([empty], '7.3.0')['detail']
