# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.5: the Move tab; the last run's results stay after Setup is closed.

The Move tab moves a project's memory to another computer with the engine's own move module,
through the move helper (app/move.py) that Setup runs with its private Python. Here the helper's
answers are given by the test, so every page, dialog and call can be checked; the helper itself is
run for real at the end, against the packaged engine when the payload carries it.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import types

import pytest
from PySide6.QtWidgets import QApplication

from pmsetup import ENGINE_VERSION, hook_outcomes as outcomes, move_steps
from pmsetup.gui import PAGE_CHOOSE, PAGE_FINISH, PAGE_MOVE, PAGE_MOVE_CHECK, PAGE_PROGRESS, SetupWindow
from pmsetup.projects import Project, inspect_project
from pmsetup.system import Host, SetupError, read_json, write_json

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def project(loc, name, *, version=ENGINE_VERSION, moved=None, copied_from=None):
    folder = loc.home / name
    memory = folder / 'project_memory'
    (memory / 'runtime').mkdir(parents=True)
    (memory / 'scripts').mkdir()
    (memory / 'scripts/memory_v62.py').write_text(f"VERSION = '{version}'\n")
    (memory / 'runtime/migration-v8.json').write_text(json.dumps({
        'stage': 6, 'store_path': copied_from or str(memory / 'memory.sqlite')}))
    if moved:
        (memory / 'runtime/moved-out.json').write_text(json.dumps({'format': 1, 'moved_out_at_ms': moved}))
    return folder


def window(loc, app, monkeypatch, folders=(), answers=None):
    """A Setup window whose project list holds these folders; the move helper answers from `answers`."""
    state = read_json(loc.state_file, {}) or {}
    state.update({'format': 2, 'integrations': {'codex': {'status': 'installed'}},
                  'projects': {str(f): {'hosts': ['codex']} for f in folders}})
    write_json(loc.state_file, state)
    calls = []

    def helper(loc_, *args, **kwargs):
        calls.append(list(args))
        reply = (answers or {}).get(args[0])
        if isinstance(reply, Exception):
            raise reply
        return reply(args) if callable(reply) else dict(reply or {'ok': True})
    monkeypatch.setattr(move_steps, 'helper', helper)
    win = SetupWindow(loc, hosts=[Host('codex', 'Codex', True), Host('claude-code', 'Claude Code', True)],
                      auto_hook_check=False)
    win.project_job.wait(5000); app.processEvents()
    told, asked = [], []
    monkeypatch.setattr(win, 'tell', lambda *a, **k: told.append((a, k)))
    monkeypatch.setattr(win, 'confirm', lambda *a, **k: asked.append((a, k)) or True)
    monkeypatch.setattr(win, 'refresh_projects', lambda: None)
    win.calls, win.told, win.asked = calls, told, asked
    win.show(); app.processEvents()
    return win


def settle(win, app):
    if win.job is not None:
        win.job.wait(10000)
    for _ in range(5):
        app.processEvents()


# -- the tab and its lists

def test_the_move_tab_sits_between_setup_and_uninstall(loc, app, monkeypatch):
    win = window(loc, app, monkeypatch)
    assert [key for key, _ in win.nav] == ['install', 'move', 'uninstall', 'diagnostics']
    win.choose_mode('move'); app.processEvents()
    assert win.pages.currentIndex() == PAGE_MOVE and win.mode == 'move'
    assert '●  Choose' in win.steps.text() and '○  Move' in win.steps.text()
    assert win.move_page.title_label.text() == 'Move a project to another computer'
    assert not win.move_in_button.isEnabled(), 'Move in waits for a file and a folder'
    win.close(); app.processEvents()


