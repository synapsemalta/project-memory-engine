# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the search service's login item.

It was never removed: after Uninstall it still started the search service at every login. On Windows it names a
release folder, so after Go back it kept starting the newer release. Now Uninstall with no project left removes it
(only Setup's own), and Go back points the Windows entry at the earlier release. Disposable folders; a fake
Windows registry.
"""
import plistlib
from pathlib import Path

import pytest

from pmsetup import startup
from pmsetup.system import Locations, read_json, write_json

ROOT = Path(__file__).resolve().parents[1]


class FakeRun:
    """HKCU ...\\Run, played by a dict."""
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
def run_entries(monkeypatch):
    FakeRun.values = {}
    monkeypatch.setattr(startup, 'RunEntries', FakeRun)
    return FakeRun.values


def managed(loc):
    executable = loc.data / 'ollama' / '0.12.3' / ('ollama.exe' if loc.system == 'Windows' else 'ollama')
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b'ollama')
    return {'ollama_managed_executable': str(executable)}


def mac(tmp_path):
    """Setup's code follows loc.system, never the machine: on Windows the shared fixture would take the Windows branch
    and write the real registry (a hosted test run)."""
    home = tmp_path.resolve() / 'machome'
    home.mkdir()
    return Locations('Darwin', home, home / 'setup-data', ROOT)


def test_uninstall_removes_the_mac_login_item_setup_made(tmp_path):
    loc = mac(tmp_path)
    state = managed(loc)
    state['search_startup'] = startup.configure_startup(loc, state)
    agent = startup.launch_agent(loc)
    assert agent.is_file() and plistlib.loads(agent.read_bytes())['Label'] == 'com.projectmemory.ollama'
    line = startup.remove_startup(loc, state)
    assert 'Removed the login item' in line and not agent.exists() and 'search_startup' not in state
    assert startup.remove_startup(loc, state) is None, 'nothing left to remove'


def test_a_login_item_that_is_not_setups_own_stays(tmp_path):
    loc = mac(tmp_path)
    state = managed(loc)
    state['search_startup'] = startup.configure_startup(loc, state)
    agent = startup.launch_agent(loc)
    agent.write_bytes(plistlib.dumps({'Label': 'com.projectmemory.ollama',
                                      'ProgramArguments': ['/usr/local/bin/ollama', 'serve']}))
    line = startup.remove_startup(loc, state)
    assert line.startswith('Kept the login item') and agent.is_file() and 'search_startup' in state
    other = {'search_startup': {'status': 'existing_ollama_preserved'}}
    assert startup.remove_startup(loc, other) is None and agent.is_file(), "someone else's Ollama is never touched"


def windows(tmp_path):
    home = tmp_path.resolve() / 'winhome'
    home.mkdir()
    return Locations('Windows', home, home / 'setup-data', ROOT)


def test_windows_go_back_points_the_entry_at_the_earlier_release_and_uninstall_removes_it(tmp_path, run_entries):
    loc = windows(tmp_path)
    state = managed(loc)
    state['search_startup'] = startup.configure_startup(loc, state)
    newer = run_entries[startup.RUN_NAME]
    assert newer == state['search_startup']['command'] and str(loc.release) in newer
    earlier = loc.data / 'releases' / '7.5.0'
    assert startup.repoint_startup(loc, state, earlier) is None
    assert run_entries[startup.RUN_NAME] == state['search_startup']['command'] == startup.windows_command(loc, earlier)
    assert str(earlier / 'app' / 'search_start.py') in run_entries[startup.RUN_NAME]
    # The earlier release's own Install / update finds its own entry (no conflict).
    record = state['search_startup']
    assert run_entries[startup.RUN_NAME] in {startup.windows_command(loc, earlier), record['command']}
    assert 'Removed the login item' in startup.remove_startup(loc, state)
    assert startup.RUN_NAME not in run_entries and 'search_startup' not in state


def test_a_windows_entry_changed_outside_setup_is_left_alone(tmp_path, run_entries):
    loc = windows(tmp_path)
    state = managed(loc)
    state['search_startup'] = startup.configure_startup(loc, state)
    run_entries[startup.RUN_NAME] = 'C:\\Tools\\my-ollama.exe serve'
    assert startup.repoint_startup(loc, state, loc.data / 'releases' / '7.5.0') is None
    assert run_entries[startup.RUN_NAME] == 'C:\\Tools\\my-ollama.exe serve'
    assert startup.remove_startup(loc, state).startswith('Kept the login item')
    assert run_entries[startup.RUN_NAME] == 'C:\\Tools\\my-ollama.exe serve'


def test_go_back_on_windows_repoints_the_entry_as_part_of_going_back(tmp_path, run_entries, monkeypatch):
    import test_rollback_672 as cases
    from pmsetup import rollback
    loc = windows(tmp_path)
    cases.installed(loc)
    cases.release(loc, cases.VERSION)
    earlier = cases.release(loc, cases.PREV)
    cases.project(loc, 'Alpha')
    state = read_json(loc.state_file)
    state.update(managed(loc))
    state['search_startup'] = startup.configure_startup(loc, state)
    write_json(loc.state_file, state)
    rollback.Rollback(loc, runner=cases.Runner(loc), idle_probe=lambda p, h: []).apply(rollback.plan(loc))
    after = read_json(loc.state_file)
    assert after['product_version'] == cases.PREV
    assert run_entries[startup.RUN_NAME] == after['search_startup']['command'] == startup.windows_command(loc, earlier)


@pytest.mark.skipif(__import__('sys').platform == 'win32', reason='the Mac login item through Uninstall')
def test_uninstall_with_no_project_left_removes_the_login_item(loc):
    from pmsetup.engine import Engine
    state = read_json(loc.state_file, {'format': 2, 'integrations': {}, 'files': {}, 'hooks': {}})
    state.update(managed(loc))
    state['search_startup'] = startup.configure_startup(loc, state)
    write_json(loc.state_file, state)
    result = Engine(loc).uninstall([])
    assert not startup.launch_agent(loc).exists()
    assert any('Removed the login item' in line for line in result['uninstall_preserved'])
    assert 'search_startup' not in read_json(loc.state_file)
