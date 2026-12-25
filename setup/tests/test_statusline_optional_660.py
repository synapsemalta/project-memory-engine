# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.0: the shell choice appears only for an existing command, and the status-line step can be skipped."""
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pmsetup.statusline_dialog import StatuslineReviewDialog
from pmsetup.gui import SetupWindow, OPEN_STATES
from pmsetup.system import Host, write_json
from test_statusline_dialog_650 import fake_service, wait


def shell_shown(dialog):
    return [widget.isVisible() for widget in dialog.shell_widgets]


def test_no_existing_command_hides_the_shell_choice(loc):
    app = QApplication.instance() or QApplication([]); service = fake_service()
    dialog = StatuslineReviewDialog(loc, service_factory=service); dialog.show()
    wait(app, lambda: service.inspected and not dialog.busy)
    assert not any(shell_shown(dialog))  # 6.7.2: Check again belongs to the shell choice too
    assert dialog.apply_button.isEnabled() and service.last_shell is None
    dialog.close(); app.processEvents(); assert service.applied == 0


def test_existing_command_shows_the_shell_choice(loc):
    app = QApplication.instance() or QApplication([]); service = fake_service(needs_shell=True)
    dialog = StatuslineReviewDialog(loc, service_factory=service); dialog.show()
    wait(app, lambda: service.inspected and not dialog.busy)
    assert all(shell_shown(dialog)) and len(shell_shown(dialog)) == 5
    assert not dialog.apply_button.isEnabled()
    dialog.close(); app.processEvents(); assert service.applied == 0


def test_skip_closes_the_status_line_step_without_a_change(loc):
    from pmsetup.projects import inspect_project
    app = QApplication.instance() or QApplication([])
    project = loc.home / 'ready'; project.mkdir()
    state = {'format': 2, 'product_version': '6.4.2',
             'integrations': {'claude-code': {'status': 'installed', 'status_line': {'status': 'awaiting_settings_review'}}},
             'project_results': [{'name': 'ready', 'project': str(project), 'state': 'installed'}]}
    window = SetupWindow(loc, hosts=[Host('claude-code', 'Claude Code', True)], auto_hook_check=False)
    window.project_job.wait(3000); app.processEvents()
    window.selected_projects = [inspect_project(project)]; window.selected = ['claude-code']
    write_json(loc.state_file, state); window.installed(state); window.show(); app.processEvents()

    def left():
        return sum(step.state in OPEN_STATES for step in window.finish_steps if not step.isHidden())

    before = left(); settings = loc.state_file.read_bytes()
    assert window.step_statusline.state == 'todo' and window.statusline_skip_button.isVisible()
    QTest.mouseClick(window.statusline_skip_button, Qt.LeftButton); app.processEvents()
    assert window.step_statusline.state == 'info' and window.step_statusline.isVisible()
    assert 'Skipped' in window.statusline_summary.text() and not window.statusline_skip_button.isVisible()
    assert window.statusline_button.isVisible()            # the review stays available
    assert left() == before - 1 and loc.state_file.read_bytes() == settings
    window.mark_chats_done(); app.processEvents()
    if left() == 0:
        assert 'All done' in window.finish_text.text()
    window.close(); app.processEvents()