def test_only_current_projects_move_out_and_moved_ones_are_listed_apart(loc, app, monkeypatch):
    current = project(loc, 'Website Redesign')
    older = project(loc, 'Old Notes', version='6.0.1')
    moved = project(loc, 'Quarterly Report', moved=1793170000000)
    win = window(loc, app, monkeypatch, [current, older, moved])
    win.choose_mode('move'); app.processEvents()
    box = win.move_out_choice
    choices = [(box.itemText(i), box.model().item(i).isEnabled()) for i in range(box.count())]
    assert choices == [('Website Redesign', True), ('Old Notes (on 6.0.1: update it first)', False)]
    assert box.currentText() == 'Website Redesign' and win.move_out_button.isEnabled()
    assert f"aren't on {ENGINE_VERSION} yet" in win.move_out_note.text()
    assert win.moved_card.isVisible()
    texts = [w.text() for w in win.moved_card.findChildren(type(win.move_out_button))]
    assert texts == ['Make the file again…', 'Undo the move…']
    row = next(r for r in win.project_rows if r.name == 'Quarterly Report')
    assert (row.action, row.selectable) == ('Moved out', False)
    assert win.action_text(row, False) == 'Moved out'
    win.close(); app.processEvents()


def test_lists_built_again_leave_no_old_rows_behind(loc, app, monkeypatch):
    """Rows that are replaced are hidden and detached at once, not left painted until Qt deletes them."""
    moved = project(loc, 'Quarterly Report', moved=1793170000000)
    folder = loc.home / 'Website Redesign'; folder.mkdir()
    win = window(loc, app, monkeypatch, [moved], {'--inspect-file': SUMMARY, '--inspect-project': {'ok': True, 'state': 'none'}})
    win.choose_mode('move'); app.processEvents()
    for _ in range(3):
        win.refresh_move()                 # no event loop turn in between, so nothing is deleted yet
    buttons = [w.text() for w in win.moved_card.findChildren(type(win.move_out_button))]
    assert buttons == ['Make the file again…', 'Undo the move…']
    names = [w for w in win.moved_card.findChildren(type(win.move_check_title)) if w.text() == 'Quarterly Report']
    assert len(names) == 1
    choose(win, app, monkeypatch, str(loc.home / 'W.pmmove'), str(folder))
    win.check_move_in(); settle(win, app)
    first = len(win.move_check_card.findChildren(type(win.move_check_title)))
    win.show_move(); win.check_move_in(); settle(win, app)
    assert len(win.move_check_card.findChildren(type(win.move_check_title))) == first
    win.close(); app.processEvents()


def test_a_copy_of_a_moved_out_memory_is_listed_for_move_in_not_as_moved_out(loc, monkeypatch):
    """On the new computer, a whole folder copied after Move out is a copy to move in there."""
    from pmsetup import memory_v67_location as location
    monkeypatch.setattr(location, 'computer_id', lambda cache=None: 'a' * 32)
    elsewhere = project(loc, 'Copied Report', moved=1793170000000, copied_from='/Users/old/Projects/Copied Report/project_memory/memory.sqlite')
    cloned = project(loc, 'Cloned Report', moved=1793170000000)
    (cloned / 'project_memory/runtime/computer.json').write_text(json.dumps({'format': 1, 'computer': 'f' * 32}))
    here = project(loc, 'Quarterly Report', moved=1793170000000)
    (here / 'project_memory/runtime/computer.json').write_text(json.dumps({'format': 1, 'computer': 'a' * 32}))
    rows = {f.name: inspect_project(f) for f in (elsewhere, cloned, here)}
    assert (rows['Copied Report'].action, rows['Copied Report'].selectable) == ('Move in', False)
    assert (rows['Cloned Report'].action, rows['Cloned Report'].selectable) == ('Move in', False)
    assert 'another computer' in rows['Cloned Report'].detail
    assert (rows['Quarterly Report'].action, rows['Quarterly Report'].selectable) == ('Moved out', False)


def test_with_no_project_on_this_version_the_list_says_so_and_still_opens(loc, app, monkeypatch):
    """Nothing to move out yet: the list shows every project greyed out, never a blank box."""
    older = [project(loc, 'Old Notes', version='6.0.1'), project(loc, 'Team Handbook', version='6.0.1')]
    win = window(loc, app, monkeypatch, older)
    win.choose_mode('move'); app.processEvents()
    box = win.move_out_choice
    assert box.count() == 2 and not any(box.model().item(i).isEnabled() for i in range(box.count()))
    assert box.currentIndex() == -1 and box.currentData() is None
    assert box.placeholderText() == f'No project is on {ENGINE_VERSION} yet'
    assert not win.move_out_button.isEnabled()
    assert win.move_out_note.isVisible() and 'Update the one you want to move on the Setup tab first' in win.move_out_note.text()
    win.move_out(); app.processEvents()                       # nothing chosen: nothing asked, nothing run
    assert win.asked == [] and win.calls == [c for c in win.calls if c[0] != '--move-out']
    win.close(); app.processEvents()


