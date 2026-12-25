# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.1: the control panel's side of tidy-up numbers and the Catch up button (panel.py).

The engine's tidy-up numbers reach the Home card and the project's page as they are (numbers and dates only). The
Catch up button's requests: /api/catch-up-status (with plan=1: what a start would do, and with which app),
/api/catch-up-start (after the person said yes) and /api/catch-up-stop. One project at a time, never a project that
is read-only here, never an app the project is not set up for, never while Setup changes things. The chat's program
is a stand-in and the numbers of what it "saved" are laid over the engine's by the test: no real AI app runs, and
disposable folders and made-up stores only.
"""
import json
import os
from pathlib import Path
import subprocess
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
import panel  # noqa: E402
from pmsetup import catch_up  # noqa: E402
from pmsetup.system import setup_lock  # noqa: E402
from test_panel_700 import Browser, engine_tree, seed  # noqa: E402,F401

TIDY_KEYS = {'days', 'learned', 'passes', 'passes_in_days', 'notes_decided_in_days', 'proposals_waiting', 'proposals_max',
             'waiting', 'nothing_learned'}


class StandIn:
    """The chat's program: runs until it is told to end."""

    def __init__(self, command, cwd, env):
        self.command, self.cwd, self.env, self.code, self.asked = command, cwd, env, None, []

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired(self.command, timeout)
        return self.code

    def terminate(self):
        self.asked.append('terminate')
        self.code = -15

    def kill(self):
        self.asked.append('kill')
        self.code = -9


class World:
    """What the test lays over the engine's numbers and what the stand-in programs were asked to do."""

    def __init__(self):
        self.tidy, self.started, self.programs, self.refuse = {}, [], {'claude-code': 'claude', 'codex': 'codex'}, None

    def popen(self, command, cwd=None, env=None):
        if self.refuse is not None:
            raise self.refuse
        chat = StandIn(command, cwd, env)
        self.started.append(chat)
        return chat

    def find(self, host, loc=None, app=None):
        name = self.programs.get(host)
        return os.path.join(os.path.abspath(os.sep), 'stand-in', 'bin', name) if name else None

    def waiting(self, folder, notes, *, saved=0, proposed=0, proposals=2):
        self.tidy[os.path.realpath(folder)] = {
            'learned': {'promoted': saved, 'proposed': proposed, 'records': saved + proposed}, 'proposals_waiting': proposals,
            'waiting': {'ready': True, 'notes_waiting': notes, 'groups': notes + 5, 'dealt_with': 5,
                        'waiting_by_field': {'user_constraints': notes, 'evidence': 0, 'open_questions': 0}}}


