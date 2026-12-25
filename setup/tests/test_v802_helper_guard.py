# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.2: one copy of Project Memory Setup at a time behind macOS's folder permission (pmsetup/helper_guard.py).

macOS ties its permission for the Desktop, Documents and Downloads folders to the exact copy of Setup that asked,
and counts the watcher and the control panel as the copy that started them. Two copies taking turns made its prompt
come back without end. Setup now stops a panel and a watcher another copy started before it looks into a project,
a second different copy does not open, and a helper Setup started steps back for a copy from another place.

Disposable folders and stand-in programs only: the "helpers" here are small sleeping programs whose command line
names a made-up installation folder, so no real control panel, watcher or copy of Setup is ever looked for or touched.
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import types

import pytest

from pmsetup import VERSION, background_watch as bw, helper_guard as guard, setup_copy, watcher
from pmsetup.system import Locations, write_json

ROOT = Path(__file__).resolve().parents[1]
mac_only = pytest.mark.skipif(sys.platform != 'darwin', reason='macOS ties its folder permission to one copy of Setup')
SLEEPER = 'import sys,time\ntime.sleep(float(sys.argv[1]))'


def mac(tmp_path, name='home'):
    home = tmp_path.resolve() / name
    home.mkdir(exist_ok=True)
    return Locations('Darwin', home, home / 'Application Support' / 'Project Memory', ROOT)


def panel_line(data, version='8.0.1'):
    release = f'{data}/releases/{version}'
    return [f'{release}/python/bin/python3', '-I', '-B', f'{release}/app/panel.py', '--data', str(data)]


def watcher_line(data, version='8.0.1'):
    release = f'{data}/releases/{version}'
    return [f'{release}/python/bin/python3', '-B', f'{release}/app/watch_service.py', '--data', str(data), '--wait', '150']