def test_the_move_tab_reads_the_projects_again_after_an_update(loc, app, monkeypatch):
    """After updating every project the Move list still offered none (it kept the versions read
    when Setup opened). Opening the Move tab, and finishing an update, read the projects again."""
    folder = project(loc, 'Website Redesign', version='6.0.1')
    win = window(loc, app, monkeypatch, [folder])
    monkeypatch.setattr(win, 'refresh_projects', type(win).refresh_projects.__get__(win))
    win.choose_mode('move')
    win.project_job.wait(5000); [app.processEvents() for _ in range(5)]
    box = win.move_out_choice
    assert box.currentData() is None and not box.model().item(0).isEnabled()
    (folder / 'project_memory/scripts/memory_v62.py').write_text(f"VERSION = '{ENGINE_VERSION}'\n")   # updated meanwhile
    win.choose_mode('install'); win.choose_mode('move')
    assert box.placeholderText() == 'Checking your projects…' or not win.project_job.isRunning()
    win.project_job.wait(5000); [app.processEvents() for _ in range(5)]
    assert box.currentText() == 'Website Redesign' and box.currentData() is not None
    assert win.move_out_button.isEnabled() and not win.move_out_note.isVisible()
    win.close(); app.processEvents()


def test_finishing_an_update_reads_the_projects_again(loc, app, monkeypatch):
    folder = project(loc, 'Website Redesign')
    win = finished_run(loc, app, monkeypatch, folder)
    read = []
    monkeypatch.setattr(win, 'refresh_projects', lambda: read.append(True))
    win.installed(read_json(loc.state_file)); app.processEvents()
    assert read == [True]
    win.close(); app.processEvents()


def test_a_copied_folder_is_listed_for_move_in_not_for_update(loc, app):
    copied = project(loc, 'Copied Site', copied_from='/Users/someone/Projects/Copied Site/project_memory/memory.sqlite')
    row = inspect_project(copied)
    assert (row.action, row.selectable) == ('Move in', False)
    assert 'Move tab' in row.detail and "can't save" in row.detail
    same = project(loc, 'Same Site')
    assert inspect_project(same).selectable


# -- Move out

def test_move_out_asks_saves_the_file_and_says_where(loc, app, monkeypatch):
    current = project(loc, 'Website Redesign')
    target = loc.home / 'Desktop'; target.mkdir()
    win = window(loc, app, monkeypatch, [current], {'--move-out': {
        'ok': True, 'name': 'Website Redesign', 'file': str(target / 'W.pmmove'), 'bytes': 3355443}})
    saved = []
    monkeypatch.setattr(win, 'pick_save_file', lambda title, suggested: saved.append(Path(suggested)) or str(target / 'W.pmmove'))
    win.choose_mode('move'); app.processEvents()
    win.move_out(); settle(win, app)
    question = win.asked[0][0]
    assert question[1] == 'Move Website Redesign out of this computer?' and question[3] == 'Choose where to save…'
    assert saved[0].parent == target and saved[0].name.startswith('Website Redesign, moved out ') and saved[0].suffix == '.pmmove'
    assert win.calls == [['--move-out', str(current), '--to', str(target / 'W.pmmove'), '--name', 'Website Redesign']]
    (title, text, info), options = win.told[0]
    assert text == 'Website Redesign is moved out.' and '3.2 MB' in info and 'click Move in' in info
    assert options['reveal'] == str(target / 'W.pmmove')
    win.close(); app.processEvents()


def test_saying_no_changes_nothing(loc, app, monkeypatch):
    current = project(loc, 'Website Redesign')
    win = window(loc, app, monkeypatch, [current])
    monkeypatch.setattr(win, 'confirm', lambda *a, **k: False)
    win.choose_mode('move'); win.move_out(); settle(win, app)
    assert win.calls == []
    win.close(); app.processEvents()


