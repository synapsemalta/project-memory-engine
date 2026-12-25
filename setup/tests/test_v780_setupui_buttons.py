# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: every button in Setup shows it worked.

A short confirmation where something happened ("Copied", "Saved to Desktop/...", "Opened in Finder" or "Opened in
File Explorer"), a plain line where nothing needs doing, or the button disabled with that line. Before, Copy report and
Save report showed no sign, the Cowork plugin's Done could seem to do nothing, and a Save that changed nothing said
"Saved". Offscreen Qt; disposable folders only; no program is started (the launcher is a stand-in).
"""
import importlib
import os
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton

from pmsetup import finish_steps, gui
from pmsetup.gui import SetupWindow, flash
from pmsetup.system import Host, write_json

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def window(loc, app, hosts=None):
    win = SetupWindow(loc, hosts=hosts or [Host('codex', 'Codex', True), Host('cowork', 'Claude Cowork', True)],
                      auto_hook_check=False)
    win.project_job.wait(5000); app.processEvents()
    return win


def close(win, app):
    if win.project_job is not None:
        win.project_job.wait(5000)
    win.close(); app.processEvents()


def test_flash_says_it_for_a_moment_then_reads_as_before(app):
    widget = QPushButton('Copy report')
    flash(widget, 'Copied ✓', 60)
    assert widget.text() == 'Copied ✓' and widget.accessibleDescription() == 'Copied ✓'
    flash(widget, 'Copied ✓', 60)                       # a second click while it shows
    QTest.qWait(250)
    assert widget.text() == 'Copy report' and widget.accessibleDescription() == ''
    flash(widget, 'Copied ✓', 60); widget.setText('Relabelled')
    QTest.qWait(250)
    assert widget.text() == 'Relabelled', 'a label set meanwhile stays'


def test_copy_report_and_save_report_say_what_they_did(loc, app, monkeypatch, tmp_path):
    win = window(loc, app)
    try:
        win.diagnostic_report = ''
        win.copy_report()
        assert win.report_saved.text().startswith('Nothing to copy yet') and not win.report_saved.isHidden()
        monkeypatch.setattr(gui.QFileDialog, 'getSaveFileName', lambda *a: pytest.fail('nothing to save yet'))
        win.save_report()
        assert win.report_saved.text().startswith('Nothing to save yet')
        win.diagnostic_report = '{"format": 1}'
        win.copy_report()
        assert QApplication.clipboard().text() == '{"format": 1}' and win.copy_report_button.text() == 'Copied ✓'
        target = loc.home / 'Desktop' / 'report.json'; target.parent.mkdir()
        monkeypatch.setattr(gui.QFileDialog, 'getSaveFileName', lambda *a: (str(target), 'JSON (*.json)'))
        win.save_report()
        assert target.read_text(encoding='utf-8') == '{"format": 1}'
        assert win.report_saved.text() == 'Saved to ' + str(Path('Desktop') / 'report.json')
        assert win.save_report_button.text() == 'Saved ✓'
        elsewhere = tmp_path.resolve() / 'elsewhere' / 'report.json'; elsewhere.parent.mkdir()
        monkeypatch.setattr(gui.QFileDialog, 'getSaveFileName', lambda *a: (str(elsewhere), 'JSON (*.json)'))
        win.save_report()
        assert win.report_saved.text() == f'Saved to {elsewhere}', 'outside the home folder: the whole path'
    finally:
        close(win, app)


@pytest.mark.parametrize('system,shown', [('Darwin', 'Opened in Finder ✓'), ('Windows', 'Opened in File Explorer ✓')])
def test_show_plugin_zip_says_where_it_opened(loc, app, monkeypatch, system, shown):
    plugin = loc.data / finish_steps.PLUGIN_ZIP
    plugin.parent.mkdir(parents=True, exist_ok=True); plugin.write_bytes(b'plugin')
    win = window(loc, app)
    started = []
    try:
        monkeypatch.setattr(gui.subprocess, 'Popen', lambda args, **kwargs: started.append(args))
        loc.system = system
        win.reveal_plugin()
        assert len(started) == 1 and str(plugin) in started[0]
        assert win.plugin_button.text() == shown
    finally:
        monkeypatch.undo()
        close(win, app)


def finished(loc, app, selected):
    """What's left after an Install / update with these apps (as tests/test_gui.py builds it)."""
    from pmsetup.projects import inspect_project
    win = SetupWindow(loc, hosts=[Host(k, k, True) for k in selected], auto_hook_check=False)
    win.project_job.wait(5000); app.processEvents()
    project = loc.home / 'ready'; project.mkdir(exist_ok=True)
    win.selected_projects = [inspect_project(project)]; win.selected = list(selected)
    state = {'format': 2, 'project_results': [{'name': 'ready', 'project': str(project), 'state': 'installed'}]}
    write_json(loc.state_file, state); win.installed(state); win.show(); app.processEvents()
    return win


def test_the_cowork_plugin_done_says_why_the_step_stays_open(loc, app, monkeypatch):
    open_step = {'state': 'todo', 'digest': 'abc', 'title': 'Claude still uses an older Cowork plugin',
                 'detail': 'In Claude, remove the older plugin and upload the new ZIP. Then click Done.'}
    monkeypatch.setattr(finish_steps, 'plugin_status', lambda loc, state, digest=None: dict(open_step))
    noted = []
    monkeypatch.setattr(finish_steps, 'acknowledge_plugin', lambda loc, digest: noted.append(digest))
    win = finished(loc, app, ['cowork'])
    try:
        assert win.step_plugin.state == 'todo' and win.plugin_done_button.isVisible() and not win.plugin_note.isVisible()
        win.plugin_done_button.click(); app.processEvents()
        assert noted == ['abc'] and win.plugin_note.isVisible()
        assert win.plugin_note.text().startswith('Noted, but Claude still shows the older plugin, so this step stays open.')
        done = {'state': 'done', 'digest': 'abc', 'title': 'Cowork plugin imported',
                'detail': 'You imported this version. Nothing more to do here.'}
        monkeypatch.setattr(finish_steps, 'plugin_status', lambda loc, state, digest=None: dict(done))
        win.refresh_finish(); app.processEvents()
        assert win.step_plugin.state == 'done' and not win.plugin_note.isVisible()
        assert not win.plugin_done_button.isVisible() and 'Nothing more to do here.' in win.step_plugin.detail.text()
    finally:
        close(win, app)


def test_diagnostics_says_there_is_nothing_to_do_for_an_imported_cowork_plugin(loc, app):
    import json
    win = window(loc, app)
    try:
        row = {'component': 'Claude Cowork plugin', 'status': 'done',
               'detail': 'Cowork plugin imported. You imported this version. Nothing more to do here.'}
        win.display_diagnostics(json.dumps({'checks': [row]}))
        text = win.diagnostic_text.toPlainText()
        assert 'Claude Cowork plugin: Already imported. Nothing to do.' in text and ': Done' not in text
        row['detail'] = 'Cowork plugin unchanged. The plugin did not change in this update, so there is nothing to re-import.'
        win.display_diagnostics(json.dumps({'checks': [row]}))
        assert 'Claude Cowork plugin: Nothing to do.' in win.diagnostic_text.toPlainText()
        row.update(status='to_do', detail='Import the Cowork plugin. In Claude, open Cowork...')
        win.display_diagnostics(json.dumps({'checks': [row]}))
        assert 'Claude Cowork plugin: To do' in win.diagnostic_text.toPlainText()
    finally:
        close(win, app)


def test_add_a_project_folder_says_added_or_already_listed(loc, app, monkeypatch):
    folder = loc.home / 'Tide Notes'; folder.mkdir()
    monkeypatch.setattr(gui.QFileDialog, 'getExistingDirectory', lambda *a, **k: str(folder))
    win = window(loc, app)
    try:
        win.add_project()
        assert win.missing_project_button.text() == 'Added ✓'
        win.project_job.wait(5000); app.processEvents()
        assert win.discovery_note.text().startswith('Added Tide Notes to the list, ticked.')
        rows = [win.projects_table.topLevelItem(i) for i in range(win.projects_table.topLevelItemCount())]
        assert [r.checkState(0) for r in rows if r.data(0, Qt.UserRole).path == str(folder)] == [Qt.Checked]
        win.add_project()
        assert win.missing_project_button.text() == 'Already in the list, ticked ✓'
        win.refresh_list(); win.project_job.wait(5000); app.processEvents()
        assert win.refresh_button.text() == 'Refreshed ✓' and win.refresh_button.isEnabled()
    finally:
        close(win, app)


def test_forget_missing_projects_says_what_it_did(loc, app, monkeypatch):
    gone = loc.home / 'Old' / 'Gone'
    write_json(loc.state_file, {'format': 2, 'projects': {str(gone): {'hosts': ['codex'], 'name': 'Gone'}}})
    win = window(loc, app, hosts=[Host('codex', 'Codex', True)])
    try:
        monkeypatch.setattr(win, 'confirm_forget', lambda missing: True)
        win.forget_missing_projects(); win.project_job.wait(5000); app.processEvents()
        assert win.discovery_note.text().startswith('Forgot 1 project whose folder is gone. No memory was touched.')
    finally:
        close(win, app)


def test_open_app_and_find_an_app_say_what_they_did(loc, app, monkeypatch):
    codex = loc.home / 'Applications' / 'Codex.app'; codex.mkdir(parents=True)
    win = window(loc, app, hosts=[Host('codex', 'Codex', True, str(codex)), Host('cowork', 'Claude Cowork', False)])
    started = []
    try:
        monkeypatch.setattr(gui.subprocess, 'Popen', lambda args, **kwargs: started.append(args))
        loc.system = 'Darwin'
        win.open_host_by_key('codex', win.open_buttons['codex'])
        assert started == [['open', str(codex)]] and win.open_buttons['codex'].text() == 'Opened Codex ✓'
        claude = loc.home / 'Applications' / 'Claude.app'; claude.mkdir()
        monkeypatch.setattr(gui.QFileDialog, 'getExistingDirectory', lambda *a, **k: str(claude))
        pick = QPushButton('Claude Cowork')
        win.locate_from(win.hosts[1], win.checkboxes, pick)
        assert pick.text() == '✓ Claude Cowork: chosen and ticked' and win.checkboxes['cowork'].isChecked()
        monkeypatch.setattr(gui.QFileDialog, 'getExistingDirectory', lambda *a, **k: '')
        other = QPushButton('Claude Cowork')
        win.locate_from(win.hosts[1], win.checkboxes, other)
        assert other.text() == 'Claude Cowork', 'nothing chosen, nothing said'
    finally:
        monkeypatch.undo()
        close(win, app)


def test_an_app_opened_from_setup_does_not_get_setups_own_settings(loc, app, monkeypatch):
    """8.3.1: Claude, opened from Setup, had Setup's window toolkit settings, and so had every program a chat started there."""
    from pmsetup import helper_guard
    codex = loc.home / 'Applications' / 'Codex.app'; codex.mkdir(parents=True)
    ours = ('QT_PLUGIN_PATH', 'QML2_IMPORT_PATH', 'PYSIDE6_OPTION_PYTHON_ENUM', '_PYI_ARCHIVE_FILE', helper_guard.ENV_BY, helper_guard.ENV_FROM)
    win = window(loc, app, hosts=[Host('codex', 'Codex', True, str(codex))])
    given = []
    try:
        for name in ours: monkeypatch.setenv(name, '/in/Setup')
        monkeypatch.setenv('SOMETHING_THE_PERSON_SET', 'kept')
        monkeypatch.setattr(gui.subprocess, 'Popen', lambda args, env=None, **kwargs: given.append(env))
        loc.system = 'Darwin'
        win.open_host_by_key('codex')
        assert len(given) == 1 and given[0] is not None, 'an environment of its own'
        assert given[0]['SOMETHING_THE_PERSON_SET'] == 'kept' and given[0].get('PATH') == os.environ.get('PATH')
        assert [name for name in ours if name in given[0]] == [], 'Setup keeps its own settings to itself'
        assert all(os.environ[name] == '/in/Setup' for name in ours), 'and still has them'
    finally:
        monkeypatch.undo()
        close(win, app)


def test_update_them_with_nothing_left_says_so(loc, app, monkeypatch):
    import pmsetup.app_links as app_links
    monkeypatch.setattr(app_links, 'old_places', lambda loc, state: [])
    win = window(loc, app)
    try:
        win.update_old_places()
        assert win.places_button.text() == 'Nothing left to update'
    finally:
        close(win, app)


@pytest.mark.parametrize('module,name,box,host', [
    ('pmsetup.cowork_trust_dialog', 'CoworkTrustDialog', 'cowork_grant', 'cowork'),
    ('pmsetup.claude_trust_dialog', 'ClaudeCodeSavingDialog', 'claude_code_grant', 'claude-code'),
    ('pmsetup.openclaw_trust_dialog', 'OpenClawSavingDialog', 'openclaw_grant', 'openclaw'),
    ('pmsetup.project_access_dialog', 'PrivateProjectsDialog', 'project_private', 'codex')])
def test_a_save_that_changes_nothing_says_so_instead_of_saved(loc, app, module, name, box, host):
    project = loc.home / 'Tide'; project.mkdir()
    write_json(loc.state_file, {'format': 2, 'projects': {str(project): {'hosts': [host], 'blocks': {}}}})
    dialog = getattr(importlib.import_module(module), name)(loc)
    try:
        switch = dialog.findChildren(QCheckBox, box)[0]
        dialog.save()
        assert dialog.status.text() == 'Nothing changed.' and not dialog.save_button.isEnabled()
        assert dialog.save_button.objectName() != 'done' and '✓' not in dialog.save_button.text()
        switch.setChecked(not switch.isChecked())
        assert dialog.save_button.isEnabled() and dialog.status.text() == '', 'a change can be saved again'
        dialog.save()
        assert dialog.save_button.objectName() == 'done' and dialog.save_button.text() == '✓ Saved'
        assert dialog.status.text().startswith('Saved')
    finally:
        dialog.close(); app.processEvents()


def test_ticking_a_project_to_search_enables_save(loc, app):
    from pmsetup.project_access_dialog import SearchProjectsDialog
    shop = loc.home / 'shop'; shop.mkdir()
    write_json(loc.state_file, {'format': 2, 'projects': {str(shop): {'hosts': ['codex'], 'blocks': {}}}})
    dialog = SearchProjectsDialog(loc, ['cursor', 'other'])
    try:
        assert not dialog.save_button.isEnabled()
        dialog.boxes[str(shop)].setChecked(True)
        assert dialog.save_button.isEnabled(), 'ticking a project enables Save (it stayed greyed out before)'
        dialog.save()
        assert dialog.save_button.objectName() == 'done' and dialog.status.text().startswith('Saved.')
    finally:
        dialog.close(); app.processEvents()


def test_the_setup_log_window_says_where_it_saved(loc, app):
    from pmsetup.setup_log_dialog import SetupLogDialog
    target = loc.home / 'Desktop' / 'Project Memory Setup log.txt'; target.parent.mkdir()
    dialog = SetupLogDialog(loc, text='Project Memory Setup log\n', save_dialog=lambda *a: (str(target), ''))
    try:
        assert dialog.saved_line.isHidden()
        dialog.save()
        assert dialog.save_button.text() == '✓ Saved' and not dialog.saved_line.isHidden()
        assert dialog.saved_line.text() == 'Saved to ' + str(Path('Desktop') / target.name)
    finally:
        dialog.close(); app.processEvents()


def test_a_stopped_measurement_says_so_in_its_own_words(loc, app):
    from pmsetup.model_dialog import SearchModelDialog
    computer = {'system': 'Darwin', 'memory_gb': 16, 'chip': 'Apple M2'}
    dialog = SearchModelDialog(loc, 'qwen3-embedding:0.6b', computer=computer, measured={},
                               installed=lambda endpoint: set())
    try:
        dialog.measure_failed('CANCELLED', 'You stopped Setup.', 'Run Setup again when you are ready.')
        assert dialog.status.text() == 'Measuring stopped. Nothing was switched.'
    finally:
        dialog.close(); app.processEvents()


def test_no_em_dash_in_what_these_windows_say():
    # The windows' own modules (gui.py is shared and checked by the release's own copy rules).
    for name in ('system', 'family_dialog', 'claude_trust_dialog', 'cowork_trust_dialog', 'openclaw_trust_dialog',
                 'project_access_dialog', 'setup_log_dialog', 'hook_dialog', 'model_dialog', 'rollback_dialog',
                 'statusline_dialog'):
        text = (ROOT / 'pmsetup' / f'{name}.py').read_text(encoding='utf-8')
        assert '—' not in text, name
