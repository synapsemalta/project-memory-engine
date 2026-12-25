# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: Setup's window opens wide enough for the Choose page on the screen in use, keeps the size the person picks
(in Setup's data folder, never in a project), and its button row wraps onto a second line instead of pushing the whole
page sideways (the table, the buttons and Connect apps only ran off the right edge at 1080 wide).

Offscreen Qt with a stand-in screen of a chosen size; disposable folders only. Sizes are worked out from the widgets'
own size hints, so other fonts (Windows) give the same answers.
"""
import json

import pytest
from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget

from pmsetup.gui import FlowRow, SetupWindow
from pmsetup.projects import inspect_project
from pmsetup.system import Host, WINDOW_SIZE_FILE, keep_window_size, read_window_size, window_size


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


class Screen:
    """A screen with `width` x `height` free (the part not taken by the menu bar, the Dock or the taskbar)."""

    def __init__(self, width, height):
        self.free = QRect(0, 0, width, height)

    def availableGeometry(self):
        return QRect(self.free)


def on_screen(monkeypatch, width, height):
    monkeypatch.setattr(SetupWindow, 'screen', lambda self: Screen(width, height))


def window(loc, app):
    win = SetupWindow(loc, hosts=[Host('codex', 'Codex', True), Host('cowork', 'Claude Cowork', True)],
                      auto_hook_check=False)
    win.project_job.wait(5000); app.processEvents()
    return win


def settle(app, rounds=8):
    for _ in range(rounds):
        app.processEvents()


def test_the_size_helpers_never_open_larger_than_the_screen(tmp_path):
    assert window_size((1600, 1000), (1220, 880), (890, 640)) == ((1220, 880), (890, 640))
    assert window_size((1024, 700), (1220, 880), (890, 640)) == ((984, 660), (890, 640))
    # A small screen: the minimum gives way too, so the window is never larger than the screen.
    assert window_size((800, 600), (1220, 880), (890, 640)) == ((760, 560), (760, 560))
    kept = {'width': 1100, 'height': 700, 'maximized': False}
    assert window_size((1600, 1000), (1220, 880), (890, 640), kept) == ((1100, 700), (890, 640))
    big = {'width': 3000, 'height': 2000, 'maximized': False}
    assert window_size((1600, 1000), (1220, 880), (890, 640), big) == ((1560, 960), (890, 640))
    data = tmp_path.resolve() / 'setup-data'
    assert read_window_size(data) is None
    assert keep_window_size(data, 1300, 850) is True
    assert read_window_size(data) == {'width': 1300, 'height': 850, 'maximized': False}
    (data / WINDOW_SIZE_FILE).write_text('{"width": "wide", "height": 800}', encoding='utf-8')
    assert read_window_size(data) is None
    (data / WINDOW_SIZE_FILE).write_text('not json', encoding='utf-8')
    assert read_window_size(data) is None


def test_setup_opens_wide_enough_for_its_buttons_on_the_screen_in_use(loc, app, monkeypatch):
    on_screen(monkeypatch, 1600, 1000)
    win = window(loc, app)
    try:
        # As wide as its buttons need, or as wide as the screen allows: with wider fonts (as on Windows) the row can
        # need more than a 1600 screen has; the window then takes the screen's room (1,560) and the row wraps.
        needed = max(1200, win.tools_row.one_line_width() + 64)
        assert win.width() >= min(needed, 1560) and win.height() == 880
        assert win.minimumWidth() <= win.width()
        win.show(); settle(app)
        page = win.choose_page
        assert page.horizontalScrollBar().maximum() == 0, 'nothing runs off the right edge'
        rows = {b.geometry().y() for b in (win.missing_project_button, win.refresh_button, win.cowork_button,
                                           win.families_button)}
        if needed <= 1560:
            assert len(rows) == 1, 'the buttons fit on one line'
        else:
            assert len(rows) > 1, 'a row wider than the screen wraps onto a second line'
    finally:
        win.close(); app.processEvents()
    assert not (loc.data / WINDOW_SIZE_FILE).exists(), 'a window left as it opened keeps nothing'
    on_screen(monkeypatch, 1024, 700)          # a small laptop screen
    win = window(loc, app)
    try:
        assert (win.width(), win.height()) == (984, 660)
        assert win.minimumWidth() <= 984 and win.minimumHeight() <= 660
    finally:
        win.close(); app.processEvents()


def test_the_button_row_wraps_instead_of_pushing_the_page_sideways(loc, app, monkeypatch):
    on_screen(monkeypatch, 1600, 1000)
    win = window(loc, app)
    try:
        page = win.choose_page
        row = win.tools_row
        # The row no longer sets the page's minimum width: before, its one-line width did (and the page scrolled).
        assert row.minimumSize().width() < row.one_line_width()
        assert page.widget().minimumSizeHint().width() < row.one_line_width()
        win.show(); settle(app)
        narrow = max(win.minimumWidth(), win.options_card.minimumSizeHint().width() + 64 + 40)
        assert narrow < row.one_line_width() + 64
        win.resize(narrow, 800); settle(app)
        assert page.horizontalScrollBar().maximum() == 0, 'a narrow window wraps the buttons instead'
        tools = (win.missing_project_button, win.refresh_button, win.cowork_button, win.claude_saving_button,
                 win.private_button, win.families_button)
        assert len({b.geometry().y() for b in tools}) >= 2
        assert max(b.geometry().right() for b in tools) < page.viewport().width()
        assert win.next_button.geometry().right() < page.viewport().width(), 'Connect apps only stays in view'
    finally:
        win.close(); app.processEvents()


def test_on_a_small_screen_the_option_columns_stack(loc, app, monkeypatch):
    on_screen(monkeypatch, 800, 800)
    win = window(loc, app)
    try:
        win.show(); settle(app)
        assert win.width() == 760 and win.options_pair.direction() == QHBoxLayout.Direction.TopToBottom
        assert win.choose_page.widget().minimumSizeHint().width() <= win.choose_page.viewport().width()
        win.resize(1200, 760); settle(app)
        assert win.options_pair.direction() == QHBoxLayout.Direction.LeftToRight
    finally:
        win.close(); app.processEvents()


def test_the_size_the_person_picks_is_kept_and_used_next_time(loc, app, monkeypatch):
    on_screen(monkeypatch, 1600, 1000)
    win = window(loc, app)
    win.resize(1300, 850); win.close(); app.processEvents()
    assert json.loads((loc.data / WINDOW_SIZE_FILE).read_text(encoding='utf-8'))['width'] == 1300
    assert read_window_size(loc.data) == {'width': 1300, 'height': 850, 'maximized': False}
    win = window(loc, app)
    assert (win.width(), win.height()) == (1300, 850)
    win.close(); app.processEvents()
    # On a smaller screen it opens smaller; closing it there unchanged keeps the size picked before.
    on_screen(monkeypatch, 1280, 760)
    win = window(loc, app)
    assert (win.width(), win.height()) == (1240, 720)
    win.close(); app.processEvents()
    assert read_window_size(loc.data)['width'] == 1300
    # Only Setup's data folder holds it, never a project.
    assert list(loc.home.rglob(WINDOW_SIZE_FILE)) == [loc.data / WINDOW_SIZE_FILE]


def test_the_projects_table_fits_the_window_at_first(loc, app, monkeypatch):
    on_screen(monkeypatch, 1600, 1000)
    win = window(loc, app)
    try:
        long_name = loc.home / ('a project with a rather long name that goes on ' * 3).strip()
        long_name.mkdir()
        win.resize(900, 800)
        win.projects_discovered(([inspect_project(long_name)], []))
        widths = [win.projects_table.columnWidth(c) for c in range(5)]
        assert widths[0] >= 240, 'still roomy for names'
        assert widths[0] == 240 or sum(widths) + 140 <= 900 - 90
    finally:
        win.close(); app.processEvents()


def test_a_flow_row_keeps_its_groups_at_both_ends_and_wraps_when_narrow(app):
    holder = QWidget(); row = FlowRow(spacing=10); holder.setLayout(row)
    left = [QPushButton(text) for text in ('Add a project folder…', 'Refresh list')]
    right = [QPushButton(text) for text in ('Cowork saving…', 'Private projects…', 'Families…')]
    hidden = QPushButton('Forget missing projects…')
    for widget in left:
        row.addWidget(widget)
    row.addWidget(hidden); hidden.hide()
    row.add_stretch()
    for widget in right:
        row.addWidget(widget)
    one = row.one_line_width()
    assert one == sum(b.sizeHint().width() for b in left + right) + 10 * 4, 'a hidden button takes no room'
    try:
        holder.resize(one + 200, 200); holder.show(); settle(app)
        assert len({b.geometry().y() for b in left + right}) == 1
        assert left[0].geometry().x() == 0 and right[-1].geometry().right() == holder.width() - 1
        assert row.heightForWidth(one - 50) > row.heightForWidth(one)
        holder.resize(one - 50, 200); settle(app)
        assert {b.geometry().y() for b in left}.isdisjoint({b.geometry().y() for b in right}), 'each group on its line'
        assert max(b.geometry().right() for b in left + right) < holder.width()
    finally:
        holder.close()