@pytest.fixture
def running(tmp_path, engine_tree, monkeypatch):  # noqa: F811
    monkeypatch.setattr(panel, 'CATCH_UP_NUMBERS_SECONDS', 0.0)       # every status read reads the numbers again
    monkeypatch.setattr(panel, 'CACHE_SECONDS', 0.0)
    engine = panel.Engine(engine_tree)
    world = World()
    for name in ('summary', 'detail'):
        real = getattr(engine.data, name)

        def laid_over(V, L, root, *args, _real=real, **kw):
            out = _real(V, L, root, *args, **kw)
            extra = world.tidy.get(os.path.realpath(root))
            if extra and isinstance(out.get('tidy_up'), dict):
                out['tidy_up'] = dict(out['tidy_up'], **extra)
            return out
        setattr(engine.data, name, laid_over)
    data = tmp_path / 'data'
    data.mkdir(mode=0o700)
    home = tmp_path / 'home'
    folders = {name: seed(engine, home / name) for name in ('Tide Notes', 'Lantern', 'Harbour', 'Old Project')}
    (folders['Old Project'] / 'project_memory' / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': '6.7.5'}))
    state = {'format': 2, 'integrations': {'codex': {'hook_trust': {'status': 'trusted'}}}, 'projects': {
        str(folders['Tide Notes']): {'hosts': ['codex', 'claude-code'], 'name': 'Tide Notes', 'claude_code_grant': {'state': 'active'}},
        str(folders['Lantern']): {'hosts': ['codex'], 'name': 'Lantern'},
        str(folders['Harbour']): {'hosts': ['cowork'], 'name': 'Harbour', 'cowork_grant': {'state': 'active'}},
        str(folders['Old Project']): {'hosts': ['claude-code'], 'name': 'Old Project', 'claude_code_grant': {'state': 'active'}}}}
    (data / 'installation.json').write_text(json.dumps(state))
    if os.name != 'nt':
        os.chmod(data / 'installation.json', 0o600)
    for name in folders:
        world.waiting(folders[name], 40)
    server = panel.Panel(data, engine, ROOT / 'panel', idle_seconds=3600)
    server.catch_up = catch_up.Runs(popen=world.popen, poll=0.01, grace=0.05)
    server.catch_up_find = world.find
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    yield server, world, folders, state
    server.catch_up.close(wait=2.0)
    server.shutdown()
    server.server_close()


def ids(b):
    status, out = b.json('GET', '/api/workspace')
    assert status == 200, out
    return {p['name']: p['id'] for p in out['projects']}


def status_of(b, pid, plan=False):
    status, out = b.json('GET', '/api/catch-up-status?project=' + pid + ('&plan=1' if plan else ''))
    assert status == 200 and out['ok'] and out['project'] == pid, out
    return out['catch_up']


def until(test, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.02)
    return False


def test_the_engines_tidy_up_numbers_reach_the_card_and_the_page_as_they_are(running):
    server, world, folders, _ = running
    world.tidy.clear()                                  # the engine's own numbers, nothing laid over
    b = Browser(server).open()
    status, out = b.json('GET', '/api/workspace')
    card = next(p for p in out['projects'] if p['name'] == 'Tide Notes')['card']
    tidy = card['tidy_up']
    assert set(tidy) == TIDY_KEYS, tidy
    assert tidy['days'] == 7 and tidy['learned'] == {'promoted': 0, 'proposed': 0, 'records': 0, 'remembered': 0} and tidy['passes'] == []
    assert tidy['proposals_waiting'] == 2 and tidy['proposals_max'] == 20, 'the two proposals the store holds, of 20'
    assert tidy['waiting'] == {'ready': False} and tidy['nothing_learned'] is False
    pid = next(p for p in out['projects'] if p['name'] == 'Tide Notes')['id']
    status, page = b.json('GET', '/api/project?project=' + pid)
    assert page['page']['tidy_up'] == tidy
    assert page['catch_up'] == {'run': None, 'other': None, 'plan': None}
    # a project on an older version is read with this release's engine too: its numbers show, read-only
    old = next(p for p in out['projects'] if p['name'] == 'Old Project')
    assert old['writable'] is False and set(old['card']['tidy_up']) == TIDY_KEYS


def test_before_it_starts_the_plan_says_which_app_and_how_long(running):
    server, world, folders, _ = running
    b = Browser(server).open()
    pid = ids(b)['Tide Notes']
    assert status_of(b, pid) == {'run': None, 'other': None, 'plan': None}, 'the plan is only made when asked for'
    plan = status_of(b, pid, plan=True)['plan']
    assert plan['can'] is True and plan['app'] == 'claude-code' and plan['minutes'] == 30 and plan['code'] is None
    assert plan['apps'] == [{'app': 'claude-code', 'name': 'Claude Code', 'ready': True, 'reason': None},
                            {'app': 'codex', 'name': 'Codex', 'ready': True, 'reason': None}]
    assert 'stand-in' not in json.dumps(plan), 'no program path reaches the page'
    assert world.started == [], 'asking starts nothing'


def test_start_needs_the_persons_yes_runs_one_chat_and_shows_numbers(running):
    server, world, folders, _ = running
    b = Browser(server).open()
    pid = ids(b)['Tide Notes']
    for body in ({'project': pid}, {'project': pid, 'confirm': 'yes'}, {'project': pid, 'confirm': True, 'app': 'cowork'},
                 {'project': pid, 'confirm': True, 'app': ['claude-code']}):
        assert b.json('POST', '/api/catch-up-start', body)[0] == 400, body
    assert world.started == []
    status, out = b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})
    assert status == 200 and out['ok'], out
    run = out['catch_up']['run']
    assert run['state'] == 'running' and run['app'] == 'claude-code' and run['app_name'] == 'Claude Code'
    assert run['limit_seconds'] == 1800
    assert run['progress'] == {'notes_waiting': 40, 'notes_waiting_before': 40, 'saved': 0, 'proposed': 0, 'review_room': 18}
    chat = world.started[0]
    assert chat.command == catch_up.command('claude-code', world.find('claude-code'))
    assert chat.cwd == str(folders['Tide Notes']), 'in the project\'s own folder'
    assert not [part for part in chat.command[3:] if 'dangerously' in part or 'bypass' in part or 'skip' in part]
    # the chat works: the engine counts, the page reads the counts
    world.waiting(folders['Tide Notes'], 31, saved=6, proposed=3, proposals=5)
    run = status_of(b, pid)['run']
    assert run['state'] == 'running'
    assert run['progress'] == {'notes_waiting': 31, 'notes_waiting_before': 40, 'saved': 6, 'proposed': 3, 'review_room': 15}
    # the project's page carries the run too, so a page opened meanwhile shows it
    assert b.json('GET', '/api/project?project=' + pid)[1]['catch_up']['run']['state'] == 'running'
    text = json.dumps(status_of(b, pid))
    assert catch_up.instruction() not in text and str(folders['Tide Notes']) not in text and 'stand-in' not in text
    # it ends by itself: the last numbers are read once more and stay
    world.waiting(folders['Tide Notes'], 12, saved=20, proposed=8, proposals=10)
    chat.code = 0
    assert until(lambda: status_of(b, pid)['run']['state'] == 'done')
    run = status_of(b, pid)['run']
    assert run['exit_code'] == 0 and run['ended_ms'] >= run['started_ms']
    assert run['progress'] == {'notes_waiting': 12, 'notes_waiting_before': 40, 'saved': 20, 'proposed': 8, 'review_room': 10}
    assert chat.asked == [], 'nothing stopped it'


