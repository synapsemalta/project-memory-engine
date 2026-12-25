# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the Help menu is placed before it is shown, never moved after it has appeared.

Once, the Help menu opened cut short (only "User guide", sitting on its bottom edge); the
next open was fine. 6.7.4 to 7.5.0 moved the menu in showEvent, after it was on screen, so one frame could show it in
Qt's own place. The offscreen test platform cannot show that frame, so this checks the order instead: the menu is
already where it belongs at the moment it becomes visible.
"""
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pmsetup.gui import SetupWindow
from pmsetup.system import Host


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(loc, app):
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    window.project_job.wait(5000); window.resize(1080, 820); window.show(); app.processEvents()
    yield window
    window.close(); app.processEvents()


def test_the_menu_is_in_place_when_it_becomes_visible(win, app, monkeypatch):
    menu = win.help_menu
    seen = []
    original = type(menu).showEvent

    def spy(self, event):
        # The first moment the menu is on screen: record where it is before anything else runs.
        seen.append(QPoint(self.pos()))
        original(self, event)

    monkeypatch.setattr(type(menu), 'showEvent', spy)
    win.help_button.showMenu()
    for _ in range(5):
        app.processEvents()
    QTest.qWait(50)
    try:
        assert seen, 'the menu was not shown'
        corner = win.help_button.mapToGlobal(QPoint(win.help_button.width(), win.help_button.height()))
        assert seen[0].x() + menu.width() == corner.x(), 'already lined up on the right when it appeared'
        assert 0 <= seen[0].y() - corner.y() <= 8, 'already under the button when it appeared'
        assert menu.pos() == seen[0], 'nothing moved it after it appeared'
    finally:
        menu.close(); app.processEvents()


def test_it_opens_in_the_same_place_every_time(win, app):
    # Measured against the Help button each time (the test window itself may settle between opens).
    offsets = []
    for _ in range(3):
        win.help_button.showMenu()
        for _ in range(5):
            app.processEvents()
        menu = win.help_menu
        corner = win.help_button.mapToGlobal(QPoint(win.help_button.width(), win.help_button.height()))
        offsets.append((corner.x() - (menu.x() + menu.width()), menu.y() - corner.y(), menu.width()))
        menu.close(); app.processEvents()
    assert offsets[0] == offsets[1] == offsets[2], offsets
    assert offsets[0][0] == 0 and 0 <= offsets[0][1] <= 8


def test_the_first_open_shows_the_whole_menu(win, app):
    win.help_button.showMenu()
    for _ in range(5):
        app.processEvents()
    menu = win.help_menu
    try:
        assert menu.isVisible()
        assert menu.height() >= menu.sizeHint().height(), 'never cut short'
        assert all(menu.actionGeometry(a).bottom() < menu.height() for a in menu.actions()), 'every entry fits'
    finally:
        menu.close(); app.processEvents()
