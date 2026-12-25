# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import shutil
import sys

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pmsetup.gui import SetupWindow
from pmsetup.projects import inspect_project
from pmsetup.system import Host, Locations, SetupError, plain


def test_frozen_mac_setup_click_reads_resources_with_all_tools_selected(loc, monkeypatch):
    contents = loc.home / 'Project Memory Setup.app/Contents'
    resources = contents / 'Resources'
    frameworks = contents / 'Frameworks'
    resources.mkdir(parents=True); frameworks.mkdir()
    for name in ('assets', 'cowork-server', 'cowork-bridge'):
        shutil.copytree(loc.bundle / name, resources / name)
        (frameworks / name).symlink_to('../Resources/' + name, target_is_directory=True)
    executable = contents / 'MacOS/Project Memory Setup'
    executable.parent.mkdir(); executable.touch()
    monkeypatch.setattr('pmsetup.system.platform.system', lambda: 'Darwin')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: loc.home))
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(frameworks), raising=False)
    monkeypatch.setattr(sys, 'executable', str(executable))
    actual = Locations.current(data=loc.data)
    assert actual.bundle == resources
    # The fix must not weaken linked-location checks for projects or installed code.
    with pytest.raises(SetupError, match='uses a link'):
        plain(frameworks / 'cowork-server')
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(actual, hosts=[Host(key, key, True) for key in
        ('codex', 'claude-code', 'cowork')], auto_hook_check=False)
    window.project_job.wait(3000); app.processEvents()
    project = loc.home / 'selected'; project.mkdir()
    window.projects_discovered(([inspect_project(project)], []))
    window.projects_table.topLevelItem(0).setCheckState(0, Qt.Checked)
    calls = []
    monkeypatch.setattr(window, 'start_install', lambda: calls.append(list(window.selected_projects)))
    window.show(); app.processEvents()
    QTest.mouseClick(window.next_button, Qt.LeftButton); app.processEvents()
    assert len(calls) == 1 and [p.path for p in calls[0]] == [str(project)]
    assert window.selected == ['codex', 'claude-code', 'cowork']
    assert window.pages.currentIndex() == 1 and not actual.state_file.exists()
    window.close(); app.processEvents()


def test_frozen_windows_keeps_pyinstaller_bundle_root(loc, monkeypatch):
    monkeypatch.setattr('pmsetup.system.platform.system', lambda: 'Windows')
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(loc.bundle), raising=False)
    assert Locations.current(data=loc.data).bundle == loc.bundle


def test_source_mac_keeps_source_bundle_root(loc, monkeypatch):
    monkeypatch.setattr('pmsetup.system.platform.system', lambda: 'Darwin')
    monkeypatch.delattr(sys, 'frozen', raising=False)
    monkeypatch.delattr(sys, '_MEIPASS', raising=False)
    assert Locations.current(data=loc.data).bundle == loc.bundle
