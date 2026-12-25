# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: what moving a project's folder showed.

- The Codex chat that moved Lena Personal and AI WORKSHOP still ran in the old Downloads folder; from then on its
  hooks found no project and stood down without a word. Now the chat is told once where the project went.
- Setup kept the two old Downloads rows with no way to drop them (a script deleted them from installation.json):
  now "Forget missing projects…" does it, after a confirm, and Refresh reads Setup's list again.
"""
import importlib.util
import io
import json
import sys
from pathlib import Path

from pmsetup import moved
from pmsetup.project_links import forget_missing

ROOT = Path(__file__).resolve().parents[1]


def moved_in(new_root, old_root):
    record = new_root / 'project_memory' / 'runtime' / 'move-in.json'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'state': 'complete', 'origin': {'from_root': str(old_root), 'from_system': 'Darwin'}}))
    return new_root


def setup_data(tmp_path, *roots):
    data = tmp_path / 'data'
    data.mkdir(exist_ok=True)
    (data / 'installation.json').write_text(json.dumps(
        {'format': 2, 'projects': {str(root): {'hosts': ['codex', 'claude-code']} for root in roots}}))
    return data


def event(name='UserPromptSubmit', session='s-1'):
    return {'hook_event_name': name, 'session_id': session}


def test_a_chat_left_in_the_old_folder_is_told_once_where_the_project_went(tmp_path):
    tmp_path = tmp_path.resolve()
    old = tmp_path / 'Downloads' / 'Lena Personal'
    new = moved_in(tmp_path / 'Personal Papers', old)
    data = setup_data(tmp_path, new)
    text = moved.notice(data, 'codex', str(old), event())
    assert text and str(new) in text and 'new chat' in text and '—' not in text
    assert moved.notice(data, 'codex', str(old), event()) is None, 'told once per chat'
    assert moved.notice(data, 'codex', str(old / 'notes'), event('SessionStart', 's-2')), 'a subfolder, another chat'
    assert moved.notice(data, 'claude-code', str(old), event()), 'the same session id in another app is another chat'
    told = json.loads((data / 'watch' / 'moved-notices.json').read_text())
    assert len(told['told']) == 3 and all(len(key) == 16 for key in told['told']), 'fingerprints only, no paths'


def test_nothing_is_said_where_nothing_moved(tmp_path):
    tmp_path = tmp_path.resolve()
    old = tmp_path / 'Downloads' / 'Lena Personal'
    new = moved_in(tmp_path / 'Personal Papers', old)
    data = setup_data(tmp_path, new, tmp_path / 'Gone')
    assert moved.notice(data, 'codex', str(old), event('PostToolUse')) is None, 'only where the chat can be told'
    assert moved.notice(data, 'codex', str(tmp_path / 'Downloads'), event()) is None, 'the folder above is not the project'
    assert moved.notice(data, 'codex', str(tmp_path / 'Downloads' / 'Lena Personal Other'), event()) is None
    (old / 'project_memory').mkdir(parents=True)
    assert moved.notice(data, 'codex', str(old), event()) is None, 'a project lives there again'
    assert moved.notice(tmp_path / 'no-setup', 'codex', str(old), event()) is None


def test_a_child_moved_with_its_parent_names_the_child(tmp_path):
    tmp_path = tmp_path.resolve()
    old_parent = tmp_path / 'Downloads' / 'Lena Personal'
    parent = moved_in(tmp_path / 'Personal Papers', old_parent)
    child = moved_in(parent / 'AI WORKSHOP', old_parent / 'AI WORKSHOP')
    data = setup_data(tmp_path, parent, child)
    assert str(child) in moved.notice(data, 'codex', str(old_parent / 'AI WORKSHOP' / 'week 1'), event())
    assert str(child) not in moved.notice(data, 'codex', str(old_parent), event())


def test_the_list_of_chats_told_stays_small(tmp_path, monkeypatch):
    tmp_path = tmp_path.resolve()
    old = tmp_path / 'Old'
    data = setup_data(tmp_path, moved_in(tmp_path / 'New', old))
    monkeypatch.setattr(moved, 'TOLD_MAX', 5)
    for number in range(8):
        assert moved.notice(data, 'codex', str(old), event(session=f's-{number}'))
    assert len(json.loads((data / 'watch' / 'moved-notices.json').read_text())['told']) == 5


def load_dispatcher():
    spec = importlib.util.spec_from_file_location('pm760_dispatcher', ROOT / 'hook.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_hook_hands_the_notice_to_the_chat(tmp_path, monkeypatch, capsys):
    tmp_path = tmp_path.resolve()
    old = tmp_path / 'Downloads' / 'Lena Personal'
    new = moved_in(tmp_path / 'Personal Papers', old)
    hook = load_dispatcher()
    data = tmp_path / 'pmdata'
    monkeypatch.setattr(hook, '__file__', str(data / 'releases' / 'test' / 'app' / 'hook.py'))
    data.mkdir()
    (data / 'installation.json').write_text(json.dumps({'format': 2, 'projects': {str(new): {'hosts': ['codex']}}}))
    monkeypatch.setattr(sys, 'argv', ['hook.py', '--host', 'codex'])

    def run(name):
        payload = json.dumps({'cwd': str(old), 'hook_event_name': name, 'session_id': 'thread-1'}).encode()
        monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(payload)))
        assert hook.main() == 0
        return capsys.readouterr().out

    said = json.loads(run('SessionStart'))
    assert said['hookSpecificOutput']['hookEventName'] == 'SessionStart'
    assert str(new) in said['hookSpecificOutput']['additionalContext']
    assert run('UserPromptSubmit') == '', 'once'


def test_forget_drops_only_folders_that_are_gone(tmp_path, loc):
    here = tmp_path.resolve() / 'Here'
    here.mkdir()
    gone = tmp_path.resolve() / 'Downloads' / 'Lena Personal'
    loc.data.mkdir(parents=True, exist_ok=True)
    loc.state_file.write_text(json.dumps({'format': 2, 'projects': {str(here): {'hosts': ['codex']},
                                                                    str(gone): {'hosts': ['codex']}}}))
    settings = {'format': 1, 'projects': {str(gone): {'values': {'x': 1}, 'revision': 1}}}
    (loc.data / 'settings.json').write_text(json.dumps(settings))
    assert forget_missing(loc, [str(gone), str(here)]) == [str(gone)]
    assert list(json.loads(loc.state_file.read_text())['projects']) == [str(here)]
    assert json.loads((loc.data / 'settings.json').read_text()) == settings, "the panel's settings file is not Setup's"
    assert forget_missing(loc, [str(gone)]) == []


def test_setup_offers_forget_and_refresh_reads_the_list_again(tmp_path, loc, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    here = tmp_path.resolve() / 'Here'
    (here / 'project_memory').mkdir(parents=True)
    gone = tmp_path.resolve() / 'Old' / 'Lena Personal'
    loc.data.mkdir(parents=True, exist_ok=True)
    loc.state_file.write_text(json.dumps({'format': 2, 'projects': {str(here): {'hosts': ['codex']},
                                                                    str(gone): {'hosts': ['codex']}}}))
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    try:
        window.project_job.wait(5000); app.processEvents()
        assert not window.forget_button.isHidden()
        assert [p.path for p in window.missing_projects()] == [str(gone)]
        monkeypatch.setattr(window, 'confirm_forget', lambda missing: False)
        window.forget_missing_projects()
        assert str(gone) in json.loads(loc.state_file.read_text())['projects'], '"Not now" changes nothing'
        monkeypatch.setattr(window, 'confirm_forget', lambda missing: True)
        window.forget_missing_projects()
        window.project_job.wait(5000); app.processEvents()
        assert str(gone) not in json.loads(loc.state_file.read_text())['projects']
        assert window.forget_button.isHidden() and str(gone) not in [p.path for p in window.project_rows]
        # A project added outside this window (another Setup, a Move, a script) shows after Refresh.
        later = tmp_path.resolve() / 'Later'
        (later / 'project_memory').mkdir(parents=True)
        state = json.loads(loc.state_file.read_text())
        state['projects'][str(later)] = {'hosts': ['codex']}
        loc.state_file.write_text(json.dumps(state))
        window.refresh_projects()
        window.project_job.wait(5000); app.processEvents()
        assert str(later) in [p.path for p in window.project_rows]
    finally:
        window.close(); app.processEvents()
