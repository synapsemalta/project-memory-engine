# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The Claude Code saving switch and its places in Setup (offscreen Qt, disposable homes)."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QCheckBox
from pmsetup.claude_trust_dialog import ClaudeCodeSavingDialog
from pmsetup.gui import SetupWindow
from pmsetup.system import Host, read_json, write_json


def registry(loc, *hosts_by_project, extra=None):
    projects = {}
    for name, hosts in hosts_by_project:
        path = loc.home / name; path.mkdir()
        projects[str(path)] = {'hosts': list(hosts), 'blocks': {}, **((extra or {}).get(name, {}))}
    write_json(loc.state_file, {'format': 2, 'projects': projects})
    return [loc.home / name for name, _ in hosts_by_project]


def test_switch_lists_only_claude_code_projects_and_saves_on_and_off(loc):
    app = QApplication.instance() or QApplication([])
    claude, cowork = registry(loc, ('claude project', ['claude-code']), ('cowork project', ['cowork']))
    dialog = ClaudeCodeSavingDialog(loc)
    boxes = dialog.findChildren(QCheckBox, 'claude_code_grant')
    assert [b.toolTip() for b in boxes] == [str(claude)] and not boxes[0].isChecked()
    boxes[0].setChecked(True); dialog.save(); app.processEvents()
    assert read_json(loc.state_file)['projects'][str(claude)]['claude_code_grant']['state'] == 'active'
    assert 'claude_code_grant' not in read_json(loc.state_file)['projects'][str(cowork)]
    assert 'Saved' in dialog.status.text()
    reopened = ClaudeCodeSavingDialog(loc)
    box = reopened.findChildren(QCheckBox, 'claude_code_grant')[0]
    assert box.isChecked()
    box.setChecked(False); reopened.save()
    assert 'claude_code_grant' not in read_json(loc.state_file)['projects'][str(claude)]
    reopened.save()
    assert reopened.status.text() == 'Nothing changed.'


def test_without_claude_code_projects_the_switch_explains_and_cannot_save(loc):
    app = QApplication.instance() or QApplication([])
    registry(loc, ('codex project', ['codex']))
    dialog = ClaudeCodeSavingDialog(loc)
    assert dialog.findChildren(QCheckBox, 'claude_code_grant') == []
    assert not dialog.save_button.isEnabled()


def test_choose_screen_shows_the_claude_code_column_and_default(loc):
    from pmsetup.projects import inspect_project
    app = QApplication.instance() or QApplication([])
    (granted,) = registry(loc, ('granted', ['claude-code']), extra={'granted': {'claude_code_grant': {
        'state': 'active', 'grant_id': '1f91dcd4-cce3-45dd-b5be-f8375868e314', 'granted_ms': 1}}})
    fresh = loc.home / 'fresh'; fresh.mkdir()
    window = SetupWindow(loc, hosts=[Host('claude-code', 'Claude Code', True)], auto_hook_check=False)
    window.project_job.wait(3000); app.processEvents()
    window.projects_discovered(([inspect_project(granted), inspect_project(fresh)], []))
    rows = {window.projects_table.topLevelItem(i).text(0): window.projects_table.topLevelItem(i) for i in range(2)}
    header = window.projects_table.headerItem()
    assert [header.text(i) for i in range(6)] == ['Project', 'Installed', 'Apps', 'Cowork saving', 'Claude Code saving', 'Setup will']
    assert rows['granted'].text(4) == 'On' and rows['granted'].text(3) == '—'
    assert window.claude_default.isVisibleTo(window) and window.claude_default.isChecked()
    assert window.cowork_default.isHidden(), 'Cowork is not one of the apps here'
    rows['fresh'].setCheckState(0, Qt.Checked); app.processEvents()
    assert rows['fresh'].text(4) == 'On after setup'
    window.claude_default.setChecked(False); app.processEvents()
    assert rows['fresh'].text(4) == '—'
    window.checkboxes['claude-code'].setChecked(False); app.processEvents()
    assert window.claude_default.isHidden() and window.claude_default_note.isHidden()
    assert window.claude_saving_button.objectName() != 'link'
    assert 'setup_default' not in loc.state_file.read_text(), 'choosing never writes a grant'
    window.close(); app.processEvents()


def test_whats_left_shows_claude_code_saving_only_for_claude_code(loc):
    app = QApplication.instance() or QApplication([])
    (project,) = registry(loc, ('ready', ['claude-code']))
    state = read_json(loc.state_file)
    for selected, visible in ((['claude-code'], True), (['codex'], False)):
        window = SetupWindow(loc, hosts=[Host(k, k, True) for k in ('codex', 'claude-code')], auto_hook_check=False)
        window.project_job.wait(3000); app.processEvents()
        window.selected_projects = []; window.selected = list(selected)
        window.installed(state); window.show(); app.processEvents()
        assert window.step_claude_saving.isVisible() is visible
        if visible:
            assert window.step_claude_saving.state == 'info'
            assert 'Claude Code saving is off' in window.step_claude_saving.title.text()
        window.close(); app.processEvents()
