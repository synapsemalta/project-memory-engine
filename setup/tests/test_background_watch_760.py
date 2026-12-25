# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the background watcher, started at login, checks every minute.

Disposable folders; no real login item or process (spawn and the Windows registry are played here).
"""
import json
import plistlib
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from pmsetup import VERSION, background_watch as bw, startup, watcher
from pmsetup.system import Locations, read_json, write_json

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def allowed(monkeypatch):
    monkeypatch.delenv('PROJECT_MEMORY_BACKGROUND_WATCH', raising=False)


class Spawned(list):
    def __call__(self, args):
        self.append(list(args))
        return True


class FakeRun:
    values = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, name):
        return FakeRun.values.get(name)

    def set(self, name, value):
        FakeRun.values[name] = value

    def delete(self, name):
        del FakeRun.values[name]


@pytest.fixture
def registry(monkeypatch):
    FakeRun.values = {}
    monkeypatch.setattr(startup, 'RunEntries', FakeRun)
    return FakeRun.values


def windows(tmp_path):
    home = tmp_path.resolve() / 'winhome'
    home.mkdir()
    return Locations('Windows', home, home / 'setup-data', ROOT)


def mac(tmp_path):
    """The Mac login item's tests run on any system (Setup's code follows loc.system, never the machine): on Windows
    the shared fixture would take the Windows branch and write the real registry (a hosted test run)."""
    home = tmp_path.resolve() / 'machome'
    home.mkdir()
    return Locations('Darwin', home, home / 'setup-data', ROOT)


# Through Uninstall and Go back, which on Windows take the Windows branch: the Mac login item is the Mac's.
mac_only = pytest.mark.skipif(sys.platform == 'win32', reason="the Mac login item through Uninstall or Go back")


def test_install_writes_a_version_free_login_item_and_starts_it(tmp_path):
    loc = mac(tmp_path)
    spawned = Spawned()
    record = bw.install(loc, {}, spawn=spawned)
    assert record['status'] == 'configured' and record['started'] is True
    agent = plistlib.loads(bw.launch_agent(loc).read_bytes())
    assert agent['Label'] == 'com.projectmemory.watcher' and agent['RunAtLoad'] is True
    assert agent['ProgramArguments'] == ['/bin/sh', str(loc.data / 'bin' / 'project-memory-watcher.sh')]
    assert agent['KeepAlive'] == {'SuccessfulExit': False} and VERSION not in json.dumps(agent), 'no version in it'
    launcher = bw.launcher_path(loc).read_text()
    assert str(loc.interpreter) in launcher and 'watch_service.py' in launcher and str(loc.release) in launcher
    assert spawned == [['/bin/sh', str(bw.launcher_path(loc)), '--wait', str(bw.HANDOVER_WAIT_S)]]


def test_a_running_watcher_of_this_version_is_left_running(tmp_path):
    loc = mac(tmp_path)
    bw._heartbeat(loc.data, state='running', last_check_ms=int(time.time() * 1000))
    spawned = Spawned()
    assert bw.install(loc, {}, spawn=spawned)['started'] is False and spawned == []
    bw._heartbeat(loc.data, state='running', last_check_ms=int(time.time() * 1000) - 10 * 60000)
    assert bw.install(loc, {}, spawn=spawned)['started'] is True, 'a silent one is started again'


def test_switched_off_or_in_test_runs_it_does_not_start(tmp_path, monkeypatch):
    loc = mac(tmp_path)
    watcher.save_settings(loc.data, {'background': False})
    spawned = Spawned()
    record = bw.install(loc, {}, spawn=spawned)
    assert record['status'] == 'configured' and record['started'] is False and spawned == []
    assert watcher.settings(loc.data)['background'] is False
    monkeypatch.setenv('PROJECT_MEMORY_BACKGROUND_WATCH', 'off')
    other = Locations('Darwin', loc.home, loc.home / 'other-data', ROOT)
    assert bw.install(other, {}, spawn=spawned) == {'status': 'off', 'reason': 'environment'}
    assert not (other.data / 'bin').exists()


def test_another_login_item_with_its_name_is_never_overwritten(tmp_path):
    loc = mac(tmp_path)
    agent = bw.launch_agent(loc)
    agent.parent.mkdir(parents=True)
    agent.write_bytes(plistlib.dumps({'Label': 'com.projectmemory.watcher', 'ProgramArguments': ['/usr/bin/true']}))
    before = agent.read_bytes()
    record = bw.install(loc, {}, spawn=Spawned())
    assert record['status'] == 'needs_attention' and agent.read_bytes() == before
    assert bw.remove(loc, {'watch_service': record}).startswith('Kept the login item') and agent.read_bytes() == before


@mac_only
def test_uninstall_with_no_project_left_removes_it(loc):
    state = {'format': 2, 'integrations': {}, 'files': {}, 'hooks': {}}
    state['watch_service'] = bw.install(loc, state, spawn=Spawned())
    write_json(loc.state_file, state)
    from pmsetup.engine import Engine
    result = Engine(loc).uninstall([])
    assert not bw.launch_agent(loc).exists() and not bw.launcher_path(loc).exists()
    assert any('background watcher' in line for line in result['uninstall_preserved'])
    assert 'watch_service' not in read_json(loc.state_file)


def test_windows_entry_follows_go_back_and_goes_with_a_release_without_it(tmp_path, registry):
    loc = windows(tmp_path)
    state = {}
    state['watch_service'] = bw.install(loc, state, spawn=Spawned())
    assert registry[bw.RUN_NAME] == state['watch_service']['command'] and 'pythonw.exe' in registry[bw.RUN_NAME]
    later = loc.data / 'releases' / '7.6.1'
    assert bw.repoint(loc, state, later, '7.6.1') is None
    assert registry[bw.RUN_NAME] == bw.windows_command(loc, later) == state['watch_service']['command']
    assert 'background watcher' in bw.repoint(loc, state, loc.data / 'releases' / '7.5.0', '7.5.0')
    assert bw.RUN_NAME not in registry and 'watch_service' not in state


def test_windows_install_writes_the_run_entry_and_starts_it(tmp_path, registry):
    loc = windows(tmp_path)
    assert bw.install(loc, {}, spawn=Spawned())['started'] is False, 'no release Python yet: nothing to start'
    (loc.release / 'python').mkdir(parents=True)
    (loc.release / 'python' / 'pythonw.exe').write_bytes(b'')
    (loc.release / 'app').mkdir(parents=True)
    (loc.release / 'app' / bw.SCRIPT).write_text('')
    spawned = Spawned()
    record = bw.install(loc, {}, spawn=spawned)
    assert record['status'] == 'configured' and record['started'] is True
    assert registry[bw.RUN_NAME] == record['command'] == bw.windows_command(loc)
    assert spawned == [bw.command_args(loc) + ['--wait', str(bw.HANDOVER_WAIT_S)]]
    assert bw.remove(loc, {'watch_service': record}) is not None and bw.RUN_NAME not in registry


def test_a_windows_entry_changed_outside_setup_stays(tmp_path, registry):
    loc = windows(tmp_path)
    registry[bw.RUN_NAME] = 'C:\\Other\\thing.exe'
    assert bw.install(loc, {}, spawn=Spawned())['status'] == 'needs_attention'
    assert bw.remove(loc, {'watch_service': {'command': 'x'}}).startswith('Kept the login item')
    assert registry[bw.RUN_NAME] == 'C:\\Other\\thing.exe'


@mac_only
def test_go_back_to_a_release_without_it_removes_the_mac_login_item(loc, monkeypatch):
    import test_rollback_672 as cases
    from pmsetup import rollback
    # The release just before this one may have the watcher too (7.7.0 goes back to 7.6.x): make it one without.
    if bw._key(cases.PREV) >= bw._key(bw.FIRST):
        monkeypatch.setattr(bw, 'FIRST', cases.VERSION)
    cases.installed(loc)
    cases.release(loc, cases.VERSION)
    cases.release(loc, cases.PREV)
    cases.project(loc, 'Alpha')
    state = read_json(loc.state_file)
    state['watch_service'] = bw.install(loc, state, spawn=Spawned())
    write_json(loc.state_file, state)
    rollback.Rollback(loc, runner=cases.Runner(loc), idle_probe=lambda p, h: []).apply(rollback.plan(loc))
    assert not bw.launch_agent(loc).exists() and 'watch_service' not in read_json(loc.state_file)


def setup_data(tmp_path, *, version=VERSION, projects=True):
    data = tmp_path.resolve() / 'data'
    data.mkdir()
    project = tmp_path.resolve() / 'Project'
    (project / 'project_memory' / 'runtime').mkdir(parents=True)
    write_json(data / 'installation.json', {'format': 2, 'product_version': version,
                                            'projects': {str(project): {'hosts': ['codex']}} if projects else {}})
    return data, project


def test_the_watcher_checks_every_minute_and_says_so(tmp_path, monkeypatch):
    data, project = setup_data(tmp_path)
    seen = []
    monkeypatch.setattr(watcher, 'check_all', lambda d, state, **k: seen.append(sorted(state['projects'])) or {})
    naps = []
    assert bw.run(data, rounds=3, sleep=naps.append) == 'done'
    assert len(seen) == 3 and naps == [60, 60]
    beat = json.loads((data / 'watch' / 'service.json').read_text())
    assert beat['state'] == 'stopped' and beat['checks'] == 3 and beat['version'] == VERSION
    bw._heartbeat(data, state='running', last_check_ms=int(time.time() * 1000), checks=1)
    assert bw.status(data)['state'] == 'running'
    assert bw.status(data, now_ms=int(time.time() * 1000) + 10 * 60000)['state'] == 'stopped', 'a stale heartbeat'
    assert bw.status(tmp_path / 'nothing')['state'] == 'not_started'


@pytest.mark.parametrize('case, why', [('version', 'other_version'), ('empty', 'no_projects'), ('off', 'switched_off'),
                                       ('gone', 'no_setup')])
def test_it_stops_by_itself(tmp_path, monkeypatch, case, why):
    data, _ = setup_data(tmp_path, version='1.0.0' if case == 'version' else VERSION, projects=case != 'empty')
    if case == 'off':
        watcher.save_settings(data, {'background': False})
    if case == 'gone':
        (data / 'installation.json').unlink()
    monkeypatch.setattr(watcher, 'check_all', lambda *a, **k: pytest.fail('no check after a stop'))
    assert bw.run(data, sleep=lambda s: pytest.fail('no wait after a stop')) == why
    assert json.loads((data / 'watch' / 'service.json').read_text())['reason'] == why


def test_only_one_runs_at_a_time(tmp_path, monkeypatch):
    data, _ = setup_data(tmp_path)
    monkeypatch.setattr(watcher, 'check_all', lambda *a, **k: {})
    inside, done = threading.Event(), threading.Event()

    def first():
        bw.run(data, rounds=2, sleep=lambda s: (inside.set(), done.wait(10)))

    worker = threading.Thread(target=first)
    worker.start()
    assert inside.wait(10)
    assert bw.run(data, wait_s=0.1, rounds=1, sleep=lambda s: None) == 'already_running'
    done.set(); worker.join(10)
    assert bw.run(data, wait_s=0.1, rounds=1, sleep=lambda s: None) == 'done', 'free again once the first stopped'


def test_each_check_records_when_every_rule_last_passed(tmp_path):
    data, project = setup_data(tmp_path)
    state = read_json(data / 'installation.json')
    watcher.check_all(data, state, now_ms=1793700000000)
    from pmsetup import hook_outcomes
    digest = watcher.project_digest(hook_outcomes.project_key(str(project)))
    entry = watcher.last_passed(data)[digest]['codex']
    assert entry['checked_ms'] == 1793700000000 and entry['passed']['W5'] == 1793700000000
    assert {rule for _, _, rules in watcher.AREAS for rule in rules} >= set(watcher.RULES), 'every rule has a tile'


def test_the_program_runs_from_the_release_folder(tmp_path):
    out = subprocess.run([sys.executable, '-B', str(ROOT / 'watch_service.py'), '--data', str(tmp_path / 'none')],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert json.loads((tmp_path / 'none' / 'watch' / 'service.json').read_text())['reason'] == 'no_setup'
    assert 'watch_service.py' in __import__('pmsetup').APPLICATION_FILES
