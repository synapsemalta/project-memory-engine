# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0 review fixes: the time left for notes, and three small things the first page said wrongly.

- The time left is worked out from the notes actually prepared, at the search model's own recent rate: the helper's
  start-up is not counted as note time and a handful of notes never outweighs a big project (a 12-note run once made
  2 minutes of work read as 14). What is said after the hand-over is honest about how the rest gets done: a little at
  a time while the project is used (nothing prepares them for a project nobody opens), or all at once with Finish now.
- Refresh list shows its tick only when the list was read; Add a project folder says "ticked" only for a row that is;
  and an added folder is found whatever way its path is spelled (a folder dialog on Windows gives forward slashes).
Offscreen Qt and disposable folders only; fakes for the helper.
"""
import functools
import json
import ntpath
import time
from pathlib import Path
from threading import Event

import pytest

from pmsetup import search_model, search_vectors
from pmsetup.system import Host, SetupError, path_key

MODEL = search_model.DEFAULT_MODEL


# ── the time left for notes ──────────────────────────────────────────────────────────────────────────────

def test_the_rate_is_the_models_own_recent_one_from_the_part_that_prepared_the_most():
    assert search_vectors.recent_rate({'state': 'complete', 'published': 12, 'seconds_per_note': 0.031}) == (0.031, 12)
    switched = {'state': 'switched', 'prepare': {'published': 480, 'seconds_per_note': 0.9},
                'catch_up': {'published': 9, 'seconds_per_note': 2.5}}
    assert search_vectors.recent_rate(switched) == (0.9, 480), 'not the few notes caught up afterwards'
    assert search_vectors.recent_rate({'published': 7, 'seconds_per_note': 0.03}) is None, 'less than one full batch'
    assert search_vectors.recent_rate({'published': 40}) is None and search_vectors.recent_rate(None) is None
    assert search_vectors.recent_rate({'published': 40, 'seconds_per_note': 0}) is None


def test_start_up_is_not_counted_and_a_few_notes_never_outweigh_a_big_project():
    """A small project (12 notes, the helper took 1.9 s to start) and a big one (500 of 5,000 notes in its share).
    The model took 0.03 s a note in both."""
    clock = iter([0.0, 0.0, 2.3, 2.3, 17.9] + [18.0] * 20)
    results = [{'project': '/p/small', 'name': 'Small', 'state': 'installed'},
               {'project': '/p/big', 'name': 'Big', 'state': 'installed'}]

    def runner(loc, project, action, *, model=None, seconds=0, on_event=None, cancel=None):
        if project == '/p/small':
            return {'state': 'complete', 'model': MODEL, 'records': 400, 'already_searchable': 388, 'published': 12,
                    'to_fill': 12, 'skipped': 0, 'seconds_per_note': 0.03}
        return {'state': 'time_up', 'model': MODEL, 'records': 5000, 'already_searchable': 0, 'published': 500,
                'to_fill': 5000, 'skipped': 0, 'seconds_per_note': 0.031}
    said = []
    search_vectors.prepare_projects(None, results, MODEL, lambda *a: said.append(a), Event(), runner=runner,
                                    clock=lambda: next(clock))
    kept = [(r['search_vectors'].get('seconds_per_note'), r['search_vectors'].get('notes_timed')) for r in results]
    assert kept == [(0.03, 12), (0.031, 500)], 'the helper start-up (1.9 s for 12 notes) is not note time'
    speed = search_vectors.computer_speed({'project_results': results}, MODEL)
    assert 0.03 <= speed <= 0.031, 'weighted by the notes each rate comes from'
    assert search_vectors.time_left_text(500, 5000, speed).startswith('About 2 minutes of preparing left')
    # After the hand-over the run says how the rest gets done
    assert said[-1] == ('vectors', search_vectors.HANDED_OVER, 100)


def test_what_is_said_after_the_hand_over_is_honest_about_the_rest():
    said = search_vectors.HANDED_OVER
    assert 'a little at a time while each project is used (not while it stays closed)' in said
    assert 'search by keywords works meanwhile' in said and 'Finish now does them all at once.' in said
    left = search_vectors.time_left_text(100, 2500, 1.0)
    assert left == ('About 40 minutes of preparing left with Finish now; otherwise the notes get ready a little at a '
                    'time, only while this project is used.')
    for text in (said, left, search_vectors.STOPPED_NOTES):
        assert 'in the background it takes longer' not in text and '—' not in text
    assert search_vectors.time_left_text(10, 10, 1.0) is None and search_vectors.time_left_text(1, 10, None) is None


def test_this_computers_speed_comes_from_the_notes_prepared_else_from_measure():
    state = {'project_results': [
        {'search_vectors': {'model': MODEL, 'seconds_per_note': 0.2, 'notes_timed': 8}},
        {'search_vectors': {'model': MODEL, 'seconds_per_note': 0.03, 'notes_timed': 792}},
        {'search_vectors': {'model': 'qwen3-embedding:4b', 'seconds_per_note': 9.0, 'notes_timed': 50}},
        {'search_vectors': {'model': MODEL, 'seconds_per_note': 900}}, 'not a row']}
    assert search_vectors.computer_speed(state, MODEL) == 0.0317, 'never the slowest rate seen'
    assert search_vectors.computer_speed(state, 'qwen3-embedding:4b') == 9.0
    older = {'project_results': [{'search_vectors': {'model': MODEL, 'seconds_per_note': 0.5}},
                                 {'search_vectors': {'model': MODEL, 'seconds_per_note': 0.7}}]}
    assert search_vectors.computer_speed(older, MODEL) == 0.6, 'rows without a count weigh the same'
    measured = {'search_model': {'measurements': {MODEL: {'seconds_per_note': 0.2}}}}
    assert search_vectors.computer_speed(measured, MODEL) == 0.2 and search_vectors.computer_speed({}, MODEL) is None


# ── the first page ───────────────────────────────────────────────────────────────────────────────────────

def test_one_spelling_for_a_folder_however_a_dialog_writes_it():
    dialog, row = 'C:/Users/sam/Projects/Tide Notes', 'C:\\Users\\sam\\Projects\\Tide Notes'
    assert dialog != row and path_key(dialog, flavour=ntpath) == path_key(row, flavour=ntpath)
    assert path_key('c:/users/SAM/Projects/Tide Notes/', flavour=ntpath) == path_key(row, flavour=ntpath)
    assert path_key('C:/Users/sam/Projects/Tide', flavour=ntpath) != path_key(row, flavour=ntpath)
    here = Path(__file__).resolve().parent
    assert path_key(str(here) + '/') == path_key(here) == path_key(here / '.' / '')


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def settle(app, rounds=10):
    for _ in range(rounds):
        app.processEvents(); time.sleep(0.01)


@pytest.fixture
def win(loc, app, monkeypatch):
    from pmsetup import gui
    monkeypatch.setenv('PROJECT_MEMORY_WATCH', '0')
    window = gui.SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    window.project_job.wait(5000); settle(app)
    yield window
    if window.project_job is not None:
        window.project_job.wait(5000)
    window.close(); settle(app)


def rows(window):
    from PySide6.QtCore import Qt
    items = [window.projects_table.topLevelItem(i) for i in range(window.projects_table.topLevelItemCount())]
    return {item.data(0, Qt.UserRole).name: item.checkState(0) == Qt.Checked for item in items}


def test_refresh_shows_its_tick_only_when_the_list_was_read(loc, app, win, monkeypatch):
    win.refresh_list(); win.project_job.wait(5000); settle(app)
    assert win.refresh_button.text() == 'Refreshed ✓' and 'could not be read' not in win.discovery_note.text()
    win.refresh_button._pm_flash.stop(); win.refresh_button.setText('Refresh list')

    def broken(state, extra, emit, cancel):
        raise SetupError('CONFIG_UNREADABLE', 'Cannot read installation.json: bad', 'Restore valid JSON.')
    monkeypatch.setattr(win, 'find_projects', broken)
    win.refresh_list(); win.project_job.wait(5000); settle(app)
    assert win.refresh_button.text() == 'Could not refresh' and '✓' not in win.refresh_button.text()
    assert win.discovery_note.text() == ('The project list could not be read again (Cannot read installation.json: '
                                         'bad). The list shown may be out of date.')
    assert win.refresh_button.isEnabled(), 'it can be tried again'


def test_refresh_says_so_when_setups_own_list_cannot_be_read(loc, app, win):
    loc.data.mkdir(parents=True, exist_ok=True)
    loc.state_file.write_text('{ not json', encoding='utf-8')
    win.refresh_list(); win.project_job.wait(5000); settle(app)
    assert win.refresh_button.text() == 'Could not refresh'
    assert win.discovery_note.text().startswith('The project list could not be read again (Cannot read installation.json')
    loc.state_file.unlink()
    win.refresh_button._pm_flash.stop(); win.refresh_button.setText('Refresh list')
    win.refresh_list(); win.project_job.wait(5000); settle(app)
    assert win.refresh_button.text() == 'Refreshed ✓' and 'could not be read' not in win.discovery_note.text()


def test_an_added_folder_is_called_ticked_only_when_it_is(loc, app, win, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    # A folder that cannot be selected (the whole user folder): added, not ticked, and the line says why
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', staticmethod(lambda *a, **k: str(loc.home)))
    win.add_project(); win.project_job.wait(5000); settle(app)
    note = win.discovery_note.text()
    assert rows(win) == {loc.home.name: False}
    assert note.startswith(f'Added {loc.home.name} to the list. It is not ticked: ') and 'ticked.' not in note
    assert 'not a project' in note, 'the row\'s own reason'


def test_an_added_folder_is_found_and_ticked_however_the_dialog_spells_it(loc, app, win, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    folder = loc.home / 'Projects' / 'Fresh'; folder.mkdir(parents=True)
    # As a folder dialog can return it: forward slashes (on Windows the rows have backslashes) and a separator at the end
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', staticmethod(lambda *a, **k: folder.as_posix() + '/'))
    win.add_project()
    assert win.missing_project_button.text() == 'Added ✓'
    win.project_job.wait(5000); settle(app)
    assert rows(win) == {'Fresh': True}
    assert win.discovery_note.text().startswith('Added Fresh to the list, ticked.')
    win.add_project()                                    # the same folder again, spelled the same way
    assert win.missing_project_button.text() == 'Already in the list, ticked ✓'


def test_a_forward_slash_windows_path_matches_its_row(loc, app, win, monkeypatch):
    """The list as a Windows PC has it: the row's path with backslashes, the added folder as the dialog gave it."""
    import pmsetup.system as system
    from pmsetup.projects import Project
    monkeypatch.setattr(system, 'path_key', functools.partial(path_key, flavour=ntpath))
    row = Project('C:\\Users\\sam\\Projects\\Tide Notes', 'Tide Notes', None, 'Install',
                  detail='No Project Memory installation found.')
    win.extra_projects = ['C:/Users/sam/Projects/Tide Notes']
    win.added_folder = 'C:/Users/sam/Projects/Tide Notes'
    win.projects_discovered(([row], []), {})
    assert rows(win) == {'Tide Notes': True}, 'ticked: the added folder is the row (it never matched before)'
    assert win.discovery_note.text().startswith('Added Tide Notes to the list, ticked.')
    win.extra_projects = []


def test_the_review_page_says_how_the_rest_of_the_notes_gets_done(loc, app, win):
    from pmsetup.projects import inspect_project
    folder = loc.home / 'Projects' / 'Fresh'; folder.mkdir(parents=True)
    win.extra_projects.append(str(folder))
    win.refresh_projects(); win.project_job.wait(5000); settle(app)
    win.semantic.setChecked(True)
    assert win.review() is True
    said = win.summary.text()
    assert 'a little at a time while each project is used (not while it stays closed)' in said
    assert 'Finish now does them all at once' in said and inspect_project(folder).action == 'Install'
