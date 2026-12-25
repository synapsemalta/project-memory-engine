# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: older versions of Project Memory go to the Trash after a confirm; what is installed, needed for Go back or
still in use by anything stays. When something cannot be read, nothing is offered."""
import json
import sys
from pathlib import Path

import pytest

from pmsetup import old_versions as old

VERSIONS = ['7.9.0', '8.0.0', '8.0.5', '8.1.0', '8.2.0', '8.3.0']
IDLE = [{'exe': '/usr/bin/python3', 'cmdline': ['python3', '-V'], 'cwd': '/'}]


def _release(loc, name, *, whole=True, size=1000):
    folder = loc.data / 'releases' / name
    (folder / 'app').mkdir(parents=True)
    (folder / 'app' / 'panel.py').write_bytes(b'x' * size)
    if whole:
        (folder / 'app' / 'activate.py').write_text('', encoding='utf-8')
        python = folder / 'python' / ('python.exe' if loc.system == 'Windows' else 'bin/python3')
        python.parent.mkdir(parents=True)
        python.write_text('', encoding='utf-8')
        (folder / 'package' / 'MAC_Project_Memory').mkdir(parents=True)
    return folder


@pytest.fixture
def shelf(loc):
    for name in VERSIONS:
        _release(loc, name)
    return {'product_version': '8.2.0', 'projects': {}}


def names(items):
    return [item['name'] for item in items]


def test_the_installed_one_what_is_newer_and_the_two_before_it_stay(loc, shelf):
    plan = old.survey(loc, shelf, processes=IDLE)
    assert plan['keep'] == ['8.3.0', '8.2.0', '8.1.0', '8.0.5']
    assert names(plan['remove']) == ['8.0.0', '7.9.0']
    assert plan['free_bytes'] == 2000 and plan['installed'] == '8.2.0'


def test_a_version_that_cannot_run_is_not_counted_as_one_to_go_back_to(loc, shelf):
    (loc.data / 'releases' / '8.1.0' / 'app' / 'activate.py').unlink()
    _release(loc, '8.0.5-failed-check')
    plan = old.survey(loc, shelf, processes=IDLE)
    assert plan['keep'] == ['8.3.0', '8.2.0', '8.0.5', '8.0.0']
    assert set(names(plan['remove'])) == {'8.1.0', '8.0.5-failed-check', '7.9.0'}


@pytest.mark.parametrize('where', ['project', 'claude', 'codex', 'starter', 'state', 'plugin'])
def test_a_version_something_still_names_stays(loc, shelf, where, tmp_path):
    named = str(loc.data / 'releases' / '7.9.0' / 'app' / 'hook.py')
    if where == 'project':
        project = tmp_path / 'Garden'
        project.mkdir()
        (project / '.mcp.json').write_text(json.dumps({'mcpServers': {'project-memory': {'command': named}}}), encoding='utf-8')
        shelf['projects'][str(project)] = {'name': 'Garden'}
    elif where == 'claude':
        (loc.home / '.claude').mkdir()
        (loc.home / '.claude' / 'settings.json').write_text(json.dumps({'hooks': named}), encoding='utf-8')
    elif where == 'codex':
        (loc.home / '.codex').mkdir()
        (loc.home / '.codex' / 'config.toml').write_text('notify = [%s]\n' % json.dumps(named), encoding='utf-8')
    elif where == 'starter':
        (loc.data / 'bin').mkdir()
        (loc.data / 'bin' / 'start.sh').write_text('exec "%s"\n' % named, encoding='utf-8')
    elif where == 'state':
        loc.state_file.write_text(json.dumps({'upgrade_from': named}), encoding='utf-8')
    else:
        base = 'Library/Application Support/Claude' if loc.system == 'Darwin' else 'AppData/Roaming/Claude'
        manifest = loc.home / base / 'local-agent-mode-sessions/a/b/rpm/plugin_1/.claude-plugin/plugin.json'
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({'name': 'project-memory-cowork', 'version': '7.9.0'}), encoding='utf-8')
    plan = old.survey(loc, shelf, processes=IDLE)
    assert '7.9.0' in plan['keep'] and names(plan['remove']) == ['8.0.0']


@pytest.mark.parametrize('process', [
    {'exe': '{data}/releases/8.0.0/python/bin/python3', 'cmdline': None, 'cwd': None},
    {'exe': None, 'cmdline': ['python3', '{data}/releases/8.0.0/app/watch_service.py'], 'cwd': None},
    {'exe': None, 'cmdline': [], 'cwd': '{data}/releases/8.0.0/app'},
    {'exe': r'C:\Data\Project Memory\releases\8.0.0\python\python.exe', 'cmdline': [], 'cwd': None}])
def test_a_version_a_program_runs_from_stays(loc, shelf, process):
    fill = lambda value: value.replace('{data}', str(loc.data)) if isinstance(value, str) else value
    process = {key: [fill(v) for v in value] if isinstance(value, list) else fill(value) for key, value in process.items()}
    assert names(old.survey(loc, shelf, processes=[process])['remove']) == ['7.9.0']


def test_when_something_cannot_be_read_nothing_is_offered(loc, shelf, monkeypatch):
    (loc.home / '.claude').mkdir()
    (loc.home / '.claude' / 'settings.json').write_text('{}', encoding='utf-8')
    read = Path.read_bytes
    monkeypatch.setattr(Path, 'read_bytes', lambda self: (_ for _ in ()).throw(PermissionError()) if self.name == 'settings.json' else read(self))
    plan = old.survey(loc, shelf, processes=IDLE)
    assert plan['remove'] == [] and plan['free_bytes'] == 0 and plan['unsure'] is True
    monkeypatch.setattr(Path, 'read_bytes', read)

    class Closed:
        def __iter__(self):
            raise PermissionError()
    assert old.survey(loc, shelf, processes=Closed())['remove'] == []


@pytest.mark.parametrize('state', [{}, {'product_version': None}, {'product_version': '9.9.9'}, {'product_version': '../..'}])
def test_without_a_known_installed_version_nothing_is_offered(loc, shelf, state):
    assert old.survey(loc, state, processes=IDLE)['remove'] == []


def test_only_version_folders_are_looked_at(loc, shelf, tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (loc.data / 'releases' / 'notes').mkdir()
    (loc.data / 'releases' / '6.0.0.txt').write_text('', encoding='utf-8')
    if sys.platform != 'win32':
        (loc.data / 'releases' / '6.1.0').symlink_to(outside, target_is_directory=True)
    assert names(old.survey(loc, shelf, processes=IDLE)['remove']) == ['8.0.0', '7.9.0']


def test_moving_looks_again_and_leaves_what_is_used_by_now(loc, shelf):
    plan = old.survey(loc, shelf, processes=IDLE)
    trashed = []
    busy = [{'exe': str(loc.data / 'releases/7.9.0/python/bin/python3'), 'cmdline': [], 'cwd': None}]
    outside = {'name': '8.0.0', 'path': str(loc.data / 'releases/8.2.0'), 'bytes': 5}
    moved, problems = old.move_to_trash(plan['remove'] + [outside], loc, shelf, lambda path: trashed.append(path) or True, processes=busy)
    assert names(moved) == ['8.0.0'] and trashed == [str(loc.data / 'releases' / '8.0.0')]
    assert problems == ['7.9.0: in use, so it stays', '8.2.0: in use, so it stays']
    moved, problems = old.move_to_trash(plan['remove'][:1], loc, shelf, lambda path: False, processes=IDLE)
    assert moved == [] and problems == ['8.0.0: could not be moved to the Trash']


def test_whats_left_offers_it_and_moves_only_after_a_confirm(loc, shelf, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup import gui
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    window = gui.SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    window.project_job.wait(5000)
    trashed = []
    try:
        window.engine.state.update(shelf)
        monkeypatch.setattr(old, 'running', lambda loc, processes=None: set())
        monkeypatch.setattr(gui, 'trash_path', lambda path: trashed.append(Path(path).name) or True)
        window.old_versions_survey = old.survey(loc, shelf, processes=IDLE)
        window.refresh_old_versions_step()
        assert window.step_old_versions.isHidden(), 'a few kilobytes are not worth a row'
        monkeypatch.setattr(old, 'SHOW_FROM_BYTES', 1000)
        window.refresh_old_versions_step()
        said = window.step_old_versions.detail.text()
        assert not window.step_old_versions.isHidden() and '2 older versions' in said and '8.2.0' in said
        monkeypatch.setattr(window, 'confirm_trash_old_versions', lambda plan: False)
        window.trash_old_versions()
        assert trashed == [], '"Not now" changes nothing'
        monkeypatch.setattr(window, 'confirm_trash_old_versions', lambda plan: True)
        monkeypatch.setattr(window, 'survey_old_versions', lambda: None)
        window.trash_old_versions()
        assert trashed == ['8.0.0', '7.9.0'] and window.old_versions_moved == (2, 2000)
        window.old_versions_survey = {'installed': '8.2.0', 'keep': [], 'remove': [], 'free_bytes': 0}
        window.refresh_old_versions_step()
        assert 'Moved 2 older versions' in window.step_old_versions.detail.text() and window.old_versions_button.isHidden()
    finally:
        window.close(); app.processEvents()
