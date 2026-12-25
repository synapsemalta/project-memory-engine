# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.0 Windows build 2 (W26): Setup and its installer never close another program.

On one Windows PC, opening Setup 6.6.6 made another running pythonw app quit. The
cause was not pinned down, so the rule is enforced from both ends: the installer cannot close
programs (it asks the person to close Setup instead), and opening Setup's window leaves an
unrelated pythonw program running.
"""
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_installer_never_closes_programs_and_asks_about_setup_instead():
    script = (ROOT / 'tools/windows-installer.iss').read_text(encoding='utf-8')
    settings = {line.split('=', 1)[0].strip(): line.split('=', 1)[1].strip()
                for line in script.splitlines() if '=' in line and not line.lstrip().startswith((';', '#'))}
    assert settings['CloseApplications'] == 'no'
    assert settings['RestartApplications'] == 'no'
    import main
    assert settings['AppMutex'] == main.INSTALLER_MUTEX


def test_the_mutex_is_windows_only():
    import main
    if os.name != 'nt':
        assert main.hold_installer_mutex() is None


@pytest.mark.skipif(os.name != 'nt', reason='Windows: the program that quit was a pythonw app')
def test_opening_setup_leaves_an_unrelated_pythonw_program_running(tmp_path):
    pythonw = Path(sys.executable).with_name('pythonw.exe')
    if not pythonw.is_file():
        pythonw = Path(sys.base_prefix) / 'pythonw.exe'
    assert pythonw.is_file(), 'pythonw.exe is part of every Windows Python'
    bystander = subprocess.Popen([str(pythonw), '-c', 'import time; time.sleep(600)'],
                                 creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        time.sleep(1)
        assert bystander.poll() is None
        import main
        assert main.hold_installer_mutex()
        from PySide6.QtWidgets import QApplication
        from pmsetup.gui import SetupWindow
        from pmsetup.system import Host, Locations
        app = QApplication.instance() or QApplication([])
        home = tmp_path.resolve()
        fixture = Locations('Windows', home, home / 'setup', ROOT)
        window = SetupWindow(fixture, hosts=[Host('codex', 'Codex', True), Host('claude-code', 'Claude Code', True),
                                             Host('cowork', 'Claude Cowork', True)], auto_hook_check=False)
        window.project_job.wait(5000); app.processEvents()
        window.review(); app.processEvents()
        time.sleep(2); app.processEvents()
        window.close(); app.processEvents()
        assert bystander.poll() is None, 'Setup must never end another program'
    finally:
        bystander.kill(); bystander.wait(10)
