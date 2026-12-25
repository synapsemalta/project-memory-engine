# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.1 (W29): Setup shows how far each project's notes are with search by meaning.

After Install / update hands the rest to the project's background chores, Setup's cards show
the progress live (read from two small counts-only files, never the store) and Finish now does
the rest at full speed.
"""
import json
import os
from pathlib import Path
import threading
import time

import pytest

from pmsetup import search_progress

ROOT = Path(__file__).resolve().parents[1]


def notebook(tmp_path, name='Lighthouse', config='embeddings:\n  mode: auto\n  model: "qwen3-embedding:0.6b"\n'):
    project = tmp_path / name
    memory = project / 'project_memory'
    (memory / 'runtime/background').mkdir(parents=True)
    (memory / 'memory.sqlite').write_bytes(b'')
    (memory / 'config.yaml').write_text(config, encoding='utf-8')
    return project


def plan(project, **values):
    data = {'format': 1, 'action': 'prepare', 'model': 'qwen3-embedding:0.6b', 'created_at': time.time() - 600,
            'created_by': 'setup', 'steps': 3}
    data.update(values)
    (project / 'project_memory/runtime/background/search-vectors-plan.json').write_text(json.dumps(data), encoding='utf-8')


def status(project, **values):
    data = {'format': 1, 'result': 'done', 'finished_at_ms': int(time.time() * 1000), 'interval_seconds': 120}
    data.update(values)
    (project / 'project_memory/runtime/background/status.json').write_text(json.dumps(data), encoding='utf-8')


# -- reading the two files

def test_no_notebook_is_not_shown(tmp_path):
    assert search_progress.progress(tmp_path / 'nothing') is None
    (tmp_path / 'empty/project_memory').mkdir(parents=True)
    assert search_progress.progress(tmp_path / 'empty') is None


def test_nothing_left_from_setup_reads_as_ready_and_off_as_off(tmp_path):
    assert search_progress.progress(notebook(tmp_path))['state'] == 'ready'
    off = notebook(tmp_path, 'Off', 'embeddings:\n  mode: off\n')
    assert search_progress.progress(off)['state'] == 'off'
    assert not search_progress.unfinished(search_progress.progress(off))


def test_a_fill_in_the_background_shows_its_counts(tmp_path):
    project = notebook(tmp_path)
    plan(project, ready=812, records=1240, updated_at=time.time() - 180)
    entry = search_progress.progress(project)
    assert entry['state'] == 'preparing' and search_progress.unfinished(entry)
    assert search_progress.counts_text(entry) == '812 of 1,240 notes ready'
    assert search_progress.fraction(entry) == pytest.approx(812 / 1240)
    assert search_progress.detail_text(entry) == 'Last step 3 min ago.'
    # What moves every project on is said once on the card.
    assert 'every couple of minutes' in search_progress.GENERAL and 'Finish now' in search_progress.GENERAL


def test_counts_not_known_yet(tmp_path):
    project = notebook(tmp_path)
    plan(project)
    entry = search_progress.progress(project)
    assert search_progress.counts_text(entry) == 'Waiting for the first step'
    assert search_progress.fraction(entry) is None


def test_a_switch_names_both_models(tmp_path):
    project = notebook(tmp_path)
    plan(project, action='switch', model='qwen3-embedding:4b', previous_model='qwen3-embedding:0.6b', ready=5, records=9)
    entry = search_progress.progress(project)
    assert entry['state'] == 'switching'
    assert 'Switching search to Qwen3 Embedding 4B' in search_progress.detail_text(entry)
    assert 'keeps searching with Qwen3 Embedding 0.6B' in search_progress.detail_text(entry)


@pytest.mark.parametrize('last_state,state,words', [
    ('waits_for_setup', 'waits_for_setup', 'not got enough free memory'),
    ('model_unavailable', 'model_unavailable', 'search model was not running'),
    ('needs_setup', 'needs_setup', 'too long to prepare in the background'),
])
def test_a_paused_plan_says_why(tmp_path, last_state, state, words):
    project = notebook(tmp_path)
    plan(project, last_state=last_state, ready=1, records=2)
    entry = search_progress.progress(project)
    assert entry['state'] == state and words in search_progress.detail_text(entry)


def test_notes_too_long_for_the_background_are_named_and_a_slow_model_is_not_a_missing_one(tmp_path):
    # 6.7.1 (W33): the background learns a slow model and sets aside a note too long for a step.
    project = notebook(tmp_path)
    plan(project, last_state='too_slow', ready=352, records=2518, too_long_count=2, seconds_per_note=2.5)
    entry = search_progress.progress(project)
    assert entry['state'] == 'preparing' and search_progress.unfinished(entry)
    words = search_progress.detail_text(entry)
    assert '2 notes are too long for the background' in words and 'not running' not in words
    assert search_progress.counts_text(entry) == '352 of 2,518 notes ready'
    assert 'took too long' in search_progress.finished_text('Lighthouse', {'state': 'preparing', 'stopped': 'too_slow',
                                                                           'ready': 360, 'records': 2518})


@pytest.mark.parametrize('values,words', [
    ({'interval_seconds': 600}, 'moves on about every 10 minutes'),
    ({'result': 'skipped', 'reason': 'switched_off'}, 'only Finish now moves this on'),
    ({'result': 'error', 'error_code': 'STORAGE_BUSY'}, 'hit a problem (STORAGE_BUSY)'),
    ({'search_vectors': {'state': 'error', 'error_code': 'ValueError'}}, 'hit a problem (ValueError)'),
])
def test_the_last_background_run_shapes_the_words(tmp_path, values, words):
    project = notebook(tmp_path)
    plan(project, ready=1, records=2)
    status(project, **values)
    assert words in search_progress.detail_text(search_progress.progress(project))


def test_unreadable_or_strange_files_read_as_no_plan(tmp_path):
    project = notebook(tmp_path)
    target = project / 'project_memory/runtime/background/search-vectors-plan.json'
    for raw in (b'{broken', b'[]', json.dumps({'format': 2, 'action': 'prepare', 'model': 'm'}).encode(),
                json.dumps({'format': 1, 'action': 'delete', 'model': 'm'}).encode(),
                json.dumps({'format': 1, 'action': 'prepare', 'model': 'm', 'pad': 'x' * 5000}).encode()):
        target.write_bytes(raw)
        assert search_progress.progress(project)['state'] == 'ready'
    plan(project, ready=-4, records='lots')
    entry = search_progress.progress(project)
    assert (entry['ready'], entry['records']) == (None, None)


@pytest.mark.skipif(os.name == 'nt', reason='symbolic links need extra rights on Windows')
def test_a_linked_plan_is_never_followed(tmp_path):
    project = notebook(tmp_path)
    elsewhere = tmp_path / 'elsewhere.json'
    elsewhere.write_text(json.dumps({'format': 1, 'action': 'prepare', 'model': 'm', 'ready': 1, 'records': 2}))
    (project / 'project_memory/runtime/background/search-vectors-plan.json').symlink_to(elsewhere)
    assert search_progress.progress(project)['state'] == 'ready'


def test_reading_never_opens_the_store(tmp_path, monkeypatch):
    import sqlite3
    project = notebook(tmp_path)
    plan(project, ready=1, records=2)
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: pytest.fail('the store was opened'))
    assert search_progress.progress(project)['state'] == 'preparing'


def test_ago_and_finished_words():
    now = 1_000_000.0
    assert [search_progress.ago(now - s, now) for s in (5, 125, 7300, 90000, 400000)] == [
        'just now', '2 min ago', '2 h ago', 'yesterday', '4 days ago']
    assert search_progress.finished_text('P', {'state': 'ready'}) == 'P: every note is ready for search by meaning.'
    assert search_progress.finished_text('P', {'state': 'partly_ready', 'ready': 5, 'records': 9, 'stopped': 'stopped'}) == \
        'P: 5 of 9 notes ready, stopped; what was done is kept.'
    assert 'keeps its current model' in search_progress.finished_text(
        'P', {'state': 'switch_pending', 'ready': 5, 'records': 9, 'model': 'qwen3-embedding:4b'})


# -- Setup leaves counts in the plan it hands over

class Plans:
    """The engine's plan file functions, in memory."""
    def __init__(self):
        self.plan = None

    def read(self, memory):
        return None if self.plan is None else dict(self.plan)

    def write(self, memory, plan):
        self.plan = dict(plan)

    def leave(self, memory, *, action, model, previous_model=None, setup_cutoff=None):
        self.plan = {'format': 1, 'action': action, 'model': model, 'previous_model': previous_model,
                     'setup_cutoff': setup_cutoff, 'created_at': 1.0, 'steps': 0}

    def clear(self, memory):
        self.plan = None


