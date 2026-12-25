# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.4: after a run, the Setup tab shows its results; no Modify tab.

Once an Install / update has finished in this window, the Setup tab (and Diagnostics' Back) bring
back the results page with What's left, not the first page. The results page has Run Setup again,
which goes to the first page. Before any run, Setup opens the first page as before. The Modify tab
is gone: it was the Setup page under another name.
"""
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pmsetup.gui import PAGE_CHOOSE, PAGE_DIAGNOSTICS, PAGE_FINISH, PAGE_UNINSTALL, SetupWindow
from pmsetup.projects import inspect_project
from pmsetup.system import Host, read_json, write_json

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def window(loc, app, monkeypatch=None):
    win = SetupWindow(loc, hosts=[Host('codex', 'Codex', True), Host('cowork', 'Claude Cowork', True)],
                      auto_hook_check=False)
    win.project_job.wait(5000); app.processEvents()
    if monkeypatch is not None:
        monkeypatch.setattr(win, 'run_diagnostics', lambda: None)
    win.show(); app.processEvents()
    return win


def finish_a_run(loc, app, win, selected=('codex',)):
    project = loc.home / 'ready'; project.mkdir(exist_ok=True)
    win.selected = list(selected); win.selected_projects = [inspect_project(project)]
    state = {'format': 2, 'integrations': {key: {'status': 'installed'} for key in selected},
             'projects': {str(project): {'hosts': list(selected), 'blocks': {}}},
             'project_results': [{'name': 'ready', 'project': str(project), 'state': 'installed', 'changed': True,
                                  'hosts': {key: {'state': 'installed'} for key in selected},
                                  'checked_at': time.time()}]}
    write_json(loc.state_file, state); win.installed(state); app.processEvents()
    return project


def test_there_is_no_modify_tab(loc, app):
    win = window(loc, app)
    assert [key for key, _ in win.nav] == ['install', 'move', 'uninstall', 'diagnostics']   # 6.7.5: Move
    header = win.nav[0][1].parentWidget()
    assert 'Modify' not in [b.text() for b in header.findChildren(type(win.help_button))]
    guide = (ROOT / 'docs/USER-GUIDE.md').read_text(encoding='utf-8')
    assert 'Modify' not in guide
    win.close(); app.processEvents()


def test_before_any_run_the_setup_tab_opens_the_first_page(loc, app):
    win = window(loc, app)
    assert win.pages.currentIndex() == PAGE_CHOOSE and win.results_selection is None
    win.choose_mode('uninstall'); win.choose_mode('install'); app.processEvents()
    assert win.pages.currentIndex() == PAGE_CHOOSE
    win.close(); app.processEvents()


def test_after_a_run_the_setup_tab_brings_back_its_results(loc, app):
    win = window(loc, app)
    finish_a_run(loc, app, win, ('codex', 'cowork'))
    assert win.pages.currentIndex() == PAGE_FINISH
    assert win.again_button.text() == 'Run Setup again' and win.again_button.isVisible()
    win.choose_mode('uninstall'); app.processEvents()
    assert win.pages.currentIndex() == PAGE_UNINSTALL
    # Reviewing a removal changes the window's selection; the results keep their own run's.
    win.remove_checkboxes['cowork'].setChecked(False); win.review(); app.processEvents()
    assert win.selected == ['codex']
    QTest.mouseClick(next(b for key, b in win.nav if key == 'install'), Qt.MouseButton.LeftButton); app.processEvents()
    assert win.pages.currentIndex() == PAGE_FINISH and win.mode == 'install'
    assert next(b for key, b in win.nav if key == 'install').isChecked()
    assert win.selected == ['codex', 'cowork'] and win.step_plugin.isVisible(), 'the steps of that run, not the review'
    assert win.steps.text().endswith("●  What's left")
    win.close(); app.processEvents()


def test_run_setup_again_goes_to_the_first_page_with_a_fresh_list(loc, app):
    win = window(loc, app)
    finish_a_run(loc, app, win)
    found = []
    real = win.refresh_projects
    win.refresh_projects = lambda: (found.append(True), real())
    QTest.mouseClick(win.again_button, Qt.MouseButton.LeftButton); app.processEvents()
    assert win.pages.currentIndex() == PAGE_CHOOSE and win.mode == 'install' and found == [True]
    assert next(b for key, b in win.nav if key == 'install').isChecked()
    assert win.steps.text().startswith('●  Choose')
    win.project_job.wait(5000); app.processEvents()
    # The results stay one click away until another run starts.
    win.choose_mode('install'); app.processEvents()
    assert win.pages.currentIndex() == PAGE_FINISH
    win.close(); app.processEvents()


def test_diagnostics_back_returns_to_the_results(loc, app, monkeypatch):
    win = window(loc, app, monkeypatch)
    finish_a_run(loc, app, win)
    QTest.mouseClick(next(b for key, b in win.nav if key == 'diagnostics'), Qt.MouseButton.LeftButton)
    assert win.pages.currentIndex() == PAGE_DIAGNOSTICS
    QTest.mouseClick(win.diagnostic_back, Qt.MouseButton.LeftButton); app.processEvents()
    assert win.pages.currentIndex() == PAGE_FINISH
    # From the first page after Run Setup again, Back also shows the results (as the Setup tab does).
    win.run_setup_again(); win.project_job.wait(5000); app.processEvents()
    win.show_diagnostics(); win.back_from_diagnostics(); app.processEvents()
    assert win.pages.currentIndex() == PAGE_FINISH and win.mode == 'install'
    # From the Uninstall page, Back returns there.
    win.choose_mode('uninstall'); win.show_diagnostics(); win.back_from_diagnostics(); app.processEvents()
    assert win.pages.currentIndex() == PAGE_UNINSTALL and win.mode == 'uninstall'
    win.close(); app.processEvents()


class Signal:
    def connect(self, *args):
        pass


class IdleJob:
    """Stands in for a run that has started (nothing runs)."""
    def __init__(self, *args):
        self.progress = self.done = self.failed = self.finished = Signal()
        self.cancel = SimpleNamespace(set=lambda: None, is_set=lambda: False)

    def start(self):
        pass

    def isRunning(self):
        return False


def test_a_new_run_or_a_removal_replaces_the_results(loc, app, monkeypatch):
    win = window(loc, app)
    finish_a_run(loc, app, win)
    assert win.results_selection == (['codex'], win.selected_projects)
    monkeypatch.setattr('pmsetup.gui.Job', IdleJob)
    win.choose_mode('install'); win.run_setup_again(); app.processEvents()
    win.start_install(); app.processEvents()
    assert win.results_selection is None and win.run_started is not None
    win.choose_mode('install'); app.processEvents()
    assert win.pages.currentIndex() == PAGE_CHOOSE, 'a run that did not finish has no results to show'
    finish_a_run(loc, app, win)
    win.mode = 'uninstall'; win.installed({'uninstall_preserved': []}); app.processEvents()
    assert win.results_selection is None
    win.close(); app.processEvents()


def test_going_back_to_the_earlier_version_drops_the_results(loc, app, monkeypatch):
    win = window(loc, app)
    finish_a_run(loc, app, win)

    class Done:
        completed = True

        def __init__(self, *args, **kwargs):
            pass

        def exec(self):
            return 0
    monkeypatch.setattr('pmsetup.rollback_dialog.RollbackDialog', Done)
    win.show_rollback()
    assert win.results_selection is None
    win.close(); app.processEvents()