def test_a_refused_move_out_shows_the_helpers_words(loc, app, monkeypatch):
    current = project(loc, 'Website Redesign')
    win = window(loc, app, monkeypatch, [current], {'--move-out': SetupError(
        'PROJECT_IN_USE', 'Project Memory is still running for this project: python (process 4).', 'Quit Codex and Claude.')})
    monkeypatch.setattr(win, 'pick_save_file', lambda *a: str(loc.home / 'W.pmmove'))
    win.choose_mode('move'); win.move_out(); settle(win, app)
    (title, text, info), options = win.told[0]
    assert text.startswith('Project Memory is still running') and info == 'Quit Codex and Claude.' and options['failed']
    assert win.move_out_button.isEnabled()
    win.close(); app.processEvents()


def test_make_the_file_again_and_undo_the_move(loc, app, monkeypatch):
    moved = project(loc, 'Quarterly Report', moved=1793170000000)
    win = window(loc, app, monkeypatch, [moved], {'--move-out': {'ok': True, 'name': 'Quarterly Report', 'file': 'x', 'bytes': 9},
                                                 '--undo': {'ok': True, 'state': 'here'}})
    monkeypatch.setattr(win, 'pick_save_file', lambda *a: str(loc.home / 'again.pmmove'))
    win.choose_mode('move'); app.processEvents()
    row = next(r for r in win.project_rows if r.name == 'Quarterly Report')
    win.move_file_again(row); settle(win, app)
    assert win.calls[-1] == ['--move-out', str(moved), '--to', str(loc.home / 'again.pmmove'), '--again', '--name', 'Quarterly Report']
    win.undo_move(row); settle(win, app)
    assert win.calls[-1] == ['--undo', str(moved)]
    assert win.asked[-1][1].get('warning') is True, 'Undo the move warns first'
    assert win.told[-1][0][1] == 'Quarterly Report saves on this computer again.'
    win.close(); app.processEvents()


# -- Move in

SUMMARY = {'ok': True, 'name': 'Website Redesign', 'project_id': 'P-1', 'moved_out_at_ms': 1793170000000,
           'from_system': 'Windows', 'counts': {'records': 214, 'vectors': 214}, 'bytes': 3355443}


def choose(win, app, monkeypatch, file, folder):
    monkeypatch.setattr(win, 'pick_move_file', lambda: file)
    monkeypatch.setattr(win, 'pick_folder', lambda: folder)
    win.choose_mode('move'); win.choose_move_file(); win.choose_move_folder(); settle(win, app)


def test_move_in_checks_the_file_shows_what_it_will_do_then_sets_the_project_up(loc, app, monkeypatch):
    folder = loc.home / 'Website Redesign'; folder.mkdir()
    win = window(loc, app, monkeypatch, [], {'--inspect-file': SUMMARY, '--inspect-project': {'ok': True, 'state': 'none'},
                                            '--move-in': {'ok': True, 'project': str(folder), 'name': 'Website Redesign'}})
    started = []
    monkeypatch.setattr(win, 'start_install', lambda: started.append((list(win.selected), [p.path for p in win.selected_projects])))
    choose(win, app, monkeypatch, str(loc.home / 'W.pmmove'), str(folder))
    assert win.move_in_button.isEnabled() and not win.copy_row.isVisible()
    win.check_move_in(); settle(win, app)
    assert win.pages.currentIndex() == PAGE_MOVE_CHECK and '✓  Choose' in win.steps.text()
    shown = [w.text() for w in win.move_check_card.findChildren(type(win.move_check_title))]
    assert 'Website Redesign' in shown and '✓ Complete and unchanged' in shown
    assert '214 notes and decisions (3.2 MB), with search data' in shown
    assert any(t.endswith('on a Windows PC') for t in shown)
    assert 'Setup connects Codex, then gets search ready.' in shown      # the apps ticked on the Setup tab
    assert not win.move_check_note.isVisible()
    win.confirm_move_in(); settle(win, app)
    assert win.calls[-1] == ['--move-in', str(folder), '--file', str(loc.home / 'W.pmmove')]
    assert started == [(['codex'], [str(folder)])]
    assert win.mode == 'install'
    win.close(); app.processEvents()


