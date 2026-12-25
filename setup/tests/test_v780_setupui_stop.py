# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: stopping Setup part-way says what happened in plain words.

A run stopped by the person showed "Setup paused", "Setup needs your attention" and an empty bar, and Diagnostics said
only "Installation: Paused", which read like damage. Now it says "You stopped Setup. Nothing was changed after: <step>.
Your apps and projects are as they were." (or which apps and projects were done, when the stop came later), offers
Retry or Leave it, and Diagnostics says the same. Connect apps only is explained before it runs. Offscreen Qt,
disposable folders only; the engine's install is a stand-in that stops where a real run would.
"""
import json
import time

import pytest
from PySide6.QtWidgets import QApplication

from pmsetup import gui
from pmsetup.gui import CONNECT_APPS_ONLY, PAGE_CHOOSE, SetupWindow
from pmsetup.setup_log import RunLog, last_log
from pmsetup.system import Cancelled, Host, RETRY_HINT, stop_details, stopped_step, stopped_text, write_json

BEFORE_APPS = ('You stopped Setup. Nothing was changed after: Set up local search. Your apps and projects are as they '
               'were.')


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def window(loc, app):
    win = SetupWindow(loc, hosts=[Host('codex', 'Codex', True), Host('claude-code', 'Claude Code', True)],
                      auto_hook_check=False)
    win.project_job.wait(5000); app.processEvents()
    return win


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        self.now += 1.0
        return self.now


def test_the_stop_is_said_plainly():
    error = Cancelled()
    assert str(error) == 'You stopped Setup.' and error.code == 'CANCELLED'
    assert 'Nothing was changed after the step it was on' in error.remedy and 'paused' not in error.remedy.lower()
    assert stopped_text('Set up local search', 'search') == BEFORE_APPS
    assert stopped_text(None) == ('You stopped Setup. Nothing was changed after: the first step. Your apps and projects '
                                  'are as they were.')
    # Stopped while connecting apps: the ones set up before the stop are named, the rest are as they were.
    assert stopped_text('Connect your apps', 'integrations', apps=['Codex']) == (
        'You stopped Setup. Nothing was changed after: Connect your apps. Connected before you stopped: Codex. Your '
        'other apps and your projects are as they were.')
    assert stopped_text('Connect your apps', 'integrations').endswith('Your apps and projects are as they were.')
    # Stopped while updating projects: the apps are connected; what each project had is said (finished, with or
    # without a change, could not be set up, or not started: a stop never lands inside a project).
    text = stopped_text('Back up and update the selected projects', 'projects', updated=['Alpha', 'Beta'],
                        unchanged=['Quiet'], attention=['Delta'], not_started=['Gamma'])
    assert text == ('You stopped Setup. Nothing was changed after: Back up and update the selected projects. Your apps '
                    'are connected. Set up or updated before you stopped: Alpha and Beta (anything already there was '
                    'backed up first). Already up to date, checked: Quiet. Could not be set up: Delta. Not started: '
                    'Gamma. Your other projects are as they were.')
    # A record an earlier Setup left can still name a project stopped between two apps: said, with no promise.
    older = stopped_text('Back up and update the selected projects', 'projects', part_way=['Gamma'])
    assert 'Left part-way by that stop: Gamma.' in older and 'Retry finishes' not in older
    # The page that has the Retry button says what it does; Diagnostics in another window does not.
    assert stopped_text('Set up local search', 'search', retry=True) == BEFORE_APPS + ' ' + RETRY_HINT
    assert RETRY_HINT == 'Retry runs Setup again and keeps what is done.'
    assert stopped_text('Waiting for your apps to close', 'waiting').endswith(
        'Your apps are connected. Your projects are as they were.')
    for line in (text, BEFORE_APPS):
        assert '—' not in line


def test_what_a_stopped_run_did_is_read_from_setups_state_for_its_own_stage_only():
    started = 1000.0
    state = {'changes_summary': {'integrations_reused': ['claude-code'], 'integrations_updated': ['codex']},
             'project_results': [
                 {'name': 'Alpha', 'project': '/p/a', 'state': 'installed', 'checked_at': 1005.0},
                 {'name': 'Old', 'project': '/p/o', 'state': 'installed', 'checked_at': 900.0},     # an earlier run
                 {'name': 'Gamma', 'project': '/p/g', 'state': 'paused', 'hosts': {'codex': {'state': 'installed'}}},
                 {'name': 'Quiet', 'project': '/p/q', 'state': 'paused', 'hosts': {'codex': {'state': 'already_current'}}},
                 {'name': 'Delta', 'project': '/p/d', 'state': 'needs_attention'}]}
    empty = {'apps': [], 'part_way': [], 'updated': [], 'unchanged': [], 'attention': [], 'not_started': [],
             'notes_later': [], 'notes_failed': []}
    assert stop_details(state, 'integrations', started) == dict(empty, stage='integrations', apps=['codex'])
    # No record of the stop itself here (a stop inside a step, or one an earlier Setup left): this run's rows by time
    assert stop_details(state, 'projects', started) == dict(empty, stage='projects', updated=['Alpha'],
                                                            part_way=['Gamma'], attention=['Delta'])
    assert stop_details(state, 'search', started) == dict(empty, stage='search'), 'before the apps step nothing is read'
    assert stop_details({'project_results': 'bad', 'changes_summary': []}, 'projects') == dict(empty, stage='projects')
    state['project_results'][0]['changed'] = False
    assert stop_details(state, 'projects', started)['unchanged'] == ['Alpha'], 'no change needed is not called updated'


def test_the_step_a_run_stopped_at_comes_from_its_setup_log(loc):
    log = RunLog(loc, clock=Clock())
    for stage in ('package', 'tests', 'search'):
        log.progress(stage)
    log.finish('Paused')
    assert stopped_step(log.text()) == 'Set up local search'
    done = RunLog(loc, clock=Clock()); done.progress('integrations'); done.finish('Completed')
    assert stopped_step(done.text()) is None and stopped_step(None) is None and stopped_step('Result: Paused') is None


def test_a_stopped_run_says_what_happened_with_retry_or_leave_it(loc, app, monkeypatch):
    def install(self, selected, *, semantic=True):
        # Where the stop happened on the computer it was first seen on: during local search, before any app.
        self.emit('package', 'Verifying the complete Project Memory package', None)
        self.emit('tests', 'Getting the engine check ready', None)
        self.emit('search', 'Checking local semantic search', None)
        raise Cancelled()
    monkeypatch.setattr(gui.Engine, 'install', install)
    win = window(loc, app)
    try:
        assert win.pause.text() == 'Stop setup'
        win.selected = ['codex']; win.selected_projects = []; win.semantic.setChecked(False)
        win.start_install(); win.job.wait(10000)
        for _ in range(5):
            app.processEvents()
        assert win.stage_name.text() == 'You stopped Setup'
        assert win.progress_detail.text() == BEFORE_APPS + ' ' + RETRY_HINT
        assert not win.progress.isVisibleTo(win) and not win.percent_label.isVisibleTo(win), 'no empty bar'
        assert win.stage_checks['search'][0].text().endswith('Set up local search (stopped here)')
        assert win.retry_button.isVisibleTo(win) and win.leave_button.isVisibleTo(win)
        assert not win.pause.isVisibleTo(win) and not win.error_diagnostics.isVisibleTo(win)
        assert 'needs your attention' not in win.stage_name.text()
        assert 'Result: Paused' in last_log(loc) and stopped_step(last_log(loc)) == 'Set up local search'
        win.leave_stopped(); app.processEvents()
        assert win.pages.currentIndex() == PAGE_CHOOSE and dict(win.nav)['install'].isChecked()
    finally:
        if win.project_job is not None:
            win.project_job.wait(5000)
        win.close(); app.processEvents()


def test_a_stop_while_apps_were_connecting_names_the_ones_done(loc, app):
    win = window(loc, app)
    try:
        win.run_log = RunLog(loc); win.run_started = time.time() - 5
        win.pages.setCurrentIndex(2)
        for stage in ('package', 'search', 'integrations'):
            win.on_progress(stage, stage, None)
        write_json(loc.state_file, {'format': 2, 'changes_summary': {'integrations_reused': [],
                                                                     'integrations_updated': ['codex']}})
        win.failed('CANCELLED', str(Cancelled()), Cancelled().remedy, 'retry')
        assert win.progress_detail.text() == (
            'You stopped Setup. Nothing was changed after: Connect your apps. Connected before you stopped: Codex. '
            'Your other apps and your projects are as they were. ' + RETRY_HINT)
    finally:
        win.close(); app.processEvents()


def report(last_error=True):
    data = {'checks': [{'component': 'Installation', 'status': 'paused', 'detail': 'Selected integrations: Codex'}]}
    if last_error:
        data['last_error'] = {'code': 'CANCELLED', 'message': 'You stopped Setup.', 'remedy': 'Run Setup again.'}
    return json.dumps(data)


def test_diagnostics_never_says_only_paused(loc, app):
    win = window(loc, app)
    try:
        win.stopped_line = BEFORE_APPS             # this window's own run
        win.display_diagnostics(report())
        text = win.diagnostic_text.toPlainText()
        assert 'Installation: Stopped by you\n' + BEFORE_APPS in text
        assert 'Paused' not in text and 'Last setup issue' not in text
    finally:
        win.close(); app.processEvents()


def test_after_setup_was_closed_diagnostics_reads_the_step_from_the_setup_log(loc, app):
    log = RunLog(loc, clock=Clock())
    for stage in ('package', 'search', 'integrations'):
        log.progress(stage)
    log.finish('Paused'); assert log.save() is not None
    write_json(loc.state_file, {'format': 2, 'operation': {'mode': 'install', 'state': 'paused', 'started': 1.0},
                                'changes_summary': {'integrations_reused': [], 'integrations_updated': ['codex']}})
    win = window(loc, app)                          # a new window: it did not see the run
    try:
        win.display_diagnostics(report())
        text = win.diagnostic_text.toPlainText()
        assert 'Installation: Stopped by you' in text
        assert ('You stopped Setup. Nothing was changed after: Connect your apps. Connected before you stopped: Codex. '
                'Your other apps and your projects are as they were. Run Setup again when you are ready.') in text
        # With no log to read, it still says it plainly, without claiming what it cannot know.
        for path in (loc.data / 'setup-logs').glob('*.txt'):
            path.unlink()
        win.display_diagnostics(report(last_error=False))
        text = win.diagnostic_text.toPlainText()
        assert 'You stopped the last Setup run before it finished.' in text and 'as they were' not in text
    finally:
        win.close(); app.processEvents()


def test_connect_apps_only_is_explained_before_it_runs(loc, app):
    win = window(loc, app)
    try:
        win.update_project_count()
        assert win.next_button.text() == 'Connect apps only'
        assert win.project_count.text() == CONNECT_APPS_ONLY and win.next_button.toolTip() == CONNECT_APPS_ONLY
        assert 'no project is changed' in CONNECT_APPS_ONLY
        assert win.review() is True
        assert 'No project is ticked, so no project is changed' in win.summary.text()
        assert not loc.state_file.exists(), 'reviewing changes nothing'
    finally:
        win.close(); app.processEvents()