def test_stop_ends_the_chat_and_another_can_start_afterwards(running):
    server, world, folders, _ = running
    b = Browser(server).open()
    pid = ids(b)['Tide Notes']
    b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True, 'app': 'codex'})
    assert world.started[0].command[:4] == [world.find('codex'), 'exec', '-s', 'read-only'], 'the app the person picked'
    status, out = b.json('POST', '/api/catch-up-stop', {'project': pid})
    assert status == 200 and out['catch_up']['run']['state'] == 'stopped', out
    assert world.started[0].asked == ['terminate'] and server.catch_up.running() is None
    assert b.json('POST', '/api/catch-up-stop', {'project': pid})[1]['catch_up']['run']['state'] == 'stopped'
    status, out = b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})
    assert status == 200 and out['catch_up']['run']['state'] == 'running' and len(world.started) == 2


def test_one_project_at_a_time_and_the_other_page_says_who_runs(running):
    server, world, folders, _ = running
    b = Browser(server).open()
    listed = ids(b)
    tide, lantern = listed['Tide Notes'], listed['Lantern']
    b.json('POST', '/api/catch-up-start', {'project': tide, 'confirm': True})
    status, out = b.json('POST', '/api/catch-up-start', {'project': lantern, 'confirm': True})
    assert status == 409 and out['code'] == 'CATCH_UP_RUNNING' and 'Tide Notes' in out['message'], out
    status, out = b.json('POST', '/api/catch-up-start', {'project': tide, 'confirm': True})
    assert status == 409 and out['code'] == 'CATCH_UP_RUNNING'
    assert len(world.started) == 1, 'no second program was started'
    seen = status_of(b, lantern, plan=True)
    assert seen['run'] is None and seen['other'] == {'name': 'Tide Notes'}
    assert seen['plan']['can'] is False and seen['plan']['code'] == 'CATCH_UP_RUNNING' and 'One project at a time' in seen['plan']['reason']
    assert b.json('POST', '/api/catch-up-stop', {'project': lantern})[1]['catch_up']['run'] is None, 'Stop there stops nothing'
    assert server.catch_up.running() == tide
    b.json('POST', '/api/catch-up-stop', {'project': tide})
    status, out = b.json('POST', '/api/catch-up-start', {'project': lantern, 'confirm': True})
    assert status == 200 and out['catch_up']['run']['app'] == 'codex', 'Lantern is set up for Codex only'