def test_a_copy_in_the_folder_is_put_aside_and_another_projects_memory_stops_it(loc, app, monkeypatch):
    folder = loc.home / 'Website Redesign'; folder.mkdir()
    # A copy from the other system names it; one from this system cannot say which (move_steps.copy_words; run 39).
    other = 'Mac' if move_steps.current_system() == 'Windows' else 'Windows'
    copy = {'ok': True, 'state': 'copied', 'project_id': 'P-1', 'came_from': {'system': other}}
    win = window(loc, app, monkeypatch, [], {'--inspect-file': SUMMARY, '--inspect-project': copy,
                                            '--move-in': {'ok': True, 'project': str(folder), 'name': 'Website Redesign'}})
    monkeypatch.setattr(win, 'start_install', lambda: None)
    choose(win, app, monkeypatch, str(loc.home / 'W.pmmove'), str(folder))
    assert win.copy_row.isVisible() and move_steps.system_words(other) in win.copy_text.text()
    win.check_move_in(); settle(win, app)
    assert win.move_check_note.isVisible() and win.move_note_title.text() == 'This folder already has a copy of this memory'
    assert 'nothing is deleted' in win.move_note_text.text() and win.confirm_move_button.isEnabled()
    win.confirm_move_in(); settle(win, app)
    assert win.calls[-1][-1] == '--set-aside'
    win.close(); app.processEvents()
    other = window(loc, app, monkeypatch, [], {'--inspect-file': SUMMARY,
                                              '--inspect-project': {'ok': True, 'state': 'here', 'project_id': 'P-2'}})
    choose(other, app, monkeypatch, str(loc.home / 'W.pmmove'), str(folder))
    other.check_move_in(); settle(other, app)
    assert other.move_note_title.text() == "This folder has another project's memory"
    assert not other.confirm_move_button.isEnabled()
    other.close(); app.processEvents()


def test_use_this_copy_here_warns_then_moves_the_copy_in(loc, app, monkeypatch):
    folder = loc.home / 'Website Redesign'; folder.mkdir()
    win = window(loc, app, monkeypatch, [], {'--inspect-project': {'ok': True, 'state': 'other_computer', 'project_id': 'P-1'},
                                            '--move-in': {'ok': True, 'project': str(folder), 'name': 'Website Redesign'}})
    started = []
    monkeypatch.setattr(win, 'start_install', lambda: started.append(True))
    monkeypatch.setattr(win, 'pick_folder', lambda: str(folder))
    win.choose_mode('move'); win.choose_move_folder(); settle(win, app)
    assert win.copy_row.isVisible() and 'another computer' in win.copy_text.text()
    win.use_copy_here(); settle(win, app)
    assert win.asked[-1][1].get('warning') is True
    assert 'original memory is no longer used' in win.asked[-1][0][2]
    assert win.calls[-1] == ['--move-in', str(folder), '--use-copy'] and started == [True]
    win.close(); app.processEvents()


# -- item 36: results kept after Setup is closed

def finished_run(loc, app, monkeypatch, folder):
    win = window(loc, app, monkeypatch, [folder])
    win.selected = ['codex']; win.selected_projects = [inspect_project(folder)]; win.run_started = time.time() - 30
    state = read_json(loc.state_file)
    state['project_results'] = [{'name': folder.name, 'project': str(folder), 'state': 'installed', 'changed': True,
                                 'hosts': {'codex': {'state': 'installed'}}, 'checked_at': time.time()}]
    write_json(loc.state_file, state)
    win.installed(state); app.processEvents()
    return win


