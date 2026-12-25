# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: memory copies a move set aside, on What's left, to the Trash only after a confirm.

After a move a copy set aside by the move (project_memory-copied-2026-11-04-123526) took 1.1 GB in
the project, and nothing in Setup said so."""
import json

from pmsetup import set_aside


def project(tmp_path, name='Personal Papers'):
    root = tmp_path.resolve() / name
    (root / 'project_memory').mkdir(parents=True)
    copy = root / 'project_memory-copied-2026-11-04-123526'
    copy.mkdir()
    (copy / 'memory.sqlite').write_bytes(b'x' * 3000)
    before = root / 'project_memory-before-move-in-2026-11-03-090000'
    before.mkdir()
    (before / 'memory.sqlite').write_bytes(b'y' * 1000)
    (root / 'project_memory-notes').mkdir()                      # not a name a move gives
    return root


def test_set_aside_copies_are_found_with_sizes_newest_first(tmp_path):
    root = project(tmp_path)
    found = set_aside.survey(root)
    assert [(i['name'], i['bytes'], i['kind']) for i in found] == [
        ('project_memory-copied-2026-11-04-123526', 3000, 'copied'),
        ('project_memory-before-move-in-2026-11-03-090000', 1000, 'before-move-in')]
    assert set_aside.survey(tmp_path / 'missing') == []


def test_only_set_aside_folders_beside_a_listed_project_go_to_the_trash(tmp_path):
    root = project(tmp_path)
    found = set_aside.survey(root)
    trashed = []
    moved, problems = set_aside.move_to_trash(found, [str(root)], trash=lambda path: trashed.append(path) or True)
    assert len(moved) == 2 and not problems and len(trashed) == 2
    other = {'name': 'project_memory', 'path': str(root / 'project_memory'), 'bytes': 1}
    elsewhere = dict(found[0], path=str(tmp_path / 'Elsewhere' / found[0]['name']))
    moved, problems = set_aside.move_to_trash([other, elsewhere], [str(root)], trash=lambda path: pytest_fail())
    assert moved == [] and len(problems) == 2 and all('not a copy a move set aside' in p for p in problems)


def pytest_fail():
    raise AssertionError('a folder that is not a set-aside copy was offered to the Trash')


def test_whats_left_offers_them_and_moves_only_after_a_confirm(tmp_path, loc, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    root = project(tmp_path)
    loc.data.mkdir(parents=True, exist_ok=True)
    loc.state_file.write_text(json.dumps({'format': 2, 'projects': {str(root): {'hosts': ['codex'], 'name': 'Personal Papers'}}}))
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    try:
        window.project_job.wait(5000)
        window.aside_survey = {str(root): set_aside.survey(root)}
        window.refresh_aside_step()
        assert not window.step_aside.isHidden() and 'Personal Papers' in window.step_aside.detail.text()
        assert 'Nothing was deleted' in window.step_aside.detail.text()
        monkeypatch.setattr(window, 'confirm_trash_aside', lambda found: False)
        window.trash_set_aside()
        assert (root / 'project_memory-copied-2026-11-04-123526').is_dir(), '"Not now" changes nothing'
        monkeypatch.setattr(window, 'confirm_trash_aside', lambda found: True)
        monkeypatch.setattr(set_aside, 'move_to_trash', lambda items, projects, trash=None: (list(items), []))
        monkeypatch.setattr(window, 'survey_set_aside', lambda: None)
        window.trash_set_aside()
        assert window.aside_moved == (2, 4000)
    finally:
        window.close(); app.processEvents()
