# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the control panel's Watcher tab: the live board, the background watcher's switch and
the fix buttons on flags (run the waiting jobs, retire week-old ones, open Setup on a page).

A real panel server on a store saved through the packaged engine (test_panel_700's fixture); the engine's chores
starter and the program that opens Setup are played here, so nothing is started for real.
"""
import json
import sys

import pytest

from test_panel_700 import Browser, engine_tree, running  # noqa: F401 - pytest fixtures

import panel


class Chores:
    def __init__(self, started=True):
        self.calls, self.started = [], started

    def run_now(self, memory, reason=None, *, tidy_up=False):
        self.calls.append((memory, reason, tidy_up))
        return self.started


def ids(browser):
    status, out = browser.json('GET', '/api/workspace')
    assert status == 200, out
    return {p['name']: p['id'] for p in out['projects']}


def test_the_board_lists_each_project_and_area_read_only(running):
    server, engine, current, older = running
    b = Browser(server).open()
    status, out = b.json('GET', '/api/watcher-board')
    assert status == 200 and out['ok']
    names = [row['name'] for row in out['board']]
    assert 'Tide Notes' in names and 'Old Project' in names
    assert all(len(area['strip']) == 24 for row in out['board'] for area in row['areas'])
    assert out['settings']['background'] is True and out['service'] == {'state': 'not_started'}
    assert not (server.data / 'watch' / 'last-passed.json').exists(), 'reading the board checks nothing'
    status, out = b.json('GET', '/api/watcher')
    assert status == 200 and (server.data / 'watch' / 'last-passed.json').exists(), 'opening the tab checks'


def test_run_and_retire_go_through_the_engines_own_chores(running, monkeypatch):
    server, engine, current, older = running
    chores = Chores()
    monkeypatch.setattr(engine, 'background', chores)
    b = Browser(server).open()
    pid = ids(b)['Tide Notes']
    status, out = b.json('POST', '/api/watcher-fix', {'project': pid, 'fix': 'run_jobs'})
    assert status == 200 and out['fixed'] == {'fix': 'run_jobs', 'started': True, 'project': pid}
    status, out = b.json('POST', '/api/watcher-fix', {'project': pid, 'fix': 'retire_jobs'})
    assert status == 200 and out['fixed']['started'] is True
    assert chores.calls == [(str(current / 'project_memory'), 'watcher_run_jobs', False),
                            (str(current / 'project_memory'), 'watcher_retire_jobs', True)]
    log = [line for line in (server.data / 'watch' / 'log.jsonl').read_text().splitlines() if '"fix"' in line]
    assert len(log) == 2 and all(json.loads(line)['change'] == 'fix' for line in log)
    assert str(current) not in (server.data / 'watch' / 'log.jsonl').read_text(), 'no paths in the log'


def test_an_older_project_or_an_unknown_fix_is_refused(running, monkeypatch):
    server, engine, current, older = running
    chores = Chores()
    monkeypatch.setattr(engine, 'background', chores)
    b = Browser(server).open()
    projects = ids(b)
    status, out = b.json('POST', '/api/watcher-fix', {'project': projects['Old Project'], 'fix': 'run_jobs'})
    assert status == 409 and out['code'] == 'READ_ONLY'
    status, out = b.json('POST', '/api/watcher-fix', {'project': projects['Tide Notes'], 'fix': 'delete_everything'})
    assert status == 400
    assert chores.calls == []


def test_open_in_setup_starts_only_the_recorded_copy_on_a_known_page(running, monkeypatch, tmp_path):
    server, engine, current, older = running
    started = []
    monkeypatch.setattr(panel.subprocess if hasattr(panel, 'subprocess') else __import__('subprocess'), 'Popen',
                        lambda command, **kw: started.append(command))
    b = Browser(server).open()
    status, out = b.json('POST', '/api/watcher-open-setup', {'page': 'move'})
    assert status == 409 and out['code'] == 'SETUP_NOT_FOUND'
    app = tmp_path / 'Project Memory Setup.app'
    app.mkdir()
    state = json.loads((server.data / 'installation.json').read_text())
    state['setup_copy'] = {'version': '7.6.0', 'path': str(app), 'at': 1}
    (server.data / 'installation.json').write_text(json.dumps(state))
    status, out = b.json('POST', '/api/watcher-open-setup', {'page': 'move'})
    assert status == 200 and out['opened'] is True
    expected = ['open', '-n', str(app), '--args', '--page', 'move'] if sys.platform == 'darwin' else [str(app), '--page', 'move']
    assert started == [expected]
    status, out = b.json('POST', '/api/watcher-open-setup', {'page': '--evil'})
    assert status == 400 and len(started) == 1


def test_setup_opens_on_the_page_it_is_asked_for(loc, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    try:
        window.project_job.wait(5000)
        window.open_page('move')
        assert window.mode == 'move'
        opened = []
        monkeypatch.setattr(window, 'open_families', lambda: opened.append(True))
        window.open_page('families')
        for _ in range(20):
            app.processEvents()
            if opened:
                break
            import time
            time.sleep(0.05)
        assert opened == [True]
        window.open_page('setup')
        assert window.mode == 'install'
    finally:
        window.close(); app.processEvents()


def test_the_kept_view_keeps_the_spacing_default_and_the_map_dimension():
    """7.6.0: the map's spacing dial can make the person's spacing the default; the panel keeps it."""
    kept = panel.clean_ui({'mapSpacingDefault': 1.75, 'mapDim': '2d', 'other': 1})
    assert kept == {'mapSpacingDefault': 1.75, 'mapDim': '2d'}
    for bad in (0.1, 9, True, 'wide', None):
        assert 'mapSpacingDefault' not in panel.clean_ui({'mapSpacingDefault': bad})
    assert 'mapDim' not in panel.clean_ui({'mapDim': '4d'})


def test_the_kept_view_keeps_look_alike_pairs_the_person_kept():
    """7.6.0: "Keep both" is remembered by the panel on this computer."""
    kept = panel.clean_ui({'pairsKept': ['abc:decision/DEC-1|decision/DEC-2', 7, 'x' * 400]})
    assert kept == {'pairsKept': ['abc:decision/DEC-1|decision/DEC-2']}