def test_the_results_page_comes_back_after_setup_is_closed(loc, app, monkeypatch):
    folder = project(loc, 'Website Redesign')
    win = finished_run(loc, app, monkeypatch, folder)
    kept = read_json(loc.state_file)['last_run']
    assert kept['apps'] == ['codex'] and kept['projects'] == [{'path': str(folder), 'name': 'Website Redesign'}]
    assert kept['version'] == move_steps.VERSION
    win.close(); app.processEvents()
    again = window(loc, app, monkeypatch, [folder])
    assert again.pages.currentIndex() == PAGE_FINISH
    assert again.results_when.text().startswith('Results of the setup run on ')
    assert again.again_button.isVisible() and [p.path for p in again.selected_projects] == [str(folder)]
    again.run_setup_again(); app.processEvents()
    assert again.pages.currentIndex() == PAGE_CHOOSE
    again.close(); app.processEvents()


def test_a_new_run_replaces_the_kept_results_and_old_ones_are_not_shown(loc, app, monkeypatch):
    folder = project(loc, 'Website Redesign')
    win = finished_run(loc, app, monkeypatch, folder)
    monkeypatch.setattr(type(win), 'search_running_warning', lambda self: True)   # stop right after the start
    win.forget_results()
    assert 'last_run' not in read_json(loc.state_file)
    win.close(); app.processEvents()
    state = read_json(loc.state_file)
    state['last_run'] = {'format': 1, 'apps': ['codex'], 'projects': [{'path': str(folder), 'name': 'W'}],
                         'started': time.time() - 40 * 86400, 'finished': time.time() - 40 * 86400}
    write_json(loc.state_file, state)
    old = window(loc, app, monkeypatch, [folder])
    assert old.pages.currentIndex() == PAGE_CHOOSE and old.results_selection is None
    old.close(); app.processEvents()


def test_kept_results_drop_projects_that_are_gone():
    now = time.time()
    state = {'last_run': {'format': 1, 'version': move_steps.VERSION, 'apps': ['codex', 'unknown'],
                          'projects': [{'path': '/no/such/folder', 'name': 'x'}], 'started': now - 10, 'finished': now - 5}}
    kept = move_steps.remembered_run(state, now=now)
    assert kept['apps'] == ['codex'] and kept['projects'] == []
    assert move_steps.remembered_run({'last_run': {'format': 2}}) is None


def test_a_run_made_by_another_setup_version_is_not_shown(loc, app, monkeypatch):
    """7.0.0 build 2: the new Setup opened on 6.7.5's kept run (which kept no version) and called it
    "updated to 7.0.0"; a run kept by another version leaves Setup on its first page."""
    folder = project(loc, 'Website Redesign')
    now = time.time()
    for version in (None, '6.7.5', '9.9.9'):
        state = read_json(loc.state_file)
        state['last_run'] = {'format': 1, 'apps': ['codex'], 'projects': [{'path': str(folder), 'name': 'W'}],
                             'started': now - 40, 'finished': now - 30}
        if version:
            state['last_run']['version'] = version
        write_json(loc.state_file, state)
        assert move_steps.remembered_run(state, now=now) is None
        win = window(loc, app, monkeypatch, [folder])
        assert win.pages.currentIndex() == PAGE_CHOOSE and win.results_selection is None, version
        win.close(); app.processEvents()
    state['last_run']['version'] = move_steps.VERSION
    assert move_steps.remembered_run(state, now=now)['apps'] == ['codex']


# -- words

def test_going_back_leaves_a_moved_out_project_on_this_version(loc):
    """An earlier version would not know the memory moved out and would save to it again."""
    import test_rollback_672 as rb
    from pmsetup import rollback
    rb.installed(loc); rb.release(loc, rb.VERSION); rb.release(loc, rb.PREV)
    rb.project(loc, 'Alpha')
    moved = rb.project(loc, 'Quarterly Report')
    (moved / 'project_memory/runtime/moved-out.json').write_text(json.dumps({'format': 1, 'moved_out_at_ms': 1793170000000}))
    plan = rollback.plan(loc)
    assert plan['available'] and [p['name'] for p in plan['projects']] == ['Alpha']
    assert plan['unchanged'] == [{'name': 'Quarterly Report', 'path': str(moved),
                                  'why': f'moved to another computer, so it stays read-only on {rb.VERSION}'}]


# -- a copied project folder brings the old computer's .mcp.json

