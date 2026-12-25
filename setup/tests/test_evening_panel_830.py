# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: evening sorting on the control panel (panel.py): what its settings page and the line on the Projects page get, and
that "Sort them now" and evening sorting never run together. Disposable projects and a stand-in program only.
"""
import json
import time

import pytest

from pmsetup import background_watch, catch_up, evening, watcher
from test_panel_700 import Browser, engine_tree  # noqa: F401
from test_v801_catch_up_panel import StandIn, ids, running, status_of  # noqa: F401


@pytest.fixture
def quiet(monkeypatch):
    """No login item and no program is started by a test."""
    asked = []
    monkeypatch.setattr(background_watch, 'start', lambda loc: asked.append('start'))
    return asked


def signed_in(server):
    b = Browser(server)
    b.open()
    return b


def board(b):
    status, out = b.json('GET', '/api/watcher-board')
    assert status == 200, out
    return out['evening']


def change(b, **changes):
    return b.json('POST', '/api/watcher-settings', {'changes': {'evening': changes}})


def test_it_is_off_and_turned_on_only_by_the_person(running, quiet):  # noqa: F811
    server, world, folders, state = running
    b = signed_in(server)
    seen = board(b)
    assert seen == {'settings': {'on': False, 'from': 20, 'to': 8, 'minutes': 30, 'app': 'auto'}, 'running': None, 'waits': None,
                    'failed': [], 'runs': [], 'apps': ['claude-code', 'codex']}
    status, out = change(b, on=True)
    assert status == 200 and out['evening']['settings']['on'] is True
    assert quiet == ['start'], 'the program that starts it is running from now on'
    status, out = change(b, minutes=45, app='codex')
    assert status == 200 and out['evening']['settings'] == {'on': True, 'from': 20, 'to': 8, 'minutes': 45, 'app': 'codex'}
    assert quiet == ['start']
    assert watcher.settings(server.data)['evening']['minutes'] == 45
    for wrong in ({'minutes': 5000}, {'from': 24}, {'app': 'cowork'}, {'on': 'yes'}, {'folder': '/x'}):
        status, out = change(b, **wrong)
        assert status == 400, wrong
    assert watcher.settings(server.data)['evening'] == {'on': True, 'from': 20, 'to': 8, 'minutes': 45, 'app': 'codex'}


def test_what_the_last_evening_did_is_counted_from_the_projects_own_memory(running, quiet, monkeypatch):  # noqa: F811
    server, world, folders, state = running
    now = int(time.time() * 1000)
    run = {'night': '2026-11-10', 'app': 'claude-code', 'started_ms': now - 1800000, 'ended_ms': now - 60000, 'state': 'timed_out', 'waiting_before': 90}
    evening.write(server.data, {'runs': [dict(run, project=evening.name_of(str(folders['Lantern']))),
                                         dict(run, project=evening.name_of(str(folders['Tide Notes']))), dict(run, project='gone')]})
    asked = []

    def counted(V, L, root, start, end):
        asked.append((root, start, end))
        return {'sorted': 12, 'saved': 4, 'proposed': 1} if root == str(folders['Lantern']) else None
    monkeypatch.setattr(server.engine.data, 'sorted_between', counted, raising=False)
    b = signed_in(server)
    seen = board(b)
    known = ids(b)
    assert [(r['project'], r['name'], r['sorted'], r['saved'], r['proposed'], r['state']) for r in seen['runs']] == [
        (known['Lantern'], 'Lantern', 12, 4, 1, 'timed_out'), (known['Tide Notes'], 'Tide Notes', None, None, None, 'timed_out')]
    assert asked[0] == (str(folders['Lantern']), now - 1800000, now - 58000)
    board(b)
    assert [root for root, *_ in asked].count(str(folders['Lantern'])) == 1, 'a finished evening is counted once'
    assert str(folders['Lantern']) not in json.dumps(seen)


def test_the_engines_own_count_answers_for_a_real_memory(running):  # noqa: F811
    server, world, folders, state = running
    project = server.workspace.find(ids(signed_in(server))['Lantern'])
    assert server.workspace.sorted_between(project, 0, int(time.time() * 1000) + 1000)['proposed'] == 0


def test_sort_them_now_waits_while_the_evening_works(running, quiet):  # noqa: F811
    server, world, folders, state = running
    server.catch_up.hold = lambda: catch_up.only_one(server.data)
    b = signed_in(server)
    pid = ids(b)['Lantern']
    at_night = catch_up.Runs(popen=lambda command, cwd, env: StandIn(command, cwd, env), poll=0.01, hold=lambda: catch_up.only_one(server.data))
    root = str(folders['Tide Notes'])
    at_night.start(evening.name_of(root), root, 'codex', '/bin/codex', evening=True)
    try:
        evening.write(server.data, {'running': {'project': evening.name_of(root), 'app': 'codex', 'started_ms': int(time.time() * 1000), 'minutes': 30}})
        assert board(b)['running']['name'] == 'Tide Notes'
        plan = status_of(b, pid, plan=True)['plan']
        assert plan['can'] is False and plan['reason'].startswith('Evening sorting is working right now')
        status, out = b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})
        assert status == 409 and out['code'] == 'CATCH_UP_RUNNING' and not world.started
    finally:
        at_night.close(wait=2.0)
    assert status_of(b, pid, plan=True)['plan']['can'] is True
    status, out = b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})
    assert status == 200, out
    assert catch_up.runs_elsewhere(server.data) is True, 'and the evening sees that this one runs'


def test_the_watchers_log_says_when_it_began_and_ended(running):  # noqa: F811
    server, world, folders, state = running
    name = evening.name_of(str(folders['Lantern']))
    watcher.log(server.data, {'change': 'evening', 'kind': 'started', 'project': name, 'app': 'codex'})
    watcher.log(server.data, {'change': 'evening', 'kind': 'done', 'project': name, 'seconds': 300})
    status, out = signed_in(server).json('GET', '/api/watcher-board')
    lines = [(line['change'], line['kind'], line['name']) for line in out['log'] if line['change'] == 'evening']
    assert lines == [('evening', 'done', 'Lantern'), ('evening', 'started', 'Lantern')]