def test_never_a_project_that_is_read_only_here(running):
    server, world, folders, _ = running
    b = Browser(server).open()
    old = ids(b)['Old Project']
    plan = status_of(b, old, plan=True)['plan']
    assert plan['can'] is False and plan['code'] == 'READ_ONLY' and plan['apps'] == []
    status, out = b.json('POST', '/api/catch-up-start', {'project': old, 'confirm': True})
    assert status == 409 and out['code'] == 'READ_ONLY' and 'Update Old Project to' in out['message'], out
    assert world.started == []


def test_never_an_app_the_project_is_not_set_up_for(running):
    server, world, folders, _ = running
    b = Browser(server).open()
    listed = ids(b)
    # Harbour is used from Cowork only: no chat is started with Claude Code or Codex, and the page says what happens instead
    plan = status_of(b, listed['Harbour'], plan=True)['plan']
    assert plan['can'] is False and plan['code'] == 'NO_APP' and plan['apps'] == []
    assert 'Cowork only' in plan['reason'] and catch_up.GRADUALLY in plan['reason']
    for app in (None, 'claude-code', 'codex'):
        body = {'project': listed['Harbour'], 'confirm': True}
        if app:
            body['app'] = app
        status, out = b.json('POST', '/api/catch-up-start', body)
        assert status == 409 and out['code'] == 'NO_APP', out
    # Lantern is set up for Codex only: Claude Code is never run in it
    status, out = b.json('POST', '/api/catch-up-start', {'project': listed['Lantern'], 'confirm': True, 'app': 'claude-code'})
    assert status == 409 and out['code'] == 'NOT_ITS_APP', out
    assert world.started == []


def test_when_no_program_is_found_the_page_says_chats_clear_the_notes_gradually(running):
    server, world, folders, _ = running
    world.programs.clear()
    b = Browser(server).open()
    pid = ids(b)['Tide Notes']
    plan = status_of(b, pid, plan=True)['plan']
    assert plan['can'] is False and plan['code'] == 'NO_APP' and [row['ready'] for row in plan['apps']] == [False, False]
    assert 'command line program was not found on this computer' in plan['reason'] and plan['reason'].endswith(catch_up.GRADUALLY)
    status, out = b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})
    assert status == 409 and out['code'] == 'NO_APP' and catch_up.GRADUALLY in out['message']
    # Claude Code found, but it may not save here without asking: it is not run, Codex is
    world.programs.update({'claude-code': 'claude', 'codex': 'codex'})
    state = json.loads((server.data / 'installation.json').read_text())
    state['projects'][str(folders['Tide Notes'])].pop('claude_code_grant')
    (server.data / 'installation.json').write_text(json.dumps(state))
    plan = status_of(b, pid, plan=True)['plan']
    assert plan['can'] is True and plan['app'] == 'codex' and 'may not save without asking' in plan['apps'][0]['reason']
    status, out = b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True, 'app': 'claude-code'})
    assert status == 409 and out['code'] == 'NOT_ITS_APP' and 'may not save without asking' in out['message']