def _mcp(folder, servers):
    (folder / '.mcp.json').write_text(json.dumps({'mcpServers': servers}, indent=2))


def _journal(folder, root, system, state='complete'):
    runtime = folder / 'project_memory/runtime'; runtime.mkdir(parents=True, exist_ok=True)
    (runtime / 'move-in.json').write_text(json.dumps({'format': 1, 'state': state,
                                                     'origin': {'kind': 'move_file', 'from_root': root, 'from_system': system}}))


@pytest.mark.parametrize('root,system,script', [
    ('/Users/old/Projects/Website Redesign', 'Mac', '/Users/old/Projects/Website Redesign/project_memory/mcp-server/project_memory_server.py'),
    ('C:\\Users\\old\\Website Redesign', 'Windows', 'C:\\Users\\old\\Website Redesign\\project_memory\\mcp-server\\project_memory_server.py'),
])
def test_after_a_move_in_the_projects_own_old_connection_is_pointed_here(tmp_path, root, system, script):
    from pmsetup import claude_connection as cc
    folder = tmp_path / 'Website Redesign'; folder.mkdir()
    interpreter = tmp_path / 'data/releases/6.7.5/python/bin/python3'
    old = {'type': 'stdio', 'command': '/somewhere/old/python3', 'args': [script, '--root', root],
           'env': {'MEMORY_DIRECT_IO': '1', 'EXTRA': 'kept'}}
    other = {'type': 'stdio', 'command': '/usr/bin/other', 'args': ['x']}
    _mcp(folder, {'project-memory': old, 'other-server': other})
    with pytest.raises(SetupError) as refused:            # without a Move in: still a conflict to review
        cc.prepare(folder, interpreter)
    assert refused.value.code == 'MCP_CONFLICT'
    _journal(folder, root, system)
    assert cc.moved_from(folder) == (root, system)
    plan = cc.prepare(folder, interpreter, moved=cc.moved_from(folder))
    assert plan.action == 'relink_after_move' and plan.name == 'project-memory'
    plan.apply()
    servers = json.loads((folder / '.mcp.json').read_text())['mcpServers']
    assert servers['project-memory'] == {**old, 'command': str(interpreter), 'args': cc.server_args(folder)}
    assert servers['other-server'] == other
    assert cc.prepare(folder, interpreter, moved=cc.moved_from(folder)).action == 'preserve'   # once is enough


def test_a_connection_for_some_other_folder_is_still_a_conflict_after_a_move_in(tmp_path):
    from pmsetup import claude_connection as cc
    folder = tmp_path / 'Website Redesign'; folder.mkdir()
    other_root = '/Users/old/Projects/Another Project'
    _mcp(folder, {'project-memory': {'type': 'stdio', 'command': '/somewhere/python3', 'env': {'MEMORY_DIRECT_IO': '1'},
                                     'args': [other_root + '/project_memory/mcp-server/project_memory_server.py', '--root', other_root]}})
    _journal(folder, '/Users/old/Projects/Website Redesign', 'Mac')
    with pytest.raises(SetupError) as refused:
        cc.prepare(folder, tmp_path / 'python3', moved=cc.moved_from(folder))
    assert refused.value.code == 'MCP_CONFLICT'
    _journal(folder, '/Users/old/Projects/Website Redesign', 'Mac', state='ready')
    assert cc.moved_from(folder) is None                   # only a finished Move in counts


def test_the_move_words():
    assert move_steps.file_name('Site: v2/3', 1793170000000).endswith('.pmmove')
    assert '/' not in move_steps.file_name('Site: v2/3', 1793170000000) and ':' not in move_steps.file_name('a:b', 0)
    assert move_steps.size(3355443) == '3.2 MB' and move_steps.size(2000) == '2 KB'
    assert move_steps.memory_words({'records': 1}) == '1 note and decisions'
    for words in (move_steps.copy_words({'state': 'copied'}), *(n[1] for n in [
            move_steps.folder_note({'state': 'copied'}), move_steps.folder_note({'state': 'here'})])):
        assert '—' not in words


