# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.4: the header's Help is a small menu: User guide, Terms of Use, Third-party notices.

Each opens a plain read-only window showing the document (Markdown, rendered). The two new
documents travel with the app the way the user guide does (tools/build.py). The notices name what
Setup includes, installs or downloads, with the LGPL statement Qt for Python needs.
"""
import importlib.util
import re
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QTextBrowser

from pmsetup import RUNTIME_REQUIREMENTS
from pmsetup.gui import SetupWindow
from pmsetup.system import Host

ROOT = Path(__file__).resolve().parents[1]
NOTICES = ROOT / 'docs/THIRD-PARTY-NOTICES.md'


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(loc, app):
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    window.project_job.wait(5000); window.resize(1080, 820); window.show(); app.processEvents()
    yield window
    window.close(); app.processEvents()


def test_help_is_a_menu_with_three_entries(win):
    assert isinstance(win.help_button.menu(), QMenu) and win.help_button.objectName() == 'nav'
    assert win.help_button.accessibleName() == 'Help'
    assert [a.text() for a in win.help_button.menu().actions()] == ['User guide', 'Terms of Use', 'Third-party notices']


def test_the_menu_opens_under_the_button_lined_up_on_the_right(win, app):
    win.help_button.showMenu()
    for _ in range(5):
        app.processEvents()
    QTest.qWait(50)
    menu = win.help_menu
    try:
        assert menu.isVisible()
        corner = win.help_button.mapToGlobal(QPoint(win.help_button.width(), win.help_button.height()))
        assert menu.geometry().right() + 1 == corner.x()
        assert 0 <= menu.y() - corner.y() <= 8
        assert menu.geometry().left() >= win.mapToGlobal(QPoint(0, 0)).x(), 'it stays over the window'
    finally:
        menu.close(); app.processEvents()


@pytest.mark.parametrize('key,title,first', [
    ('guide', 'Project Memory setup guide', 'Project Memory Setup'),
    ('terms', 'Terms of Use', 'Project Memory Terms of Use'),
    ('notices', 'Third-party notices', 'Third-party notices'),
])
def test_each_entry_opens_its_document(win, app, monkeypatch, key, title, first):
    shown = []
    monkeypatch.setattr(QDialog, 'exec', lambda dialog: shown.append(dialog) or 0)
    win.help_actions[key].trigger(); app.processEvents()
    assert len(shown) == 1
    dialog = shown[0]
    view = dialog.findChild(QTextBrowser)
    assert dialog.windowTitle() == title and view.isReadOnly() and view.objectName() == 'document'
    text = view.toPlainText()
    assert text.startswith(first) and '# ' not in text.splitlines()[0], 'Markdown is rendered, not shown raw'
    assert view.openExternalLinks()
    dialog.close()


def test_a_missing_document_is_said_not_silent(win, monkeypatch, tmp_path):
    told = []
    monkeypatch.setattr('pmsetup.gui.QMessageBox.information', lambda *args: told.append(args[1:]))
    monkeypatch.setattr(win.loc, 'bundle', tmp_path)
    win.help_actions['terms'].trigger()
    assert told and told[0][0] == 'Terms of Use' and 'does not include this document' in told[0][1]


def test_the_documents_travel_with_the_app_like_the_guide():
    spec = importlib.util.spec_from_file_location('pm674_build_data_test', ROOT / 'tools/build.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    mappings = dict(module.bundled_data_files())
    for name in ('USER-GUIDE.md', 'TERMS-OF-USE.md', 'THIRD-PARTY-NOTICES.md'):
        assert (ROOT / 'docs' / name).is_file()
        assert mappings[ROOT / 'docs' / name] == 'docs'


def test_the_notices_name_what_setup_ships_installs_or_downloads():
    text = NOTICES.read_text(encoding='utf-8')
    own = text[:text.index('## Licence texts')]
    pins = dict(line.split('==') for line in (ROOT / 'requirements.txt').read_text().split() if '==' in line)
    # Qt for Python and Qt, with what the LGPL v3 asks for.
    assert f'- Version: {pins["PySide6"]}' in own and 'GNU Lesser General Public License, version 3' in own
    assert 'without changes' in own and 'dynamic linking' in own and 'You may replace them' in own
    assert 'https://code.qt.io/cgit/pyside/pyside-setup.git/' in own and 'https://download.qt.io/' in own
    # Python, Ollama, the Qwen3 Embedding models, the MCP Python SDK, psutil.
    assert 'Python Software Foundation License, version 2' in own
    release = (ROOT / 'release.json').read_text()
    python = re.search(r'cpython-(\d+\.\d+\.\d+)\+', release)[1]
    assert f'- Version: {python} (the private copy)' in own
    ollama = re.search(r'ollama/releases/download/v(\d+\.\d+\.\d+)/', release)[1]
    assert '### Ollama' in own and f'- Version: {ollama}' in own and '- Licence: MIT' in own
    assert '### Qwen3 Embedding models' in own and '- Licence: Apache License 2.0' in own
    for requirement in RUNTIME_REQUIREMENTS:
        name, version = requirement.split('==')
        assert re.search(rf'\*\*[^*]*\b{re.escape(name)}\b[^*]*\*\*, version {re.escape(version)}\.', own), requirement
    assert '**MCP Python SDK (mcp)**, version' in own
    # Every package in the private copy has a licence, a copyright holder and a link.
    for line in own.splitlines():
        if line.startswith('- **'):
            assert re.search(r'Licence: .+?\. Copyright: .+\. https://\S+$', line), line
    # The licence texts the LGPL asks to accompany Qt, and Python's.
    assert 'GNU LESSER GENERAL PUBLIC LICENSE\n                       Version 3, 29 June 2007' in text
    assert 'GNU GENERAL PUBLIC LICENSE\n                       Version 3, 29 June 2007' in text
    assert 'PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2' in text
    # Plain words: no dashes of our own.
    assert '—' not in own and '–' not in own


def test_the_terms_point_to_the_notices_where_they_are():
    terms = (ROOT / 'docs/TERMS-OF-USE.md').read_text(encoding='utf-8')
    assert 'in Help, under Third-party notices' in terms