def test_never_while_setup_is_installing_or_updating(running):
    server, world, folders, state = running
    b = Browser(server).open()
    pid = ids(b)['Tide Notes']
    with setup_lock(server.data / 'batch'):
        plan = status_of(b, pid, plan=True)['plan']
        assert plan['can'] is False and plan['code'] == 'SETUP_BUSY'
        status, out = b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})
        assert status == 423 and out['code'] == 'SETUP_BUSY' and 'Setup is changing things' in out['message'], out
    running_now = dict(state, operation={'mode': 'install', 'state': 'running', 'started': time.time()})
    (server.data / 'installation.json').write_text(json.dumps(running_now))
    status, out = b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})
    assert status == 423 and out['code'] == 'SETUP_BUSY'
    assert world.started == []
    (server.data / 'installation.json').write_text(json.dumps(state))
    assert b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})[0] == 200


def test_nothing_waiting_or_a_list_not_made_yet_starts_nothing(running):
    server, world, folders, _ = running
    b = Browser(server).open()
    pid = ids(b)['Tide Notes']
    world.waiting(folders['Tide Notes'], 0)
    status, out = b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})
    assert status == 409 and out['code'] == 'NOTHING_WAITING', out
    world.tidy.clear()                                   # the engine's own answer: the list is not made yet
    plan = status_of(b, pid, plan=True)['plan']
    assert plan['can'] is False and plan['code'] == 'NOT_READY' and 'still being prepared' in plan['reason']
    assert b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})[1]['code'] == 'NOT_READY'
    assert world.started == []


def test_a_program_that_cannot_be_started_is_said_plainly_and_nothing_runs(running):
    server, world, folders, _ = running
    world.refuse = PermissionError('not allowed to run')
    b = Browser(server).open()
    pid = ids(b)['Tide Notes']
    status, out = b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})
    assert status == 409 and out['code'] == 'CHAT_NOT_STARTED', out
    assert out['message'].startswith('Claude Code could not be started (PermissionError).')
    assert server.catch_up.running() is None and status_of(b, pid)['run'] is None


def test_an_unknown_project_or_no_session_gets_nothing(running):
    server, world, folders, _ = running
    b = Browser(server).open()
    assert b.json('GET', '/api/catch-up-status?project=' + '0' * 24)[0] == 404
    assert b.json('POST', '/api/catch-up-start', {'project': '0' * 24, 'confirm': True})[0] == 404
    assert b.json('POST', '/api/catch-up-stop', {'project': 'nope'})[0] == 404
    stranger = Browser(server)
    assert stranger.json('GET', '/api/catch-up-status?project=' + ids(b)['Tide Notes'])[0] == 401
    assert stranger.json('POST', '/api/catch-up-start', {'project': ids(b)['Tide Notes'], 'confirm': True})[0] == 401
    assert world.started == []


def test_a_running_chat_keeps_the_panel_open_and_a_stopping_panel_stops_the_chat(running):
    server, world, folders, _ = running
    b = Browser(server).open()
    pid = ids(b)['Tide Notes']
    b.json('POST', '/api/catch-up-start', {'project': pid, 'confirm': True})
    server.idle_seconds = 1
    server.last_use = time.monotonic() - 60              # nobody used the panel for a minute
    watch = threading.Thread(target=server.watch_idle, daemon=True)
    watch.start()
    time.sleep(2.6)
    assert watch.is_alive() and server.catch_up.running() == pid, 'the chat counts as use'
    assert b.json('GET', '/api/ping')[0] == 200
    # what main() does when the panel stops for any reason: the chat is stopped first
    server.catch_up.close(wait=2.0)
    assert world.started[0].asked == ['terminate'] and server.catch_up.view(pid)['state'] == 'panel_closed'
    watch.join(8)
    assert not watch.is_alive(), 'with no chat running the idle panel stops as before'


def test_the_page_carries_the_numbers_the_block_and_the_button():
    # the built page beside this copy: the one that ships with it (8.1 made the page new, so an older page's words prove nothing)
    page = ROOT / 'panel' / 'app.js'
    if not page.is_file():
        pytest.skip('the built page is not beside this copy')
    text = page.read_text(encoding='utf-8')
    for needed in ('/api/catch-up-status', '/api/catch-up-start', '/api/catch-up-stop', 'data-act="sort"', '\'dosort\'',
                   '\'stopsort\'', 'Sort them now', 'your own'):
        assert needed in text, needed
    assert '\u2014' not in text
