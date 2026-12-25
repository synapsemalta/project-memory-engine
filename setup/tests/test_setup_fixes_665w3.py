# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.5 Windows build 3: Setup fixes from a live test on Windows.

W5  the home folder (or the folder holding home folders, or a drive) is never offered.
W8  each install-check group removes its own private test folder from the home folder.
W9  "getting ready" and "unpacking" lines instead of a frozen 100%.
W10 Setup's Ollama gets a hidden console, so its helpers stop opening visible windows.
W11 the app-waiting line names the apps, says where a closed app may still run, and
    shows how long Setup keeps waiting.
W12 a first Cowork plugin import is not called a re-import.
"""
import json
import os
from pathlib import Path
import stat
import subprocess
import threading

import pytest

import core_acceptance
from pmsetup import WINDOWS_BUILD, build_label
from pmsetup import finish_steps
from pmsetup.projects import BROAD_FOLDER_DETAIL, broad_folder, discover_projects
from pmsetup.project_setup import waiting_message, wait_for_idle
from pmsetup.system import write_json


def installed(root, version='6.6.5'):
    (root / 'project_memory').mkdir(parents=True)
    (root / 'project_memory/VERSION').write_text(version + '\n')


def test_the_windows_label_follows_the_respin_number():
    # 6.6.5 shipped Windows builds 2 and 3; 6.6.6 is a first build, which carries no label.
    expected = f'Windows build {WINDOWS_BUILD}' if WINDOWS_BUILD > 1 else ''
    assert build_label('Windows') == expected and build_label('Darwin') == ''


# W5 -----------------------------------------------------------------------------

def test_broad_folders_are_home_its_parent_and_drive_roots(loc):
    assert broad_folder(str(loc.home), loc.home)
    assert broad_folder(str(loc.home.parent), loc.home)
    assert broad_folder(os.path.abspath(os.sep), loc.home)
    assert not broad_folder(str(loc.home / 'PM-Test'), loc.home)


def test_the_home_folder_a_host_recorded_is_not_offered(loc):
    project = loc.home / 'PM-Test'; project.mkdir()
    write_json(loc.home / '.claude.json', {'projects': {str(loc.home): {}, str(project): {}}})
    write_json(loc.home / '.codex/.codex-global-state.json',
               {'electron-saved-workspace-roots': [str(loc.home), os.path.abspath(os.sep)]})
    rows, warnings = discover_projects(loc)
    assert [Path(row.path) for row in rows] == [project.resolve()] and not warnings


def test_a_home_folder_chosen_by_hand_is_shown_with_the_reason_but_not_selectable(loc):
    rows, _ = discover_projects(loc, extra=[loc.home])
    assert len(rows) == 1
    row = rows[0]
    assert not row.selectable and row.detail == BROAD_FOLDER_DETAIL and row.action == 'Choose a folder inside it'


def test_an_existing_memory_in_the_home_folder_stays_listed_for_updates(loc):
    installed(loc.home)
    write_json(loc.home / '.claude.json', {'projects': {str(loc.home): {}}})
    rows, _ = discover_projects(loc)
    assert len(rows) == 1 and Path(rows[0].path) == loc.home.resolve()
    assert rows[0].detail != BROAD_FOLDER_DETAIL


# W8 -----------------------------------------------------------------------------

def test_a_finished_group_removes_its_own_test_folder_even_with_read_only_files(tmp_path):
    root = tmp_path / core_acceptance.private_test_name()
    (root / 'store').mkdir(parents=True)
    locked = root / 'store/memory.sqlite'; locked.write_bytes(b'x')
    os.chmod(locked, stat.S_IREAD)
    assert core_acceptance.remove_test_root(root, seconds=5) is True
    assert not root.exists()


def test_only_a_setup_test_folder_is_ever_removed(tmp_path):
    other = tmp_path / 'Documents'; other.mkdir(); (other / 'keep.txt').write_text('mine')
    assert core_acceptance.remove_test_root(other, seconds=1) is False
    assert (other / 'keep.txt').read_text() == 'mine'


def test_the_group_report_says_whether_its_folder_was_removed():
    source = Path(core_acceptance.__file__).read_text(encoding='utf-8')
    assert "report['test_directory_removed'] = remove_test_root(test_root)" in source


# W9 -----------------------------------------------------------------------------

def test_the_engine_check_says_it_is_getting_ready_before_fingerprinting(loc, monkeypatch):
    import pmsetup.engine as module
    lines = []
    setup = module.Engine(loc, emit=lambda *a: lines.append(a))
    def identity(*args, **kwargs):
        lines.append(('fingerprint',))
        raise RuntimeError('stop here')
    monkeypatch.setattr(module, 'acceptance_identity', identity)
    monkeypatch.setattr(setup, 'manifest', lambda: {})
    with pytest.raises(RuntimeError):
        setup.acceptance(loc.data)
    assert lines[0] == ('tests', 'Getting the engine check ready', None) and lines[1] == ('fingerprint',)


def test_unpacking_the_search_service_is_announced(loc, monkeypatch):
    import pmsetup.engine as module
    lines = []
    setup = module.Engine(loc, emit=lambda *a: lines.append(a))
    monkeypatch.setattr(module, 'ollama_request', lambda *a, **k: (_ for _ in ()).throw(OSError('down')))
    monkeypatch.setattr(module.shutil, 'which', lambda name: None)
    # 7.2.1 (Mac checks): and no Ollama.app either, or a Mac that has it starts the real one instead of unpacking.
    real_exists = module.Path.exists
    monkeypatch.setattr(module.Path, 'exists',
                        lambda self, *a, **k: False if str(self).startswith('/Applications/Ollama.app') else real_exists(self, *a, **k))
    monkeypatch.setattr(setup, 'manifest', lambda: {'ollama': {loc.platform_key: {
        'file': 'ollama.zip', 'url': 'https://example.invalid/ollama.zip', 'sha256': '0' * 64, 'version': '0.35.1'}}})
    monkeypatch.setattr(module, 'download', lambda *a, **k: loc.data / 'downloads/ollama.zip')
    def extract(archive, target):
        lines.append(('extract',))
        raise RuntimeError('stop here')
    monkeypatch.setattr(module, 'extract_archive', extract)
    with pytest.raises(RuntimeError):
        setup.semantic_search()
    position = lines.index(('extract',))
    assert lines[position - 1][0] == 'search' and lines[position - 1][1].startswith('Unpacking the local search service')


# W10 ----------------------------------------------------------------------------

def test_windows_ollama_gets_a_hidden_console_not_a_detached_one(loc, monkeypatch):
    import pmsetup.engine as module
    loc.system = 'Windows'
    seen = {}
    class FakePopen:
        def __init__(self, argv, **kwargs):
            seen.update(kwargs, argv=argv)
    monkeypatch.setattr(module.subprocess, 'Popen', FakePopen)
    setup = module.Engine(loc)
    monkeypatch.setattr(setup, 'save', lambda: None)
    setup.start_ollama('C:/ollama/ollama.exe')
    create_no_window, new_group, detached = 0x08000000, 0x00000200, 0x00000008
    assert seen['creationflags'] & create_no_window and seen['creationflags'] & new_group
    assert not seen['creationflags'] & detached
    assert seen['stdin'] is subprocess.DEVNULL and seen['argv'] == ['C:/ollama/ollama.exe', 'serve']


# W11 ----------------------------------------------------------------------------

def test_the_waiting_line_names_the_app_and_where_a_closed_app_still_runs():
    blockers = [{'pid': 1, 'name': 'ChatGPT.exe'}, {'pid': 2, 'name': 'codex.exe'}]
    text = waiting_message(blockers, '13:32', windows=True)
    assert text.startswith('Waiting for Codex to close (ChatGPT.exe, codex.exe).')
    assert 'near the clock' in text and 'right-click' in text and 'waits until 13:32' in text
    mac = waiting_message([{'pid': 3, 'name': 'Codex'}], '09:05', windows=False)
    assert 'Dock' in mac and 'near the clock' not in mac
    both = waiting_message(blockers + [{'pid': 4, 'name': 'claude.exe'}], '10:00', windows=True)
    assert both.startswith('Waiting for Claude and Codex to close')
    helper = waiting_message([{'pid': 5, 'name': 'python.exe'}], '10:00', windows=True)
    assert 'a Project Memory helper' in helper
    assert waiting_message(blockers, '13:32', 3, windows=True) == \
        'Still waiting for Codex to close (3 min so far). Setup waits until 13:32.'


def test_wait_for_idle_reports_once_a_minute_while_the_same_apps_stay_open(monkeypatch):
    import pmsetup.project_setup as module
    clock = [1000.0]
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
    lines, calls = [], []
    cancel = threading.Event()
    def probe(projects, hosts):
        calls.append(1)
        if len(calls) > 4:
            return []
        clock[0] += 40  # each check sees 40 more seconds
        return [{'pid': 1, 'name': 'ChatGPT.exe'}]
    monkeypatch.setattr(cancel, 'wait', lambda seconds: None)
    wait_for_idle([], ['codex'], lambda *a: lines.append(a[1]), cancel, probe=probe, timeout=900)
    assert lines[0].startswith('Waiting for Codex to close')
    assert [line for line in lines[1:]] == ['Still waiting for Codex to close (1 min so far). Setup waits until '
                                            + lines[0].rsplit('waits until ', 1)[1].rstrip('.') + '.',
                                            'Still waiting for Codex to close (2 min so far). Setup waits until '
                                            + lines[0].rsplit('waits until ', 1)[1].rstrip('.') + '.']


# W12 ----------------------------------------------------------------------------

def test_a_first_cowork_import_is_not_called_a_re_import(loc):
    zip_path = loc.data / finish_steps.PLUGIN_ZIP
    zip_path.parent.mkdir(parents=True); zip_path.write_bytes(b'plugin')
    state = {'changes_summary': {'integrations_updated': ['cowork']}}
    first = finish_steps.plugin_status(loc, state)
    assert first['title'] == 'Import the Cowork plugin' and not first['detail'].startswith('The plugin changed')
    state['cowork_plugin_imported'] = 'an-older-digest'
    again = finish_steps.plugin_status(loc, state)
    assert again['title'] == 'Re-import the Cowork plugin' and again['detail'].startswith('The plugin changed')
