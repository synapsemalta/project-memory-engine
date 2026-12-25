# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.4: the Uninstall tab has its own page, built like the approved mockup.

It used to borrow the Choose page and hide most of it, which left big gaps. Now: the title, the
go-back card (only when an earlier version is kept), and the Disconnect apps card, close together
under the title with the space left at the bottom. What it does is unchanged: only connected apps
can be ticked, Find an app works, Review removal starts the same removal, the Setup page is as before.
"""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from pmsetup.engine import Engine
from pmsetup.gui import PAGE_CHOOSE, PAGE_REVIEW, PAGE_UNINSTALL, SetupWindow
from pmsetup.system import Host, read_json, write_json
import test_rollback_672 as rollback_fixtures

NAMES = {'codex': 'Codex', 'claude-code': 'Claude Code', 'cowork': 'Claude Cowork'}


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def connected(loc, *hosts, previous=False):
    rollback_fixtures.installed(loc)
    if previous:
        rollback_fixtures.release(loc, rollback_fixtures.VERSION); rollback_fixtures.release(loc, rollback_fixtures.PREV)
        rollback_fixtures.project(loc, 'Alpha', hosts=('codex',))
    state = read_json(loc.state_file)
    state['integrations'] = {host: {'status': 'installed'} for host in hosts}
    write_json(loc.state_file, state)


def window(loc, app):
    win = SetupWindow(loc, hosts=[Host(key, name, True) for key, name in NAMES.items()], auto_hook_check=False)
    win.project_job.wait(5000); app.processEvents()
    win.resize(1080, 820); win.show(); app.processEvents()
    return win


def test_the_uninstall_tab_has_its_own_compact_page(loc, app):
    connected(loc, 'codex', 'cowork', previous=True)
    win = window(loc, app)
    win.choose_mode('uninstall'); app.processEvents()
    page = win.uninstall_page
    assert win.pages.currentIndex() == PAGE_UNINSTALL and win.pages.currentWidget() is page
    assert page.title_label.text() == 'Go back or uninstall'
    assert page.subtitle_label.text() == 'Either way, nothing you saved is deleted.'
    assert win.steps.text() == '●  Choose      ─────      ○  Remove'
    # Go back first, then Disconnect apps: close together under the title, nothing stretched.
    assert win.rollback_card.isVisible() and win.remove_card.isVisible()
    subtitle_bottom = page.subtitle_label.geometry().bottom()
    assert 0 < win.rollback_card.y() - subtitle_bottom <= 40
    assert 0 < win.remove_card.y() - win.rollback_card.geometry().bottom() <= 20
    for frame in (win.rollback_card, win.remove_card):
        assert frame.height() == frame.heightForWidth(frame.width()), 'cards keep their own height'
    assert page.height() - win.remove_card.geometry().bottom() > 200, 'the free space is at the bottom'
    assert win.rollback_title.text() == f'Go back to Project Memory {rollback_fixtures.PREV}'
    assert win.rollback_button.text() == f'Go back to {rollback_fixtures.PREV}…' and win.rollback_button.isEnabled()
    # Disconnect apps: the text, the boxes in a row with Find an app on the right, then the note and the button.
    texts = [w.text() for w in win.remove_card.findChildren(type(win.removal_note))]
    assert 'Disconnect apps' in texts
    assert 'The ticked apps stop using Project Memory. You can connect them again any time with Setup.' in texts
    assert win.removal_note.text() == ('Stays on this computer: every project’s memory, its search data and backups, '
                                       'and the search model.')
    assert win.removal_note.objectName() == 'muted' and win.remove_button.objectName() == 'primary'
    assert win.remove_button.text() == 'Review removal' and win.remove_locate_button.text() == 'Find an app…'
    boxes = [win.remove_checkboxes[key] for key in NAMES]
    assert [box.text() for box in boxes] == list(NAMES.values())
    assert len({box.y() for box in boxes}) == 1 and win.remove_locate_button.x() > boxes[-1].x()
    assert win.removal_note.y() > boxes[0].y() and win.remove_button.x() > win.removal_note.x()
    win.close(); app.processEvents()


def test_only_connected_apps_can_be_ticked_and_the_setup_page_is_unchanged(loc, app):
    connected(loc, 'codex')
    win = window(loc, app)
    before = {key: (box.isEnabled(), box.isChecked()) for key, box in win.checkboxes.items()}
    win.choose_mode('uninstall'); app.processEvents()
    assert win.rollback_card.isHidden(), 'no earlier version is kept here'
    assert {k: (b.isEnabled(), b.isChecked()) for k, b in win.remove_checkboxes.items()} == {
        'codex': (True, True), 'claude-code': (False, False), 'cowork': (False, False)}
    win.choose_mode('install'); app.processEvents()
    assert win.pages.currentIndex() == PAGE_CHOOSE
    assert win.choose_page.title_label.text() == 'Choose apps and projects'
    assert {key: (box.isEnabled(), box.isChecked()) for key, box in win.checkboxes.items()} == before
    for widget in (win.projects_table, win.options_card, win.missing_project_button, win.project_count):
        assert widget.isVisible(), 'the Setup page hides nothing any more'
    assert win.next_button.text().startswith(('Install / update', 'Connect apps only'))
    win.close(); app.processEvents()


def test_find_an_app_ticks_it_on_the_uninstall_page(loc, app, monkeypatch):
    connected(loc, 'codex')
    win = window(loc, app)
    win.choose_mode('uninstall'); app.processEvents()
    seen = []

    def run(dialog):
        seen.append(dialog)
        found = [b for b in dialog.findChildren(type(win.remove_button)) if b.text() == 'Claude Code']
        found[0].click()
        return 0
    monkeypatch.setattr(QDialog, 'exec', run)
    monkeypatch.setattr('pmsetup.gui.QFileDialog.getExistingDirectory', lambda *a, **k: '/Applications/Claude.app')
    monkeypatch.setattr('pmsetup.gui.QFileDialog.getOpenFileName', lambda *a, **k: ('/usr/local/bin/claude', ''))
    QTest.mouseClick(win.remove_locate_button, Qt.MouseButton.LeftButton); app.processEvents()
    assert seen and win.remove_checkboxes['claude-code'].isEnabled() and win.remove_checkboxes['claude-code'].isChecked()
    win.close(); app.processEvents()


def test_review_removal_starts_the_same_removal_as_before(loc, app, monkeypatch):
    connected(loc, 'codex', 'claude-code')
    calls = []

    def uninstall(self, selected):
        calls.append(list(selected))
        return {'uninstall_preserved': ['Kept a changed project connection.']}
    monkeypatch.setattr(Engine, 'uninstall', uninstall)
    win = window(loc, app)
    win.choose_mode('uninstall'); app.processEvents()
    win.remove_checkboxes['claude-code'].setChecked(False)
    QTest.mouseClick(win.remove_button, Qt.MouseButton.LeftButton); app.processEvents()
    assert win.pages.currentIndex() == PAGE_REVIEW and win.selected == ['codex']
    assert win.summary.text().startswith('Remove Project Memory’s integration from: Codex.')
    assert win.install_button.text() == 'Remove integrations'
    QTest.mouseClick(win.review_back, Qt.MouseButton.LeftButton); app.processEvents()
    assert win.pages.currentIndex() == PAGE_UNINSTALL, 'Back returns to the Uninstall page'
    QTest.mouseClick(win.remove_button, Qt.MouseButton.LeftButton); app.processEvents()
    QTest.mouseClick(win.install_button, Qt.MouseButton.LeftButton)
    win.job.wait(10000); app.processEvents(); app.processEvents()
    assert calls == [['codex']]
    assert win.stage_name.text() == 'Integrations removed'
    assert 'Kept a changed project connection.' in win.activity.toPlainText()
    win.close(); app.processEvents()


def test_nothing_ticked_says_so_and_stays_on_the_page(loc, app, monkeypatch):
    connected(loc)
    win = window(loc, app)
    win.choose_mode('uninstall'); app.processEvents()
    told = []
    monkeypatch.setattr('pmsetup.gui.QMessageBox.information', lambda *a: told.append(a[1:]))
    QTest.mouseClick(win.remove_button, Qt.MouseButton.LeftButton); app.processEvents()
    assert told and told[0][0] == 'Select an app' and win.pages.currentIndex() == PAGE_UNINSTALL
    win.close(); app.processEvents()


def test_go_back_opens_the_same_window_as_before(loc, app, monkeypatch):
    connected(loc, 'codex', previous=True)
    opened = []
    monkeypatch.setattr('pmsetup.rollback_dialog.RollbackDialog.exec',
                        lambda self: opened.append((self.windowTitle(), self.review.get('to'))) or 0)
    win = window(loc, app)
    win.choose_mode('uninstall'); app.processEvents()
    QTest.mouseClick(win.rollback_button, Qt.MouseButton.LeftButton); app.processEvents()
    assert opened == [(f'Go back to Project Memory {rollback_fixtures.PREV}', rollback_fixtures.PREV)]
    assert win.rollback_card.isVisible()
    win.close(); app.processEvents()
