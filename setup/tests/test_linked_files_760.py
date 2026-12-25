# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: files shared with another place (hard links) are found before an update changes
anything, named in plain words, and can be given their own copy ("Make separate copies").

A project's update stopped with "ValueError: Upgrade files must be regular and have no
hard-link aliases." Five of its memory files had been attached to a Claude Cowork chat, which keeps uploads as hard
links in the Claude app's own folder.
"""
import hashlib
import os
from pathlib import Path

import pytest

import activate
from pmsetup import finish_steps
from pmsetup.linked_files import linked_files, names, refusal, separate
from pmsetup.system import SetupError

pytestmark = pytest.mark.skipif(not hasattr(os, 'link'), reason='hard links are not available here')


def _project(tmp_path):
    project = tmp_path / 'project'
    (project / 'project_memory' / 'scripts').mkdir(parents=True)
    (project / 'project_memory' / 'upgrade-audits').mkdir()
    (project / 'project_memory' / 'BOOT.md').write_text('# Boot\n', encoding='utf-8')
    (project / 'project_memory' / 'INDEX.md').write_text('# Index\n', encoding='utf-8')
    (project / 'project_memory' / 'scripts' / 'memory_db.py').write_text('print(1)\n', encoding='utf-8')
    (project / 'project_memory' / 'upgrade-audits' / 'old.md').write_text('old\n', encoding='utf-8')
    (project / 'AGENTS.md').write_text('# Agents\n', encoding='utf-8')
    return project


def _upload(tmp_path, source, name):
    """A second name for the file, as the Claude app keeps a chat upload."""
    uploads = tmp_path / 'Claude' / 'uploads'
    uploads.mkdir(parents=True, exist_ok=True)
    target = uploads / name
    os.link(source, target)
    return target


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_files_an_update_would_change_are_found_when_they_have_a_second_name(tmp_path):
    project = _project(tmp_path)
    _upload(tmp_path, project / 'project_memory' / 'BOOT.md', 'BOOT.md')
    _upload(tmp_path, project / 'project_memory' / 'scripts' / 'memory_db.py', 'memory_db.py')
    # Files the update never touches are not its business, linked or not.
    _upload(tmp_path, project / 'project_memory' / 'upgrade-audits' / 'old.md', 'old.md')
    assert linked_files(project) == ['project_memory/BOOT.md', 'project_memory/scripts/memory_db.py']


def test_nothing_is_reported_for_a_project_without_shared_files(tmp_path):
    assert linked_files(_project(tmp_path)) == []


def test_the_message_names_the_files_in_plain_words():
    message, remedy = refusal(['project_memory/BOOT.md'])
    assert message.startswith('BOOT.md in this project is also stored under another name')
    assert 'nothing was changed' in message and 'Make separate copies' in remedy and 'Run Setup again' in remedy
    assert names(['a/1.md', 'a/2.md']) == '1.md and 2.md'
    assert names(['a/1.md', 'a/2.md', 'a/3.md', 'a/4.md', 'a/5.md']) == '1.md, 2.md, 3.md and 2 more'
    assert '—' not in message + remedy


def test_separate_copies_keep_the_content_and_leave_the_other_copy_alone(tmp_path):
    project = _project(tmp_path)
    boot = project / 'project_memory' / 'BOOT.md'
    boot.chmod(0o640)
    other = _upload(tmp_path, boot, 'BOOT.md')
    before, mode = _sha(boot), boot.stat().st_mode
    assert separate(project) == ['project_memory/BOOT.md']
    assert boot.stat().st_nlink == 1 and other.stat().st_nlink == 1
    assert boot.stat().st_ino != other.stat().st_ino
    assert _sha(boot) == before == _sha(other) and boot.stat().st_mode == mode
    assert not list(boot.parent.glob('.pm-separate-*')), 'no temporary file is left behind'
    # Changing one now never changes the other.
    other.write_text('changed in the chat\n', encoding='utf-8')
    assert _sha(boot) == before
    assert linked_files(project) == [] and separate(project) == []


def test_the_update_stops_before_anything_changes(tmp_path, loc):
    project = _project(tmp_path)
    _upload(tmp_path, project / 'project_memory' / 'BOOT.md', 'BOOT.md')
    listing = sorted((p.relative_to(project).as_posix(), p.stat().st_mtime_ns) for p in project.rglob('*'))
    with pytest.raises(SetupError) as stopped:
        activate.activate_selected_project(loc, tmp_path / 'no-package', project, Path('/no/python'), 'codex',
                                           apply=True, quiesced=True)
    assert stopped.value.code == 'LINKED_FILES'
    assert 'BOOT.md' in str(stopped.value)
    assert sorted((p.relative_to(project).as_posix(), p.stat().st_mtime_ns) for p in project.rglob('*')) == listing
    failure = activate.failure(stopped.value)
    assert failure['code'] == 'LINKED_FILES' and 'unexpected problem' not in failure['message']
    assert 'Make separate copies' in failure['remedy']


def test_whats_left_shows_the_step_until_the_files_are_separated():
    results = [{'name': 'AI WORKSHOP', 'project': '/p', 'state': 'needs_attention', 'code': 'LINKED_FILES'},
               {'name': 'Other', 'project': '/o', 'state': 'installed'}]
    shown = finish_steps.linked_status(results)
    assert shown['state'] == 'attention' and 'AI WORKSHOP' in shown['detail']
    assert finish_steps.linked_status(results, {'/p'})['state'] == 'todo'
    assert finish_steps.linked_status([{'name': 'Other', 'project': '/o', 'state': 'installed'}]) is None


def test_the_whats_left_button_separates_only_after_a_confirm(tmp_path, loc, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    project = _project(tmp_path)
    boot = project / 'project_memory' / 'BOOT.md'
    _upload(tmp_path, boot, 'BOOT.md')
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    window.project_job.wait(5000)
    try:
        window.selected, window.selected_projects = ['codex'], [str(project)]
        window.engine.state['project_results'] = [{'name': 'AI WORKSHOP', 'project': str(project),
                                                   'state': 'needs_attention', 'code': 'LINKED_FILES'}]
        window.refresh_finish()
        assert not window.step_links.isHidden() and not window.links_button.isHidden()
        monkeypatch.setattr(window, 'confirm_separate_copies', lambda plan: False)
        window.make_separate_copies()
        assert boot.stat().st_nlink == 2, '"Not now" changes nothing'
        asked = []
        monkeypatch.setattr(window, 'confirm_separate_copies', lambda plan: asked.append(plan) or True)
        window.make_separate_copies()
        assert asked and asked[0][0][1] == ['project_memory/BOOT.md']
        assert boot.stat().st_nlink == 1
        assert window.links_button.isHidden() and 'Run Setup again' in window.step_links.detail.text()
    finally:
        window.close(); app.processEvents()