class FakeProject:
    def __init__(self, tmp_path, plans):
        self.memory = tmp_path / 'project_memory'; self.memory.mkdir(exist_ok=True)
        (self.memory / 'config.yaml').write_text('embeddings:\n  model: "qwen3-embedding:0.6b"\n')
        self.plans = plans; self.background = None


def test_counts_from_a_stopped_prepare_go_into_the_plan(tmp_path):
    from pmsetup import search_vectors
    plans = Plans(); project = FakeProject(tmp_path, plans)
    with search_vectors.handed_over(project, 'prepare', None, None) as hand_over:
        hand_over({'state': 'stopped', 'already_searchable': 800, 'published': 12, 'to_fill': 440, 'records': 1240,
                   'skipped': 0})
    assert (plans.plan['ready'], plans.plan['records']) == (812, 1240) and plans.plan['updated_at'] > 0


def test_a_new_run_keeps_the_counts_of_the_same_model(tmp_path):
    from pmsetup import search_vectors
    plans = Plans(); project = FakeProject(tmp_path, plans)
    plans.plan = {'format': 1, 'action': 'prepare', 'model': 'qwen3-embedding:0.6b', 'created_at': 1.0,
                  'ready': 700, 'records': 1240, 'updated_at': 50.0}
    with search_vectors.handed_over(project, 'prepare', None, None) as hand_over:
        assert (plans.plan['ready'], plans.plan['records'], plans.plan['updated_at']) == (700, 1240, 50.0)
        hand_over({'state': 'stopped', 'already_searchable': 700, 'published': 40, 'records': 1240})
    assert plans.plan['ready'] == 740
    # A switch to another model starts without the old model's counts.
    with search_vectors.handed_over(project, 'switch', 'qwen3-embedding:4b', None) as hand_over:
        assert 'ready' not in plans.plan
        hand_over({'state': 'not_switched', 'ready': 30, 'records': 1240})
    assert (plans.plan['action'], plans.plan['ready']) == ('switch', 30)


