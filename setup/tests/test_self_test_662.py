# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The frozen build's self-test must agree with the window it probes (6.6.2).

BUILD-SETUP-APP.command runs `Project Memory Setup --self-test` on the frozen app and
stops the build when it fails. The self-test in main.py checks the project table's
column count and the number of What's left steps. 6.6.2 added a "Claude Code saving"
column and step but left the self-test at the 6.6.1 numbers, so the first Mac build
of 6.6.2 failed its self-test (ui_modules_ready false) although the window was fine.
This test builds the window exactly as the self-test does and holds the numbers in
main.py to it, so the next change to the window cannot reach a Mac build unnoticed.
"""
import re
from pathlib import Path

from PySide6.QtWidgets import QApplication
from pmsetup.gui import SetupWindow
from pmsetup.system import Host, Locations

MAIN = Path(__file__).resolve().parents[1] / 'main.py'


def expected():
    text = MAIN.read_text(encoding='utf-8')
    columns = re.search(r'projects_table\.columnCount\(\) == (\d+)', text)
    steps = re.search(r'len\(window\.finish_steps\) == (\d+)', text)
    assert columns and steps, 'main.py self-test no longer checks the table columns and What\'s left steps'
    return int(columns.group(1)), int(steps.group(1))


def test_self_test_numbers_match_the_window_it_probes(loc):
    app = QApplication.instance() or QApplication([])
    home = loc.home
    fixture = Locations(loc.system, home, home / 'setup', loc.bundle)
    window = SetupWindow(fixture, hosts=[Host('codex', 'Codex', True), Host('claude-code', 'Claude Code', True),
                                         Host('cowork', 'Claude Cowork', True)], auto_hook_check=False)
    window.project_job.wait(3000); app.processEvents()
    columns, steps = expected()
    assert window.projects_table.columnCount() == columns, (window.projects_table.columnCount(), columns)
    assert len(window.finish_steps) == steps, (len(window.finish_steps), steps)
    headers = [window.projects_table.headerItem().text(i) for i in range(window.projects_table.columnCount())]
    assert 'Claude Code saving' in headers
    assert window.step_claude_saving in window.finish_steps
    # The rest of the self-test: all three apps selected, stop at the install boundary.
    window.review()
    starts = []
    window.start_install = lambda: starts.append(list(window.selected))
    window.next_button.click()
    assert starts == [['codex', 'claude-code', 'cowork']]
    assert not fixture.state_file.exists(), 'The self-test path must never install anything'
    window.close(); app.processEvents()
