# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2: the setup log: time per step and the computer.

Each Install / update keeps a plain text log in Setup's data folder (the newest ten).
Diagnostics' "Last setup log" and the finish screen's "See how long each step took" show it
with Copy and Save. It names projects and apps, never memory content or account details.
"""
from pathlib import Path

from PySide6.QtWidgets import QApplication, QPushButton
from pmsetup import VERSION, ENGINE_VERSION
from pmsetup import setup_log
from pmsetup.setup_log import RunLog, duration, last_log
from pmsetup.system import Host


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def run(loc, clock, before=0):
    log = RunLog(loc, clock=clock, wall=lambda: 1793030400.0)
    clock.now += before                                    # checking the selected projects
    for stage, seconds in [('access', 3), ('package', 20), ('runtime', 18), ('tests', 190), ('download', 40),
                           ('search', 25), ('integrations', 9), ('waiting', 30), ('projects', 300), ('waiting', 12),
                           ('projects', 40), ('vectors', 41)]:
        log.progress(stage, 'message'); clock.now += seconds
    return log


def test_each_step_is_timed_and_repeats_add_up(loc):
    clock = Clock()
    log = run(loc, clock, before=4)
    log.finish('Completed', projects=[{'project': '/Users/someone/Greenery Operations', 'state': 'installed',
                                      'version': VERSION}, {'name': 'Arcadia', 'state': 'needs_attention'}])
    steps = dict(log.steps)
    assert steps['Check the selected projects'] == 4
    assert steps['Waiting for macOS to allow folder access'] == 3
    assert steps['Prepare memory files'] == 38               # package + runtime are one step
    assert steps['Set up local search'] == 65
    assert steps['Waiting for your apps to close'] == 42     # it came back once
    assert steps['Back up and update the selected projects'] == 340
    text = log.text([Host('codex', 'Codex', True, version='1.4.0'), Host('cowork', 'Claude Cowork', False)])
    # 7.6.0: never better than the worst project (it said "Completed" here before).
    assert 'Result: Needs attention (1 of 2 projects)' in text and 'Total time: 12 min 12 s' in text
    assert '  Greenery Operations: done (' + VERSION + ')' in text and 'Arcadia: needs attention' in text
    assert '/Users/someone' not in text                      # project names, never paths
    assert f'Project Memory Setup: {VERSION}' in text and f'engine {ENGINE_VERSION}' in text
    assert 'Apps found: Codex 1.4.0' in text and 'Claude Cowork' not in text
    assert 'Memory: ' in text and 'Free disk space: ' in text


def test_durations_read_plainly():
    assert [duration(s) for s in (0, 59.4, 61, 3599, 3720)] == ['0 s', '59 s', '1 min 1 s', '59 min 59 s', '1 h 2 min']


def test_the_newest_ten_logs_are_kept_and_the_newest_is_shown(loc):
    for minute in range(12):
        clock = Clock()
        log = RunLog(loc, clock=clock, wall=lambda minute=minute: 1793030400.0 + minute * 60)
        log.finish('Completed' if minute < 11 else 'Needs attention', detail=None if minute < 11 else 'PROJECT_SETUP')
        assert log.save() is not None
    logs = sorted((loc.data / setup_log.FOLDER).glob('setup-*.txt'))
    assert len(logs) == 10
    assert 'Result: Needs attention (PROJECT_SETUP)' in last_log(loc)


def test_the_window_copies_and_saves_the_log(loc, tmp_path):
    from pmsetup.setup_log_dialog import SetupLogDialog
    app = QApplication.instance() or QApplication([])
    target = tmp_path / 'log.txt'
    dialog = SetupLogDialog(loc, text='Project Memory Setup log\n', save_dialog=lambda *a: (str(target), ''))
    dialog.copy()
    assert QApplication.clipboard().text() == 'Project Memory Setup log\n'
    assert dialog.copy_button.objectName() == 'done' and dialog.copy_button.text() == '✓ Copied'
    dialog.save()
    assert target.read_text() == 'Project Memory Setup log\n' and dialog.save_button.text() == '✓ Saved'
    empty = SetupLogDialog(loc)
    assert 'No setup log yet' in empty.view.toPlainText()
    assert not empty.copy_button.isEnabled() and not empty.save_button.isEnabled()
    dialog.close(); empty.close(); app.processEvents()


def test_diagnostics_and_the_finish_screen_open_it_and_a_run_keeps_one(loc, monkeypatch):
    from pmsetup.gui import SetupWindow
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)])
    assert any(b.text() == 'Last setup log' for b in window.findChildren(QPushButton))
    assert window.log_link.text() == 'See how long each step took' and window.log_link.objectName() == 'link'
    window.run_log = RunLog(loc)
    window.on_progress('tests', 'Checking the engine', None)
    window.failed('PROJECT_SETUP', 'Project setup could not finish.', 'Review it.')
    assert 'Result: Needs attention (PROJECT_SETUP)' in last_log(loc)
    assert 'Check the memory engine' in last_log(loc)
    opened = []
    monkeypatch.setattr('pmsetup.setup_log_dialog.SetupLogDialog.exec', lambda self: opened.append(self.text))
    window.show_setup_log()
    assert opened and 'Needs attention' in opened[0]
    window.close(); app.processEvents()