def test_a_finished_run_still_removes_the_plan(tmp_path):
    from pmsetup import search_vectors
    plans = Plans(); project = FakeProject(tmp_path, plans)
    with search_vectors.handed_over(project, 'prepare', None, None) as hand_over:
        hand_over({'state': 'complete', 'already_searchable': 1, 'published': 3, 'to_fill': 3, 'skipped': 0, 'records': 4})
    assert plans.plan is None


def test_the_real_worker_leaves_counts_setup_can_show(tmp_path):
    from test_search_model_667 import fake_ollama, make_project, worker, package_or_engine  # noqa: F401
    engine = os.environ.get('PROJECT_MEMORY_TEST_ENGINE')
    from fixture_paths import engine_root
    engine = Path(engine) if engine else engine_root()
    if not (engine / 'codex-skills-folder/project-memory/scripts/memory_v65_search_plan.py').is_file():
        pytest.skip('needs a 6.6.8 engine')
    with fake_ollama() as (endpoint, _):
        project = make_project(tmp_path, engine, endpoint, count=12)
        stop = tmp_path / 'stop'; stop.write_text('stop')
        result, _ = worker(project, engine, 'prepare', stop_file=stop)       # stopped before the first batch
        assert result['state'] == 'stopped'
        entry = search_progress.progress(project)
        assert entry['state'] == 'preparing' and (entry['ready'], entry['records']) == (0, 12)
        assert search_progress.counts_text(entry) == '0 of 12 notes ready'
        done, _ = worker(project, engine, 'prepare')
        assert done['state'] == 'complete' and search_progress.progress(project)['state'] == 'ready'


# -- the cards in Setup

