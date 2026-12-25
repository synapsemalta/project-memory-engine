# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the Families window offers Forget for a project whose folder is gone, as the Setup tab does.

After a move the old places of a parent and its child stayed in Setup's list, so their family stayed in
the Families window with no way to drop it there. Only a folder that is really gone is forgotten; no memory is
touched (Fake disposable folders only)."""
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from pmsetup.family_dialog import FamiliesDialog
from pmsetup.system import read_json, write_json


def state_with(loc, *folders):
    state = read_json(loc.state_file, {}) or {}
    state['projects'] = {str(f): {'hosts': ['codex'], 'name': f.name} for f in folders}
    write_json(loc.state_file, state)


def forget_buttons(dialog):
    return [b for b in dialog.findChildren(QPushButton) if b.text() == 'Forget…' and not b.isHidden()]


def test_a_gone_parent_and_child_can_be_forgotten_and_a_folder_that_is_there_cannot(loc, monkeypatch):
    app = QApplication.instance() or QApplication([])
    old = loc.home / 'Downloads' / 'Personal'                  # gone after the move
    child = old / 'AI WORKSHOP'
    here = loc.home / 'Codex'; (here / 'project_memory').mkdir(parents=True)
    (here / 'Projects' / 'project_memory').mkdir(parents=True)
    loc.data.mkdir(parents=True, exist_ok=True)
    state_with(loc, old, child, here, here / 'Projects')
    asked = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: asked.append(a) or QMessageBox.StandardButton.Yes)
    dialog = FamiliesDialog(loc)
    try:
        dialog.show(); app.processEvents()
        assert len(forget_buttons(dialog)) == 2, 'the gone parent and its gone child, not the family that is there'
        forget_buttons(dialog)[0].click(); app.processEvents()
        assert str(old) in asked[-1][2] and 'not touched' in asked[-1][2]
        projects = read_json(loc.state_file)['projects']
        assert str(old) not in projects and str(here) in projects
        assert dialog.status.text().startswith('Forgotten')
        dialog.forget(str(here)); app.processEvents()
        assert str(here) in read_json(loc.state_file)['projects'], 'a folder that is there is never forgotten'
        assert dialog.status.text().startswith('Not forgotten')
    finally:
        dialog.close(); app.processEvents()


def test_no_is_no(loc, monkeypatch):
    app = QApplication.instance() or QApplication([])
    old = loc.home / 'Gone'; child = old / 'Child'
    loc.data.mkdir(parents=True, exist_ok=True)
    state_with(loc, old, child)
    monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: QMessageBox.StandardButton.No)
    dialog = FamiliesDialog(loc)
    try:
        dialog.forget(str(old)); app.processEvents()
        assert set(read_json(loc.state_file)['projects']) == {str(old), str(child)}
    finally:
        dialog.close(); app.processEvents()