def stand_in(data, script, version='8.0.1', seconds=60):
    """A real sleeping program whose command line reads like a helper of the installation in `data`."""
    return subprocess.Popen([sys.executable, '-B', '-c', SLEEPER, str(seconds), f'{data}/releases/{version}/app/{script}',
                             '--data', str(data)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def ended(process, seconds=5):
    try:
        process.wait(seconds)
    except subprocess.TimeoutExpired:
        return False
    return True


# ---------------------------------------------------------------- which programs are this installation's helpers
@mac_only
def test_a_command_line_is_a_helper_only_of_its_own_installation(tmp_path):
    data = tmp_path / 'Application Support' / 'Project Memory'      # spaces, as on a real Mac
    assert guard.helper_kind(panel_line(data), data) == 'panel'
    assert guard.helper_kind(watcher_line(data, '7.8.0'), data) == 'watcher'
    assert guard.helper_kind([' '.join(panel_line(data))], data) == 'panel', 'one string, as ps gives it'
    other = tmp_path / 'Other' / 'Project Memory'
    assert guard.helper_kind(panel_line(other), data) is None, 'another installation'
    assert guard.helper_kind(['/bin/sh', f'{data}/bin/project-memory-watcher.sh'], data) is None
    assert guard.helper_kind([f'{data}/releases/8.0.1/python/bin/python3', f'{data}/releases/8.0.1/app/hook.py'], data) is None
    assert guard.helper_kind(['python3', 'devserver.py', str(data)], data) is None
    assert guard.helper_kind([f'{data}/releases/8.0.1/app/panel.py.bak'], data) is None


@mac_only
def test_helpers_are_found_with_what_they_wrote_about_their_starter(tmp_path):
    data = tmp_path / 'data'
    (data / 'panel').mkdir(parents=True); (data / 'watch').mkdir()
    write_json(data / 'panel' / 'panel.json', {'pid': 11, 'port': 1, 'started_by': 'app:one', 'started_from': '/Apps/One.app'})
    write_json(data / 'watch' / 'service.json', {'format': 1, 'pid': 22, 'state': 'running'})    # an earlier version
    table = [(11, panel_line(data)), (22, watcher_line(data)), (33, watcher_line(data, '8.0.2')), (44, ['/usr/bin/true']),
             (55, panel_line(tmp_path / 'elsewhere')), (os.getpid(), panel_line(data))]
    found = guard.helpers(data, table=table)
    assert found == [
        {'kind': 'panel', 'pid': 11, 'recorded': True, 'started_by': 'app:one', 'started_from': '/Apps/One.app'},
        {'kind': 'watcher', 'pid': 22, 'recorded': False, 'started_by': None, 'started_from': None},
        {'kind': 'watcher', 'pid': 33, 'recorded': False, 'started_by': None, 'started_from': None}]
    # another copy's, an earlier version's and an unknown one are foreign; this copy's and the login item's are not
    assert [guard.foreign(h, 'app:two') for h in found] == [True, True, True]
    assert guard.foreign(found[0], 'app:one') is False
    assert guard.foreign({'kind': 'watcher', 'pid': 1, 'recorded': True, 'started_by': None, 'started_from': None}, 'app:two') is False


@mac_only
def test_stop_asks_first_waits_and_ends_only_what_did_not_leave():
    sent, running, now = [], {1, 2, 3}, [0.0]

    def kill(pid, sig):
        sent.append((pid, sig))
        if pid not in running:
            raise ProcessLookupError()
        if sig == signal.SIGTERM and pid == 1:
            running.discard(1)                      # leaves when asked
        if sig == signal.SIGKILL and pid == 2:
            running.discard(2)                      # has to be ended
    left = guard.stop([{'kind': 'panel', 'pid': 1}, {'kind': 'watcher', 'pid': 2}, {'kind': 'watcher', 'pid': 3},
                       {'kind': 'panel', 'pid': 9}], kill=kill, alive=lambda pid: pid in running,
                      sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0], wait_s=1.0, end_wait_s=0.5)
    assert sent[:4] == [(1, signal.SIGTERM), (2, signal.SIGTERM), (3, signal.SIGTERM), (9, signal.SIGTERM)]
    assert sorted(sent[4:]) == [(2, signal.SIGKILL), (3, signal.SIGKILL)]
    assert left == [{'kind': 'watcher', 'pid': 3}], 'what could not be ended is reported, never hidden'
    assert 1.0 <= now[0] <= 1.7


# ---------------------------------------------------------------- Setup stops another copy's helpers
@mac_only
def test_setup_stops_the_helpers_another_copy_started_and_leaves_its_own(tmp_path):
    loc = mac(tmp_path)
    data = loc.data
    (data / 'panel').mkdir(parents=True); (data / 'watch').mkdir()
    mine = guard.copy_id(loc)
    old_panel, old_watcher, own_panel, elsewhere = (
        stand_in(data, 'panel.py', '8.0.1'), stand_in(data, 'watch_service.py', '8.0.1'),
        stand_in(data, 'panel.py', VERSION), stand_in(tmp_path / 'another' / 'Project Memory', 'panel.py'))
    everyone = (old_panel, old_watcher, own_panel, elsewhere)
    try:
        # this copy's panel says who started it; 8.0.1's watcher and a panel 8.0.1 left behind wrote no starter
        write_json(data / 'panel' / 'panel.json', {'pid': own_panel.pid, 'port': 1, 'started_by': mine, 'started_from': str(ROOT)})
        write_json(data / 'watch' / 'service.json', {'format': 1, 'version': '8.0.1', 'pid': old_watcher.pid, 'state': 'running',
                                                     'last_check_ms': int(time.time() * 1000)})
        found = {h['pid']: h for h in guard.helpers(data)}
        assert set(found) == {old_panel.pid, old_watcher.pid, own_panel.pid}, 'never a program of another installation'
        assert bw.status(data)['state'] == 'running'
        report = guard.stop_foreign(loc)
        assert report == {'stopped': ['panel', 'watcher'], 'left': [], 'watcher': True}
        assert ended(old_panel) and ended(old_watcher)
        assert own_panel.poll() is None and elsewhere.poll() is None
        # the stopped watcher's record no longer says it runs, so a start is not skipped as already running
        beat = json.loads((data / 'watch' / 'service.json').read_text())
        assert (beat['state'], beat['reason'], beat['pid']) == ('stopped', 'another_copy', old_watcher.pid)
        assert bw.status(data)['state'] == 'stopped'
        assert guard.stopped_note(report).startswith('Setup closed the control panel that another copy of Project Memory Setup had started')
        assert guard.stop_foreign(loc) == {'stopped': [], 'left': [], 'watcher': False}, 'its own panel is not another copy’s'
        assert own_panel.poll() is None
    finally:
        for process in everyone:
            if process.poll() is None:
                process.kill()
            process.wait(10)


@mac_only
def test_a_watcher_the_login_item_started_is_left_alone_and_another_copys_is_not(tmp_path):
    loc = mac(tmp_path)
    data = loc.data
    (data / 'watch').mkdir(parents=True)
    login = stand_in(data, 'watch_service.py', VERSION)
    try:
        beat = {'format': 1, 'version': VERSION, 'pid': login.pid, 'state': 'running', 'last_check_ms': int(time.time() * 1000)}
        write_json(data / 'watch' / 'service.json', dict(beat, started_by=None, started_from=None))
        assert guard.stop_foreign(loc) == {'stopped': [], 'left': [], 'watcher': False}
        assert login.poll() is None, 'to macOS it is not Setup: it takes no permission from any copy'
        write_json(data / 'watch' / 'service.json', dict(beat, started_by='app:another-copy', started_from='/Old Builds/Project Memory Setup.app'))
        assert guard.stop_foreign(loc) == {'stopped': ['watcher'], 'left': [], 'watcher': True}
        assert ended(login)
        assert guard.stopped_note({'stopped': ['watcher'], 'left': [], 'watcher': True}) is None, 'it starts again by itself: no line'
    finally:
        if login.poll() is None:
            login.kill()
        login.wait(10)


@mac_only
def test_a_helper_that_ignores_the_request_is_ended(tmp_path):
    loc = mac(tmp_path)
    stubborn = subprocess.Popen([sys.executable, '-B', '-c',
                                 'import signal,sys,time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint("ready", flush=True)\ntime.sleep(60)',
                                 f'{loc.data}/releases/7.8.0/app/panel.py', '--data', str(loc.data)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        assert stubborn.stdout.readline().strip() == 'ready'
        began = time.monotonic()
        report = guard.stop_foreign(loc, wait_s=0.5, end_wait_s=3.0)
        assert report == {'stopped': ['panel'], 'left': [], 'watcher': False}
        assert ended(stubborn) and time.monotonic() - began < 5
    finally:
        if stubborn.poll() is None:
            stubborn.kill()
        stubborn.wait(10)


def test_on_another_system_nothing_is_looked_for(tmp_path, monkeypatch):
    home = tmp_path.resolve() / 'winhome'; home.mkdir()
    loc = Locations('Windows', home, home / 'setup-data', ROOT)
    monkeypatch.setattr(guard, 'processes', lambda: pytest.fail('no look at the running programs'))
    assert guard.stop_foreign(loc) == {'stopped': [], 'left': [], 'watcher': False}
    assert guard.blocking_copy(loc) is None
    assert guard.mark_children(loc, environ={}) == {}
    assert guard.stopped_note({'stopped': ['watcher'], 'left': [], 'watcher': True}) is None
    assert 'could not be stopped' in guard.stopped_note({'stopped': [], 'left': ['panel'], 'watcher': False})


def test_a_failure_while_looking_never_keeps_setup_from_opening(tmp_path, monkeypatch):
    loc = mac(tmp_path)
    monkeypatch.setattr(guard, 'processes', lambda: (_ for _ in ()).throw(RuntimeError('no list today')))
    if sys.platform == 'darwin':
        assert guard.stop_foreign(loc) == {'stopped': [], 'left': [], 'watcher': False}


# ---------------------------------------------------------------- who started a helper
@mac_only
def test_setup_tells_what_it_starts_which_copy_started_it(tmp_path):
    loc = mac(tmp_path)
    environ = {}
    values = guard.mark_children(loc, environ)
    assert values == environ == {guard.ENV_BY: guard.copy_id(loc), guard.ENV_FROM: setup_copy.running_copy(loc)}
    assert values[guard.ENV_BY].startswith('source:') and values[guard.ENV_FROM] == str(ROOT)
    assert guard.started(environ) == {'started_by': values[guard.ENV_BY], 'started_from': str(ROOT)}
    assert guard.started({}) == {'started_by': None, 'started_from': None}, 'the login item, the desktop icon'
    # another copy (another place) has another name; the same place the same one
    assert guard.copy_id(Locations('Darwin', loc.home, loc.data, tmp_path)) != guard.copy_id(loc)
    assert guard.copy_id(mac(tmp_path, 'second')) == guard.copy_id(loc)


def test_the_watcher_writes_who_started_it_from_its_first_moment(tmp_path, monkeypatch):
    data = tmp_path.resolve() / 'data'; data.mkdir()
    project = tmp_path.resolve() / 'Project'; (project / 'project_memory' / 'runtime').mkdir(parents=True)
    write_json(data / 'installation.json', {'format': 2, 'product_version': VERSION, 'projects': {str(project): {'hosts': ['codex']}}})
    monkeypatch.setenv(guard.ENV_BY, 'app:one'); monkeypatch.setenv(guard.ENV_FROM, '/Apps/One.app')
    seen = []

    def check(d, state, **k):
        seen.append(json.loads((data / 'watch' / 'service.json').read_text()))
        return {}
    monkeypatch.setattr(watcher, 'check_all', check)
    assert bw.run(data, rounds=1, sleep=lambda s: None) == 'done'
    first = seen[0]
    assert (first['state'], first['checks'], first['pid']) == ('running', 0, os.getpid()), 'written before the first check'
    assert (first['started_by'], first['started_from']) == ('app:one', '/Apps/One.app')
    last = json.loads((data / 'watch' / 'service.json').read_text())
    assert (last['state'], last['started_by'], last['started_from']) == ('stopped', 'app:one', '/Apps/One.app')
    monkeypatch.delenv(guard.ENV_BY); monkeypatch.delenv(guard.ENV_FROM)
    assert bw.run(data, rounds=1, sleep=lambda s: None) == 'done'
    last = json.loads((data / 'watch' / 'service.json').read_text())
    assert 'started_by' in last and last['started_by'] is None and last['started_from'] is None, 'the login item: said, as nobody'


def test_the_panel_writes_who_started_it(tmp_path, monkeypatch):
    import panel
    monkeypatch.setenv(guard.ENV_BY, 'app:one'); monkeypatch.setenv(guard.ENV_FROM, '/Apps/One.app')
    panel.write_state(tmp_path, types.SimpleNamespace(port=4321, control='c' * 43))
    info = json.loads((tmp_path / 'panel' / 'panel.json').read_text())
    assert (info['pid'], info['port'], info['started_by'], info['started_from']) == (os.getpid(), 4321, 'app:one', '/Apps/One.app')
    monkeypatch.delenv(guard.ENV_BY); monkeypatch.delenv(guard.ENV_FROM)
    panel.write_state(tmp_path, types.SimpleNamespace(port=4321, control='c' * 43))
    info = json.loads((tmp_path / 'panel' / 'panel.json').read_text())
    assert 'started_by' in info and info['started_by'] is None, 'the desktop icon: said, as nobody'


# ---------------------------------------------------------------- a helper steps back for a copy from another place
def window_record(data, path, pid):
    data.mkdir(parents=True, exist_ok=True)
    (data / setup_copy.INFO_NAME).write_text(json.dumps({'version': '8.0.1', 'build': '', 'path': path, 'pid': pid, 'started': 1}))


@mac_only
def test_a_helper_setup_started_steps_back_only_for_an_open_copy_from_another_place(tmp_path):
    data = tmp_path / 'data'
    mine = {guard.ENV_BY: 'app:one', guard.ENV_FROM: '/Apps/One/Project Memory Setup.app'}
    other = '/Old Builds/Project Memory Setup.app'
    table = [(700, [other + '/Contents/MacOS/Project Memory Setup', '--page', 'setup']), (701, ['/usr/bin/true'])]
    assert guard.foreign_window(data, environ=mine, table=table) is None, 'no window was ever open'
    window_record(data, other, 700)
    found = guard.foreign_window(data, environ=mine, table=table)
    assert found['path'] == other and found['pid'] == 700
    # the same place as the one that started it: its own copy
    window_record(data, mine[guard.ENV_FROM], 700)
    assert guard.foreign_window(data, environ=mine, table=table) is None
    # the record outlives its window: an ended program, or its number given to another program, is no open copy
    window_record(data, other, 999)
    assert guard.foreign_window(data, environ=mine, table=table) is None
    window_record(data, other, 701)
    assert guard.foreign_window(data, environ=mine, table=table) is None
    # a helper the login item or the desktop icon started is not Setup's to macOS: it never steps back
    window_record(data, other, 700)
    assert guard.foreign_window(data, environ={}, table=table) is None
    (data / setup_copy.INFO_NAME).write_text('not json')
    assert guard.foreign_window(data, environ=mine, table=table) is None


def test_a_paused_round_looks_into_no_project_and_says_so(tmp_path, monkeypatch):
    data = tmp_path.resolve() / 'data'; data.mkdir()
    project = tmp_path.resolve() / 'Project'; (project / 'project_memory' / 'runtime').mkdir(parents=True)
    write_json(data / 'installation.json', {'format': 2, 'product_version': VERSION, 'projects': {str(project): {'hosts': ['codex']}}})
    answers = [{'path': '/Old Builds/Project Memory Setup.app', 'pid': 7}, None]
    monkeypatch.setattr(guard, 'foreign_window', lambda d, **k: answers.pop(0))
    checked, beats = [], []
    monkeypatch.setattr(watcher, 'check_all', lambda d, state, **k: checked.append(1) or {})
    assert bw.run(data, rounds=2, sleep=lambda s: beats.append(json.loads((data / 'watch' / 'service.json').read_text()))) == 'done'
    assert checked == [1], 'only the round with no other copy open looked into the projects'
    assert beats[0]['paused'] == 'another_copy_open' and beats[0]['state'] == 'running' and beats[0]['checks'] == 1
    assert 'paused' not in json.loads((data / 'watch' / 'service.json').read_text())


def test_the_panel_stops_once_for_a_copy_from_another_place(tmp_path, monkeypatch):
    import panel
    calls, stopped, said = [], [], []
    server = types.SimpleNamespace(stepped_back=False, step_back_at=0.0, data=tmp_path, log=said.append,
                                   shutdown=lambda: stopped.append(1))
    answers = [None, {'path': '/Old Builds/Project Memory Setup.app', 'pid': 7}]
    monkeypatch.setattr(guard, 'foreign_window', lambda d, **k: calls.append(1) or answers.pop(0))
    assert panel.Panel.stepping_back(server) is False
    assert panel.Panel.stepping_back(server) is False and len(calls) == 1, 'looked at no more than every two seconds'
    server.step_back_at = 0.0                       # as if two seconds had passed
    assert panel.Panel.stepping_back(server) is True
    deadline = time.time() + 5
    while not stopped and time.time() < deadline:
        time.sleep(0.01)
    assert stopped == [1] and said == ['stopping: another copy of Setup is open']
    server.step_back_at = 0.0
    assert panel.Panel.stepping_back(server) is True and len(calls) == 2 and stopped == [1], 'it stays stopped and says it once'
    source = (ROOT / 'panel.py').read_text(encoding='utf-8')
    assert source.index('if self.server.stepping_back():') < source.index("return self.api_get(path, query, session)")
    assert source.index('if session is None:') < source.index('if self.server.stepping_back():'), 'only for the person in the panel'


# ---------------------------------------------------------------- a second, different copy of Setup does not open
LOCK_HOLDER = ("import sys;sys.path.insert(0,sys.argv[1]);from pathlib import Path;from pmsetup.system import Locations;"
               "from pmsetup.setup_copy import WindowLock;loc=Locations('Darwin',Path(sys.argv[2]),Path(sys.argv[3]),"
               "Path(sys.argv[4]));lock=WindowLock(loc);import os;print(lock.claim(),os.getpid(),flush=True);sys.stdin.read()")


@mac_only
def test_a_different_open_copy_is_named_and_the_same_copy_twice_is_not(tmp_path):
    loc = mac(tmp_path)
    assert guard.blocking_copy(loc) is None, 'no other copy is open'
    again = setup_copy.WindowLock(loc)
    assert again.claim() is None, 'and the look gave the lock back'
    again.release()
    for place, same in ((loc.home / 'Other Copy.app', False), (ROOT, True)):
        child = subprocess.Popen([sys.executable, '-B', '-c', LOCK_HOLDER, str(ROOT), str(loc.home), str(loc.data), str(place)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            claimed, pid = child.stdout.readline().split()
            assert claimed == 'None'
            other = guard.blocking_copy(loc)
            if same:
                assert other is None, 'a second window of this same copy (the panel’s Open in Setup) opens'
            else:
                assert other == {'version': VERSION, 'build': '', 'path': str(place), 'pid': int(pid)}
                message, details = guard.blocked_text(other)
                assert message == 'Another copy of Project Memory Setup is open.'
                assert f'The open copy: Project Memory Setup {VERSION} at {place} (process {pid}).' in details
                assert 'Close that copy first' in details and 'again and again' in details
        finally:
            child.stdin.close(); child.wait(10)
    assert guard.blocking_copy(loc) is None, 'the copy has closed'
    assert 'it wrote nothing more about itself' in guard.blocked_text({})[1]


def test_the_window_program_checks_for_another_copy_before_it_builds_the_window():
    source = (ROOT / 'main.py').read_text(encoding='utf-8')
    block, mark, build = (source.index('helper_guard.blocking_copy(loc)'), source.index('helper_guard.mark_children(loc)'),
                          source.index('window = SetupWindow(loc)'))
    assert block < mark < build
    assert 'return 0' in source[block:mark], 'a blocked copy leaves before anything is started'


# ---------------------------------------------------------------- the window: stop first, look afterwards, then restart
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def open_window(loc, **kwargs):
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app()
    return SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False, **kwargs)


def settle(win):
    from PySide6.QtTest import QTest
    deadline = time.monotonic() + 10
    while (win.project_job is None or win.project_job.isRunning()) and time.monotonic() < deadline:
        app().processEvents(); QTest.qWait(10)
    app().processEvents(); QTest.qWait(30); app().processEvents()


@mac_only
def test_setup_stops_the_helpers_before_its_first_look_into_a_project_and_restarts_the_watcher_after_it(tmp_path, monkeypatch):
    loc = mac(tmp_path)
    project = loc.home / 'Desktop' / 'Notes'; (project / 'project_memory').mkdir(parents=True)
    loc.data.mkdir(parents=True)
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'integrations': {}, 'files': {}, 'hooks': {},
                                'projects': {str(project): {'hosts': ['codex']}}})
    order = []
    monkeypatch.setattr(guard, 'stop_foreign', lambda l, **k: order.append('stop') or {'stopped': ['panel', 'watcher'], 'left': [], 'watcher': True})
    monkeypatch.setattr(bw, 'switched_on', lambda data: True)
    monkeypatch.setattr(bw, 'start', lambda l, **k: order.append('start') or True)
    monkeypatch.setenv('PROJECT_MEMORY_WATCH', '0')
    win = open_window(loc, folder_probe=lambda path: order.append('look'))
    try:
        settle(win)
        assert order == ['stop', 'look', 'start'], order
        assert win.watcher_to_restart is False
        assert 'Setup closed the control panel that another copy of Project Memory Setup had started' in win.copy_warning.text()
        assert not win.copy_warning.isHidden()
        win.refresh_projects(); settle(win)
        assert order.count('start') == 1, 'started again once, not at every refresh'
    finally:
        if win.project_job:
            win.project_job.wait(5000)
        win.close(); app().processEvents()


def test_nothing_stopped_means_no_line_and_no_restart(tmp_path, monkeypatch):
    loc = mac(tmp_path)
    started = []
    monkeypatch.setattr(bw, 'start', lambda l, **k: started.append(1) or True)
    monkeypatch.setenv('PROJECT_MEMORY_WATCH', '0')
    win = open_window(loc)
    try:
        settle(win)
        assert win.stopped_helpers == {'stopped': [], 'left': [], 'watcher': False}
        assert win.copy_warning.isHidden() and started == []
    finally:
        if win.project_job:
            win.project_job.wait(5000)
        win.close(); app().processEvents()