@pytest.fixture
def window(loc, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr('pmsetup.gui.discover_projects', lambda *a, **k: ([], []))
    win = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    win.project_job.wait(5000); app.processEvents()
    yield win, app
    if win.search_job:
        win.search_job.cancel.set(); win.search_job.wait(10000)
    win.window_lock.release()


def listed(win, app, *projects):
    from pmsetup import ENGINE_VERSION
    from pmsetup.projects import Project
    win.projects_discovered(([Project(str(path), path.name, version, 'Update') for path, version in projects], []))
    app.processEvents()


def test_the_card_shows_live_progress_and_hides_when_done(tmp_path, window):
    from pmsetup import ENGINE_VERSION
    win, app = window
    project = notebook(tmp_path)
    plan(project, ready=812, records=1240, updated_at=time.time())
    listed(win, app, (project, ENGINE_VERSION))
    card = win.search_card_choose
    assert not card.isHidden() and card.finish_button.isEnabled()
    row = next(iter(card.rows.values()))
    assert row['counts'].text() == '812 of 1,240 notes ready' and row['bar'].value() == round(812 / 1240 * 1000)
    plan(project, ready=1000, records=1240, updated_at=time.time())
    win.refresh_search_progress()
    assert row['counts'].text() == '1,000 of 1,240 notes ready'
    (project / 'project_memory/runtime/background/search-vectors-plan.json').unlink()
    win.refresh_search_progress()
    assert card.isHidden() and not card.rows


def test_an_older_project_is_shown_but_waits_for_its_update(tmp_path, window):
    win, app = window
    project = notebook(tmp_path)
    plan(project, ready=1, records=2)
    listed(win, app, (project, '6.6.8'))
    card = win.search_card_choose
    assert not card.isHidden() and not card.finish_button.isEnabled()
    assert 'Update this project with Install / update first' in next(iter(card.rows.values()))['detail'].text()


def test_uninstall_hides_the_card(tmp_path, window):
    from pmsetup import ENGINE_VERSION
    win, app = window
    project = notebook(tmp_path); plan(project, ready=1, records=2)
    listed(win, app, (project, ENGINE_VERSION))
    win.choose_mode('uninstall')
    assert win.search_card_choose.isHidden()
    win.choose_mode('install')
    assert not win.search_card_choose.isHidden()


def wait_for(app, job, seconds=20):
    deadline = time.monotonic() + seconds
    while job.isRunning() and time.monotonic() < deadline:
        app.processEvents(); time.sleep(0.02)
    app.processEvents()
    assert not job.isRunning()


def test_finish_now_runs_the_worker_for_the_plan_and_says_how_it_went(tmp_path, window, monkeypatch):
    from pmsetup import ENGINE_VERSION, search_vectors
    from pmsetup.engine import Engine
    win, app = window
    prepare = notebook(tmp_path, 'Lighthouse'); plan(prepare, ready=812, records=1240)
    switch = notebook(tmp_path, 'trading')
    plan(switch, action='switch', model='qwen3-embedding:4b', previous_model='qwen3-embedding:0.6b', setup_cutoff=0.45)
    listed(win, app, (prepare, ENGINE_VERSION), (switch, ENGINE_VERSION))
    monkeypatch.setattr(Engine, 'start_search_service', lambda self, **k: 'running')
    calls, shown = [], []
    release = threading.Event()

    def runner(loc, project, action, *, model, seconds, setup_cutoff, on_event, cancel):
        calls.append((Path(project).name, action, model, setup_cutoff))
        on_event({'event': 'progress', 'state': 'starting', 'total': 428, 'done': 0})
        on_event({'event': 'progress', 'state': 'filling', 'total': 428, 'done': 214})
        release.wait(10)
        if action == 'prepare':
            return {'state': 'complete', 'already_searchable': 812, 'published': 428, 'to_fill': 428, 'skipped': 0,
                    'records': 1240}
        return {'state': 'not_switched', 'model': model, 'previous_model': 'qwen3-embedding:0.6b', 'ready': 9,
                'records': 10}
    monkeypatch.setattr(search_vectors, 'run_worker', runner)
    win.search_card_choose.finish_button.click()
    deadline = time.monotonic() + 10
    while not calls and time.monotonic() < deadline:
        app.processEvents(); time.sleep(0.02)
    for _ in range(20):
        app.processEvents(); time.sleep(0.01)
    card = win.search_card_choose
    assert card.stop_button.isVisible() or not card.stop_button.isHidden()
    live = card.rows[os.path.normcase(str(prepare))]
    assert live['counts'].text() == '1,026 of 1,240 notes ready'          # 1,240 - 428 + 214
    # 7.8.0: with the time left at this run's own speed (half done in a moment: less than a minute left)
    assert live['detail'].text() == 'Preparing now: less than a minute left.' and card.subtitle.text() == search_progress.RUNNING
    assert card.rows[os.path.normcase(str(switch))]['detail'].text() == 'Waiting its turn.'
    # Install / update waits for it.
    monkeypatch.setattr('pmsetup.gui.QMessageBox.information', lambda *a: shown.append(a[1]))
    win.start_install()
    assert shown == ['Notes are being prepared'] and win.pages.currentIndex() == 0
    release.set()
    wait_for(app, win.search_job)
    assert calls == [('Lighthouse', 'prepare', None, None), ('trading', 'switch', 'qwen3-embedding:4b', 0.45)]
    note = card.note.text()
    assert 'Lighthouse: every note is ready for search by meaning.' in note
    assert 'trading: 9 of 10 notes ready for Qwen3 Embedding 4B' in note
    assert win.search_card_finish.note.text() == note


def test_stop_keeps_what_was_done(tmp_path, window, monkeypatch):
    from pmsetup import ENGINE_VERSION, search_vectors
    from pmsetup.engine import Engine
    win, app = window
    project = notebook(tmp_path); plan(project, ready=1, records=9)
    listed(win, app, (project, ENGINE_VERSION))
    monkeypatch.setattr(Engine, 'start_search_service', lambda self, **k: 'running')
    started, release = threading.Event(), threading.Event()

    def runner(loc, project, action, *, model, seconds, setup_cutoff, on_event, cancel):
        started.set()
        cancel.wait(10)
        release.wait(10)          # the worker finishing the batch in hand
        return {'state': 'stopped', 'already_searchable': 1, 'published': 2, 'to_fill': 8, 'skipped': 0, 'records': 9}
    monkeypatch.setattr(search_vectors, 'run_worker', runner)
    win.finish_search_now()
    assert started.wait(10)
    win.stop_search_now(); app.processEvents()
    assert win.search_card_choose.stop_button.text() == 'Stopping…'
    assert not win.search_card_choose.stop_button.isEnabled()
    release.set()
    wait_for(app, win.search_job)
    note = win.search_card_choose.note.text()
    assert 'stopped; what was done is kept' in note and 'Stopped. What was done is kept' in note


def test_finish_now_reports_a_search_service_it_cannot_start(tmp_path, window, monkeypatch):
    from pmsetup import ENGINE_VERSION
    from pmsetup.engine import Engine
    from pmsetup.system import SetupError
    win, app = window
    project = notebook(tmp_path); plan(project, ready=1, records=9)
    listed(win, app, (project, ENGINE_VERSION))

    def missing(self, **k):
        raise SetupError('SEARCH_NOT_INSTALLED', 'The local search service is not installed on this computer.',
                         'Run Install / update with Local semantic search ticked; the notes wait until then.')
    monkeypatch.setattr(Engine, 'start_search_service', missing)
    win.finish_search_now()
    wait_for(app, win.search_job)
    assert 'not installed on this computer' in win.search_card_choose.note.text()
    assert not win.search_card_choose.isHidden() and win.search_card_choose.finish_button.isEnabled()


# -- starting the search service without downloading anything

def test_the_search_service_is_left_alone_when_it_answers(loc, monkeypatch):
    from pmsetup import engine as engine_module
    monkeypatch.setattr(engine_module, 'ollama_request', lambda *a, **k: {'version': '0.12'})
    started = []
    monkeypatch.setattr(engine_module.Engine, 'start_ollama', lambda self, *a, **k: started.append(a))
    assert engine_module.Engine(loc).start_search_service() == 'running' and not started


def test_a_changed_setup_copy_of_the_service_is_never_started(loc, monkeypatch, tmp_path):
    from pmsetup import engine as engine_module
    from pmsetup.system import SetupError

    def down(*a, **k):
        raise OSError('refused')
    monkeypatch.setattr(engine_module, 'ollama_request', down)
    monkeypatch.setattr(engine_module.shutil, 'which', lambda name: None)
    monkeypatch.setattr(engine_module.Path, 'exists', lambda self: False if 'Ollama.app' in str(self) else os.path.exists(self))
    executable = tmp_path / 'ollama'; executable.write_bytes(b'changed')
    eng = engine_module.Engine(loc)
    eng.state['ollama_managed_executable'] = str(executable); eng.state['ollama_executable_sha256'] = '0' * 64
    started = []
    monkeypatch.setattr(engine_module.Engine, 'start_ollama', lambda self, *a, **k: started.append(a))
    with pytest.raises(SetupError) as caught:
        eng.start_search_service()
    assert caught.value.code == 'SEARCH_NOT_INSTALLED' and not started


def test_setups_own_copy_is_started_without_rewriting_setup_state(loc, monkeypatch, tmp_path):
    from pmsetup import engine as engine_module
    from pmsetup.system import digest
    answers = iter([False, False, True])

    def request(*a, **k):
        if not next(answers):
            raise OSError('refused')
        return {'version': '0.12'}
    monkeypatch.setattr(engine_module, 'ollama_request', request)
    monkeypatch.setattr(engine_module.shutil, 'which', lambda name: None)
    monkeypatch.setattr(engine_module.Path, 'exists', lambda self: False if 'Ollama.app' in str(self) else os.path.exists(self))
    executable = tmp_path / 'ollama'; executable.write_bytes(b'verified')
    eng = engine_module.Engine(loc)
    eng.state['ollama_managed_executable'] = str(executable); eng.state['ollama_executable_sha256'] = digest(executable)
    started = []
    monkeypatch.setattr(engine_module.Engine, 'start_ollama', lambda self, path, **k: started.append((path, k)))
    monkeypatch.setattr(engine_module.Engine, 'save', lambda self: pytest.fail('state rewritten'))
    assert eng.start_search_service() == 'started'
    assert started == [(str(executable), {'remember': False})]