def test_hook_lines_say_a_project_moved_out(tmp_path):
    key = outcomes.project_key('/fixture/Moved')
    entry = outcomes.Ring(tmp_path, 'codex', key, 'UserPromptSubmit')
    entry.entry['started_at'] = round(time.time() - 120, 3)
    entry.record(status='ok', engine_code='moved_out')
    assert 'moved_out' in outcomes.ENGINE_CODES
    summary = outcomes.prompt_summary(tmp_path, 'codex', key)
    assert (summary['moved_out'], summary['failed'], summary['recent']) == (1, 0, 0)
    assert outcomes.prompt_line(tmp_path, 'codex', key).startswith('Moved to another computer: messages here are not recorded')


# -- activation and the helper

def stub_package(tmp_path, state, at=1793170000000):
    package = tmp_path / 'package'
    scripts = package / 'codex-skills-folder/project-memory/scripts'
    scripts.mkdir(parents=True)
    (scripts / 'memory_v67_move.py').write_text(
        f'def inspect_project(project):\n    return {{"state": {state!r}, "moved_out_at_ms": {at}}}\n'
        'def record_computer(project):\n    return {"recorded": True}\n')
    return package


def test_hook_lines_say_a_copy_is_not_moved_in_yet(tmp_path):
    key = outcomes.project_key('/fixture/Copied')
    entry = outcomes.Ring(tmp_path, 'codex', key, 'UserPromptSubmit')
    entry.entry['started_at'] = round(time.time() - 120, 3)
    entry.record(status='ok', engine_code='copied')
    assert {'copied', 'other_computer'} <= set(outcomes.ENGINE_CODES)
    summary = outcomes.prompt_summary(tmp_path, 'codex', key)
    assert (summary['copies'], summary['failed'], summary['recent']) == (1, 0, 0)
    assert outcomes.prompt_line(tmp_path, 'codex', key).startswith('Not moved in yet: messages here are not recorded until Move in')


@pytest.mark.parametrize('state,code', [('moved_out', 'MOVED_OUT'), ('copied', 'MEMORY_COPIED'), ('other_computer', 'MEMORY_COPIED')])
def test_activation_leaves_a_moved_or_copied_memory_alone(tmp_path, state, code):
    import activate
    with pytest.raises(SetupError) as caught:
        activate.memory_location(stub_package(tmp_path, state), tmp_path)
    assert caught.value.code == code and 'Move tab' in caught.value.remedy
    assert activate.memory_location(stub_package(tmp_path / 'b', 'here'), tmp_path)['state'] == 'here'
    assert activate.record_this_computer(stub_package(tmp_path / 'c', 'here'), tmp_path) == {'recorded': True}


def test_the_move_helper_runs_in_isolated_mode():
    run = subprocess.run([sys.executable, '-I', str(ROOT / 'move.py'), '--help'], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0 and 'Setup' in run.stdout, run.stderr


def test_the_move_helper_answers_with_the_packaged_engine(tmp_path):
    from fixture_paths import engine_root
    engine = engine_root()
    if not (engine / 'codex-skills-folder/project-memory/scripts/memory_v67_move.py').is_file():
        pytest.skip('this payload predates moving projects')
    release = tmp_path / 'data/releases/x'; release.mkdir(parents=True)
    from pmsetup.engine import copy_application
    copy_application(ROOT, release / 'app')
    (release / 'package').mkdir(parents=True)
    shutil.copytree(engine, release / 'package' / engine.name)
    folder = tmp_path / 'empty project'; folder.mkdir()
    env = dict(os.environ, MEMORY_DIRECT_IO='1')
    run = subprocess.run([sys.executable, '-I', '-B', str(release / 'app/move.py'), '--inspect-project', str(folder)],
                         capture_output=True, text=True, timeout=120, env=env)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)['state'] == 'none'
    refused = subprocess.run([sys.executable, '-I', '-B', str(release / 'app/move.py'), '--move-out', str(folder),
                              '--to', str(tmp_path / 'x.pmmove')], capture_output=True, text=True, timeout=120, env=env)
    answer = json.loads(refused.stdout)
    assert refused.returncode == 1 and answer['ok'] is False and answer['code'] == 'NO_MEMORY' and answer['remedy']
