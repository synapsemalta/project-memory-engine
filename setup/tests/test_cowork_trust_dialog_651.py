# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The Cowork saving switch in a disposable installation home (offscreen Qt)."""
from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton
from pmsetup.cowork_trust_dialog import CoworkTrustDialog
from pmsetup.system import read_json, write_json


def registry(loc, *hosts_by_project):
    projects = {}
    for name, hosts in hosts_by_project:
        path = loc.home / name; path.mkdir()
        projects[str(path)] = {'hosts': list(hosts), 'blocks': {}}
    write_json(loc.state_file, {'format': 2, 'projects': projects})
    return [loc.home / name for name, _ in hosts_by_project]


def test_switch_lists_only_cowork_projects_and_saves_on_and_off(loc):
    app = QApplication.instance() or QApplication([])
    cowork, codex = registry(loc, ('cowork project', ['cowork']), ('codex project', ['codex']))
    dialog = CoworkTrustDialog(loc)
    boxes = dialog.findChildren(QCheckBox, 'cowork_grant')
    assert [b.toolTip() for b in boxes] == [str(cowork)] and not boxes[0].isChecked()
    boxes[0].setChecked(True); dialog.save(); app.processEvents()
    assert read_json(loc.state_file)['projects'][str(cowork)]['cowork_grant']['state'] == 'active'
    assert 'cowork_grant' not in read_json(loc.state_file)['projects'][str(codex)]
    assert 'Saved' in dialog.status.text()
    reopened = CoworkTrustDialog(loc)
    box = reopened.findChildren(QCheckBox, 'cowork_grant')[0]
    assert box.isChecked()
    box.setChecked(False); reopened.save()
    assert 'cowork_grant' not in read_json(loc.state_file)['projects'][str(cowork)]
    reopened.save()
    assert reopened.status.text() == 'Nothing changed.'


def test_without_cowork_projects_the_switch_explains_and_cannot_save(loc):
    app = QApplication.instance() or QApplication([])
    registry(loc, ('codex project', ['codex']))
    dialog = CoworkTrustDialog(loc)
    assert dialog.findChildren(QCheckBox, 'cowork_grant') == []
    assert not dialog.save_button.isEnabled()
