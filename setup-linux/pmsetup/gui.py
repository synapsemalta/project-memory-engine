# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from PySide6.QtCore import Qt, QThread, Signal, QUrl, QTimer, QRect, QSize, QPoint
from PySide6.QtGui import QDesktopServices, QFont, QPixmap, QIcon, QTextBlockFormat, QTextCursor
from PySide6.QtSvg import QSvgRenderer  # Keep SVG checkbox rendering in the native bundle.
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QCheckBox, QStackedWidget, QProgressBar, QTextEdit, QFrame,
    QFileDialog, QMessageBox, QScrollArea, QDialog, QTextBrowser, QTreeWidget, QTreeWidgetItem, QHeaderView, QStyle, QPlainTextEdit,
    QMenu, QComboBox, QGridLayout)

from . import VERSION, ENGINE_VERSION, build_label
from . import finish_steps
from . import claude_logs
from . import search_connector
from . import move_steps
from . import long_paths
from . import desktop_icon
from .engine import Engine
from .integrations import HOST_NAMES, activation_prompt, integration_current
from .system import Locations, SetupError, detect_hosts
from .openclaw_setup import host as openclaw_host
from .guard import guarded
from .projects import discover_projects
from .project_setup import ProjectSetup, stop_point
from .hook_review import HookReview, EVENT_LABELS

# The pages in the window's stack, in the order SetupWindow builds them (6.7.4: the Uninstall tab
# has its own page, added last so the earlier numbers stay as they were).
PAGE_CHOOSE, PAGE_REVIEW, PAGE_PROGRESS, PAGE_FINISH, PAGE_DIAGNOSTICS, PAGE_UNINSTALL = range(6)
# 6.7.5: the Move tab's page and its "Ready to move in" check, added after the others.
PAGE_MOVE, PAGE_MOVE_CHECK = 6, 7

# 6.7.4: "QFrame#card QWidget { background: transparent }" outranks "QPushButton#primary"
# (one id and two types against one id and one type), so a teal button inside a card lost its
# colour and showed white text on white. The "QFrame#card QPushButton..." rules give every kind of
# button in a card its own background back. Search cards, steps and the attention card make only
# their labels transparent, so their buttons were never affected.
STYLE = '''
QMainWindow, QWidget { background: #f8f9fa; color: #172530; font-family: 'Inter', 'Segoe UI', '.AppleSystemUIFont'; font-size: 14px; }
QFrame#header { background: #ffffff; border-bottom: 1px solid #e1e6ea; }
QFrame#header QLabel { background: transparent; }
QLabel#brand { font-size: 18px; font-weight: 650; }
QLabel#title { font-size: 29px; font-weight: 700; color: #102934; }
QLabel#subtitle { color: #5b6c7b; font-size: 15px; }
QLabel#muted { color: #667786; font-size: 12px; }
QLabel#steps { color: #667786; font-size: 12px; }
QLabel#section { color: #3c4f5c; font-size: 13px; font-weight: 700; }
QLabel#badge { background: #e6f3f2; color: #08636b; padding: 5px 9px; border-radius: 6px; font-size: 11px; }
QFrame#card { background: white; border: 1px solid #dce4e8; border-radius: 10px; }
QFrame#card QLabel, QFrame#card QCheckBox, QFrame#card QWidget { background: transparent; }
QFrame#searchcard { background: white; border: 1px solid #dce4e8; border-radius: 10px; }
QFrame#searchcard QLabel, QFrame#searchcard QWidget#searchrow { background: transparent; }
QFrame#step { background: white; border: 1px solid #dce4e8; border-radius: 10px; }
QFrame#step[state="done"], QFrame#step[state="info"] { background: #f7fbfa; border-color: #d3e6e2; }
QFrame#step[state="attention"] { border-color: #e2b778; }
QFrame#step QLabel { background: transparent; }
QLabel#mark { min-width: 26px; max-width: 26px; min-height: 26px; max-height: 26px; border-radius: 15px; font-size: 13px; font-weight: 700; }
QLabel#mark[state="todo"] { background: white; color: #0b626b; border: 2px solid #0b626b; }
QLabel#mark[state="working"] { background: white; color: #8a99a5; border: 2px solid #c3ccd2; }
QLabel#mark[state="done"] { background: #0b626b; color: white; border: 2px solid #0b626b; }
QLabel#mark[state="attention"] { background: #b45f06; color: white; border: 2px solid #b45f06; }
QLabel#mark[state="info"] { background: #e8eef1; color: #4f6170; border: 2px solid #e8eef1; }
QLabel#step_title { font-size: 15px; font-weight: 650; color: #102934; }
QLabel#step_detail { color: #4f6170; font-size: 13px; }
QPushButton { background: #fff; border: 1px solid #b8c6cf; padding: 9px 15px; border-radius: 7px; font-weight: 600; color: #0f3f46; }
QPushButton:hover { background: #edf5f5; border-color: #6f9ea4; }
QPushButton:disabled { color: #97a3ad; background: #f0f3f5; border-color: #dbe2e6; }
QPushButton#primary { background: #0b626b; color: white; border: 1px solid #0b626b; }
QPushButton#primary:hover { background: #084f57; }
QPushButton#primary:disabled { background: #a6c4c7; border-color: #a6c4c7; }
QPushButton#done, QPushButton#done:disabled { background: #2e7d32; color: white; border: 1px solid #2e7d32; }
QPushButton#failed { background: #c62828; color: white; border: 1px solid #c62828; }
QPushButton#failed:hover { background: #a61f1f; }
QFrame#card QPushButton { background: #fff; }
QFrame#card QPushButton:hover { background: #edf5f5; }
QFrame#card QPushButton:disabled { background: #f0f3f5; }
QFrame#card QPushButton#primary { background: #0b626b; }
QFrame#card QPushButton#primary:hover { background: #084f57; }
QFrame#card QPushButton#primary:disabled { background: #a6c4c7; }
QFrame#card QPushButton#done, QFrame#card QPushButton#done:disabled { background: #2e7d32; }
QFrame#card QPushButton#failed { background: #c62828; }
QFrame#card QPushButton#failed:hover { background: #a61f1f; }
QFrame#card QPushButton#link, QFrame#card QPushButton#link:hover { background: transparent; }
QFrame#card QFrame#divider { background: #e6ecef; min-height: 1px; max-height: 1px; border: 0; }
QFrame#attention { background: #fff8ec; border: 1px solid #e2b778; border-radius: 12px; }
QFrame#attention QLabel { background: transparent; }
QLabel#attention_title { font-size: 22px; font-weight: 700; color: #102934; }
QLabel#attention_body { font-size: 16px; color: #172530; }
QLabel#attention_note { font-size: 14px; color: #4f6170; }
QLabel#attention_status { font-size: 15px; font-weight: 650; color: #9a4a00; }
QPushButton#big { background: #0b626b; color: white; border: 1px solid #0b626b; font-size: 16px; padding: 12px 22px; }
QPushButton#big:hover { background: #084f57; }
QPushButton#nav { background: transparent; border: 0; color: #637582; padding: 8px 10px; font-size: 12px; }
QPushButton#panel { background: #0b626b; color: white; border: 1px solid #0b626b; padding: 7px 14px; font-size: 12px; font-weight: 650; border-radius: 7px; }
QPushButton#panel:hover { background: #084f57; }
QPushButton#panel:disabled { background: #a6c4c7; border-color: #a6c4c7; color: white; }
QPushButton#nav:checked, QPushButton#nav:open { background: #e7f1f1; color: #0b626b; }
QPushButton#nav::menu-indicator { image: none; width: 0px; }
QMenu { background: white; border: 1px solid #dce4e8; border-radius: 10px; padding: 6px; font-size: 13px; }
QMenu::item { background: transparent; color: #172530; padding: 9px 16px; border-radius: 6px; }
QMenu::item:selected { background: #edf6f6; color: #0b626b; }
QTextBrowser#document { background: white; font-family: 'Inter', 'Segoe UI', '.AppleSystemUIFont'; font-size: 14px; padding: 14px 18px; }
QPushButton#link { background: transparent; border: 0; padding: 4px 0; color: #0b626b; text-align: left; }
QCheckBox { spacing: 8px; font-weight: 600; font-size: 14px; }
QCheckBox::indicator, QTreeWidget::indicator { width: 18px; height: 18px; border: 1px solid #93a3af; border-radius: 4px; background: white; }
QCheckBox::indicator:checked, QTreeWidget::indicator:checked { background: #0b626b; border-color: #0b626b; }
QCheckBox::indicator:disabled { background: #edf1f5; border-color: #d4dde6; }
QProgressBar { border: 0; border-radius: 6px; background: #e4ebed; min-height: 12px; text-align: center; }
QProgressBar::chunk { background: #127780; border-radius: 6px; }
QTextEdit, QPlainTextEdit { background: white; border: 1px solid #dce4e8; border-radius: 8px; padding: 10px; font-family: 'SF Mono', 'Consolas', monospace; font-size: 12px; }
QComboBox { background: white; padding: 8px; border: 1px solid #d0d9df; border-radius: 6px; }
QTreeWidget { background: #fff; border: 1px solid #dce4e8; border-radius: 8px; outline: none; }
QTreeWidget::item { padding: 8px 8px; border-bottom: 1px solid #edf0f2; }
QTreeWidget::item:selected { background: #edf6f6; color: #172530; }
QHeaderView::section { background: #f7f9fa; border: 0; border-bottom: 1px solid #dce4e8; padding: 9px; color: #61717d; font-weight: 600; }
QScrollArea { border: 0; background: transparent; }
QLabel#field { color: #3c4f5c; font-size: 13px; font-weight: 650; min-width: 112px; }
QLabel#chosen { color: #172530; font-size: 13px; }
QLabel#good { color: #2e7d32; font-size: 13px; font-weight: 650; }
'''

ACTION_TEXT = {'Install': 'Install', 'Check setup': 'Check (up to date)', 'Inspect and update': 'Inspect and update',
               'Needs attention': 'Needs attention'}
OPEN_STATES = ('todo', 'working', 'attention')
# 7.8.0: said beside the button (and on the review page) before a run with no project ticked.
CONNECT_APPS_ONLY = ('No project ticked. Connect apps only sets up Project Memory and connects the ticked apps: no '
                     'project is changed. Tick a project to set it up too.')
# 7.8.0: why Install / update and Finish now are off while Diagnostics' full check runs (its tests are timed, and fail
# when the computer is busy with something else).
FULL_CHECK_BUSY = ('The full check is running (Diagnostics). Install / update and Finish now wait until it has '
                   'finished, or stop it there: running both at once makes its tests fail.')


FILES_APP = ('File Explorer' if os.name == 'nt' else 'Finder' if sys.platform == 'darwin'   # 7.6.0: where people move folders
             else 'your file manager')


def trash_path(path):
    """7.6.0: one folder to the Trash (the Recycle Bin on Windows), so it can be put back. Here, in the window's module,
    because the modules that list what to remove are also read by Setup's private Python, which has no Qt."""
    from PySide6.QtCore import QFile
    result = QFile.moveToTrash(path)
    return bool(result[0] if isinstance(result, tuple) else result)


class Job(QThread):
    progress = Signal(str, str, object)
    done = Signal(object)
    failed = Signal(str, str, str, str)

    def __init__(self, function, parent=None):
        super().__init__(parent); self.function = function; self.cancel = threading.Event()

    def run(self):
        try:
            self.done.emit(self.function(self.progress.emit, self.cancel))
        except Exception as error:
            self.failed.emit(getattr(error, 'code', 'SETUP_FAILED'), str(error),
                             getattr(error, 'remedy', 'Run diagnostics and keep the report before trying again.'),getattr(error,'action','retry'))


def label(text, name=None, wrap=True):
    widget = QLabel(text); widget.setTextFormat(Qt.TextFormat.PlainText)
    if name: widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def _alert(title, text):
    """7.5.0: a plain box: what did not work and what to do, in a sentence or two; the technical
    details only behind Show Details and Copy details (guard.message puts them after 'Details:')."""
    plain, _, details = str(text).partition('\n\nDetails: ')
    box = QMessageBox(QApplication.activeWindow()); box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(title); box.setText(plain.strip() or 'That did not work.')
    box.addButton(QMessageBox.StandardButton.Ok)
    if details:
        box.setDetailedText(details)
        copy = box.addButton('Copy details', QMessageBox.ButtonRole.ActionRole)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(title + ': ' + details))
    box.exec()


def button(text, callback, primary=False):
    # Every button reports its own failure; none can fail silently.
    widget = QPushButton(text); widget.clicked.connect(guarded(callback, _alert))
    if primary: widget.setObjectName('primary')
    return widget


def card():
    frame = QFrame(); frame.setObjectName('card')
    layout = QVBoxLayout(frame); layout.setContentsMargins(22, 20, 22, 20); layout.setSpacing(10)
    return frame, layout


def fit_wrapped_rows(tree, column, inset=28, extra=20, width=None):
    """6.7.1: rows grow to show one wrapped column in full.

    A tree view wraps text only inside the row's existing height (one line plus the style's
    padding) and cuts the rest off, so a long note lost its remedy ("...so nobody else can swap
    or…", seen on a Windows PC). Each row is given the height its wrapped text needs
    at the column's width; inset and extra cover the item padding (8 px a side here) and margins,
    measured on the narrow side so a row is never short of a line. 7.3.0: width is the new size
    sectionResized reports, since the header stores a stretched column's size only after that
    signal (the old width left a row a line short after the window narrowed)."""
    if getattr(tree, '_pm_fitting', False):
        return
    width = (tree.header().sectionSize(column) if width is None else width) - inset
    if width <= 40:
        return
    tree._pm_fitting = True
    try:
        metrics = tree.fontMetrics(); line = metrics.height() + extra
        for index in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(index)
            text = item.text(column)
            needed = metrics.boundingRect(QRect(0, 0, width, 1 << 20), int(Qt.TextFlag.TextWordWrap), text).height() + extra
            item.setSizeHint(column, QSize(width, max(line, needed)))
        tree.doItemsLayout()
    finally:
        tree._pm_fitting = False


def _restyle(widget):
    widget.style().unpolish(widget); widget.style().polish(widget)


def show_done(widget, text):
    """6.7.2 (S2): a confirm button shows its own result: green, a tick and what happened.

    Before 6.7.2 only a small status line changed, so people could not tell that Allow, Apply
    or Save had worked. The button is disabled until something changes."""
    widget.setObjectName('done'); widget.setText('\u2713 ' + text); widget.setEnabled(False)
    widget.setAccessibleDescription(text); _restyle(widget)


def show_failed(widget, text):
    """6.7.2 (S2): red, with the next step on the button; the reason is shown next to it."""
    widget.setObjectName('failed'); widget.setText(text); widget.setEnabled(True)
    widget.setAccessibleDescription(text); _restyle(widget)


def show_ready(widget, text, primary=True):
    """6.7.2 (S2): back to an ordinary button once there is something new to confirm."""
    widget.setObjectName('primary' if primary else ''); widget.setText(text)
    widget.setAccessibleDescription(''); _restyle(widget)


def flash(widget, text, ms=2000):
    """7.8.0: a button whose work leaves nothing else to see ("Copied", "Opened in Finder") says so for a moment, then
    reads as before. A second click while it shows keeps the button's own text; a label set meanwhile stays."""
    timer = getattr(widget, '_pm_flash', None)
    if timer is None:
        timer = QTimer(widget); timer.setSingleShot(True); widget._pm_flash = timer

        def back():
            if widget.text() == widget._pm_shown:
                widget.setText(widget._pm_text)
            widget.setAccessibleDescription('')
        timer.timeout.connect(back)
    if not timer.isActive():
        widget._pm_text = widget.text()
    widget._pm_shown = text; widget.setText(text); widget.setAccessibleDescription(text); timer.start(ms)


def opened_in(system):
    """7.8.0: what a button that shows a file says once it did: the file manager by its name on this system."""
    return ('Opened in File Explorer' if system == 'Windows' else 'Opened in Finder' if system == 'Darwin'
            else 'Opened in your file manager')


from PySide6.QtWidgets import QLayout, QSizePolicy, QSpacerItem  # noqa: E402  (FlowRow only)


class FlowRow(QLayout):
    """7.8.0: a row of buttons that wraps onto more lines when the window is narrow, instead of making the whole page
    scroll sideways (the Choose page's buttons ran off the right edge). add_stretch() splits the row into groups:
    while everything fits on one line, the space left goes there, so the groups sit at both ends as in a plain row;
    when it does not fit, each group starts a line of its own, and a group too wide for a line wraps inside."""

    def __init__(self, spacing=10, line_spacing=8):
        super().__init__()
        self._row_items = []; self._gap = spacing; self._line_gap = line_spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._row_items.append(item)

    def add_stretch(self):
        self.addItem(QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum))

    def count(self):
        return len(self._row_items)

    def itemAt(self, index):
        return self._row_items[index] if 0 <= index < len(self._row_items) else None

    def takeAt(self, index):
        return self._row_items.pop(index) if 0 <= index < len(self._row_items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def _groups(self):
        groups = [[]]
        for item in self._row_items:
            if item.spacerItem() is not None:
                if groups[-1]:
                    groups.append([])
            elif not item.isEmpty():                     # a hidden button takes no room
                groups[-1].append((item, item.sizeHint()))
        return [group for group in groups if group]

    def one_line_width(self):
        """The width the row needs to stay on one line (the window opens at least this wide when the screen allows)."""
        items = [size for group in self._groups() for _, size in group]
        margins = self.contentsMargins()
        return sum(size.width() for size in items) + self._gap * max(0, len(items) - 1) + margins.left() + margins.right()

    def sizeHint(self):
        heights = [size.height() for group in self._groups() for _, size in group]
        margins = self.contentsMargins()
        return QSize(self.one_line_width(), max(heights or [0]) + margins.top() + margins.bottom())

    def minimumSize(self):
        size = QSize()
        for group in self._groups():
            for item, _ in group:
                size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _arrange(self, rect, move):
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        groups = self._groups()
        pairs = [pair for group in groups for pair in group]
        lines = []
        if pairs and sum(size.width() for _, size in pairs) + self._gap * (len(pairs) - 1) <= area.width():
            spare = area.width() - sum(size.width() for _, size in pairs) - self._gap * (len(pairs) - 1)
            lines.append([(item, size, spare if index == 1 and position == 0 else 0)
                          for index, group in enumerate(groups) for position, (item, size) in enumerate(group)])
        else:
            for group in groups:
                line, used = [], 0
                for item, size in group:
                    needed = size.width() + (self._gap if line else 0)
                    if line and used + needed > area.width():
                        lines.append(line); line, used, needed = [], 0, size.width()
                    line.append((item, size, 0)); used += needed
                if line:
                    lines.append(line)
        y = area.y()
        for number, line in enumerate(lines):
            height = max(size.height() for _, size, _ in line)
            x = area.x()
            for position, (item, size, extra) in enumerate(line):
                x += (self._gap if position else 0) + extra
                if move:
                    item.setGeometry(QRect(QPoint(x, y + (height - size.height()) // 2), size))
                x += size.width()
            y += height + (self._line_gap if number < len(lines) - 1 else 0)
        return y - rect.y() + margins.bottom()


class Step(QFrame):
    """One row of What's left: a mark, a plain title and detail, and its own buttons.

    The mark shows the step number while it is still to do, a tick once done and
    "!" when it needs attention, so the page reads as a checklist.
    """
    MARKS = {'done': '✓', 'attention': '!', 'info': 'i', 'working': '…'}
    NAMES = {'done': 'Done', 'attention': 'Needs attention', 'info': 'Information', 'working': 'Checking', 'todo': 'To do'}

    def __init__(self, key, title):
        super().__init__(); self.key = key; self.number = 0; self.state = 'todo'
        self.setObjectName('step')
        row = QHBoxLayout(self); row.setContentsMargins(18, 14, 18, 14); row.setSpacing(14)
        self.mark = QLabel(); self.mark.setObjectName('mark'); self.mark.setAlignment(Qt.AlignCenter)
        row.addWidget(self.mark, 0, Qt.AlignTop)
        text = QVBoxLayout(); text.setSpacing(4); text.setContentsMargins(0, 3, 0, 0)
        self.title = label(title, 'step_title'); self.detail = label('', 'step_detail')
        text.addWidget(self.title); text.addWidget(self.detail); row.addLayout(text, 1)
        self.text_box = text   # 6.7.4: a step may add a line of its own under the detail
        self.actions = QHBoxLayout(); self.actions.setSpacing(8); row.addLayout(self.actions)
        self.set('todo')

    def add(self, widget):
        self.actions.addWidget(widget, 0, Qt.AlignVCenter)
        return widget

    def set(self, state, detail=None, title=None):
        self.state = state
        for widget in (self, self.mark):
            widget.setProperty('state', state); _restyle(widget)
        self.mark.setText(self.MARKS.get(state, str(self.number or '')))
        self.mark.setAccessibleName(self.NAMES.get(state, 'To do'))
        if detail is not None: self.detail.setText(detail)
        if title is not None: self.title.setText(title)

    def renumber(self, number):
        self.number = number
        if self.state not in self.MARKS: self.mark.setText(str(number))


class HelpMenu(QMenu):
    """6.7.4: the header's Help menu (User guide, Terms of Use, Third-party notices).

    It opens under the Help button with the two right edges lined up: the button sits at the
    window's right edge, so a menu lined up on its left edge would hang past the window."""

    def __init__(self, anchor):
        super().__init__(anchor); self.anchor = anchor
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)   # round corners, no square behind them
        self.setMinimumWidth(210)

    def target(self):
        """Where the menu belongs: under the Help button, right edges lined up. Qt opens it above the button when
        there is no room below; that choice is kept."""
        below = self.anchor.mapToGlobal(QPoint(self.anchor.width(), self.anchor.height()))
        y = below.y() + 6 if self.y() >= below.y() - 1 else self.y()
        return QPoint(below.x() - max(self.width(), self.sizeHint().width()), y)

    def setVisible(self, visible):
        # 7.6.0: once the first open showed a menu cut short (only "User guide",
        # sitting on its bottom edge); the next open was fine. The menu now gets its full size (polished first, so
        # the style's padding and font count) and its place while it is still hidden, so the first frame is right.
        if visible and not self.isVisible():
            self.ensurePolished()
            self.resize(self.sizeHint().expandedTo(self.minimumSize()))
            self.move(self.target())
        super().setVisible(visible)
        if visible and self.pos() != self.target():
            # The window system can nudge a menu it shows again (2 px in the offscreen test); put it back at once.
            self.move(self.target())

    def showEvent(self, event):
        super().showEvent(event)
        where = self.target()
        if self.pos() != where:   # only if something moved it after setVisible (normally never)
            self.move(where)


class SearchProgressCard(QFrame):
    """6.7.1 (W29): how far each project's notes are with search by meaning, live while Setup is
    open, with Finish now to do the rest here. Shown only while something is left, running or
    just finished; the window fills it in (SetupWindow.refresh_search_progress)."""
    BAR_STEPS = 1000

    def __init__(self, window):
        # Its own frame name: inside QFrame#card every widget is transparent, which would hide the
        # primary button's colour and the bars' track.
        super().__init__(); self.setObjectName('searchcard')
        layout = QVBoxLayout(self); layout.setContentsMargins(18, 14, 18, 14); layout.setSpacing(8)
        head = QHBoxLayout(); head.setSpacing(10)
        self.title = label('Preparing notes for search by meaning', 'section', False); head.addWidget(self.title, 1)
        self.finish_button = button('Finish now', window.finish_search_now, True)
        self.finish_button.setToolTip('Prepare the rest here, at full speed. You can keep working meanwhile.')
        head.addWidget(self.finish_button)
        self.stop_button = button('Stop', window.stop_search_now); self.stop_button.hide(); head.addWidget(self.stop_button)
        layout.addLayout(head)
        self.subtitle = label('', 'muted'); layout.addWidget(self.subtitle)
        self.rows_box = QVBoxLayout(); self.rows_box.setSpacing(10); layout.addLayout(self.rows_box)
        self.note = label('', 'muted'); self.note.hide(); layout.addWidget(self.note)
        self.rows = {}
        self.hide()

    def _row(self, key, name):
        if key not in self.rows:
            holder = QWidget(); holder.setObjectName('searchrow')
            box = QVBoxLayout(holder); box.setContentsMargins(0, 0, 0, 0); box.setSpacing(4)
            top = QHBoxLayout(); top.setSpacing(10)
            title = label(name, 'step_title', False); top.addWidget(title, 1)
            counts = label('', 'muted', False); top.addWidget(counts)
            box.addLayout(top)
            bar = QProgressBar(); bar.setRange(0, self.BAR_STEPS); bar.setTextVisible(False); bar.setMaximumHeight(12)
            box.addWidget(bar)
            detail = label('', 'muted'); box.addWidget(detail)
            self.rows_box.addWidget(holder)
            self.rows[key] = {'holder': holder, 'title': title, 'counts': counts, 'bar': bar, 'detail': detail}
        return self.rows[key]

    def show_rows(self, rows, *, running=False, stopping=False, can_finish=True, note=None):
        """rows: [(key, name, counts_text, fraction or None, detail)]."""
        keys = {row[0] for row in rows}
        for key in [k for k in self.rows if k not in keys]:
            holder = self.rows.pop(key)['holder']; self.rows_box.removeWidget(holder)
            holder.hide(); holder.setParent(None); holder.deleteLater()   # never left painted until deleted
        for key, name, counts, part, detail in rows:
            widgets = self._row(key, name)
            widgets['title'].setText(name); widgets['counts'].setText(counts)
            widgets['detail'].setText(detail); widgets['detail'].setVisible(bool(detail))
            widgets['bar'].setValue(0 if part is None else round(part * self.BAR_STEPS))
            widgets['bar'].setAccessibleName(f'{name}: {counts}')
        from .search_progress import GENERAL, RUNNING
        self.title.setText('Preparing notes for search by meaning' if rows or running else 'Search by meaning')
        self.subtitle.setText(RUNNING if running else GENERAL); self.subtitle.setVisible(bool(rows) or running)
        self.finish_button.setVisible(not running and bool(rows)); self.finish_button.setEnabled(can_finish)
        self.stop_button.setVisible(running); self.stop_button.setEnabled(not stopping)
        self.stop_button.setText('Stopping…' if stopping else 'Stop')
        self.note.setText(note or ''); self.note.setVisible(bool(note))
        self.setVisible(bool(rows) or running or bool(note))


def family_order(rows):
    """7.3.0: the project list grouped by family: each project right under the listed project whose
    folder holds it (nearest first), in the list's own order otherwise."""
    keys=[(os.path.normcase(os.path.abspath(r.path)),r) for r in rows]
    def parent(key):
        holders=[k for k,_ in keys if k!=key and key.startswith(k.rstrip(os.sep)+os.sep)]
        return max(holders,key=len) if holders else None
    kids={}
    for key,row in keys:kids.setdefault(parent(key),[]).append((key,row))
    out=[]
    def add(key):
        for child,row in kids.get(key,[]):out.append(row);add(child)
    add(None)
    return out


class SetupWindow(QMainWindow):
    def __init__(self, loc: Locations, *, hosts=None, auto_hook_check=True, hook_service_factory=HookReview,
                 folder_probe=None, desktop=None):
        super().__init__()
        self.loc = loc
        # 8.0.2 (Mac): the very first thing, before anything here can look into a project: stop a control panel and
        # a watcher that another copy of Setup started. macOS counts them as that copy, and two copies asking for the
        # person's folders in turn made its prompt come back without end. The watcher starts again after the first
        # look into the projects (refreshed); a panel that was closed is named on the first screen.
        self.stopped_helpers = self.stop_other_helpers(); self.watcher_to_restart = self.stopped_helpers['watcher']
        # Linux: Claude Code and Codex only. OpenClaw's plugin and memory connection have not been tried there, so it is
        # not offered.
        self.hosts = hosts if hosts is not None else detect_hosts(loc) + ([] if loc.system == 'Linux' else [openclaw_host(loc)])
        # The Control panel icon: the desktop folder to use (None: this account's own; tests pass a folder of their
        # own), and whether the box on the last page is waiting to be applied when Setup closes.
        self.desktop = desktop; self.desktop_icon_pending = False
        self.engine = Engine(loc); self.mode = 'install'; self.job = None; self.selected = []
        # 6.6.8 (F53): how Setup opens a project folder to ask macOS for access (tests pass their own).
        self.folder_probe = folder_probe; self.folder_answers = {}
        # 6.6.8 (F52): held while this window is open, so a second copy can say that this one is open.
        from .setup_copy import WindowLock
        self.window_lock = WindowLock(loc); self.other_copy = self.window_lock.claim()
        self.hook_action = None
        self.diagnostics_return = (PAGE_CHOOSE, 'install')
        # 6.7.4: the apps and projects of the last Install / update that finished in this
        # window (None before any): the Setup tab then shows its results page, not the first page.
        self.results_selection = None
        # 6.7.4: when this run started, and whether its "haven't used the new version" step showed.
        self.run_started = None; self.results_at = None; self.new_version_shown = False
        self.setWindowTitle('Project Memory Setup'); self.resize(1080, 820); self.setMinimumSize(890, 640)
        self.selected_projects = []; self.project_rows = []; self.extra_projects = []
        self.project_job = None
        # 6.7.1 (W29): Finish now for search by meaning, and what the cards last showed.
        self.search_job=None;self.search_live={};self.search_note=None;self.search_cards=[];self.search_todo=set()
        self.hook_job=None;self.hook_review=None;self.auto_hook_check=auto_hook_check;self.hook_service_factory=hook_service_factory
        self.chats_done=False;self.plugin_digest=None
        check=(loc.bundle/'assets/check.svg').as_posix()
        self.setStyleSheet(STYLE + f'\nQCheckBox::indicator:checked, QTreeWidget::indicator:checked {{ image: url("{check}"); }}')
        outer = QWidget(); self.setCentralWidget(outer)
        shell = QVBoxLayout(outer); shell.setContentsMargins(0, 0, 0, 0); shell.setSpacing(0)
        header = QFrame(); header.setObjectName('header')
        top = QHBoxLayout(header); top.setContentsMargins(24, 14, 24, 14)
        logo = QLabel(); logo.setPixmap(QIcon(str(loc.bundle/'assets/project-memory-logo.svg')).pixmap(30,30))
        logo.setAccessibleName('Project Memory'); top.addWidget(logo)
        top.addWidget(label('Project Memory', 'brand', False)); top.addStretch()   # 6.6.7 (F36): never wraps
        # 7.0: the control panel opens in the browser; it comes with the installed release.
        self.panel_button=QPushButton('Control panel');self.panel_button.setObjectName('panel')
        self.panel_button.setAccessibleName('Control panel')
        self.panel_button.setToolTip('Opens in your browser: your projects, what waits for your OK, and the settings only you change')
        self.panel_button.clicked.connect(guarded(self.open_control_panel,_alert));self.panel_job=None
        top.addWidget(self.panel_button);top.addSpacing(12)
        self.nav = []
        # 6.7.4: no Modify tab; it was the Setup page under another name.
        # 6.7.5: Move sits between Setup and Uninstall.
        for mode, title in [('install','Setup'),('move','Move'),('uninstall','Uninstall'),('diagnostics','Diagnostics')]:
            b=QPushButton(title); b.setObjectName('nav'); b.setCheckable(True)
            b.clicked.connect(lambda checked=False,m=mode:self.choose_mode(m));self.nav.append((mode,b));top.addWidget(b)
        # 6.7.4: Help is a small menu: the user guide, the Terms of Use and the third-party notices.
        self.help_button=QPushButton('Help  ▾');self.help_button.setObjectName('nav')
        self.help_button.setAccessibleName('Help');self.help_button.setToolTip('User guide, Terms of Use and third-party notices')
        self.help_menu=HelpMenu(self.help_button);self.help_actions={}
        for key,text,callback in (('guide','User guide',self.open_guide),('terms','Terms of Use',self.open_terms),
                                  ('notices','Third-party notices',self.open_notices)):
            action=self.help_menu.addAction(text);action.triggered.connect(guarded(callback,_alert));self.help_actions[key]=action
        self.help_button.setMenu(self.help_menu);top.addWidget(self.help_button)
        shell.addWidget(header)
        main=QWidget();main_layout=QVBoxLayout(main);main_layout.setContentsMargins(32,18,32,14);main_layout.setSpacing(10)
        self.steps=label('','steps')
        self.steps.setAlignment(Qt.AlignCenter);main_layout.addWidget(self.steps)
        self.pages=QStackedWidget();main_layout.addWidget(self.pages,1)
        self.build_choices();self.build_review();self.build_progress();self.build_finish();self.build_diagnostics()
        self.build_uninstall()
        self.move_file=None;self.move_folder=None;self.move_found=None;self.move_summary=None;self.move_aside=False
        self.move_copies=None   # 7.6.0: the copies in the chosen folder and inside it
        self.build_move();self.build_move_check()
        self.pages.currentChanged.connect(self.update_steps);self.update_steps(0)
        build=build_label(self.loc.system)
        footer=label(f'Project Memory {VERSION}' + (f' ({build})' if build else '') + '  ·  Release candidate','muted')
        from .setup_copy import running_copy
        footer.setToolTip('This copy: '+running_copy(self.loc))  # 6.6.8 (F52); Diagnostics names it too
        self.footer=footer;main_layout.addWidget(footer)
        shell.addWidget(main,1)
        self.fit_window()        # 7.8.0: wide enough for this screen, or the size the person left it at
        self.restore_results()   # 6.7.5: the last run's results, kept after Setup was closed
        self.choose_mode('install')
        self.show_copy_warnings()
        # 6.7.1 (W29): the cards read two small files per project every few seconds (never the store).
        self.search_timer=QTimer(self);self.search_timer.setInterval(3000)
        self.search_timer.timeout.connect(self.refresh_search_progress);self.search_timer.start()
        self.refresh_projects()
        # 7.5.0: the watcher checks every project when Setup opens (in the background).
        self.watch_job=None;QTimer.singleShot(1500,self.watch_on_open)

    def fit_window(self):
        """7.8.0: open wide enough for the Choose page's table and buttons on the screen in use (at 1080 wide they ran
        off the right edge), or at the size the person left Setup at last time; never larger than the screen."""
        from .system import read_window_size, window_size
        screen=self.screen() or QApplication.primaryScreen()
        free=screen.availableGeometry() if screen is not None else QRect(0,0,1280,800)
        wanted=(max(1200,self.tools_row.one_line_width()+64+60),880)   # the button row, the page margins, a scroll bar
        self.remembered_size=read_window_size(self.loc.data)
        (width,height),(low_w,low_h)=window_size((free.width(),free.height()),wanted,(890,640),self.remembered_size)
        self.setMinimumSize(low_w,low_h);self.resize(width,height)
        self.opened_size=(width,height,bool(self.remembered_size and self.remembered_size['maximized']))
        if self.opened_size[2]:
            self.setWindowState(self.windowState()|Qt.WindowState.WindowMaximized)

    def keep_size(self):
        """7.8.0: keep the size the person picked, in Setup's data folder (setup-window-size.json, never in a project).
        A window left as it opened keeps nothing new, so a size kept on a bigger screen is not lost on a smaller one."""
        from .system import keep_window_size
        maximized=self.isMaximized()
        size=self.normalGeometry().size() if maximized else self.size()
        if (size.width(),size.height(),maximized)==getattr(self,'opened_size',None):return
        keep_window_size(self.loc.data,size.width(),size.height(),maximized)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 7.8.0: on a narrow window the Choose page's two option columns stack, so the page never scrolls sideways.
        pair=getattr(self,'options_pair',None)
        if pair is not None:
            narrow=self.width()<900
            pair.setDirection(QHBoxLayout.Direction.TopToBottom if narrow else QHBoxLayout.Direction.LeftToRight)
            pair.setSpacing(10 if narrow else 28)

    def watch_on_open(self):
        if os.environ.get('PROJECT_MEMORY_WATCH','').strip().lower() in ('0','false','off','no'):return
        from . import watcher
        state=dict(self.engine.state) if isinstance(self.engine.state,dict) else {}
        self.watch_job=Job(lambda emit,cancel:watcher.check_all(self.loc.data,state),self)
        self.watch_job.start()

    def open_control_panel(self):
        """7.0: start the control panel (or ask the running one for a new link) and open it in the browser."""
        if self.panel_job and self.panel_job.isRunning():return
        from . import control_panel
        control_panel.command(self.loc)   # not installed yet: says so straight away
        self.panel_button.setEnabled(False);self.panel_button.setText('Opening…')
        self.panel_job=Job(lambda emit,cancel:control_panel.start(self.loc),self)
        self.panel_job.done.connect(lambda url:QDesktopServices.openUrl(QUrl(url)))
        self.panel_job.failed.connect(lambda code,message,remedy,action:_alert('Control panel',message+'\n\n'+remedy))
        self.panel_job.finished.connect(lambda:(self.panel_button.setEnabled(True),self.panel_button.setText('Control panel')))
        self.panel_job.start()

    def stop_other_helpers(self):
        """8.0.2 (Mac): helper_guard.stop_foreign for this installation; what it stopped. Never raises."""
        from . import helper_guard
        try:
            return helper_guard.stop_foreign(self.loc)
        except Exception:  # noqa: BLE001 - never keeps Setup from opening
            return {'stopped':[],'left':[],'watcher':False}

    def restart_watcher(self):
        """8.0.2 (Mac): the watcher Setup stopped when it opened starts again, now as this copy's, once the first
        look into the projects is over (so macOS has had its answer for this copy). The installed release's own
        watcher, by its launcher; nothing when it is switched off or not installed."""
        if not getattr(self,'watcher_to_restart',False):return
        self.watcher_to_restart=False
        from . import background_watch
        try:
            if background_watch.switched_on(self.loc.data):background_watch.start(self.loc)
        except Exception:  # noqa: BLE001 - the login item starts it at the next login
            pass

    def show_copy_warnings(self):
        """6.6.8 (F52): say on the first screen when another copy is open, or when this copy is not
        the one that installed this version (Install / update would stop on it)."""
        from . import setup_copy
        lines=[]
        other=setup_copy.other_copy_warning(self.other_copy)
        if other:lines.append(other)
        if setup_copy.differs_from_installed(self.loc):
            lines.append(setup_copy.different_copy_warning(self.loc,self.engine.state))
        # 8.0.2 (Mac): a control panel Setup had to close says so here (the person's browser tab stopped answering)
        from . import helper_guard
        stopped=helper_guard.stopped_note(getattr(self,'stopped_helpers',None) or {})
        if stopped:lines.append(stopped)
        self.copy_warning.setText('\n'.join(lines));self.copy_warning.setVisible(bool(lines))


    def page(self, title, subtitle, spacing=16, scroll=False):
        widget = QWidget(); layout = QVBoxLayout(widget); layout.setContentsMargins(0, 6, 0, 0); layout.setSpacing(spacing)
        widget.title_label = label(title, 'title'); widget.subtitle_label = label(subtitle, 'subtitle')
        layout.addWidget(widget.title_label); layout.addWidget(widget.subtitle_label)
        if scroll:
            # 6.6.7 (F36): on a short screen the page scrolls instead of squeezing its list away.
            holder = QScrollArea(); holder.setWidgetResizable(True); holder.setFrameShape(QFrame.NoFrame)
            holder.setWidget(widget)
            holder.title_label = widget.title_label; holder.subtitle_label = widget.subtitle_label
            self.pages.addWidget(holder)
        else:
            self.pages.addWidget(widget)
        return layout

    def update_steps(self, index=None):
        index = self.pages.currentIndex() if index is None else index
        if index == PAGE_DIAGNOSTICS: return  # Diagnostics keeps the step it was opened from.
        current = {PAGE_CHOOSE: 1, PAGE_REVIEW: 1, PAGE_PROGRESS: 2, PAGE_FINISH: 3, PAGE_UNINSTALL: 1}.get(index, 1)
        if self.mode == 'uninstall':
            names = ['Choose', 'Remove']; current = min(current, 2)
        elif self.mode == 'move':
            names = ['Choose', 'Move']; current = 2 if index == PAGE_MOVE_CHECK else 1
        else:
            names = ['Choose', 'Install / update', "What's left"]
        marks = [('✓' if i + 1 < current else '●' if i + 1 == current else '○') + '  ' + name for i, name in enumerate(names)]
        self.steps.setText('      ─────      '.join(marks))

    # ----- 1. Choose --------------------------------------------------------------------------------

    def build_choices(self):
        layout=self.page('Choose apps and projects',
                         'Tick the projects to install or update. Setup backs up each project before changing it; '
                         'existing memories, settings and search data are kept.',spacing=10,scroll=True)
        self.choose_page=self.pages.widget(self.pages.count()-1)
        self.copy_warning=label('','attention_status');self.copy_warning.hide();layout.addWidget(self.copy_warning)
        # 7.3.0: where to keep projects, said once to someone with no project set up yet.
        from . import project_places
        self.where_row=QWidget();where=QHBoxLayout(self.where_row);where.setContentsMargins(0,0,0,0);where.setSpacing(10)
        self.where_note=label(project_places.recommendation(self.loc.home,self.loc.system),'muted');where.addWidget(self.where_note,1)
        self.where_button=button('Create it',self.create_projects_folder)
        self.where_button.setToolTip('Make the Projects folder in your home folder. Nothing else changes.')
        where.addWidget(self.where_button);layout.addWidget(self.where_row)
        self.where_row.setVisible(not finish_steps.registry(self.engine.state))
        self.where_button.setVisible(not project_places.recommended(self.loc.home,self.loc.system).is_dir())
        self.checkboxes={};self.host_details={}
        apps=QHBoxLayout();apps.setSpacing(18)
        apps.addWidget(label('Apps','section',False))
        for host in self.hosts:
            choice=QCheckBox(host.name);choice.setObjectName('host_'+host.key)
            choice.setEnabled(host.detected);choice.setChecked(host.detected)
            choice.setToolTip(self.host_evidence(host));self.checkboxes[host.key]=choice;apps.addWidget(choice)
            choice.toggled.connect(self.update_project_count)
            detail=label(self.host_evidence(host),'muted');detail.hide();self.host_details[host.key]=detail
        apps.addStretch()
        self.locate_button=button('Find an app…',self.locate_tool);self.locate_button.setToolTip('Choose an app Setup did not find.')
        apps.addWidget(self.locate_button);layout.addLayout(apps)
        head=QHBoxLayout();head.setSpacing(14)
        self.projects_heading=label('Projects','section',False);head.addWidget(self.projects_heading)
        self.discovery_note=label('Finding your projects…','muted');head.addWidget(self.discovery_note,1)
        layout.addLayout(head)
        self.projects_table=QTreeWidget();self.projects_table.setObjectName('projects')
        self.projects_table.setHeaderLabels(['Project','Installed','Apps','Cowork saving','Claude Code saving','Setup will'])
        if self.loc.system=='Linux':self.projects_table.setColumnHidden(3,True)   # Linux: no Cowork
        self.projects_table.setRootIsDecorated(False)
        self.projects_table.setAlternatingRowColors(False);self.projects_table.setUniformRowHeights(True)
        # 7.4.1: drag a column's edge to widen it, a long project name for example. The columns are fitted
        # to their contents once, when the first projects arrive; after that the widths are the person's.
        header=self.projects_table.header();header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True);header.setMinimumSectionSize(48);self.projects_columns_fitted=False
        # 6.6.7 (F36): always room for about three projects, even on a short screen.
        row=self.projects_table.fontMetrics().height()+10
        self.projects_table.setMinimumHeight(row*4+self.projects_table.header().sizeHint().height())
        self.projects_table.itemChanged.connect(self.update_project_count);layout.addWidget(self.projects_table,1)
        # 7.3.0: a project in a risky place says why; Move is offered, nothing moves by itself.
        self.places_row=QWidget();places=QHBoxLayout(self.places_row);places.setContentsMargins(0,0,0,0);places.setSpacing(10)
        self.places_note=label('','attention_status');places.addWidget(self.places_note,1)
        self.places_button=button('Move…',self.show_move);places.addWidget(self.places_button)
        self.places_row.hide();layout.addWidget(self.places_row)
        # 7.8.0: the buttons wrap onto a second line on a small screen instead of pushing the page sideways.
        tools=FlowRow(spacing=10);self.tools_row=tools
        self.missing_project_button=button('Add a project folder…',self.add_project);tools.addWidget(self.missing_project_button)
        self.refresh_button=button('Refresh list',self.refresh_list);tools.addWidget(self.refresh_button)
        # 7.6.0: projects whose folders are gone (moved or deleted) can be forgotten here.
        self.forget_button=button('Forget missing projects…',self.forget_missing_projects);tools.addWidget(self.forget_button)
        self.forget_button.setToolTip('Removes projects whose folder is gone from Setup\'s list. No memory is touched.')
        self.forget_button.hide()
        tools.add_stretch()
        self.cowork_button=button('Cowork saving…',self.open_cowork_trust)
        self.cowork_button.setToolTip('Choose, per project, whether Cowork may save without asking.')
        tools.addWidget(self.cowork_button)
        if self.loc.system=='Linux':self.cowork_button.hide()   # Linux: no Cowork (no Claude desktop app there)
        self.claude_saving_button=button('Claude Code saving…',self.open_claude_trust)
        self.claude_saving_button.setToolTip('Choose, per project, whether Claude Code may save without asking.')
        tools.addWidget(self.claude_saving_button)
        self.openclaw_saving_button=button('OpenClaw saving…',self.open_openclaw_trust)
        self.openclaw_saving_button.setToolTip('Choose, per project, whether OpenClaw may save without asking.')
        tools.addWidget(self.openclaw_saving_button)
        if self.loc.system=='Linux':self.openclaw_saving_button.hide()   # Linux: OpenClaw is not offered (self.hosts says why)
        # 7.2.1: a private project is never given to other apps or to Cowork.
        self.private_button=button('Private projects…',self.open_private_projects)
        self.private_button.setToolTip('Choose which projects only their own Claude Code and Codex chats may use.')
        tools.addWidget(self.private_button)
        # 7.3.0: families (a project inside another's folder), reads outside them, other memories.
        self.families_button=button('Families…',self.open_families)
        self.families_button.setToolTip('See which projects sit inside others, what they share, and the other memories in their folders.')
        tools.addWidget(self.families_button);layout.addLayout(tools)
        self.search_card_choose=SearchProgressCard(self);self.search_cards.append(self.search_card_choose)
        layout.addWidget(self.search_card_choose)
        self.options_card,options=card();options.setContentsMargins(18,14,18,14)
        pair=QHBoxLayout();pair.setSpacing(28);options.addLayout(pair)
        self.options_pair=pair   # 7.8.0: its two columns stack on a narrow window (resizeEvent)
        left=QVBoxLayout();left.setSpacing(3);pair.addLayout(left,1)
        self.semantic=QCheckBox('Local semantic search (recommended)');self.semantic.setChecked(True);left.addWidget(self.semantic)
        self.semantic_note=label('Finds memories by meaning, on this computer. Installs or reuses Ollama and its public '
                                 'embedding model; no account needed.','muted');left.addWidget(self.semantic_note)
        # 6.6.7: the search model picker (what each model gains and costs on this computer).
        from . import search_model
        self.model_choice=self.initial_model()
        model_row=QHBoxLayout();model_row.setSpacing(10)
        self.model_label=label('','muted');model_row.addWidget(self.model_label,1)
        self.model_button=button('Change…',self.change_search_model)
        self.model_button.setToolTip('Compare the search models: what each finds and what it costs on this computer.')
        model_row.addWidget(self.model_button);left.addLayout(model_row)
        self.semantic.toggled.connect(lambda on:(self.model_label.setEnabled(on),self.model_button.setEnabled(on)))
        self.show_model_choice()
        right=QVBoxLayout();right.setSpacing(3);pair.addLayout(right,1)
        self.cowork_default=QCheckBox('Let Cowork save without asking (recommended)');self.cowork_default.setChecked(True)
        self.cowork_default.toggled.connect(self.update_project_count);right.addWidget(self.cowork_default)
        self.cowork_default_note=label('Cowork saves checkpoints and progress in the selected projects without a prompt. '
                                       'Decisions still need your OK. You can turn it off per project with the Cowork saving… button.','muted')
        right.addWidget(self.cowork_default_note)
        self.claude_default=QCheckBox('Let Claude Code save without asking (recommended)');self.claude_default.setChecked(True)
        self.claude_default.toggled.connect(self.update_project_count);right.addWidget(self.claude_default)
        self.claude_default_note=label('Claude Code saves progress and task records in the selected projects without a prompt. '
                                       'Decisions still need your OK. You can turn it off per project with the Claude Code saving… button.','muted')
        right.addWidget(self.claude_default_note)
        # 7.7.0: OpenClaw (its plugin and memory connection); the person's own switch, as for Claude Code
        from . import openclaw_setup
        self.openclaw_default=QCheckBox(openclaw_setup.CHECKBOX);self.openclaw_default.setChecked(True)
        self.openclaw_default.setObjectName('openclaw_default')
        self.openclaw_default.toggled.connect(self.update_project_count);right.addWidget(self.openclaw_default)
        self.openclaw_default_note=label(openclaw_setup.OPTION_NOTE,'muted');right.addWidget(self.openclaw_default_note)
        # 7.1.1: Claude Code deletes its chat logs after 30 days; kept for a year, older chats can still be opened.
        # Offered only while it is below a year, Setup may change it, and Claude Code is in this run.
        self.claude_logs=QCheckBox(claude_logs.CHECKBOX);self.claude_logs.setChecked(True);right.addWidget(self.claude_logs)
        self.claude_logs_note=label('','muted');right.addWidget(self.claude_logs_note)
        self.claude_logs_state=None;self.claude_logs_run={}
        # 7.2: Project Memory search (read-only) in the other AI apps found on this computer.
        # 7.2.1: unticked until the person chooses (7.2.0 started ticked, giving the apps found every project).
        self.search_apps=QCheckBox(search_connector.CHECKBOX);self.search_apps.setChecked(False);right.addWidget(self.search_apps)
        self.search_apps_note=label('','muted');right.addWidget(self.search_apps_note)
        self.search_apps_found=None;self.search_connector_run={}
        layout.addWidget(self.options_card)
        # 7.8.0: the line beside the button says what Connect apps only does, before it runs (it wraps when long).
        bottom=QHBoxLayout();bottom.setSpacing(18);self.project_count=label('No projects selected','muted');bottom.addWidget(self.project_count,1)
        self.next_button=button('Install / update',self.begin_selected_setup,True);bottom.addWidget(self.next_button);layout.addLayout(bottom)

    def refresh_list(self):
        """7.8.0: Refresh list says it looked once the list is read again, even when nothing in it changed."""
        self.refresh_clicked=True;self.refresh_projects()

    def full_check_running(self):
        return bool(getattr(self,'full_check_on',False))   # set while Diagnostics' full check runs (full_check_switch)

    def enable_next(self):
        """7.8.0: Install / update can be clicked unless a Setup step or the full check is running. While the full
        check runs, the button is off and the line beside it says why (update_project_count)."""
        self.next_button.setEnabled(not self.full_check_running() and not (self.job and self.job.isRunning()))
        self.update_project_count()

    def refreshed(self):
        self.refresh_button.setEnabled(True)
        self.restart_watcher()   # 8.0.2 (Mac): the one Setup stopped when it opened, after the first look
        # 7.8.0: a tick only when the list was read again. When it was not, the list's line says so and why, and
        # the button says it too (it showed "Refreshed" with a tick over the reason).
        problem=getattr(self,'refresh_problem',None)
        if problem:
            self.discovery_note.setText('The project list could not be read again ('+str(problem).rstrip('.')+
                                        '). The list shown may be out of date.')
        if getattr(self,'refresh_clicked',False):
            self.refresh_clicked=False;flash(self.refresh_button,'Could not refresh' if problem else 'Refreshed ✓')

    def refresh_projects(self):
        if self.job and self.job.isRunning():return
        if self.project_job and self.project_job.isRunning():return
        # 7.6.0: read Setup's project list again, so a change made outside this window (another
        # Setup, a Move, a script) shows here instead of the list this window read when it opened.
        self.refresh_problem=None
        try:
            self.engine.reload_state()
        except SetupError as error:
            self.refresh_problem=str(error)   # the list this window has stays, and its line says so (refreshed)
        self.claude_logs_state=None   # 7.1.1: read Claude Code's chat-log setting again with the list
        self.search_apps_found=None   # 7.2: and look for the other AI apps again
        previous={self.projects_table.topLevelItem(i).data(0,Qt.UserRole).path:self.projects_table.topLevelItem(i).checkState(0)==Qt.Checked for i in range(self.projects_table.topLevelItemCount())}
        state=dict(self.engine.state);extra=list(self.extra_projects)
        self.refresh_button.setEnabled(False);self.next_button.setEnabled(False);self.discovery_note.setText('Finding your projects…')
        self.project_job=Job(lambda emit,cancel:self.find_projects(state,extra,emit,cancel),self)
        # 6.6.8 (F53): what Setup waits for (a macOS folder-access prompt) shows where the list appears.
        self.project_job.progress.connect(lambda stage,message,percent:self.discovery_note.setText(message))
        self.project_job.done.connect(lambda result:self.projects_discovered(result,previous))
        self.project_job.failed.connect(lambda code,message,remedy,action:setattr(self,'refresh_problem',message))
        self.project_job.finished.connect(self.refreshed)
        self.project_job.finished.connect(self.enable_next)
        self.project_job.start()

    def missing_projects(self):
        """Rows Setup knows whose folder is gone (not a folder macOS has not let Setup look into)."""
        known={os.path.normcase(key) for key in (self.engine.state.get('projects') or {})}
        return [p for p in self.project_rows if os.path.normcase(p.path) in known and not Path(p.path).exists()]

    def confirm_forget(self, missing):
        box=QMessageBox(self);box.setWindowTitle('Forget missing projects');box.setIcon(QMessageBox.Question)
        box.setText('Setup will forget '+('this project' if len(missing)==1 else f'these {len(missing)} projects')+
                    ': the folder is not there any more. Its memory is not touched. If you moved a project, '
                    'choose Move in at its new place instead (Move tab).')
        box.setDetailedText('\n'.join(f'{p.name}: {p.path}' for p in missing))
        yes=box.addButton('Forget',QMessageBox.AcceptRole);box.addButton('Not now',QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is yes

    def forget_missing_projects(self):
        from .project_links import forget_missing
        missing=self.missing_projects()
        if not missing or not self.confirm_forget(missing):return
        forgotten=forget_missing(self.loc,[p.path for p in missing])
        # 7.8.0: said once the list is read again (the rows simply vanishing was the only sign).
        count=len(forgotten) if isinstance(forgotten,(list,tuple,set)) else len(missing)
        self.after_refresh_note=(f'Forgot {count} project{"s" if count!=1 else ""} whose folder is gone. No memory was touched.'
                                 if count else 'Nothing was forgotten: those folders are there again.')
        self.engine.reload_state();self.refresh_projects()

    def ask_folder_access(self, paths, emit, cancel, after):
        """6.6.8 (F53): on a Mac, ask once per Desktop, Documents or Downloads folder that holds a
        project, saying what Setup waits for while macOS shows its prompt. Other systems: nothing."""
        if self.loc.system!='Darwin':return {}
        from . import folder_access
        answers=folder_access.ask(paths,self.loc.home,emit=emit,cancel=cancel,probe=self.folder_probe,after=after,
                                  skip={f for f,a in self.folder_answers.items() if a=='allowed'})
        self.folder_answers.update(answers)
        return answers

    def find_projects(self, state, extra, emit, cancel):
        from . import folder_access
        answers={}
        def ask(paths):answers.update(self.ask_folder_access(paths,emit,cancel,'Finding your projects…'))
        rows,warnings=discover_projects(self.loc,state,extra=extra,before_inspect=ask)
        denied=[folder_access.denied_line(folder) for folder,answer in answers.items() if answer=='denied']
        return rows,list(warnings)+denied

    def projects_discovered(self, result, previous=None):
        self.project_rows,warnings=result;previous=previous or {};self.projects_table.blockSignals(True);self.projects_table.clear()
        self.project_rows=family_order(self.project_rows)   # 7.3.0: each child right under its parent
        known=finish_steps.registry(self.engine.state)
        # 7.8.0: a folder added by hand is matched by its normalised path: a folder dialog on Windows gives forward
        # slashes where the rows have backslashes, so the added row was never found (and never ticked).
        from .system import path_key
        extra={path_key(p) for p in self.extra_projects}
        for project in self.project_rows:
            entry=known.get(os.path.normcase(project.path))
            installed=project.version or ('—' if project.action=='Install' else 'Unknown')
            item=QTreeWidgetItem([project.name,installed,finish_steps.apps_text(entry),'','',''])
            item.setIcon(0,self.style().standardIcon(QStyle.SP_DirIcon))
            item.setData(0,Qt.UserRole,project);item.setToolTip(0,project.path+'\n'+project.detail)
            item.setToolTip(5,project.detail)
            item.setFlags(item.flags()|Qt.ItemIsUserCheckable)
            if not project.selectable:item.setFlags(item.flags()&~Qt.ItemIsEnabled)
            selected=previous.get(project.path,project.recommended or path_key(project.path) in extra)
            item.setCheckState(0,Qt.Checked if selected and project.selectable else Qt.Unchecked);self.projects_table.addTopLevelItem(item)
        self.projects_table.blockSignals(False)
        if self.project_rows and not self.projects_columns_fitted:
            self.projects_columns_fitted=True
            for column in range(1,5):self.projects_table.resizeColumnToContents(column)
            self.projects_table.setColumnWidth(0,min(max(self.projects_table.sizeHintForColumn(0)+24,240),440))
            # 7.8.0: and to the window, so the table does not scroll sideways at first: the name column gives way
            # first (never below 240) and Setup will keeps room; every edge can still be dragged.
            over=sum(self.projects_table.columnWidth(c) for c in range(5))+140-(self.width()-90)
            if over>0:self.projects_table.setColumnWidth(0,max(240,self.projects_table.columnWidth(0)-over))
        self.show_inside()
        self.show_places()
        self.forget_button.setVisible(bool(self.missing_projects()))
        found=len(self.project_rows)
        note=getattr(self,'after_refresh_note',None);self.after_refresh_note=None   # 7.8.0: what a click just did
        added=getattr(self,'added_folder',None);self.added_folder=None
        if added:
            # 7.8.0: what Add a project folder did, said once its row is known: ticked only when it is, else why not.
            row=next((p for p in self.project_rows if path_key(p.path)==path_key(added)),None)
            name=row.name if row is not None else Path(added).name
            note=(f'Added {name} to the list, ticked.' if row is not None and row.selectable else
                  f'Added {name} to the list. It is not ticked: {row.detail}' if row is not None else
                  f'{name} could not be added to the list.')
        self.discovery_note.setText((note+' ' if note else '')+(' '.join(warnings) if warnings else (
            f'{found} project{"s" if found!=1 else ""} found. Updates are ticked for you; tick any others you want.' if found else
            'No projects found yet. Use Add a project folder…, or connect the apps now and add projects later.')))
        self.update_project_count()
        self.refresh_search_progress()
        if self.mode=='move':self.refresh_move()

    def show_places(self):
        """7.3.0: the projects in risky places, in plain words, with Move offered."""
        from . import project_places
        try:
            found=project_places.risky([p for p in self.project_rows if p.selectable or p.version],self.loc.home,self.loc.system)
        except Exception:   # never in the way of setting up
            found=[]
        for i in range(self.projects_table.topLevelItemCount()):
            item=self.projects_table.topLevelItem(i);project=item.data(0,Qt.UserRole)
            reason=next((r for row,r in found if row is project),None)
            if reason:item.setToolTip(0,item.toolTip(0)+'\n'+reason)
        if found:
            self.places_note.setText(' '.join(f'{row.name}: {reason}' for row,reason in found[:3])
                                     +(f' (and {len(found)-3} more: see each project’s tip)' if len(found)>3 else '')
                                     +' Nothing moves by itself.')
        self.places_row.setVisible(bool(found))
        self.where_row.setVisible(not finish_steps.registry(self.engine.state))

    def create_projects_folder(self):
        from . import project_places
        try:
            path,made=project_places.create(self.loc.home,self.loc.system)
        except OSError as error:
            self.where_note.setText(f'The Projects folder could not be made: {error}');return
        self.where_button.hide()
        self.where_note.setText(f'{"Made" if made else "Found"} {path}. Make a folder inside it for each project, then use '
                                'Add a project folder… (it opens there).')

    def show_inside(self):
        """7.3.0: a project inside another listed project's folder is its child: the row says so."""
        paths=[(os.path.normcase(os.path.abspath(p.path)),p) for p in self.project_rows]
        for i in range(self.projects_table.topLevelItemCount()):
            item=self.projects_table.topLevelItem(i);project=item.data(0,Qt.UserRole)
            mine=os.path.normcase(os.path.abspath(project.path))
            parents=[(key,p) for key,p in paths if key!=mine and mine.startswith(key.rstrip(os.sep)+os.sep)]
            if parents:
                parent=max(parents,key=lambda pair:len(pair[0]))[1]
                item.setText(0,'    '*min(3,len(parents))+f'↳ {project.name}  ·  inside {parent.name}')
                item.setToolTip(0,project.path+'\n'+project.detail+f'\nInside {parent.name}: they form a family (Families…).')

    def action_text(self, project, checked):
        # 6.7.5: moved out, or copied here without Move in: the Move tab handles it.
        if not project.selectable:return {'Moved out':'Moved out','Move in':'Move in (Move tab)'}.get(project.action,'Needs attention')
        if not checked:return 'Skip'
        if project.action=='Update':return f'Update to {ENGINE_VERSION}'
        return ACTION_TEXT.get(project.action,project.action)

    def update_project_count(self,*args):
        if not hasattr(self,'next_button'):return
        cowork=self.cowork_selected();claude=self.claude_selected();count=0
        known=finish_steps.registry(self.engine.state)
        self.projects_table.blockSignals(True)
        try:
            for i in range(self.projects_table.topLevelItemCount()):
                item=self.projects_table.topLevelItem(i);project=item.data(0,Qt.UserRole)
                checked=item.checkState(0)==Qt.Checked and project.selectable;count+=checked
                entry=known.get(os.path.normcase(project.path))
                item.setText(3,finish_steps.saving_text(entry,cowork_selected=cowork,
                    default_on=self.cowork_default.isChecked(),project_selected=checked))
                item.setText(4,finish_steps.claude_saving_text(entry,claude_selected=claude,
                    default_on=self.claude_default.isChecked(),project_selected=checked))
                item.setText(5,self.action_text(project,checked))
        finally:
            self.projects_table.blockSignals(False)
        self.cowork_default.setVisible(cowork and self.mode!='uninstall');self.cowork_default_note.setVisible(cowork and self.mode!='uninstall')
        self.claude_default.setVisible(claude and self.mode!='uninstall');self.claude_default_note.setVisible(claude and self.mode!='uninstall')
        openclaw=self.openclaw_selected()
        self.openclaw_default.setVisible(openclaw and self.mode!='uninstall')
        self.openclaw_default_note.setVisible(openclaw and self.mode!='uninstall')
        offer=claude and self.mode!='uninstall' and self.claude_logs_offer()
        self.claude_logs.setVisible(offer);self.claude_logs_note.setVisible(offer)
        apps=self.mode!='uninstall' and self.search_apps_offer()
        self.search_apps.setVisible(bool(apps));self.search_apps_note.setVisible(bool(apps))
        # 7.8.0: Connect apps only is explained next to it before it runs (it once ran by accident and was stopped).
        self.project_count.setText(f'{count} project{"s" if count!=1 else ""} selected' if count else CONNECT_APPS_ONLY)
        if self.mode!='uninstall':
            self.next_button.setText(f'Install / update {count} project{"s" if count!=1 else ""}' if count else 'Connect apps only')
            self.next_button.setToolTip('' if count else CONNECT_APPS_ONLY)
        if self.full_check_running():
            # 7.8.0: while the full check runs, Install / update is off and says why, here and on the button
            self.project_count.setText(FULL_CHECK_BUSY);self.next_button.setToolTip(FULL_CHECK_BUSY)

    def claude_logs_offer(self):
        """7.1.1: whether the first page offers to keep Claude Code's chat logs for a year (read once per list)."""
        if self.claude_logs_state is None:
            try:
                self.claude_logs_state=claude_logs.status(self.loc,self.engine.state)
            except Exception:   # never in the way of setting up: no offer when it cannot be read
                self.claude_logs_state={'state':'error'}
            if self.claude_logs_state.get('state')=='offer':
                self.claude_logs_note.setText(claude_logs.offer_note(self.claude_logs_state))
        return self.claude_logs_state.get('state')=='offer'

    def search_apps_offer(self):
        """7.2: the other AI apps Setup can add the search connector to that do not have it yet (read once per list)."""
        if self.search_apps_found is None:
            try:
                st=search_connector.status(self.loc,self.engine.state)
                self.search_apps_found=list(st['available'])
            except Exception:   # never in the way of setting up: no offer when it cannot be read
                self.search_apps_found=[]
            if self.search_apps_found:
                self.search_apps_note.setText(search_connector.offer_note(self.search_apps_found))
        return self.search_apps_found

    def initial_model(self):
        """The model Setup uses: the one chosen before; on a first installation the one suggested
        for this computer when it is clearly better there; else the quick default."""
        from . import search_model
        chosen=search_model.chosen(self.engine.state)
        if chosen:return chosen
        if not self.engine.state.get('semantic_search'):
            advice=search_model.recommendation(search_model.this_computer())
            if advice['preselect']:return advice['suggested']
        return search_model.DEFAULT_MODEL

    def show_model_choice(self):
        from .search_model import BY_ID
        info=BY_ID[self.model_choice]
        self.model_label.setText(f'Search model: {info["name"]} · {info["tagline"]} ({info["download_gb"]} GB download)')

    def change_search_model(self):
        from .model_dialog import SearchModelDialog
        from .search_model import BY_ID
        measured=(self.engine.state.get('search_model') or {}).get('measurements') or {}
        dialog=SearchModelDialog(self.loc,self.model_choice,self,measured=measured)
        if dialog.exec()==QDialog.Accepted and dialog.choice in BY_ID:
            self.model_choice=dialog.choice;self.engine.reload_state();self.show_model_choice()

    def cowork_selected(self):
        box=self.checkboxes.get('cowork')
        return bool(box and box.isChecked() and box.isEnabled())

    def claude_selected(self):
        box=self.checkboxes.get('claude-code')
        return bool(box and box.isChecked() and box.isEnabled())

    def openclaw_selected(self):
        box=self.checkboxes.get('openclaw')
        return bool(box and box.isChecked() and box.isEnabled())

    def open_openclaw_trust(self):
        from .openclaw_trust_dialog import OpenClawSavingDialog
        OpenClawSavingDialog(self.loc,self).exec()
        # The dialog writes Setup's state directly; never save a stale copy later.
        self.engine.reload_state();self.update_project_count();self.refresh_openclaw()

    def open_claude_trust(self):
        from .claude_trust_dialog import ClaudeCodeSavingDialog
        ClaudeCodeSavingDialog(self.loc,self).exec()
        # The dialog writes Setup's state directly; never save a stale copy later.
        self.engine.reload_state();self.update_project_count()

    def open_cowork_trust(self):
        from .cowork_trust_dialog import CoworkTrustDialog
        CoworkTrustDialog(self.loc,self).exec()
        # The dialog writes Setup's registry directly; never save a stale copy later.
        self.engine.reload_state();self.update_project_count()

    def add_project(self):
        from . import project_places
        start=project_places.start_folder(self.loc.home,self.loc.system)   # 7.3.0: the Projects folder when there is one
        path=QFileDialog.getExistingDirectory(self,'Select a project folder',str(start))
        if not path:return
        # 7.8.0: the folder as this system spells it (a folder dialog on Windows gives forward slashes, and may
        # leave a separator at the end), so it is the same folder as its row in the list.
        path=os.path.normpath(path)
        # 7.8.0: the click says what it did: added and ticked (once the list is read again), or already listed.
        key=os.path.normcase(os.path.abspath(path))
        for i in range(self.projects_table.topLevelItemCount()):
            item=self.projects_table.topLevelItem(i);project=item.data(0,Qt.UserRole)
            if os.path.normcase(os.path.abspath(project.path))==key:
                if project.selectable:item.setCheckState(0,Qt.Checked)
                flash(self.missing_project_button,'Already in the list, ticked ✓' if project.selectable else 'Already in the list')
                return
        if path not in self.extra_projects:self.extra_projects.append(path)
        # Whether it is ticked is said once its row is known (projects_discovered): a folder that cannot be
        # selected is added but not ticked, and the line says why.
        self.added_folder=path
        flash(self.missing_project_button,'Added ✓');self.refresh_projects()

    def locate_tool(self):
        dialog=QDialog(self);dialog.setWindowTitle('Find an app');layout=QVBoxLayout(dialog)
        layout.addWidget(label('Choose the app Setup did not find:','subtitle'))
        # 6.7.4: the Uninstall page has its own boxes; the app found is ticked on the page in use.
        boxes=self.remove_checkboxes if self.mode=='uninstall' else self.checkboxes
        picks={}
        for host in self.hosts:
            picks[host.key]=button(host.name,lambda checked=False,h=host:self.locate_from(h,boxes,picks[h.key]))
            layout.addWidget(picks[host.key])
        layout.addWidget(button('Done',dialog.accept));dialog.exec()

    def locate_from(self, host, boxes, widget):
        """7.8.0: an app chosen in Find an app says so on its button; it is ticked on the page in use."""
        if self.locate(host,boxes[host.key],self.host_details[host.key]):
            show_done(widget,f'{host.name}: chosen and ticked')

    def begin_selected_setup(self):
        try:
            if self.search_running_warning():return   # 6.7.1 (W29): one preparation of notes at a time
            if self.review() is False:return
            if self.mode!='uninstall':self.start_install()
        except SetupError as error:
            QMessageBox.critical(self, 'Setup needs attention',
                                 f'{error}\n\n{error.remedy}\n\nDetails: {error.code}')
        except Exception as error:
            # A Qt signal exception otherwise only reaches stderr, which a
            # windowed application hides, leaving an apparently dead button.
            QMessageBox.critical(self, 'Setup needs attention',
                                 f'Setup could not start. Your selections are kept.\n\n'
                                 f'Details: {type(error).__name__}: {error}')

    def build_review(self):
        layout = self.page('Ready when you are.', 'Review what setup will do before making changes.')
        frame, body = card(); self.summary = label(''); body.addWidget(self.summary)
        layout.addWidget(frame)
        self.review_notice = label('Setup checks existing components and reuses healthy ones. Changed engine or runtime files require the full tests. A host may request trust when its hook definition changes.', 'subtitle')
        layout.addWidget(self.review_notice); layout.addStretch()
        row = QHBoxLayout(); self.review_back = button('← Back', self.back_from_review); row.addWidget(self.review_back); row.addStretch()
        self.install_button = button('Install', self.start_install, True); row.addWidget(self.install_button); layout.addLayout(row)

    def back_from_review(self):
        # 6.7.4: removal is reviewed from the Uninstall tab's own page, so Back returns there.
        self.pages.setCurrentIndex(PAGE_UNINSTALL if self.mode == 'uninstall' else PAGE_CHOOSE)

    # ----- 2. Install / update ----------------------------------------------------------------------

    def build_progress(self):
        layout = self.page('Setting things up.', 'You can follow every stage here. Setup keeps its progress if something needs attention.')
        self.stage_name = label('Preparing', 'subtitle'); layout.addWidget(self.stage_name)
        self.percent_label = label('', 'title'); layout.addWidget(self.percent_label)
        self.progress = QProgressBar(); self.progress.setTextVisible(False); layout.addWidget(self.progress)
        self.progress_detail = label('', 'muted'); layout.addWidget(self.progress_detail)
        # Windows build 2: the long-paths step gets its own large, plain card with the button in it.
        self.long_paths_card = QFrame(); self.long_paths_card.setObjectName('attention')
        attention = QVBoxLayout(self.long_paths_card); attention.setContentsMargins(26, 22, 26, 22); attention.setSpacing(12)
        attention.addWidget(label(long_paths.TITLE, 'attention_title'))
        attention.addWidget(label(long_paths.BODY, 'attention_body'))
        self.long_paths_status = label('', 'attention_status'); self.long_paths_status.hide(); attention.addWidget(self.long_paths_status)
        action_row = QHBoxLayout(); action_row.setSpacing(14)
        self.error_long_paths = button('Turn on long paths', self.turn_on_long_paths); self.error_long_paths.setObjectName('big')
        _restyle(self.error_long_paths)  # The larger font must size the button, not only paint it.
        action_row.addWidget(self.error_long_paths); action_row.addWidget(label(long_paths.HINT, 'attention_body', wrap=False)); action_row.addStretch()
        attention.addLayout(action_row)
        attention.addWidget(label(long_paths.WORK_NOTE, 'attention_note'))
        self.long_paths_card.hide(); layout.addWidget(self.long_paths_card)
        frame,body=card();self.stage_checks={}
        for key,title in [('files','Prepare memory files'),('tests','Check the memory engine'),('search','Set up local search'),('integrations','Connect your apps'),('projects','Back up and update the selected projects'),('vectors','Prepare notes for search by meaning')]:
            item=label('○  '+title);self.stage_checks[key]=(item,title);body.addWidget(item)
        self.seen_stages=set();self.last_progress_stage=None;layout.addWidget(frame);self.stage_frame=frame
        self.activity = QPlainTextEdit(); self.activity.setReadOnly(True); self.activity.hide(); layout.addWidget(self.activity, 1)
        self.details_button=button('Show technical details',self.toggle_activity);layout.addWidget(self.details_button,0,Qt.AlignLeft)
        layout.addStretch()
        # 7.8.0: Stop (it said Pause: the run does not wait to go on; Retry starts it again and reuses what was done).
        row = QHBoxLayout(); row.addStretch(); self.pause = button('Stop setup', self.pause_setup); row.addWidget(self.pause)
        self.pause.setToolTip('Stops at the next safe point: a test, a file step or a project that is in hand is '
                              'finished first. Nothing after that step is changed.')
        # 7.8.0: after a stop, Leave it goes back to the first page; nothing more runs.
        self.leave_button = button('Leave it', self.leave_stopped); self.leave_button.hide(); row.addWidget(self.leave_button)
        self.leave_button.setToolTip('Back to the first page. Nothing more runs; your apps and projects stay as they are now.')
        self.retry_button = button('Retry', self.retry_install, True); self.retry_button.hide(); row.addWidget(self.retry_button)
        self.retry_button.setToolTip('Runs Setup again with the same apps and projects. What is done is kept: projects '
                                     'this run already finished are not done twice.')
        self.error_diagnostics = button('View diagnostics', self.show_diagnostics); self.error_diagnostics.hide(); row.addWidget(self.error_diagnostics)
        self.error_open_app = button('Open app',lambda: self.open_host_by_key(self.last_error_action,self.error_open_app));self.error_open_app.hide();row.addWidget(self.error_open_app)
        layout.addLayout(row)

    def toggle_activity(self):
        # 6.6.8: the button says what a click does next (it used to stay "Show" after showing).
        show=self.activity.isHidden();self.activity.setVisible(show)
        self.details_button.setText('Hide technical details' if show else 'Show technical details')

    # ----- 3. What's left ---------------------------------------------------------------------------

    def build_finish(self):
        layout = self.page("What's left", '', spacing=12)
        self.finish_page=self.pages.widget(self.pages.count()-1)
        self.finish_text=self.finish_page.subtitle_label
        # 6.7.5: which run these results are from (they stay after Setup is closed).
        self.results_when=label('','muted');layout.addWidget(self.results_when)
        scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setFrameShape(QFrame.NoFrame)
        holder=QWidget();self.step_list=QVBoxLayout(holder);self.step_list.setContentsMargins(0,0,6,0);self.step_list.setSpacing(10)
        self.step_projects=Step('projects','Projects updated')
        self.results_button=self.step_projects.add(button('Show details',self.toggle_results))
        self.result_table=QTreeWidget();self.result_table.setHeaderLabels(['Project','Result','Note']);self.result_table.setRootIsDecorated(False)
        self.result_table.header().setSectionResizeMode(0,QHeaderView.ResizeMode.ResizeToContents)
        self.result_table.header().setSectionResizeMode(1,QHeaderView.ResizeMode.ResizeToContents)
        self.result_table.header().setSectionResizeMode(2,QHeaderView.ResizeMode.Stretch)
        self.result_table.setMinimumHeight(150);self.result_table.hide()
        self.result_table.setWordWrap(True)  # 6.6.7 (F48): the note now carries the next step too
        # 6.7.1: and each row is as tall as its note needs, so the next step is never cut off.
        self.result_table.header().sectionResized.connect(lambda index, old, new: index == 2 and self.fit_results(new))
        # 7.6.0: files shared with another place (hard links) stop a project's update; fixed here.
        self.step_links=Step('links','Files shared with another place')
        self.links_button=self.step_links.add(button('Make separate copies',self.make_separate_copies,True))
        self.links_separated=set()
        # 7.6.0: old upgrade backups (about 11 GB on one Mac), the last 3 per project kept, the rest to the Trash.
        self.step_backups=Step('backups','Old upgrade backups')
        self.backups_button=self.step_backups.add(button('Move old backups to the Trash…',self.trash_old_backups,True))
        self.backups_survey=None;self.backups_job=None;self.backups_moved=None
        # 8.3.0: the program files of older versions (about 150 MB each), the last ones kept, the rest to the Trash.
        self.step_old_versions=Step('old_versions','Older versions of Project Memory')
        self.old_versions_button=self.step_old_versions.add(button('Move them to the Trash…',self.trash_old_versions,True))
        self.old_versions_survey=None;self.old_versions_job=None;self.old_versions_moved=None
        # 7.6.0: memory copies a move set aside, offered to the Trash once the person has checked
        self.step_aside=Step('aside','Copies set aside by a move')
        self.aside_button=self.step_aside.add(button('Move them to the Trash…',self.trash_set_aside,True))
        self.aside_survey=None;self.aside_job=None;self.aside_moved=None
        # 7.6.0: a moved project's old place, still named in Codex's settings
        self.step_places=Step('places','Codex\'s settings after a move')
        self.places_button=self.step_places.add(button('Update them…',self.update_old_places,True))
        self.places_done=None
        # 6.6.7 (F41): older Project Memory notes in AGENTS.md / CLAUDE.md; removed only after review.
        self.step_search=Step('search','Search by meaning')
        self.step_notes=Step('notes','Remove older Project Memory notes')
        self.notes_button=self.step_notes.add(button('Review…',self.review_old_notes,True))
        self.notes_keep_button=self.step_notes.add(button('Keep them',self.keep_old_notes))
        self.notes_kept=False;self.notes_removed=[];self.notes_found=[]
        self.step_hooks=Step('hooks','Allow Project Memory in Codex')
        self.hook_button=self.step_hooks.add(button('Check hooks',self.allow_inline_hooks,True))
        self.hook_details_button=self.step_hooks.add(button('What runs?',self.show_inline_hook_details))
        self.step_hooks.add(button('How?',lambda:self.show_connection_help('codex')))
        self.step_plugin=Step('plugin','Import the Cowork plugin')
        self.plugin_button=self.step_plugin.add(button('Show plugin ZIP',self.reveal_plugin,True))
        self.step_plugin.add(button('How?',lambda:self.show_connection_help('cowork')))
        self.plugin_done_button=self.step_plugin.add(button('Done',self.plugin_imported))
        # 7.8.0: what a Done click did when the step stays open (it seemed to do nothing)
        self.plugin_note=label('','muted');self.plugin_note.hide();self.step_plugin.text_box.addWidget(self.plugin_note)
        self.step_saving=Step('saving','Cowork saving')
        self.saving_button=self.step_saving.add(button('Change…',self.change_cowork_saving))
        self.step_claude_saving=Step('claude_saving','Claude Code saving')
        self.claude_saving_change=self.step_claude_saving.add(button('Change…',self.change_claude_saving))
        # 7.1.1: Claude Code's chat logs kept for a year (Claude Code's own setting), or why not.
        self.step_claude_logs=Step('claude_logs','Claude Code chat logs')
        self.claude_logs_keep=self.step_claude_logs.add(button('Keep for a year',self.keep_claude_logs,True))
        self.claude_logs_skip=self.step_claude_logs.add(button('Not now',self.skip_claude_logs))
        self.claude_logs_back=self.step_claude_logs.add(button('Change back…',self.change_back_claude_logs))
        self.claude_logs_status={}
        # 7.2: Project Memory search (read-only) in the person's other AI apps.
        self.step_search_apps=Step('search_apps','Other AI apps can search memory')
        self.search_apps_add=self.step_search_apps.add(button('Add to the apps found',self.add_search_apps,True))
        self.search_apps_choose=self.step_search_apps.add(button('Choose projects…',self.choose_search_projects))
        self.search_apps_copy=self.step_search_apps.add(button('Copy settings for another app',self.copy_search_settings))
        self.search_apps_remove=self.step_search_apps.add(button('Remove…',self.remove_search_apps))
        self.step_statusline=Step('statusline','Review the Claude Code status line')
        self.statusline_button=self.step_statusline.add(button('Review status-line change',self.review_statusline,True))
        # Optional step (6.6.0): Skip lets What's left reach "All done" without a status-line change.
        self.statusline_skip_button=self.step_statusline.add(button('Skip',self.skip_statusline))
        self.statusline_skipped=False
        self.statusline_summary=self.step_statusline.detail
        self.step_chats=Step('chats','Start fresh chats')
        self.open_buttons={'codex':self.step_chats.add(button('Open Codex',lambda:self.open_host_by_key('codex',self.open_buttons['codex']))),
                           'cowork':self.step_chats.add(button('Open Claude',lambda:self.open_host_by_key('cowork',self.open_buttons['cowork'])))}
        self.copy_buttons={}
        for key,text in (('codex','Copy Codex prompt'),('claude-code','Copy Claude Code prompt'),('cowork','Copy Cowork prompt')):
            self.copy_buttons[key]=self.step_chats.add(button(text,lambda checked=False,h=key:self.copy_prompt(h)))
        self.copy_activation_button=self.copy_buttons['cowork']
        self.chats_done_button=self.step_chats.add(button('Done',self.mark_chats_done))
        # 6.7.4: projects whose hooks have not run with the new version yet (Codex, Claude Code).
        self.step_new_version=Step('new_version',finish_steps.NEW_VERSION_TITLE)
        self.new_version_hint=label(finish_steps.CHECK_HINT,'muted');self.step_new_version.text_box.addWidget(self.new_version_hint)
        self.check_prompt_button=self.step_new_version.add(button('Copy check prompt',self.copy_check_prompt,True))
        self.check_prompt_button.setToolTip('Copies a short message to paste into a new chat in that project.')
        self.check_again_button=self.step_new_version.add(button('Check again',self.check_new_version))
        # 7.5.0: every project at once, then one chat per app (or Setup runs that one chat itself).
        self.check_all_button=self.step_new_version.add(button('Check all projects',self.check_all_projects))
        self.check_all_button.setToolTip('Checks every project here without a chat. Then one chat in each app ticks them all.')
        self.run_check_button=self.step_new_version.add(button('Run the check for me',self.run_app_checks))
        self.run_check_button.setToolTip('Runs one short check chat per app through its command line, in the background. Uses a few tokens.')
        self.all_checks=None;self.check_job=None
        # The Control panel icon on the desktop: added or removed here at any time. An optional row, never a step left to
        # do, so it stays out of finish_steps (the checklist the frozen self-test counts) and is laid out after them.
        self.step_desktop_icon=Step('desktop_icon','Control panel icon')
        self.desktop_icon_add=self.step_desktop_icon.add(button('Put it on my desktop',self.put_desktop_icon))
        self.desktop_icon_add.setToolTip('A double-click on it opens the control panel in your browser, without Setup.')
        self.desktop_icon_remove=self.step_desktop_icon.add(button('Remove the desktop icon',self.remove_desktop_icon))
        # 7.7.0: OpenClaw (its plugin, memory connection and saving switch). Shown only when OpenClaw is set up or was
        # chosen, and, like the icon row, kept out of finish_steps (the checklist main.py's frozen self-test counts).
        # 8.0.0: the question "keep a copy of what you and the AI say?" is asked in the control panel, once per project.
        # This optional row says so and opens it; like the icon row it stays out of finish_steps.
        self.step_chat_copy=Step('chat_copy','Keep a copy of your chats?')
        self.chat_copy_open=self.step_chat_copy.add(button('Answer in the control panel',self.open_control_panel))
        self.step_openclaw=Step('openclaw','OpenClaw')
        self.openclaw_change=self.step_openclaw.add(button('OpenClaw saving…',self.open_openclaw_trust))
        self.finish_steps=[self.step_projects,self.step_links,self.step_backups,self.step_old_versions,self.step_aside,self.step_places,self.step_search,self.step_notes,self.step_hooks,self.step_plugin,self.step_saving,
                           self.step_claude_saving,self.step_claude_logs,self.step_search_apps,self.step_statusline,self.step_chats,
                           self.step_new_version]
        self.step_list.addWidget(self.step_projects);self.step_list.addWidget(self.result_table)
        self.search_card_finish=SearchProgressCard(self);self.search_cards.append(self.search_card_finish)
        for step in self.finish_steps[1:]:
            self.step_list.addWidget(step)
            if step is self.step_search:self.step_list.addWidget(self.search_card_finish)
        self.step_list.addWidget(self.step_openclaw);self.step_openclaw.hide()
        self.step_list.addWidget(self.step_chat_copy);self.step_chat_copy.hide()
        self.step_list.addWidget(self.step_desktop_icon);self.step_desktop_icon.hide()
        self.step_list.addStretch();scroll.setWidget(holder);layout.addWidget(scroll,1)
        # After an Install / update: the box beside Close. Closing Setup with it ticked puts the icon on the desktop.
        self.desktop_icon_box=QCheckBox(desktop_icon.CHECKBOX);self.desktop_icon_box.setChecked(True)
        self.desktop_icon_box.setObjectName('desktop_icon_box')
        self.desktop_icon_box.setToolTip('When you close Setup, it puts Project Memory Control Panel on your desktop. '
                                         'Double-click it to open the control panel without opening Setup.')
        icon_row=QHBoxLayout();icon_row.addStretch();icon_row.addWidget(self.desktop_icon_box)
        self.desktop_icon_box.hide();layout.addLayout(icon_row)
        row=QHBoxLayout();row.addWidget(button('Check setup again',self.show_diagnostics))
        self.log_link=button('See how long each step took',self.show_setup_log);self.log_link.setObjectName('link');row.addWidget(self.log_link)
        row.addStretch()
        # 6.7.4: this page stays the Setup tab's page after a run; this starts another.
        self.again_button=button('Run Setup again',self.run_setup_again);row.addWidget(self.again_button)
        self.again_button.setToolTip('Back to the first page to choose apps and projects again. These results stay '
                                     'one click away under Setup.')
        self.close_button=button('Close',self.close);row.addWidget(self.close_button);layout.addLayout(row)

    def refresh_rollback(self, removing=None):
        """6.7.2: the Uninstall page offers going back when an earlier version is kept."""
        removing=self.mode=='uninstall' if removing is None else removing
        try:
            from .rollback import plan as rollback_plan
            self.rollback_review=rollback_plan(self.loc) if removing else None
        except Exception:
            self.rollback_review=None
        review=self.rollback_review
        if not review or not review.get('to'):
            self.rollback_card.hide();return
        target=review['to']
        self.rollback_title.setText(f'Go back to Project Memory {target}')
        self.rollback_text.setText(f'If {VERSION} broke something or works less well for you, go back to {target}. '
                                   'Everything saved since the update stays.' if review.get('available') else
                                   review.get('reason') or 'Going back is not possible here.')
        self.rollback_button.setText(f'Go back to {target}…');self.rollback_button.setEnabled(bool(review.get('available')))
        self.rollback_card.show()

    def show_rollback(self):
        from .rollback_dialog import RollbackDialog
        dialog=RollbackDialog(self.loc,self,plan=getattr(self,'rollback_review',None));dialog.exec()
        # 6.7.4: once this computer is back on the earlier version, this window's results are out of date.
        if getattr(dialog,'completed',False):self.results_selection=None;self.forget_results()
        self.engine=Engine(self.loc);self.refresh_rollback()

    def end_run_log(self, outcome, detail=None, projects=()):
        """6.7.2: close and keep this run's setup log (never fails the run)."""
        log=getattr(self,'run_log',None)
        if log is None or log.ended is not None:return
        try:
            log.finish(outcome,detail,projects);log.save(self.hosts)
        except Exception:
            pass

    def show_setup_log(self):
        from .setup_log_dialog import SetupLogDialog
        SetupLogDialog(self.loc,self).exec()

    def build_diagnostics(self):
        layout = self.page('Let’s check your setup.', 'Checks run on this computer. Project and host access are verified separately during activation.')
        self.diagnostic_text = QTextEdit(); self.diagnostic_text.setReadOnly(True); layout.addWidget(self.diagnostic_text, 1)
        self.diagnostic_report = ''
        row = QHBoxLayout(); self.diagnostic_back = button('← Back', self.back_from_diagnostics); row.addWidget(self.diagnostic_back)
        self.diagnostic_back.setToolTip('Return to your previous screen after these checks finish. Your selections and progress are kept.')
        self.diagnostic_run = button('Run checks', self.run_diagnostics, True); row.addWidget(self.diagnostic_run)
        # 7.8.0: Copy and Save say what they did ("Copied", "Saved to Downloads/..."); they showed no sign before.
        self.copy_report_button = button('Copy report', self.copy_report); row.addWidget(self.copy_report_button)
        self.save_report_button = button('Save report…', self.save_report); row.addWidget(self.save_report_button)
        row.addWidget(button('Last setup log', self.show_setup_log)); row.addStretch(); layout.addLayout(row)
        self.report_saved = label('', 'muted'); self.report_saved.hide(); layout.addWidget(self.report_saved)
        # 7.8.0: the install check is the quick one; the full check (every engine test, as the test machines run
        # them) runs here on request, in the background: Setup stays open to look around, but Install / update and
        # Finish now wait for it (its tests are timed, and fail beside heavy work).
        row = QHBoxLayout(); self.full_check_job = None
        self.full_check_button = button('Run the full check', self.toggle_full_check); row.addWidget(self.full_check_button)
        self.full_check_button.setToolTip('Runs every engine test on this computer in disposable projects, about 15 to 25 '
                                          'minutes on a slower PC. Nothing is changed. Install / update and Finish now '
                                          'wait until it has finished.')
        self.full_check_note = label('', 'muted'); row.addWidget(self.full_check_note, 1); layout.addLayout(row)

    def build_uninstall(self):
        """6.7.4: the Uninstall tab's own page, two cards close together under the title.

        It used to borrow the Choose page and hide most of it, which left big gaps. Going back to the
        previous version (6.7.2) comes first, shown only when one is kept; then the apps to disconnect.
        Review removal starts the same removal as before."""
        layout = self.page('Go back or uninstall', 'Either way, nothing you saved is deleted.', spacing=14)
        self.uninstall_page = self.pages.widget(self.pages.count() - 1)
        layout.addSpacing(6)
        # 6.7.2: not only uninstall; go back to the previous version, keeping everything saved.
        self.rollback_card, body = card(); body.setSpacing(6)
        row = QHBoxLayout(); row.setSpacing(18)
        text = QVBoxLayout(); text.setSpacing(4)
        self.rollback_title = label('Go back to the previous version', 'step_title')
        self.rollback_text = label('', 'step_detail')
        text.addWidget(self.rollback_title); text.addWidget(self.rollback_text); row.addLayout(text, 1)
        self.rollback_button = button('Go back…', self.show_rollback); row.addWidget(self.rollback_button, 0, Qt.AlignVCenter)
        body.addLayout(row); self.rollback_card.hide(); layout.addWidget(self.rollback_card)
        self.remove_card, body = card(); body.setSpacing(12)
        body.addWidget(label('Disconnect apps', 'step_title'))
        body.addWidget(label('The ticked apps stop using Project Memory. You can connect them again any time with Setup.',
                             'step_detail'))
        apps = QHBoxLayout(); apps.setSpacing(22); self.remove_checkboxes = {}
        for host in self.hosts:
            choice = QCheckBox(host.name); choice.setObjectName('remove_' + host.key)
            choice.setToolTip(self.host_evidence(host)); self.remove_checkboxes[host.key] = choice; apps.addWidget(choice)
        apps.addStretch()
        self.remove_locate_button = button('Find an app…', self.locate_tool)
        self.remove_locate_button.setToolTip('Choose an app Setup did not find.'); apps.addWidget(self.remove_locate_button)
        body.addLayout(apps)
        divider = QFrame(); divider.setObjectName('divider'); body.addWidget(divider)
        bottom = QHBoxLayout(); bottom.setSpacing(18)
        self.removal_note = label('Stays on this computer: every project’s memory, its search data and backups, and the '
                                  'search model.', 'muted')
        bottom.addWidget(self.removal_note, 1)
        self.remove_button = button('Review removal', self.begin_selected_setup, True)
        bottom.addWidget(self.remove_button, 0, Qt.AlignVCenter); body.addLayout(bottom)
        layout.addWidget(self.remove_card)
        layout.addStretch(1)

    # ----- 6.7.5: Move a project to another computer ------------------------------------------------

    def build_move(self):
        """The Move tab: Move out of this computer, Move in to it, and the projects moved out from here."""
        between = 'Linux, Mac and Windows computers' if self.loc.system == 'Linux' else 'Macs and Windows PCs'
        layout = self.page('Move a project to another computer', 'Move it out here, take the file with you, then move it '
                           f'in on the other computer. Works between {between}.', spacing=14, scroll=True)
        self.move_page = self.pages.widget(self.pages.count() - 1)
        layout.addSpacing(6)
        self.move_out_card, body = card(); body.setSpacing(10)
        body.addWidget(label('Move a project out', 'step_title'))
        body.addWidget(label("Setup packs this project's memory into one file you take with you. From then on this "
                             "computer can still read the memory but won't add to it, so you never end up with two "
                             'different versions.', 'step_detail'))
        row = QHBoxLayout(); row.setSpacing(14)
        row.addWidget(label('Project', 'field', False))
        self.move_out_choice = QComboBox(); self.move_out_choice.setMinimumWidth(300); self.move_out_choice.setAccessibleName('Project to move out')
        row.addWidget(self.move_out_choice); row.addStretch(1); body.addLayout(row)
        self.move_out_note = label('', 'muted'); self.move_out_note.hide(); body.addWidget(self.move_out_note)
        # 8.0.0: shown only for a project that keeps a copy of its chats; ticked unless the person unticks it
        self.move_out_chats = QCheckBox("Take this project's chats along"); self.move_out_chats.setChecked(True)
        self.move_out_chats.setAccessibleName("Take this project's chats along")
        self.move_out_chats_note = label('This project keeps a copy of what you and the AI said. Ticked, it goes into the '
                                         'move file too, and the other computer needs Project Memory 8.0 or newer. '
                                         'Unticked, it stays on this computer and the file is as before.', 'muted')
        body.addWidget(self.move_out_chats); body.addWidget(self.move_out_chats_note)
        self.move_out_chats.hide(); self.move_out_chats_note.hide(); self.move_chats_for = None
        self.move_out_choice.currentIndexChanged.connect(lambda _=None: self.refresh_move_chats())
        divider = QFrame(); divider.setObjectName('divider'); body.addWidget(divider)
        bottom = QHBoxLayout(); bottom.setSpacing(18)
        bottom.addWidget(label('Close Codex and Claude before you start. Take the file over any way you like: USB stick, '
                               'AirDrop or a cloud drive.', 'muted'), 1)
        self.move_out_button = button('Move out…', self.move_out, True); bottom.addWidget(self.move_out_button, 0, Qt.AlignVCenter)
        body.addLayout(bottom); layout.addWidget(self.move_out_card)
        self.move_in_card, body = card(); body.setSpacing(10)
        body.addWidget(label('Move a project in', 'step_title'))
        body.addWidget(label('Choose the file you brought and where the project lives on this computer. Setup checks '
                             'the file is complete, puts the memory in place and connects your apps. A daily backup comes back '
                             'the same way.', 'step_detail'))
        row = QHBoxLayout(); row.setSpacing(14)
        row.addWidget(label('Move file', 'field', False))
        row.addWidget(button('Choose file…', self.choose_move_file))
        self.move_file_label = label('No file chosen', 'muted'); row.addWidget(self.move_file_label, 1); body.addLayout(row)
        row = QHBoxLayout(); row.setSpacing(14)
        row.addWidget(label('Project folder', 'field', False))
        row.addWidget(button('Choose folder…', self.choose_move_folder))
        self.move_folder_label = label('No folder chosen', 'muted'); row.addWidget(self.move_folder_label, 1); body.addLayout(row)
        self.copy_row = QWidget(); copy = QHBoxLayout(self.copy_row); copy.setContentsMargins(0, 4, 0, 0); copy.setSpacing(14)
        self.copy_text = label('', 'step_detail'); copy.addWidget(self.copy_text, 1)
        self.copy_button = button('Use this copy here…', self.use_copy_here); copy.addWidget(self.copy_button, 0, Qt.AlignVCenter)
        self.copy_row.hide(); body.addWidget(self.copy_row)
        divider = QFrame(); divider.setObjectName('divider'); body.addWidget(divider)
        bottom = QHBoxLayout(); bottom.setSpacing(18)
        bottom.addWidget(label(f"Moved the project folder in {FILES_APP}, or copied the whole folder over? Choose just the folder: "
                               'Setup finds its memory and the memories inside it, and offers to move them in here.',
                               'muted'), 1)
        self.move_in_button = button('Move in…', self.check_move_in, True); bottom.addWidget(self.move_in_button, 0, Qt.AlignVCenter)
        body.addLayout(bottom); layout.addWidget(self.move_in_card)
        self.moved_card, body = card(); body.setSpacing(8)
        body.addWidget(label('Moved out from this computer', 'step_title'))
        self.moved_rows = QVBoxLayout(); self.moved_rows.setSpacing(12); body.addLayout(self.moved_rows)
        self.moved_card.hide(); layout.addWidget(self.moved_card)
        self.build_backups(layout)
        layout.addStretch(1)

    def build_backups(self, layout):
        """8.3.0: the daily backups: the folder they go into, when the last one was made, and Back up now."""
        self.backup_card, body = card(); body.setSpacing(10)
        body.addWidget(label('Daily backups', 'step_title'))
        body.addWidget(label("Once a day, a copy of every project's memory goes into a folder you choose: another disk, or a "
                             'cloud drive. The last 7 days and the last 4 weeks are kept, older copies are removed.', 'step_detail'))
        row = QHBoxLayout(); row.setSpacing(14)
        row.addWidget(label('Folder', 'field', False))
        self.backup_choose_button = button('Choose folder…', self.choose_backup_folder); row.addWidget(self.backup_choose_button)
        self.backup_folder_label = label('', 'muted'); row.addWidget(self.backup_folder_label, 1); body.addLayout(row)
        self.backup_note = label('', 'step_detail'); body.addWidget(self.backup_note)
        divider = QFrame(); divider.setObjectName('divider'); body.addWidget(divider)
        bottom = QHBoxLayout(); bottom.setSpacing(12)
        bottom.addWidget(label('The files have no password: choose a place only you can open. To bring one back, choose it above, '
                               'under Move a project in.', 'muted'), 1)
        self.backup_off_button = button('Turn off', self.turn_backups_off); bottom.addWidget(self.backup_off_button, 0, Qt.AlignVCenter)
        self.backup_now_button = button('Back up now', self.back_up_now, True); bottom.addWidget(self.backup_now_button, 0, Qt.AlignVCenter)
        body.addLayout(bottom); layout.addWidget(self.backup_card)
        self.backup_said = None

    def refresh_backups(self):
        from . import backups
        state, busy = self.engine.state, bool(self.job and self.job.isRunning())
        found = backups.view(self.loc.data, state)
        on = bool(found['folder'])
        self.backup_folder_label.setText(found['folder'] if on else 'Off: no folder chosen')
        self.backup_folder_label.setObjectName('chosen' if on else 'muted'); _restyle(self.backup_folder_label)
        self.backup_choose_button.setText('Change folder…' if on else 'Choose folder…')
        self.backup_note.setText('\n'.join(move_steps.backup_words(found, self.backup_said))); self.backup_note.setVisible(on)
        self.backup_choose_button.setEnabled(not busy and found['projects'] > 0)
        self.backup_off_button.setVisible(on); self.backup_off_button.setEnabled(not busy)
        self.backup_now_button.setVisible(on); self.backup_now_button.setEnabled(not busy and found['there'] and found['projects'] > 0)

    def pick_backup_folder(self):
        return QFileDialog.getExistingDirectory(self, 'Choose the folder for the backups', str(self.loc.home)) or None

    def choose_backup_folder(self):
        from . import backups
        path = self.pick_backup_folder()
        if not path: return
        if backups.synced(path) and not self.confirm('Daily backups', 'Keep the backups in this cloud folder?',
                                                     "What is in it is copied to the service's own computers, so your projects' notes "
                                                     'and decisions leave this computer there. The files have no password.', 'Use this folder'):
            return
        backups.choose(self.loc.data, path)
        self.backup_said = None; self.refresh_backups()
        self.back_up_now()            # the first one at once: the person sees that it works, and the system asks once if it must

    def turn_backups_off(self):
        from . import backups
        if not self.confirm('Daily backups', 'Turn the daily backups off?', 'The files made so far stay where they are.', 'Turn off'): return
        backups.choose(self.loc.data, None); self.backup_said = None; self.refresh_backups()

    def back_up_now(self):
        from . import backups
        if self.job and self.job.isRunning(): return
        loc, state, scripts = self.loc, self.engine.state, backups.scripts_of(self.loc.release / 'app')
        if scripts is None:
            self.tell('Daily backups', 'Project Memory is not set up on this computer yet.', 'Run Install / update first.', failed=True); return
        self.job = Job(lambda emit, cancel: backups.back_up_now(loc.data, state, scripts, python=loc.interpreter, emit=emit, cancel=cancel), self)
        self.job.progress.connect(lambda kind, text, extra: self.backup_note.setText(text))
        self.job.done.connect(self.backed_up); self.job.failed.connect(self.move_failed)
        self.job.finished.connect(self.refresh_move)
        for b in (self.backup_choose_button, self.backup_off_button, self.backup_now_button): b.setEnabled(False)
        self.backup_note.setText('Backing up…'); self.backup_note.setVisible(True)
        self.job.start()

    def backed_up(self, result):
        self.backup_said = result

    def build_move_check(self):
        """'Ready to move in': what the checked file holds and where it goes, before anything changes."""
        layout = self.page('Ready to move in', 'Setup checked the file. Nothing has changed on this computer yet.', spacing=14)
        self.move_check_page = self.pages.widget(self.pages.count() - 1)
        self.move_check_card, body = card(); body.setSpacing(8)
        self.move_check_title = label('', 'step_title'); body.addWidget(self.move_check_title)
        holder = QWidget(); self.move_check_grid = QGridLayout(holder); self.move_check_grid.setContentsMargins(0, 0, 0, 0)
        self.move_check_grid.setHorizontalSpacing(18); self.move_check_grid.setVerticalSpacing(6); body.addWidget(holder)
        layout.addWidget(self.move_check_card)
        self.move_check_note = QFrame(); self.move_check_note.setObjectName('attention')
        note = QVBoxLayout(self.move_check_note); note.setContentsMargins(22, 16, 22, 16); note.setSpacing(6)
        self.move_note_title = label('', 'step_title'); self.move_note_text = label('', 'step_detail')
        note.addWidget(self.move_note_title); note.addWidget(self.move_note_text)
        self.move_check_note.hide(); layout.addWidget(self.move_check_note)
        row = QHBoxLayout(); row.addStretch(1)
        row.addWidget(button('Back', self.show_move))
        self.confirm_move_button = button('Move in', self.confirm_move_in, True); row.addWidget(self.confirm_move_button)
        layout.addLayout(row); layout.addStretch(1)

    def show_move(self):
        self.mode = 'move'
        for key, b in self.nav: b.setChecked(key == 'move')
        self.pages.setCurrentIndex(PAGE_MOVE); self.update_steps(PAGE_MOVE)
        # Versions change with every Install / update: read the projects again, so the list is never
        # the one from when Setup opened (projects_discovered fills it in when the check is done).
        self.refresh_projects()
        self.refresh_move()

    def move_candidates(self):
        """Projects on this Setup's version that are where they belong: they can move out."""
        rows = [p for p in self.project_rows if p.selectable and p.version == ENGINE_VERSION]
        older = [p for p in self.project_rows if p.selectable and p.version and p.version != ENGINE_VERSION]
        moved = [p for p in self.project_rows if p.action == 'Moved out']
        return rows, older, moved

    def refresh_move(self):
        rows, older, moved = self.move_candidates()
        box = self.move_out_choice
        if box.currentData() is not None:
            self.move_choice_path = box.currentData().path     # kept while the projects are read again
        if self.project_job and self.project_job.isRunning():
            rows, older = [], []          # still checking: nothing from an older reading is offered
        box.clear()
        for project in rows:
            box.addItem(project.name, project)
        # Projects on an earlier version are listed too, greyed out, so the list never looks empty or dead.
        for project in older:
            box.addItem(f'{project.name} (on {project.version}: update it first)', None)
            box.model().item(box.count() - 1).setEnabled(False)
        chosen = getattr(self, 'move_choice_path', None)
        index = next((i for i, p in enumerate(rows) if p.path == chosen), 0 if rows else -1)
        box.setCurrentIndex(index)
        checking = bool(self.project_job and self.project_job.isRunning())
        box.setPlaceholderText('Checking your projects…' if checking else f'No project is on {ENGINE_VERSION} yet' if older
                               else 'No project uses Project Memory yet' if self.project_rows else 'Finding your projects…')
        if older and rows:
            self.move_out_note.setText(f"Greyed-out projects aren't on {ENGINE_VERSION} yet: update them on the Setup tab "
                                       'first, then move them out here.')
        elif older:
            self.move_out_note.setText(f'None of your projects is on {ENGINE_VERSION} yet, so none can move out. Update the '
                                       'one you want to move on the Setup tab first; it then shows here.')
        elif not rows and not checking:
            self.move_out_note.setText('No project here uses Project Memory yet.' if self.project_rows else 'Finding your projects…')
        self.move_out_note.setVisible(not checking and (bool(older) or not rows))
        busy = bool(self.job and self.job.isRunning())
        self.refresh_move_chats()
        self.move_out_button.setEnabled(box.currentData() is not None and not busy)
        self.move_in_button.setEnabled(bool(self.move_file and self.move_folder) and not busy)
        self.copy_button.setEnabled(not busy)
        self.confirm_move_button.setEnabled(not busy and not getattr(self, 'move_check_blocked', False))
        self.refresh_backups()
        while self.moved_rows.count():
            item = self.moved_rows.takeAt(0); old = item.widget()
            if old is not None: old.hide(); old.setParent(None); old.deleteLater()   # never left painted until deleted
        for project in moved:
            line = QWidget(); box = QHBoxLayout(line); box.setContentsMargins(0, 0, 0, 0); box.setSpacing(12)
            text = QVBoxLayout(); text.setSpacing(2)
            text.addWidget(label(project.name, 'chosen'))
            text.addWidget(label(project.detail.split(' To use it here again')[0], 'muted'))
            box.addLayout(text, 1)
            again = button('Make the file again…', lambda checked=False, p=project: self.move_file_again(p))
            undo = button('Undo the move…', lambda checked=False, p=project: self.undo_move(p))
            for b in (again, undo): b.setEnabled(not busy); box.addWidget(b, 0, Qt.AlignVCenter)
            self.moved_rows.addWidget(line)
        self.moved_card.setVisible(bool(moved))

    # Dialogs go through these, so tests can answer them.
    def confirm(self, title, text, info, action, *, warning=False):
        box = QMessageBox(self); box.setIcon(QMessageBox.Warning if warning else QMessageBox.Question)
        box.setWindowTitle(title); box.setText(text); box.setInformativeText(info)
        go = box.addButton(action, QMessageBox.DestructiveRole if warning else QMessageBox.AcceptRole)
        cancel = box.addButton('Cancel', QMessageBox.RejectRole)
        box.setDefaultButton(cancel if warning else go)   # a warning never goes ahead on Return
        box.exec()
        return box.clickedButton() is go

    def tell(self, title, text, info='', *, failed=False, reveal=None):
        box = QMessageBox(self); box.setIcon(QMessageBox.Warning if failed else QMessageBox.Information)
        box.setWindowTitle(title); box.setText(text); box.setInformativeText(info)
        show = box.addButton('Show the file', QMessageBox.ActionRole) if reveal else None
        box.addButton('OK', QMessageBox.AcceptRole); box.exec()
        if show is not None and box.clickedButton() is show: self.reveal_file(reveal)

    def pick_save_file(self, title, suggested):
        path, _ = QFileDialog.getSaveFileName(self, title, str(suggested), move_steps.FILTER)
        if path and not path.lower().endswith(move_steps.SUFFIX): path += move_steps.SUFFIX
        return path or None

    def pick_move_file(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Choose the move file or the backup', str(move_steps.default_folder(self.loc.home)), move_steps.OPEN_FILTER)
        return path or None

    def pick_folder(self):
        return QFileDialog.getExistingDirectory(self, "Choose the project's folder on this computer", str(self.loc.home)) or None

    def reveal_file(self, path):
        if self.loc.system == 'Darwin': subprocess.Popen(['open', '-R', str(path)]); return
        if self.loc.system == 'Windows': subprocess.Popen(['explorer.exe', '/select,', str(path)]); return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))

    def run_move(self, calls, done, busy=None, busy_text=None, *, steps=None):
        """Run the move helper once per call (a list of argument lists) in the background.

        7.6.0: `calls` may be a function that works the list out (in the background too), and
        `steps(i, n)` words the progress shown on the busy button when there are several."""
        if self.job and self.job.isRunning(): return
        loc = self.loc
        def work(emit, cancel):
            todo = calls() if callable(calls) else calls
            results = []
            for i, args in enumerate(todo):
                if steps is not None and len(todo) > 1: emit('move', steps(i, len(todo)), None)
                try:
                    results.append(move_steps.helper(loc, *args))
                except SetupError as error:
                    if steps is None or not results: raise
                    raise SetupError(error.code, f'{error} {len(results)} of {len(todo)} were moved in before this.',
                                     'Choose the folder again: Setup offers the rest.') from error
            return results
        self.job = Job(work, self)
        if busy is not None: self.job.progress.connect(lambda kind, text, extra: busy.setText(text))
        self.job.done.connect(lambda results: done(results[-1] if len(results) == 1 else results))
        self.job.failed.connect(self.move_failed)
        restore = busy.text() if busy is not None else None
        if busy is not None and busy_text: busy.setText(busy_text)
        self.job.finished.connect(lambda: (busy.setText(restore) if busy is not None else None, self.refresh_move()))
        for b in (self.move_out_button, self.move_in_button, self.copy_button, self.confirm_move_button): b.setEnabled(False)
        self.job.start()

    def move_failed(self, code, message, remedy, action='retry'):
        self.tell('Move', message, remedy, failed=True)

    def refresh_move_chats(self):
        """8.0.0: the tick box for the chats shows only when the chosen project keeps a copy of them. It starts ticked
        for each project and keeps the person's choice while the lists are read again."""
        project = self.move_out_choice.currentData()
        keeps = project is not None and move_steps.keeps_chats(project.path)
        if project is not None and project.path != self.move_chats_for:
            self.move_chats_for = project.path; self.move_out_chats.setChecked(True)
        self.move_out_chats.setVisible(keeps); self.move_out_chats_note.setVisible(keeps)

    def move_out(self):
        project = self.move_out_choice.currentData()
        if project is None: return
        keeps = move_steps.keeps_chats(project.path)
        along = keeps and self.move_out_chats.isChecked()
        chats = ('' if not keeps else "\n\nThe copy of this project's chats goes into the file too." if along else
                 "\n\nThe copy of this project's chats stays on this computer: it is not in the file.")
        if not self.confirm('Move out', f'Move {project.name} out of this computer?',
                            "Setup saves this project's memory into one file. After that, this computer can still read "
                            "it but won't save to it." + chats + "\n\nClose Codex and Claude first. If you change your mind later, Undo "
                            "the move puts it back, as long as you haven't moved it in on another computer.",
                            'Choose where to save…'):
            return
        path = self.pick_save_file('Save the move file', move_steps.default_folder(self.loc.home) / move_steps.file_name(project.name))
        if not path: return
        args = (['--move-out', project.path, '--to', path, '--name', project.name] + (['--overwrite'] if Path(path).exists() else [])
                + (['--no-chats'] if keeps and not along else []))
        self.run_move([args], self.moved_out_done, self.move_out_button, 'Moving out…')

    def moved_out_done(self, result):
        chats = move_steps.chat_words(result.get('chat_copy'))
        self.tell('Moved out', f'{result.get("name")} is moved out.',
                  f'The move file is saved here:\n{result.get("file")} ({move_steps.size(result.get("bytes"))})\n'
                  + (f'It holds the chats too: {chats}.\n' if chats else '') +
                  '\nOn the other computer, open Project Memory Setup, choose the Move tab and click Move in.',
                  reveal=result.get('file'))
        self.refresh_projects()

    def move_file_again(self, project):
        path = self.pick_save_file('Save the move file again', move_steps.default_folder(self.loc.home) / move_steps.file_name(project.name))
        if not path: return
        args = ['--move-out', project.path, '--to', path, '--again', '--name', project.name] + (['--overwrite'] if Path(path).exists() else [])
        self.run_move([args], self.moved_out_done)

    def undo_move(self, project):
        if not self.confirm('Undo the move', f"Use {project.name}'s memory on this computer again?",
                            "Only do this if it hasn't been moved in on another computer. If it has, both computers "
                            'would save their own versions and they would drift apart.\n\nAnything saved on the other '
                            'computer since the move stays there.', 'Undo the move', warning=True):
            return
        self.run_move([['--undo', project.path]], lambda result: (self.tell('Move undone', f'{project.name} saves on this computer again.',
                                                                            'Start a new chat in the project to pick it up.'),
                                                                  self.refresh_projects()))

    def choose_move_file(self):
        path = self.pick_move_file()
        if not path: return
        self.move_file = path; self.move_file_label.setText(Path(path).name); self.move_file_label.setObjectName('chosen')
        _restyle(self.move_file_label); self.refresh_move()

    def choose_move_folder(self):
        path = self.pick_folder()
        if not path: return
        self.move_folder = path; self.move_folder_label.setText(path); self.move_folder_label.setObjectName('chosen')
        _restyle(self.move_folder_label); self.move_found = None; self.move_copies = None; self.copy_row.hide(); self.refresh_move()
        # 7.6.0: the memories inside the folder too, so a parent and its children move in together
        self.run_move(lambda: [['--inspect-project', p] for p in [path, *move_steps.memories_inside(path)]],
                      self.move_folder_seen)

    def move_folder_seen(self, found):
        founds = found if isinstance(found, list) else [found]
        self.move_found = founds[0]
        self.move_copies = [f for f in founds if f.get('state') in move_steps.COPY_STATES]
        many = len(self.move_copies) > 1
        self.copy_text.setText(move_steps.copies_words(self.move_copies, self.move_folder) if self.move_copies else '')
        self.copy_button.setText('Use these copies here…' if many else 'Use this copy here…')
        self.copy_row.setVisible(bool(self.move_copies))

    def check_move_in(self):
        if not (self.move_file and self.move_folder): return
        self.run_move([['--inspect-file', self.move_file], ['--inspect-project', self.move_folder]], self.show_move_check,
                      self.move_in_button, 'Checking the file…')

    def show_move_check(self, results):
        summary, found = results
        self.move_summary, self.move_found = summary, found
        note = move_steps.folder_note(found, summary)
        self.move_aside = bool(note) and not note[2]
        self.move_check_title.setText(summary.get('name') or 'This project')
        while self.move_check_grid.count():
            item = self.move_check_grid.takeAt(0); old = item.widget()
            if old is not None: old.hide(); old.setParent(None); old.deleteLater()   # never left painted until deleted
        apps = [h.name for h in self.hosts if h.key in self.move_apps()]
        for row, (name, value, good) in enumerate(move_steps.check_rows(summary, self.move_folder, apps)):
            self.move_check_grid.addWidget(label(name, 'field', False), row, 0, Qt.AlignTop)
            self.move_check_grid.addWidget(label(value, 'good' if good else 'chosen'), row, 1)
        self.move_check_grid.setColumnStretch(1, 1)
        self.move_check_note.setVisible(bool(note))
        if note: self.move_note_title.setText(note[0]); self.move_note_text.setText(note[1])
        self.move_check_blocked = bool(note and note[2])
        self.confirm_move_button.setText('Bring it back' if summary.get('kind') == 'backup' else 'Move in')      # 8.3.0
        self.confirm_move_button.setEnabled(not self.move_check_blocked)
        self.pages.setCurrentIndex(PAGE_MOVE_CHECK); self.update_steps(PAGE_MOVE_CHECK)

    def move_apps(self):
        """The apps a moved-in project is connected to: the ones ticked on the Setup tab."""
        return [key for key, box in self.checkboxes.items() if box.isChecked() and box.isEnabled()]

    def confirm_move_in(self):
        args = ['--move-in', self.move_folder, '--file', self.move_file] + (['--set-aside'] if self.move_aside else [])
        self.run_move([args], self.moved_in, self.confirm_move_button, 'Moving in…')

    def use_copy_here(self):
        copies = self.move_copies if self.move_copies is not None else [self.move_found or {}]
        if len(copies) > 1:
            self.use_copies_here(copies); return
        found = copies[0] if copies else {}
        if not self.confirm('Use this copy here', "Use the copy in this folder as this project's memory?",
                            'Only do this if the original memory is no longer used, wherever it is (another computer '
                            'or another folder). Otherwise both would save their own versions and drift apart.'
                            '\n\nSetup keeps the copy as it is now '
                            '(renamed, nothing is deleted) and makes this folder\'s memory from it.', 'Use this copy here',
                            warning=True):
            return
        self.run_move([['--move-in', found.get('project') or self.move_folder, '--use-copy']], self.moved_in,
                      self.copy_button, 'Moving in…')

    def use_copies_here(self, copies):
        """7.6.0: a folder moved in Finder with the memories inside it: all of them move in, one after
        the other, with the progress on the button, and are then set up together."""
        names = '\n'.join(f"• {c.get('name') or Path(c.get('project') or self.move_folder).name}" for c in copies)
        if not self.confirm('Use these copies here', f'Use the {len(copies)} copies in this folder as these projects\' '
                            'memories?', 'Only do this if the original memories are no longer used, wherever they are '
                            f'(for example, you moved this folder in {FILES_APP}). Otherwise both would save their own versions '
                            'and drift apart.\n\nSetup keeps each copy as it is now (renamed, nothing is deleted) and makes '
                            'each folder\'s memory from it, one after the other:\n' + names, 'Use these copies here',
                            warning=True):
            return
        self.run_move([['--move-in', c.get('project') or self.move_folder, '--use-copy'] for c in copies],
                      self.moved_in, self.copy_button, 'Moving in…', steps=lambda i, n: f'Moving in {i + 1} of {n}…')

    def moved_in(self, result):
        """The memory is in place: set the project up with this computer's apps, as Install / update does."""
        from .projects import inspect_project
        results = result if isinstance(result, list) else [result]
        projects = []
        for one in results:
            folder = str(one.get('project') or self.move_folder)
            projects.append(inspect_project(Path(folder), name=one.get('name')))
            if folder not in self.extra_projects: self.extra_projects.append(folder)
        project = projects[0]
        self.move_file = self.move_folder = self.move_found = self.move_summary = self.move_copies = None
        self.move_file_label.setText('No file chosen'); self.move_folder_label.setText('No folder chosen'); self.copy_row.hide()
        apps = self.move_apps()
        if not apps:
            one = len(projects) == 1
            self.tell('Moved in', f'{", ".join(p.name for p in projects)} {"is" if one else "are"} moved in.',
                      'Tick your apps on the Setup tab and run Install / update for ' +
                      ('this project to connect it.' if one else 'these projects to connect them.'))
            self.choose_mode('install'); self.refresh_projects(); return
        self.mode = 'install'
        for key, b in self.nav: b.setChecked(key == 'install')
        self.selected = apps; self.selected_projects = projects
        self.start_install()

    # ----- 6.7.5: the last run's results outlive the window --------------------------------------------

    def keep_results(self):
        try:
            move_steps.remember_run(self.loc, self.selected, self.selected_projects, self.run_started, self.results_at,
                                    self.new_version_shown)
        except Exception:
            pass

    def forget_results(self):
        try:
            move_steps.forget_run(self.loc)
        except Exception:
            pass

    def restore_results(self):
        kept = move_steps.remembered_run(self.engine.state)
        if not kept: return
        from .projects import inspect_project
        self.selected = [h for h in kept['apps'] if h in {host.key for host in self.hosts}]
        self.selected_projects = [inspect_project(Path(p['path']), name=p.get('name')) for p in kept['projects']]
        self.run_started, self.results_at = kept['started'], kept['finished']
        self.new_version_shown = kept['new_version_shown']
        self.results_selection = (list(self.selected), list(self.selected_projects))

    def open_page(self, page):
        """7.6.0: Setup started on a page (the control panel's Open in Setup)."""
        if page in ('move', 'uninstall', 'diagnostics'):
            self.choose_mode(page)
        elif page == 'families':
            QTimer.singleShot(400, self.open_families)
        elif page in ('setup', 'whats-left'):
            self.choose_mode('install')       # What's left when this window kept the last run's results

    def choose_mode(self, mode):
        if self.job and self.job.isRunning():
            return
        if mode == 'diagnostics': self.show_diagnostics(); return
        self.mode = mode; removing = mode == 'uninstall'
        for key,b in self.nav: b.setChecked(key == mode)
        self.refresh_rollback(removing)
        if removing:
            self.show_uninstall()
        elif mode == 'move':
            self.show_move()
        elif self.results_selection is not None:
            self.show_results()
        else:
            self.show_choices()
        self.refresh_search_progress()

    def show_uninstall(self):
        """The Uninstall page: only the apps Project Memory is connected to now can be ticked."""
        installed = self.engine.state.get('integrations', {})
        for h in self.hosts:
            choice = self.remove_checkboxes[h.key]
            choice.setEnabled(h.key in installed); choice.setChecked(h.key in installed)
        self.pages.setCurrentIndex(PAGE_UNINSTALL); self.update_steps(PAGE_UNINSTALL)

    def show_choices(self):
        """The first page, the way the Setup tab has always opened it."""
        installed = self.engine.state.get('integrations', {})
        for h in self.hosts:
            choice = self.checkboxes[h.key]
            choice.setEnabled(h.detected)
            choice.setChecked(h.key in installed if installed else h.detected)
        self.next_button.setText('Install / update')
        self.pages.setCurrentIndex(PAGE_CHOOSE); self.update_steps(PAGE_CHOOSE)
        self.update_project_count()

    def show_results(self):
        """6.7.4: after an Install / update in this window, the Setup tab shows its results
        (What's left), refreshed from Setup's own records, with the apps and projects of that run."""
        self.selected, self.selected_projects = (list(part) for part in self.results_selection)
        self.engine.reload_state()
        self.pages.setCurrentIndex(PAGE_FINISH); self.update_steps(PAGE_FINISH)
        self.refresh_finish()

    def run_setup_again(self):
        """6.7.4: the first page again, its list read afresh (the projects just set up have
        changed). The last run's results stay under the Setup tab until another run finishes."""
        if self.job and self.job.isRunning(): return
        self.mode = 'install'
        for key,b in self.nav: b.setChecked(key == 'install')
        self.show_choices()
        self.refresh_projects()
        self.refresh_search_progress()

    def locate(self, host, choice, status):
        if self.loc.system == 'Darwin' and host.key!='claude-code':
            path = QFileDialog.getExistingDirectory(self, 'Locate ' + host.name, '/Applications')
        elif self.loc.system == 'Linux':
            path, _ = QFileDialog.getOpenFileName(self, 'Locate ' + host.name, str(self.loc.home), 'All files (*)')
        else:
            path, _ = QFileDialog.getOpenFileName(self, 'Locate ' + host.name, str(self.loc.home), 'Applications (*.exe *.cmd);;All files (*)')
        if path:
            host.location = path; host.detected = True; choice.setEnabled(True); choice.setChecked(True); status.setText('LOCATED')
            host.version = ''; host.detail = 'Application location selected by you; host access still needs verification.'
            self.host_details[host.key].setText(self.host_evidence(host))
        return bool(path)

    @staticmethod
    def host_evidence(host):
        return '\n'.join(filter(None, [host.detail, host.location, 'Version '+host.version if host.version else '']))

    def review(self):
        boxes = self.remove_checkboxes if self.mode == 'uninstall' else self.checkboxes   # 6.7.4: own page
        self.selected = [k for k,c in boxes.items() if c.isChecked() and c.isEnabled()]
        if not self.selected:
            QMessageBox.information(self, 'Select an app', 'Select at least one available app. Use Find an app… if Setup did not find it.'); return False
        self.selected_projects=[self.projects_table.topLevelItem(i).data(0,Qt.UserRole) for i in range(self.projects_table.topLevelItemCount()) if self.projects_table.topLevelItem(i).checkState(0)==Qt.Checked and self.projects_table.topLevelItem(i).data(0,Qt.UserRole).selectable]
        names = ', '.join(HOST_NAMES[k] for k in self.selected)
        removing = self.mode == 'uninstall'
        project_count=sum(bool(set(entry['hosts']) & set(self.selected)) for entry in self.engine.state.get('projects',{}).values())
        self.summary.setText((f'Remove Project Memory’s integration from: {names}.\n\nRemove its unchanged setup-managed connection settings in {project_count} known project folder(s). Project data and shared search resources will remain.' if removing else
                              f'Check and update Project Memory for: {names}.\n\nIncludes engine {ENGINE_VERSION}, a private runtime, project activation helper and acceptance tests.'))
        if not removing:
            current=[HOST_NAMES[k] for k in self.selected if integration_current(self.loc,k,self.engine.state)]
            if current:self.summary.setText(self.summary.text()+'\n\nAlready current: '+', '.join(current)+'. Existing setup will be kept.')
            if 'cowork' in self.selected and HOST_NAMES['cowork'] not in current:
                # 6.6.8 (F56): said before Setup makes the file, and again where it offers it.
                self.summary.setText(self.summary.text()+'\n\nClaude Cowork: Setup makes a new plugin file for you to '
                                     'upload in Claude. '+finish_steps.PLUGIN_ACCOUNT_NOTE)
            from .legacy import inspect_legacy
            try: legacy=[item for item in inspect_legacy(self.loc,self.selected) if item['enabled']]
            except SetupError as error:
                QMessageBox.information(self,'Review existing settings',str(error)+'\n'+error.remedy);return False
            if legacy:
                self.summary.setText(self.summary.text()+'\n\nExisting plugins: '+', '.join(item['plugin'] for item in legacy)+'.\nThese stay enabled globally for your other projects. When you activate a project, setup backs up its configuration and disables the older plugin only there. Older Project Memory hooks inside a project are backed up and replaced by the global hooks (for Codex when you click Allow Project Memory); other hooks are kept.')
            if self.semantic.isChecked() and self.selected_projects:
                # 6.6.7: what happens to search by meaning in the selected projects.
                from .search_model import BY_ID, prepare_text
                # 7.8.0: the install never waits for the notes: about a minute here, the rest in the background.
                self.summary.setText(self.summary.text()+f'\n\nSearch model: {BY_ID[self.model_choice]["name"]}. Every saved note '
                    'in the selected projects is prepared for search by meaning; a project on another model switches '
                    'once all its notes are ready (until then it keeps its current model). With this model that takes '
                    f'{prepare_text(self.model_choice)}. Setup spends about a minute on it, then finishes: the rest get '
                    'ready a little at a time while each project is used (not while it stays closed), search by '
                    'keywords works meanwhile, and Finish now does them all at once.')
        if not removing:
            self.summary.setText(self.summary.text()+self.families_text())
            if not self.selected_projects:   # 7.8.0: Connect apps only, said before it runs
                self.summary.setText(self.summary.text()+'\n\nNo project is ticked, so no project is changed: Setup sets up '
                                     'Project Memory and connects the apps above. You can set up projects later.')
        self.install_button.setText('Remove integrations' if removing else 'Install')
        self.pages.setCurrentIndex(1)
        return True

    def families_text(self):
        """7.3.0: every family found, before the first chat, and how to turn sharing off."""
        try:
            from . import families
            state=self.engine.state;nodes=families.tree(state)
            lines=[]
            for name,node in sorted(nodes.items(),key=lambda item:item[1]['name'].casefold()):
                if node['parent'] is None and node['children']:
                    how=lambda c:'private' if nodes[c]['private'] else 'separate' if nodes[c]['separate'] else 'shares'   # noqa: E731
                    # 7.8.0: a child linked by hand on the control panel is named so (its folder is elsewhere)
                    kids=[f"{nodes[c]['name']} ({how(c)}{', linked by hand' if nodes[c].get('linked_by_hand') else ''})"
                          for c in node['children']]
                    lines.append(f"{node['name']} holds {', '.join(kids)}")
        except Exception:   # never in the way of setting up
            return ''
        if not lines:return ''
        return ('\n\nFamilies (a project inside another one, or linked under it in the control panel): '+'; '.join(lines)+
                '. Inside a family, chats read each other’s memory, read-only; saving never crosses. To turn it off for a '
                'child before its first chat, go Back and use Families….')

    def retry_install(self):
        """7.8.0: Retry after a stop or a failure: the same apps and projects again. The projects this run already
        finished are skipped and the others are read again from disk (ProjectSetup.resume), so what Setup itself
        changed is never taken for "changed since it was selected"."""
        self.retry_next=True
        self.start_install()

    def start_install(self):
        retry=bool(getattr(self,'retry_next',False));self.retry_next=False   # set only by retry_install, for one start
        if self.job and self.job.isRunning(): return
        if self.search_running_warning(): return   # 6.7.1 (W29)
        if self.full_check_running():
            # 7.8.0: one at a time: the full check's timed tests fail when an install runs beside them
            QMessageBox.information(self,'The full check is running',FULL_CHECK_BUSY);return
        # 7.8.0: one Install / update and its retries are one run (the id is kept with its project rows)
        if not retry or not getattr(self,'run_id',None):
            import uuid
            self.run_id=uuid.uuid4().hex
        run_id=self.run_id
        self.pages.setCurrentIndex(2); self.activity.clear(); self.retry_button.hide(); self.error_diagnostics.hide(); self.error_open_app.hide();self.pause.show(); self.pause.setEnabled(True)
        self.leave_button.hide(); self.stopped_line = None   # 7.8.0: a new run, no stop to tell about yet
        self.long_paths_card.hide(); self.progress_detail.show()
        # 6.6.8 (F53): never an old line from the last run while the first step starts.
        self.stage_name.setText('Preparing'); self.progress_detail.setText('Checking the selected projects')
        self.percent_label.setText(''); self.progress.setRange(0, 0)
        for widget in (self.stage_frame, self.percent_label, self.progress): widget.show()
        self.install_button.setEnabled(False)
        self.seen_stages=set();self.last_progress_stage=None
        for item,title in self.stage_checks.values():item.setText('○  '+title)
        # 6.7.4: a new run replaces the last one's results; its own start time dates its hook checks.
        self.results_selection=None;self.run_started=time.time()
        self.forget_results()   # 6.7.5: a new run replaces the kept results
        mode, selected, semantic = self.mode, list(self.selected), self.semantic.isChecked()
        # 6.7.2: how long each step takes, kept for Diagnostics' Last setup log.
        from .setup_log import RunLog
        self.run_log=RunLog(self.loc,'uninstall' if mode=='uninstall' else 'install')
        model = self.model_choice
        cowork_default='cowork' in selected and self.cowork_default.isChecked()
        claude_default='claude-code' in selected and self.claude_default.isChecked()
        openclaw_default='openclaw' in selected and self.openclaw_default.isChecked()
        # 7.1.1: offered (below a year, Setup may change it) and ticked; None when it was not offered this run.
        logs_offered='claude-code' in selected and mode!='uninstall' and self.claude_logs_offer()
        keep_logs=self.claude_logs.isChecked() if logs_offered else None
        # 7.2: the apps found that do not have the search connector yet, when the option is ticked.
        search_apps=list(self.search_apps_offer() or []) if mode!='uninstall' and self.search_apps.isChecked() else []
        projects=list(self.selected_projects)
        def work(emit, cancel):
            engine = Engine(self.loc, emit, cancel)
            if mode=='uninstall':return engine.uninstall(selected)
            # 6.6.8 (F53): the first project-folder access of this run; a waiting macOS prompt is named.
            answers=self.ask_folder_access([p.path for p in projects],emit,cancel,'Checking the selected projects')
            denied=[folder for folder,answer in answers.items() if answer=='denied']
            if denied:
                from . import folder_access
                raise SetupError('FOLDER_ACCESS',folder_access.denied_message(denied[0]),folder_access.denied_remedy(denied[0]))
            batch=ProjectSetup(self.loc,emit,cancel,run_id=run_id)
            # 7.8.0: Retry skips the projects this run already finished and reads the others again
            todo,done=batch.resume(projects) if retry else (projects,[])
            batch.prepare(todo,selected)
            if semantic:
                from .search_model import remember_choice
                remember_choice(self.loc,model)
            state=engine.install(selected,semantic=semantic)
            # 7.8.0: from here on a Stop takes effect at every step boundary, to the end of the run (stop_point
            # records where and raises), so nothing after the step in hand is changed and the finish page is only
            # for a run that was not stopped. Inside the projects step it takes effect between two projects.
            stop_point(self.loc,cancel,'apps')
            results=batch.apply(todo,selected,done=done)
            try:
                # 7.8.0: a moved-in project keeps the restrictions of its old place (private, kept separate), set
                # before the slower steps below so it is not shared meanwhile. A link made by hand never moves with
                # a project: its line on the results page says so (family_note).
                from .family_actions import carry_restrictions,note_results
                moved=carry_restrictions(self.loc,[r['project'] for r in results if r.get('state')=='installed'])
                if note_results(results,moved):batch._save(results)
            except SetupError:
                pass
            stop_point(self.loc,cancel,'projects' if results else 'apps',results)   # after the last project
            if semantic and results:
                # 6.6.7 (F47, F28): every note gets a vector from the chosen model; a project on
                # another model switches once its notes are ready (it keeps its model until then).
                from .search_vectors import prepare_projects
                prepare_projects(self.loc,results,model,emit,cancel)
                batch._save(results)
                # 7.8.0: a stop in the notes step keeps what was prepared and leaves the rest to each project's
                # background step (prepare_projects); the run then ends here
                stop_point(self.loc,cancel,'notes',results)
            # 7.6.0: a moved-in project keeps the choice made at its old place, before any default.
            try:
                from .move_grants import carry
                carry(self.loc,[r['project'] for r in results if r.get('state')=='installed'])
            except SetupError:
                pass
            if cowork_default:
                # 6.5.7 default: on where the person never chose; an earlier "off" stands.
                from .cowork_grant import apply_defaults
                apply_defaults(self.loc,[r['project'] for r in results if r.get('state')=='installed'])
            if claude_default:
                # 6.6.2 default, the same rule: on where the person never chose.
                from .claude_grant import apply_defaults as claude_defaults
                claude_defaults(self.loc,[r['project'] for r in results if r.get('state')=='installed'])
            if openclaw_default:
                # 7.7.0 default, the same rule: on where the person never chose.
                from .openclaw_grant import apply_defaults as openclaw_defaults
                openclaw_defaults(self.loc,[r['project'] for r in results if r.get('state')=='installed'])
            stop_point(self.loc,cancel,'last_steps',results)   # after the saving choices
            logs_failed=None
            if keep_logs:
                # 7.1.1: Claude Code's own setting, last: a refusal here never fails the run (What's left says why).
                try:claude_logs.apply(self.loc)
                except SetupError as error:logs_failed=str(error)
            stop_point(self.loc,cancel,'last_steps',results)   # after Claude Code's chat logs
            # 7.2: the search connector, after everything else: added to the apps chosen, and the apps that already
            # have it get this release's launch line. One app's refusal never fails the run (What's left says why).
            try:
                added=search_connector.apply(self.loc,search_apps) if search_apps else {}
                added.update(search_connector.refresh(self.loc))
            except (SetupError,OSError) as error:
                added={'_run':{'state':'failed','message':str(error)}}
            stop_point(self.loc,cancel,'end',results)   # a Stop clicked during the last step: no finish page
            engine.reload_state();state=engine.state;state['project_results']=results
            state['claude_logs_run']={'chosen':keep_logs,'failed':logs_failed}
            state['search_connector_run']={k:v.get('state') for k,v in added.items()}
            return state
        self.job = Job(work, self); self.job.progress.connect(self.on_progress); self.job.done.connect(self.installed); self.job.failed.connect(self.failed)
        self.job.start()

    def on_progress(self, stage, message, percent):
        if getattr(self,'run_log',None) is not None:self.run_log.progress(stage,message)
        phase={'package':'files','runtime':'files','download':'search','model':'search','model_load':'search','search':'search','tests':'tests','integrations':'integrations','projects':'projects','vectors':'vectors'}.get(stage)
        if phase and phase!=self.last_progress_stage:
            if self.last_progress_stage in self.stage_checks:
                item,title=self.stage_checks[self.last_progress_stage];item.setText('✓  '+title)
            item,title=self.stage_checks[phase];item.setText('●  '+title);self.last_progress_stage=phase;self.seen_stages.add(phase)
        self.stage_name.setText({'waiting':'Waiting for your apps', 'access':'Waiting for macOS', 'projects':'Setting up your projects', 'tests':'Checking the engine', 'download':'Downloading', 'model':'Preparing semantic search', 'integrations':'Connecting your apps', 'search':'Checking local search', 'vectors':'Preparing notes for search by meaning', 'package':'Preparing Project Memory', 'runtime':'Installing the runtime', 'complete':'Ready for the next step'}.get(stage, stage.title()))
        self.progress_detail.setText(message)
        self.percent_label.setText(f'{percent}%' if percent is not None else '')
        if percent is None: self.progress.setRange(0,0)
        else: self.progress.setRange(0,100); self.progress.setValue(percent)
        if not self.activity.toPlainText().endswith(message): self.activity.appendPlainText(message)

    def pause_setup(self):
        if self.job:
            self.job.cancel.set(); self.pause.setEnabled(False); self.progress_detail.setText('Stopping at the next safe point. A test, a file step or a project that is in hand finishes first.')

    def installed(self, state):
        self.engine = Engine(self.loc); self.install_button.setEnabled(True)
        self.end_run_log('Completed',projects=state.get('project_results') or [])
        if self.mode == 'uninstall':
            self.results_selection=None
            self.stage_name.setText('Integrations removed'); self.pause.hide(); self.error_diagnostics.show()
            self.activity.appendPlainText('Project memory, embeddings, backups, private runtimes and shared Ollama resources were preserved.')
            self.activity.appendPlainText('Reopen the selected tools to unload any cached connections.')
            for message in state.get('uninstall_preserved', []): self.activity.appendPlainText(message)
            return
        self.chats_done=False;self.hook_review=None;self.plugin_digest=None
        self.claude_logs_run=dict(state.get('claude_logs_run') or {});self.claude_logs_state=None
        self.search_connector_run=dict(state.get('search_connector_run') or {});self.search_apps_found=None
        # 6.7.4: these results stay the Setup tab's page until another run starts.
        self.results_selection=(list(self.selected),list(self.selected_projects))
        self.results_at=time.time();self.new_version_shown=False
        self.keep_results()     # 6.7.5: they outlive this window
        self.pages.setCurrentIndex(PAGE_FINISH);self.refresh_finish()
        self.offer_desktop_icon()
        # 6.7.5: the projects' versions just changed; the Setup and Move lists read them again.
        self.refresh_projects()
        if 'codex' in self.selected and self.auto_hook_check:self.check_inline_hooks()

    def failed(self, code, message, remedy, action='retry'):
        self.install_button.setEnabled(True); self.diagnostic_run.setEnabled(True)
        self.end_run_log('Paused' if code=='CANCELLED' else 'Needs attention',detail=None if code=='CANCELLED' else code)
        if code=='CANCELLED':
            self.show_stopped(); return
        self.stage_name.setText('Setup needs your attention'); self.progress.setRange(0,100); self.progress.setValue(0)
        needs_long_paths=action==long_paths.ACTION
        self.progress_detail.setText('' if needs_long_paths else message)
        self.progress_detail.setVisible(not needs_long_paths)
        self.long_paths_status.setText('' if code=='LONG_PATHS_OFF' else message)
        self.long_paths_status.setVisible(needs_long_paths and code!='LONG_PATHS_OFF')
        self.long_paths_card.setVisible(needs_long_paths)
        # The card replaces the empty progress and stage list, so it fits the default window size.
        for widget in (self.stage_frame, self.percent_label, self.progress): widget.setVisible(not needs_long_paths)
        self.activity.appendPlainText(f'\n{code}\n{message}\n\nNext step: {remedy}')
        self.pause.hide(); self.retry_button.setVisible(not needs_long_paths); self.error_diagnostics.show()
        self.last_error_action=action;self.error_open_app.setVisible(action in HOST_NAMES)
        if self.pages.currentIndex() == 4: self.diagnostic_text.setPlainText(f'{code}\n{message}\n\n{remedy}')

    def show_stopped(self):
        """7.8.0: a run the person stopped says where it stopped and what that means, with Retry or Leave it. It said
        "Setup paused" and "Setup needs your attention" over an empty bar, which read like something broke."""
        from .system import stop_details, stopped_text
        phase=self.last_progress_stage
        step=self.stage_checks[phase][1] if phase in self.stage_checks else 'Check the selected projects'
        try:
            self.engine.reload_state();state=self.engine.state
        except SetupError:
            state={}
        # What the run had done when the stop took effect: which projects were finished and which not started (a
        # stop never lands inside a project), from the record the run itself left (stop_details).
        details=stop_details(state,phase,self.run_started)
        details['apps']=[HOST_NAMES.get(k,k) for k in details['apps']]
        self.stopped_line=stopped_text(step,retry=True,**details)
        self.stage_name.setText('You stopped Setup')
        self.progress_detail.setText(self.stopped_line);self.progress_detail.show()
        self.long_paths_card.hide();self.stage_frame.show()
        for widget in (self.percent_label,self.progress):widget.hide()   # no empty bar: nothing went wrong
        if phase in self.stage_checks:
            # The last small steps have no row of their own: a stop there leaves the row above them finished.
            item,title=self.stage_checks[phase]
            item.setText('✓  '+title if details['stage'] in ('last_steps','end') else '–  '+title+' (stopped here)')
        self.activity.appendPlainText('\n'+self.stopped_line)
        self.pause.hide();self.error_diagnostics.hide();self.error_open_app.hide()
        self.leave_button.show();self.retry_button.show()
        if self.pages.currentIndex()==PAGE_DIAGNOSTICS:self.diagnostic_text.setPlainText(self.stopped_line)

    def leave_stopped(self):
        """7.8.0: Leave it: back to the first page with the choices as they were; nothing more runs."""
        if self.job and self.job.isRunning():return
        self.mode='install'
        for key,b in self.nav:b.setChecked(key=='install')
        self.pages.setCurrentIndex(PAGE_CHOOSE);self.update_steps(PAGE_CHOOSE)
        self.refresh_projects()   # a project updated before the stop shows its new version

    def turn_on_long_paths(self):
        """Windows shows its own permission prompt; once long paths are on, setup carries on."""
        try:
            long_paths.turn_on(int(self.winId()))
        except SetupError as error:
            self.failed(error.code, str(error), error.remedy, error.action)
            return
        self.retry_install()   # the same run carries on

    # -- 6.7.1 (W29): search by meaning, how far each project's notes are, and Finish now
    def search_projects(self):
        """(name, folder, current) for each set-up project Setup knows of on this screen: the
        projects listed on the first page and the ones this run set up. `current` means it runs
        this Setup's engine, so Finish now may prepare its notes."""
        seen={};results={os.path.normcase(r['project']):r for r in self.finish_results()
                         if r.get('state')=='installed' and r.get('project')}
        for project in self.project_rows:
            # 6.7.5: a memory moved out of this computer, or copied here, saves nothing here.
            if project.version and project.action not in ('Moved out','Move in'):
                key=os.path.normcase(project.path)
                seen[key]=(project.name,project.path,project.version==ENGINE_VERSION or key in results)
        for key,r in results.items():
            if key not in seen:seen[key]=(r.get('name') or Path(r['project']).name,r['project'],True)
        return list(seen.values())

    def refresh_search_progress(self):
        from . import search_progress
        if not self.search_cards:return
        running=bool(self.search_job and self.search_job.isRunning())
        rows=[];finishable=0
        for name,path,current in self.search_projects():
            key=os.path.normcase(path)
            live=self.search_live.get(key) if running else None
            if live is not None and 'counts' in live:
                rows.append((key,name,live['counts'],live['part'],live['detail']));continue
            entry=search_progress.progress(path)
            if not search_progress.unfinished(entry):continue
            detail='Waiting its turn.' if running and key in self.search_todo else search_progress.detail_text(entry)
            if current:finishable+=1
            else:detail+=' Update this project with Install / update first; then Finish now can do it here.'
            # 7.8.0: the time left, from this computer's own speed (the install's bounded preparation, or Measure)
            from .search_vectors import computer_speed, time_left_text
            left=time_left_text(entry.get('ready'),entry.get('records'),computer_speed(self.engine.state,entry.get('model')))
            if left:detail=(left+' '+detail).strip()
            rows.append((key,name,search_progress.counts_text(entry),search_progress.fraction(entry),detail))
        # 7.8.0: Finish now waits for the full check too, and the card says why (its button's tip as well)
        checking=self.full_check_running()
        can_finish=finishable>0 and not (self.job and self.job.isRunning()) and not checking
        stopping=running and self.search_job.cancel.is_set()
        for card_widget in self.search_cards:
            on_choose=card_widget is getattr(self,'search_card_choose',None)
            if on_choose and self.mode=='uninstall':card_widget.hide();continue
            card_widget.show_rows(rows,running=running,stopping=stopping,can_finish=can_finish,
                                  note=FULL_CHECK_BUSY if checking and rows and not running else self.search_note)
            card_widget.finish_button.setToolTip(FULL_CHECK_BUSY if checking else
                                                 'Prepare the rest here, at full speed. You can keep working meanwhile.')

    def finish_search_now(self):
        from . import search_progress
        if self.search_job and self.search_job.isRunning():return
        if self.job and self.job.isRunning():
            QMessageBox.information(self,'Setup is busy','Setup is installing or checking right now. Finish now is available '
                                    'again when that is done.');return
        if self.full_check_running():
            QMessageBox.information(self,'The full check is running',FULL_CHECK_BUSY);return   # 7.8.0: one at a time
        todo=[(name,path) for name,path,current in self.search_projects()
              if current and search_progress.unfinished(search_progress.progress(path))]
        if not todo:
            self.search_note='Nothing is left to prepare here.';self.refresh_search_progress();return
        self.search_note=None;self.search_live={};self.search_todo={os.path.normcase(path) for name,path in todo}
        loc=self.loc

        def work(emit,cancel):
            from .search_vectors import run_worker,summary
            from .search_model import project_model
            Engine(loc,emit,cancel).start_search_service()
            lines=[]
            for name,path in todo:
                if cancel.is_set():break
                entry=search_progress.progress(path)
                if not search_progress.unfinished(entry):continue
                switch=entry['action']=='switch' and entry['model']!=project_model(Path(path)/'project_memory')
                emit('search_row',path,{'event':'progress','state':'starting','entry':entry})
                try:
                    result=run_worker(loc,path,'switch' if switch else 'prepare',model=entry['model'] if switch else None,
                                      seconds=3600,setup_cutoff=entry.get('setup_cutoff') if switch else None,
                                      on_event=lambda packet,path=path:emit('search_row',path,packet),cancel=cancel)
                    lines.append(search_progress.finished_text(name,summary(result)))
                except SetupError as error:
                    lines.append(f'{name}: {error} {error.remedy}'.strip())
            if cancel.is_set():lines.append('Stopped. What was done is kept; the rest gets ready a little at a time while each project is used.')
            return lines
        self.search_job=Job(work,self)
        self.search_job.progress.connect(self.search_event)
        self.search_job.done.connect(self.search_done)
        self.search_job.failed.connect(self.search_failed)
        self.search_job.finished.connect(self.refresh_search_progress)
        self.search_job.start()
        self.refresh_search_progress()

    def search_event(self,stage,message,packet):
        """A progress packet from the worker (stage 'search_row', message = the project folder)."""
        from . import search_progress
        if stage!='search_row':
            self.search_note=message;self.refresh_search_progress();return
        if not isinstance(packet,dict):return
        key=os.path.normcase(message);live=self.search_live.setdefault(key,{'records':None,'ready':None})
        if 'entry' in packet:
            entry=packet['entry'] or {}
            live.update(records=entry.get('records'),ready=entry.get('ready'),total=None,done=0)
        elif type(packet.get('total')) is int and (packet.get('state')=='starting' or live.get('total') is None):
            live['total']=packet['total']      # one per fill: a switch has the new model's, then a catch-up
            live['started']=time.monotonic()   # 7.8.0: for the time left at this run's own speed
        if type(packet.get('done')) is int:live['done']=packet['done']
        total,done,records=live.get('total'),live.get('done') or 0,live.get('records')
        if total is not None and records is not None and records>=total:
            ready=min(records,records-total+done)
            live['counts']=f'{ready:,} of {records:,} notes ready';live['part']=ready/records if records else 1.0
        elif total:
            live['counts']=f'{done:,} of {total:,} prepared here';live['part']=done/total
        else:
            live['counts']=search_progress.counts_text(live);live['part']=search_progress.fraction(live)
        from .search_vectors import live_left_text
        live['detail']=live_left_text(done,total,time.monotonic()-live['started'] if live.get('started') else None)
        self.search_note=None;self.refresh_search_progress()

    def search_done(self,lines):
        self.search_live={};self.search_note='\n'.join(lines) if lines else None;self.refresh_search_progress()

    def search_failed(self,code,message,remedy,action):
        self.search_live={}
        self.search_note=('Stopped. What was done is kept; the rest gets ready a little at a time while each project is used.' if code=='CANCELLED'
                          else f'{message} {remedy}'.strip())
        self.refresh_search_progress()

    def stop_search_now(self):
        if self.search_job and self.search_job.isRunning():
            self.search_job.cancel.set();self.refresh_search_progress()

    def search_running_warning(self):
        """True (after saying so) while Finish now runs: Install / update waits for it."""
        if self.search_job and self.search_job.isRunning():
            QMessageBox.information(self,'Notes are being prepared','Setup is preparing notes for search by meaning. '
                                    'Click Stop on that card first (what is done is kept), then try again.')
            return True
        return False

    def finish_results(self):
        return self.engine.state.get('project_results',[]) if self.selected_projects else []

    def refresh_finish(self):
        """Lay out What's left for this run's apps and projects, from Setup's own state."""
        state=self.engine.state;selected=set(self.selected);results=self.finish_results()
        status=finish_steps.projects_status(results,ENGINE_VERSION)
        self.step_projects.set(status['state'],status['detail'],status['title'])
        self.results_button.setVisible(bool(results))
        self.result_table.clear()
        moved=False
        for r in results:
            outcome,note=finish_steps.result_row(r,HOST_NAMES)
            if isinstance(r.get('family_note'),str) and r['family_note']:
                # 7.8.0: what a move brought here or left behind (family_actions.carry_restrictions): on the
                # project's line, with the details open so it is seen
                note+=' '+r['family_note'];moved=True
            row=QTreeWidgetItem([r.get('name','?'),outcome,note]);row.setToolTip(0,r.get('project',''));row.setToolTip(2,note)
            self.result_table.addTopLevelItem(row)
        if status['state']=='attention' or moved:self.result_table.show()
        self.results_button.setText('Hide details' if not self.result_table.isHidden() else 'Show details')
        self.fit_results()
        self.refresh_backups_step()
        self.refresh_old_versions_step()
        self.refresh_aside_step()
        self.refresh_places_step()
        links=finish_steps.linked_status(results,self.links_separated)
        self.step_links.setVisible(links is not None)
        if links:
            self.step_links.set(links['state'],links['detail'],links['title'])
            self.links_button.setVisible(links['state']=='attention')
        from .search_model import BY_ID
        search=finish_steps.search_status(results,BY_ID.get(self.model_choice,{}).get('name',self.model_choice))
        self.step_search.setVisible(search is not None)
        if search:self.step_search.set(search['state'],search['detail'],search['title'])
        notes=finish_steps.old_notes_status(results,kept=self.notes_kept,removed=self.notes_removed)
        self.notes_found=notes['found'] if notes else []
        self.step_notes.setVisible(notes is not None)
        if notes:self.step_notes.set(notes['state'],notes['detail'],notes['title'])
        self.notes_button.setVisible(bool(self.notes_found));self.notes_keep_button.setVisible(bool(notes) and notes['state']=='todo')
        self.step_hooks.setVisible('codex' in selected)
        if ('codex' in selected and not self.hook_review and not (self.hook_job and self.hook_job.isRunning())
                and self.step_hooks.state!='attention'):
            self.step_hooks.set('todo','Codex runs Project Memory’s automatic checks only after you allow them. Click Check hooks; '
                                'Setup shows what changed before anything is allowed.')
            self.hook_button.setText('Check hooks');self.hook_button.setEnabled(True)
        cowork='cowork' in selected
        self.step_plugin.setVisible(cowork);self.step_saving.setVisible(cowork)
        if cowork:
            plugin=finish_steps.plugin_status(self.loc,state);self.plugin_digest=plugin['digest']
            self.step_plugin.set(plugin['state'],plugin['detail'],plugin['title'])
            self.plugin_done_button.setVisible(plugin['state']=='todo');self.plugin_button.setEnabled(plugin['digest'] is not None)
            self.plugin_button.setObjectName('primary' if plugin['state']=='todo' else '');_restyle(self.plugin_button)
            if plugin['state']!='todo':self.plugin_note.hide()   # 7.8.0: its note is only for a step still open
            saving=finish_steps.saving_status(state);self.step_saving.set(saving['state'],saving['detail'],saving['title'])
        claude='claude-code' in selected
        self.step_claude_saving.setVisible(claude)
        if claude:
            saving=finish_steps.claude_saving_status(state)
            self.step_claude_saving.set(saving['state'],saving['detail'],saving['title'])
        # 7.1.1: shown with Claude Code in this run, or whenever Setup has set the chat-log period before.
        logs=claude or claude_logs.has_record(state)
        self.step_claude_logs.setVisible(logs)
        if logs:self.refresh_claude_logs()
        self.refresh_search_apps()
        # 6.6.8: the same test Diagnostics uses, so the two never disagree about this step.
        review='claude-code' in selected and finish_steps.statusline_review_pending(state)
        self.step_statusline.setVisible(review)
        if review and self.statusline_skipped:
            self.step_statusline.set('info','Skipped for now. Claude Code works as normal, but Project Memory cannot see how '
                                     'full its chats are, so automatic checkpoints there wait until you review this.',
                                     'Status line skipped')
        elif review:
            self.step_statusline.set('todo','Status-line setup needs your review. The current command is kept until you '
                                     'approve the change; automatic context readings are not active until then.',
                                     'Review the Claude Code status line')
        self.statusline_skip_button.setVisible(review and not self.statusline_skipped)
        self.refresh_chats(results)
        self.refresh_new_version(results)
        self.refresh_desktop_icon()
        self.refresh_chat_copy()
        self.refresh_openclaw()
        self.results_when.setText(move_steps.results_line(self.results_at))
        self.update_finish_summary()
        self.refresh_search_progress()

    def refresh_openclaw(self):
        """7.7.0: the OpenClaw row: shown once OpenClaw is set up or was chosen in this run."""
        if not hasattr(self,'step_openclaw'):return
        from . import openclaw_setup
        try:
            st=openclaw_setup.status(self.loc,self.engine.state)
        except Exception:   # never in the way of the page: no row when it cannot be read
            self.step_openclaw.hide();return
        shown=st['recorded'] or 'openclaw' in (self.selected or [])
        self.step_openclaw.setVisible(shown)
        if shown:
            row=openclaw_setup.finish_status(st)
            self.step_openclaw.set(row['state'],row['detail'],row['title'])
            self.openclaw_change.setVisible('saving' in row['buttons'])

    def refresh_claude_logs(self):
        """7.1.1: the Claude Code chat logs row, from Claude Code's settings file as it is now."""
        try:
            st=claude_logs.status(self.loc,self.engine.state,with_logs=False)
        except Exception as error:   # the row says why; nothing else on the page depends on it
            st={'state':'error','error':{'message':str(error)}}
        self.claude_logs_status=st
        run=self.claude_logs_run or {}
        row=claude_logs.finish_status(st,chosen=run.get('chosen'),failed=run.get('failed'))
        self.step_claude_logs.set(row['state'],row['detail'],row['title'])
        self.claude_logs_keep.setVisible('keep' in row['buttons'])
        self.claude_logs_skip.setVisible('skip' in row['buttons'])
        self.claude_logs_back.setVisible('change_back' in row['buttons'])

    def refresh_search_apps(self):
        """7.2: the search connector row: the apps that can search memory, read-only, or what to do."""
        if self.loc.system=='Linux':   # Linux: not offered (search_connector.found_apps says why)
            self.step_search_apps.setVisible(False);return
        try:
            st=search_connector.status(self.loc,self.engine.state)
        except Exception:   # the row is optional: hidden when it cannot be read
            self.step_search_apps.setVisible(False);return
        row=search_connector.finish_status(st,self.search_connector_run)
        self.step_search_apps.setVisible(True)
        self.step_search_apps.set(row['state'],row['detail'],row['title'])
        self.search_apps_add.setVisible('add' in row['buttons'])
        self.search_apps_choose.setVisible('choose' in row['buttons'])
        self.search_apps_copy.setVisible('copy' in row['buttons'])
        self.search_apps_remove.setVisible('remove' in row['buttons'])

    def refresh_chat_copy(self):
        """8.0.0: the row that points at the control panel's question about keeping a copy of the chats. Shown when
        the control panel is installed and a project's memory is here on this version; hidden when it cannot be read."""
        try:
            from . import control_panel
            control_panel.command(self.loc)
            row=finish_steps.chat_copy_status(self.loc,[p.path for p in self.move_candidates()[0]])
        except Exception:   # the row is optional
            row=None
        self.step_chat_copy.setVisible(row is not None)
        if row is not None:
            self.step_chat_copy.set(row['state'],row['detail'],row['title']);self.chat_copy_open.setText(row['button'])

    def refresh_desktop_icon(self):
        """The Control panel icon: its row on What's left, or (after an Install / update, while it is not on the
        desktop) the box beside Close. Both stay hidden while the control panel is not installed."""
        try:
            st=desktop_icon.status(self.loc,self.engine.state,self.desktop)
        except Exception:   # the row is optional: hidden when it cannot be read
            st={'state':'unavailable'}
        pending=self.desktop_icon_pending and st['state']=='absent'
        self.desktop_icon_box.setVisible(pending)
        shown=st['state']!='unavailable' and not pending
        self.step_desktop_icon.setVisible(shown)
        if shown:
            row=desktop_icon.finish_status(st,self.loc.system)
            self.step_desktop_icon.set(row['state'],row['detail'],row['title'])
            self.desktop_icon_add.setVisible('add' in row['buttons'])
            self.desktop_icon_remove.setVisible('remove' in row['buttons'])

    def offer_desktop_icon(self):
        """After an Install / update: the box beside Close, ticked unless the person said no to it before."""
        try:
            st=desktop_icon.status(self.loc,self.engine.state,self.desktop)
        except Exception:
            return
        if st['state']!='absent':return
        if not self.desktop_icon_pending:   # a second run in the same window keeps what the box shows
            self.desktop_icon_box.setChecked(not st.get('declined'))
        self.desktop_icon_pending=True
        self.refresh_desktop_icon();self.update_finish_summary()

    def apply_desktop_icon_choice(self):
        """Setup closes with the box shown: ticked puts the icon on the desktop; unticked is remembered, so the box
        comes unticked next time. A problem is said plainly; Setup still closes."""
        if not self.desktop_icon_pending:return
        self.desktop_icon_pending=False
        from .guard import message
        try:
            if self.desktop_icon_box.isChecked():
                desktop_icon.put_on_desktop(self.loc,self.desktop)
            else:
                desktop_icon.remember_declined(self.loc)
        except Exception as error:
            _alert('Control panel icon',message(error))

    def put_desktop_icon(self):
        desktop_icon.put_on_desktop(self.loc,self.desktop)   # a SetupError says what to do (the button's guard)
        self.desktop_icon_pending=False
        self.engine.reload_state();self.refresh_desktop_icon();self.update_finish_summary()

    def remove_desktop_icon(self):
        removed,line=desktop_icon.take_off_desktop(self.loc,self.desktop)
        self.desktop_icon_pending=False
        self.engine.reload_state();self.refresh_desktop_icon();self.update_finish_summary()
        if line and not removed:QMessageBox.information(self,'Kept as it is',line)

    def choose_search_projects(self):
        """7.2.1: which projects each app may search (none until ticked)."""
        from .project_access_dialog import SearchProjectsDialog
        try:
            st=search_connector.status(self.loc,self.engine.state)
            apps=[*st['added'],*st['missing']]
        except Exception:
            apps=[]
        SearchProjectsDialog(self.loc,[*apps,'other'],self).exec()
        # The dialog writes Setup's state directly; never save a stale copy later.
        self.engine.reload_state();self.refresh_search_apps();self.update_finish_summary()

    def open_families(self):
        from .family_dialog import FamiliesDialog
        FamiliesDialog(self.loc,self,set_up=self.add_family_folder,move=self.show_move).exec()
        # The window writes Setup's state directly; never save a stale copy later.
        self.engine.reload_state();self.update_project_count()

    def add_family_folder(self, path):
        """7.3.0: Set up… on another memory in a project's folder: it joins the list, ticked, for Install / update."""
        if path not in self.extra_projects:self.extra_projects.append(path)
        self.refresh_projects()

    def open_private_projects(self):
        from .project_access_dialog import PrivateProjectsDialog
        PrivateProjectsDialog(self.loc,self).exec()
        # The dialog writes Setup's state directly; never save a stale copy later.
        self.engine.reload_state();self.update_project_count()

    def add_search_apps(self):
        try:
            results=search_connector.apply(self.loc)
        except (SetupError,OSError) as error:
            results={'_run':{'state':'failed','message':str(error)}}
        self.search_connector_run={k:v.get('state') for k,v in results.items()}
        failed=[v.get('message') for v in results.values() if v.get('state')=='failed' and v.get('message')]
        self.engine.reload_state();self.refresh_search_apps();self.update_finish_summary()
        if failed:QMessageBox.information(self,'Not added everywhere',' '.join(failed))

    def copy_search_settings(self):
        QApplication.clipboard().setText(search_connector.snippet(self.loc))
        original=self.search_apps_copy.text();self.search_apps_copy.setText('Copied ✓')
        QTimer.singleShot(1800,lambda:self.search_apps_copy.setText(original))

    def remove_search_apps(self):
        answer=QMessageBox.question(self,'Remove the search connector?',
            'Take Project Memory search out of the apps Setup added it to? They can no longer read the memory of the '
            'projects set up here. Nothing in the memory changes.',
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,QMessageBox.StandardButton.Cancel)
        if answer!=QMessageBox.StandardButton.Yes:return
        try:
            warnings=search_connector.remove(self.loc)
        except (SetupError,OSError) as error:
            warnings=[str(error)]
        self.search_connector_run={}
        self.engine.reload_state();self.refresh_search_apps();self.update_finish_summary()
        if warnings:QMessageBox.information(self,'Kept as it is',' '.join(warnings))

    def keep_claude_logs(self):
        try:
            claude_logs.apply(self.loc);self.claude_logs_run={'chosen':True,'failed':None}
        except SetupError as error:
            self.claude_logs_run={'chosen':True,'failed':str(error)}
        self.engine.reload_state();self.refresh_claude_logs();self.update_finish_summary()

    def skip_claude_logs(self):
        self.claude_logs_run={'chosen':False,'failed':None}
        self.refresh_claude_logs();self.update_finish_summary()

    def change_back_claude_logs(self):
        answer=QMessageBox.question(self,'Change back?',claude_logs.change_back_question(self.claude_logs_status or {}),
                                    QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,
                                    QMessageBox.StandardButton.Cancel)
        if answer!=QMessageBox.StandardButton.Yes:return
        try:
            warnings=claude_logs.change_back(self.loc)
        except SetupError as error:
            warnings=[str(error)]
        self.claude_logs_run={'chosen':False,'failed':None}
        self.engine.reload_state();self.refresh_claude_logs();self.update_finish_summary()
        if warnings:QMessageBox.information(self,'Kept as it is',' '.join(warnings))

    def refresh_new_version(self, results=None):
        """6.7.4: which projects set up in this run have not run their hooks with the new
        version yet, read from the same hook records Diagnostics uses. Shown only when one has not;
        once shown it stays, and ticks each line off as its run is seen."""
        results = self.finish_results() if results is None else results
        since = self.run_started or self.results_at or time.time()
        lines = finish_steps.new_version_lines(self.loc.data, self.engine.state, results, since=since)
        status = finish_steps.new_version_status(lines)
        if self.all_checks is not None and status is not None:
            # 7.5.0: after Check all projects, each line says what that check found
            from . import check_all
            rows = check_all.lines(self.loc.data, self.engine.state, self.all_checks, since=since)
            done = bool(rows) and all(r['state'] in ('seen', 'ticked') for r in rows)
            status = {'state': 'done' if done else 'todo', 'detail': check_all.summary_text(rows),
                      'title': finish_steps.NEW_VERSION_DONE_TITLE if done else finish_steps.NEW_VERSION_TITLE}
        show = status is not None and (status['state'] != 'done' or self.new_version_shown)
        self.step_new_version.setVisible(show)
        if not show:return
        if not self.new_version_shown:
            self.new_version_shown = True
            self.keep_results()
        self.new_version_shown = True
        self.step_new_version.set(status['state'], status['detail'], status['title'])
        waiting = status['state'] != 'done'
        for widget in (self.new_version_hint, self.check_prompt_button, self.check_again_button,
                       self.check_all_button, self.run_check_button):
            widget.setVisible(waiting)

    def check_all_projects(self):
        """7.5.0: check every registered project in the background, no chat needed."""
        if self.check_job is not None and self.check_job.isRunning():return
        from . import check_all
        state=dict(self.engine.state);release=self.loc.release
        self.check_job=Job(lambda emit,cancel:check_all.check_all(release,state,cancel=cancel),self)
        self.check_job.done.connect(self.checked_all_projects)
        self.check_job.failed.connect(lambda code,message,remedy,action:self.checked_all_projects(None,message))
        self.check_all_button.setEnabled(False);self.check_all_button.setText('Checking…')
        self.check_job.start()

    def checked_all_projects(self, checks, problem=None):
        self.check_all_button.setEnabled(True);self.check_all_button.setText('Check all projects')
        if checks is None:
            QMessageBox.information(self,'Check all projects','The check could not finish. '+str(problem or ''))
            return
        self.all_checks=checks
        self.engine.reload_state();self.refresh_new_version();self.update_finish_summary()

    def run_app_checks(self):
        """7.5.0 (optional): one short check chat per app, started by Setup through the app's own command
        line. Asked first: it uses a few tokens of the person's plan."""
        if self.check_job is not None and self.check_job.isRunning():return
        from . import check_all
        state=dict(self.engine.state)
        checks=self.all_checks or []
        ready={host:next((r['project'] for r in checks if r['state']=='ready' and host in r['hosts']),None) for host in finish_steps.HOOK_APPS}
        targets=[(h,root) for h,root in ready.items() if root]
        if not targets:
            QMessageBox.information(self,'Run the check for me','Choose Check all projects first: the check chat runs in a project whose own check passed.')
            return
        names=' and '.join(finish_steps.SHORT[h] for h,_ in targets)
        answer=QMessageBox.question(self,'Run the check for me',
            f'Setup will run one short check chat in {names}, in the background, through the app\'s command line program. '
            'It uses a few tokens of your plan and never skips a permission. Go ahead?')
        if answer!=QMessageBox.StandardButton.Yes:return
        data,loc=self.loc.data,self.loc
        apps={h.key:h for h in (self.hosts or [])}
        def work(emit,cancel):
            # 7.6.0: Setup's locations and the detected app, so Codex is found inside the ChatGPT app.
            return [(h,check_all.run_app_check(data,state,h,root,loc=loc,app=apps.get(h))) for h,root in targets if not cancel.is_set()]
        self.check_job=Job(work,self)
        self.check_job.done.connect(self.ran_app_checks)
        self.check_job.failed.connect(lambda code,message,remedy,action:QMessageBox.information(self,'Run the check for me',message))
        self.run_check_button.setEnabled(False);self.run_check_button.setText('Running…')
        self.check_job.start()

    def ran_app_checks(self, results):
        self.run_check_button.setEnabled(True);self.run_check_button.setText('Run the check for me')
        lines=[finish_steps.SHORT[h]+(': done.' if r['ok'] else ': '+r['reason']) for h,r in results or []]
        if lines:QMessageBox.information(self,'Run the check for me','\n'.join(lines))
        self.engine.reload_state();self.refresh_new_version();self.update_finish_summary()

    def copy_check_prompt(self):
        QApplication.clipboard().setText(finish_steps.CHECK_PROMPT)
        self.check_prompt_button.setText('Copied ✓')
        QTimer.singleShot(1800, lambda: self.check_prompt_button.setText('Copy check prompt'))

    def check_new_version(self):
        """Check again: read the hook records once more and tick off each project whose run is seen."""
        self.engine.reload_state()
        self.refresh_new_version(); self.update_finish_summary()
        if not self.check_again_button.isHidden():
            # Nothing new yet: the button says it looked, so the click never seems lost.
            self.check_again_button.setText('Checked ✓')
            QTimer.singleShot(1800, lambda: self.check_again_button.setText('Check again'))

    def refresh_chats(self, results):
        selected=[h for h in ('codex','claude-code','cowork') if h in self.selected]
        if results:
            lines=[]
            if 'codex' in selected:lines.append('Codex: start a new chat in each updated project; no activation prompt is needed.')
            if 'claude-code' in selected:lines.append('Claude Code: restart its session in each updated project.')
            if 'cowork' in selected:lines.append('Cowork: start a new task with the project folder; if it does not connect by itself, paste the Cowork prompt.')
            lines.append('Chats that were open during setup keep the old connection.')
            title='Start fresh chats'
        else:
            lines=['Open the project you want in your app and paste its activation prompt into a new chat. '
                   'The chat sets the project up and reports what it checked.']
            title='Activate a project'
        self.step_chats.set('done' if self.chats_done else 'todo','\n'.join(lines),title)
        self.open_buttons['codex'].setVisible('codex' in selected and bool(results))
        self.open_buttons['cowork'].setVisible('cowork' in selected and bool(results))
        for key,widget in self.copy_buttons.items():
            widget.setVisible(key in selected and (key=='cowork' or not results))
        self.copy_activation_button=self.copy_buttons['cowork' if 'cowork' in selected and results else next(iter(selected),'cowork')]
        self.chats_done_button.setVisible(not self.chats_done)

    def update_finish_summary(self):
        visible=[step for step in self.finish_steps if not step.isHidden()]
        number=0
        for step in visible:
            if step.state!='info':number+=1;step.renumber(number)
        left=sum(step.state in OPEN_STATES for step in visible)
        self.finish_text.setText('All done. You can close Setup.' if not left else
            f'Setup has done its part. {left} step{"s" if left!=1 else ""} left. Work down the list; each step ticks itself off when it is done.')
        self.close_button.setObjectName('primary' if not left else '');_restyle(self.close_button)

    def toggle_results(self):
        self.result_table.setVisible(self.result_table.isHidden())
        self.results_button.setText('Hide details' if not self.result_table.isHidden() else 'Show details')

    def fit_results(self, width=None):
        """6.7.1: every note in full, and the table as tall as its rows (up to 420 px)."""
        table=self.result_table
        fit_wrapped_rows(table,2,width=width)
        rows=sum(max(0,table.topLevelItem(i).sizeHint(2).height()) for i in range(table.topLevelItemCount()))
        table.setMinimumHeight(max(150,min(420,rows+table.header().sizeHint().height()+2*table.frameWidth()+4)))

    def plugin_imported(self):
        if not self.plugin_digest:
            self.plugin_note.setText('There is no plugin ZIP yet: run Install / update with Claude Cowork ticked.')
            self.plugin_note.show();return
        finish_steps.acknowledge_plugin(self.loc,self.plugin_digest)
        self.engine.reload_state();self.refresh_finish()
        # 7.8.0: done, the step ticks itself off and says so. Still open, Claude's own copy still shows the older
        # plugin (Setup reads it): said here, so the click never seems to do nothing.
        if self.step_plugin.state=='todo':
            self.plugin_note.setText('Noted, but Claude still shows the older plugin, so this step stays open. Do the '
                                     'steps above in Claude, then click Done again.')
            self.plugin_note.show()

    def change_cowork_saving(self):
        self.open_cowork_trust();self.refresh_finish()

    def change_claude_saving(self):
        self.open_claude_trust();self.refresh_finish()

    def mark_chats_done(self):
        self.chats_done=True;self.refresh_chats(self.finish_results());self.update_finish_summary()

    def keep_old_notes(self):
        self.notes_kept=True;self.refresh_finish()

    def survey_old_backups(self):
        """7.6.0: sizes are worked out in the background (tens of GB of files on a busy Mac)."""
        if self.backups_job is not None and self.backups_job.isRunning():return
        from .upgrade_backups import survey
        projects=[p for p in (self.engine.state.get('projects') or {}) if Path(p).is_dir()]
        def work(emit,cancel):
            return {p:survey(p) for p in projects if not cancel.is_set()}
        self.backups_job=Job(work,self)
        self.backups_job.done.connect(self.surveyed_old_backups)
        self.backups_job.failed.connect(lambda *args:None)
        self.backups_job.start()

    def surveyed_old_backups(self, result):
        self.backups_survey=result or {};self.refresh_backups_step()

    def refresh_backups_step(self):
        from .upgrade_backups import SHOW_FROM_BYTES, KEEP_NEWEST, gigabytes
        if self.backups_survey is None:
            self.step_backups.setVisible(False);self.survey_old_backups();return
        names={p:(self.engine.state.get('projects') or {}).get(p,{}).get('name') or Path(p).name for p in self.backups_survey}
        found={p:s for p,s in self.backups_survey.items() if s['remove']}
        free=sum(s['free_bytes'] for s in found.values())
        if self.backups_moved:
            count,size=self.backups_moved
            self.step_backups.setVisible(True);self.backups_button.setVisible(free>=SHOW_FROM_BYTES)
            self.step_backups.set('done',f'Moved {count} old backups ({gigabytes(size)}) to the Trash. Empty the Trash to '
                                         'free the space; until then you can put any of them back.')
            return
        self.step_backups.setVisible(free>=SHOW_FROM_BYTES)
        if free>=SHOW_FROM_BYTES:
            where=', '.join(names[p] for p in sorted(found,key=lambda p:-found[p]['free_bytes'])[:3])
            more=len(found)-3
            self.backups_button.setVisible(True)
            self.step_backups.set('info',f'{sum(len(s["remove"]) for s in found.values())} old upgrade backups use '
                                         f'{gigabytes(free)} ({where}{f" and {more} more" if more>0 else ""}). Setup keeps '
                                         f'the last {KEEP_NEWEST} of each project, and any it still needs for an update or Go back.')

    def trash_old_backups(self):
        """Only after the person confirms; folders go to the Trash, so each can still be put back."""
        from .upgrade_backups import move_to_trash
        if self.backups_survey is None:return
        found={p:s for p,s in self.backups_survey.items() if s['remove']}
        if not found:return
        if not self.confirm_trash_backups(found):return
        moved,problems=move_to_trash([item for s in found.values() for item in s['remove']],trash_path)
        self.backups_moved=(len(moved),sum(item['bytes'] for item in moved))
        if problems:QMessageBox.information(self,'Old upgrade backups','\n'.join(problems[:10]))
        self.backups_survey=None;self.refresh_finish()

    def confirm_trash_backups(self, found):
        from .upgrade_backups import gigabytes
        names={p:(self.engine.state.get('projects') or {}).get(p,{}).get('name') or Path(p).name for p in found}
        box=QMessageBox(self);box.setWindowTitle('Old upgrade backups');box.setIcon(QMessageBox.Question)
        total=sum(s['free_bytes'] for s in found.values())
        box.setText(f'Setup will move {sum(len(s["remove"]) for s in found.values())} old upgrade backups '
                    f'({gigabytes(total)}) to the Trash. Each project keeps its last 3 backups and any it still needs. '
                    'Until you empty the Trash you can put any of them back.')
        box.setDetailedText('\n'.join(f'{names[p]}: {len(s["remove"])} backups, {gigabytes(s["free_bytes"])}'
                                      for p,s in sorted(found.items(),key=lambda i:-i[1]['free_bytes'])))
        yes=box.addButton('Move to the Trash',QMessageBox.AcceptRole);box.addButton('Not now',QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is yes

    def survey_old_versions(self):
        if self.old_versions_job is not None and self.old_versions_job.isRunning():return
        from .old_versions import survey
        state=dict(self.engine.state)
        self.old_versions_job=Job(lambda emit,cancel:survey(self.loc,state),self)
        self.old_versions_job.done.connect(lambda result:(setattr(self,'old_versions_survey',result or {}),self.refresh_old_versions_step()))
        self.old_versions_job.failed.connect(lambda *args:None)
        self.old_versions_job.start()

    def refresh_old_versions_step(self):
        from .old_versions import SHOW_FROM_BYTES, gigabytes
        plan=self.old_versions_survey
        if plan is None:
            self.step_old_versions.setVisible(False);self.survey_old_versions();return
        old=plan.get('remove') or [];free=plan.get('free_bytes') or 0
        if self.old_versions_moved:
            count,size=self.old_versions_moved
            self.step_old_versions.setVisible(True);self.old_versions_button.setVisible(bool(old))
            self.step_old_versions.set('done',f'Moved {count} older {"version" if count==1 else "versions"} ({gigabytes(size)}) to the '
                                              'Trash. Empty the Trash to free the space; until then you can put any of them back.')
            return
        show=free>=SHOW_FROM_BYTES
        self.step_old_versions.setVisible(show);self.old_versions_button.setVisible(show)
        if show:
            self.step_old_versions.set('info',f'{len(old)} older versions of Project Memory use {gigabytes(free)}. Setup keeps the '
                                              f'installed one ({plan["installed"]}), the two before it for Go back, and any that is '
                                              'still in use. Your memories are not part of this: they are in your projects.')

    def trash_old_versions(self):
        """Only after the person confirms; folders go to the Trash, so each can still be put back."""
        from .old_versions import move_to_trash
        plan=self.old_versions_survey
        if not plan or not plan.get('remove') or not self.confirm_trash_old_versions(plan):return
        moved,problems=move_to_trash(plan['remove'],self.loc,dict(self.engine.state),trash_path)
        if moved:self.old_versions_moved=(len(moved),sum(item['bytes'] for item in moved))
        if problems:QMessageBox.information(self,'Older versions of Project Memory','\n'.join(problems[:10]))
        self.old_versions_survey=None;self.refresh_finish()

    def confirm_trash_old_versions(self, plan):
        from .old_versions import gigabytes
        box=QMessageBox(self);box.setWindowTitle('Older versions of Project Memory');box.setIcon(QMessageBox.Question)
        box.setText(f'Setup will move {len(plan["remove"])} older {"version" if len(plan["remove"])==1 else "versions"} of Project '
                    f'Memory ({gigabytes(plan["free_bytes"])}) to the Trash. {plan["installed"]} stays installed, and so do '
                    'the versions Go back and your apps need. No memory is touched. Until you empty the Trash you can put any '
                    'of them back.')
        box.setDetailedText('To the Trash:\n'+'\n'.join(f'{item["name"]} ({gigabytes(item["bytes"])})' for item in plan['remove'])
                            +'\n\nStays:\n'+'\n'.join(plan['keep']))
        yes=box.addButton('Move to the Trash',QMessageBox.AcceptRole);box.addButton('Not now',QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is yes

    def survey_set_aside(self):
        if self.aside_job is not None and self.aside_job.isRunning():return
        from .set_aside import survey
        projects=[p for p in (self.engine.state.get('projects') or {}) if Path(p).is_dir()]
        def work(emit,cancel):
            return {p:survey(p) for p in projects if not cancel.is_set()}
        self.aside_job=Job(work,self)
        self.aside_job.done.connect(lambda result:(setattr(self,'aside_survey',result or {}),self.refresh_aside_step()))
        self.aside_job.failed.connect(lambda *args:None)
        self.aside_job.start()

    def refresh_aside_step(self):
        from .upgrade_backups import gigabytes
        if self.aside_survey is None:
            self.step_aside.setVisible(False);self.survey_set_aside();return
        found={p:items for p,items in self.aside_survey.items() if items}
        if self.aside_moved:
            count,size=self.aside_moved
            self.step_aside.setVisible(True);self.aside_button.setVisible(bool(found))
            self.step_aside.set('done',f'Moved {count} set-aside {"copy" if count==1 else "copies"} ({gigabytes(size)}) to the '
                                       'Trash. Empty the Trash to free the space; until then you can put them back.')
            return
        self.step_aside.setVisible(bool(found));self.aside_button.setVisible(bool(found))
        if found:
            names={p:(self.engine.state.get('projects') or {}).get(p,{}).get('name') or Path(p).name for p in found}
            total=sum(i['bytes'] for items in found.values() for i in items)
            count=sum(len(items) for items in found.values())
            self.step_aside.set('info',f'{count} memory {"copy" if count==1 else "copies"} set aside by a move '
                                       f'({gigabytes(total)}: {", ".join(names[p] for p in found)}). Nothing was deleted. '
                                       'Once you have checked the project works at its new place, you can move them to '
                                       'the Trash.')

    def trash_set_aside(self):
        from .set_aside import move_to_trash
        found={p:items for p,items in (self.aside_survey or {}).items() if items}
        if not found or not self.confirm_trash_aside(found):return
        moved,problems=move_to_trash([i for items in found.values() for i in items],list(found),trash_path)
        self.aside_moved=(len(moved),sum(i['bytes'] for i in moved))
        if problems:QMessageBox.information(self,'Copies set aside by a move','\n'.join(problems[:10]))
        self.aside_survey=None;self.refresh_finish()

    def confirm_trash_aside(self, found):
        from .upgrade_backups import gigabytes
        names={p:(self.engine.state.get('projects') or {}).get(p,{}).get('name') or Path(p).name for p in found}
        box=QMessageBox(self);box.setWindowTitle('Copies set aside by a move');box.setIcon(QMessageBox.Question)
        total=sum(i['bytes'] for items in found.values() for i in items)
        box.setText(f'Setup will move these copies ({gigabytes(total)}) to the Trash. Do this only once you have checked '
                    'that each project works at its new place. Until you empty the Trash you can put them back.')
        box.setDetailedText('\n'.join(f'{names[p]}: {i["name"]} ({gigabytes(i["bytes"])})' for p,items in found.items() for i in items))
        yes=box.addButton('Move to the Trash',QMessageBox.AcceptRole);box.addButton('Not now',QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is yes

    def refresh_places_step(self):
        from .app_links import old_places
        try:
            found=old_places(self.loc,self.engine.state)
        except Exception:  # noqa: BLE001 - a step that cannot be worked out stays hidden
            found=[]
        self.places_button.setVisible(bool(found))
        if self.places_done and not found:
            self.step_places.setVisible(True)
            self.step_places.set('done','Codex\'s settings now name the new places. A copy of the file as it was is '
                                        f'kept in {self.places_done}. Codex and Claude Code each ask once about the new '
                                        'place; that is expected.')
            return
        self.step_places.setVisible(bool(found))
        if found:
            names=', '.join(sorted({f['name'] for f in found}))
            self.step_places.set('info',f'Codex\'s settings still name the old place of {names}, from before the move, '
                                        'with the trust you gave it there. Setup can give the new place that same '
                                        'entry, and remove the old one.')

    def confirm_update_places(self, found):
        box=QMessageBox(self);box.setWindowTitle('Codex\'s settings after a move');box.setIcon(QMessageBox.Question)
        box.setText('Setup will update these entries in Codex\'s settings (Show Details lists them). It keeps a copy of '
                    'the file first and changes nothing else in it. Quit Codex first, so it does not write its old '
                    'settings back.')
        box.setDetailedText('\n'.join((f'{f["name"]}: moves from {f["old"]} to {f["project"]}' if f['carry'] else
                                       f'{f["name"]}: {f["old"]} is removed (the new place has its own entry)')
                                      for f in found))
        yes=box.addButton('Update them',QMessageBox.AcceptRole);box.addButton('Not now',QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is yes

    def update_old_places(self):
        from .app_links import old_places, update_old_places
        found=old_places(self.loc,self.engine.state)
        if not found:   # 7.8.0: already done elsewhere: the step goes, and the button says why
            flash(self.places_button,'Nothing left to update');self.refresh_places_step();return
        if not self.confirm_update_places(found):return
        try:
            self.places_done=str(update_old_places(self.loc,found).parent)
        except SetupError as error:
            QMessageBox.information(self,'Codex\'s settings after a move',str(error)+'\n\n'+error.remedy);return
        self.refresh_places_step()

    def confirm_separate_copies(self, plan):
        box=QMessageBox(self);box.setWindowTitle('Make separate copies');box.setIcon(QMessageBox.Question)
        box.setText('Setup will give each file listed under Show Details its own copy in the project. The content stays '
                    'exactly the same, and the other copy (for example in a Claude chat\'s uploads) is not touched. '
                    'Then choose Run Setup again to finish the update.')
        box.setDetailedText('\n'.join(f"{r.get('name','?')}: {name}" for r,files in plan for name in files))
        yes=box.addButton('Make separate copies',QMessageBox.AcceptRole);box.addButton('Not now',QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is yes

    def make_separate_copies(self):
        """7.6.0: only after the person confirms; plain files only, never a memory database."""
        from .linked_files import linked_files, separate
        waiting=[r for r in self.finish_results() if r.get('code')=='LINKED_FILES' and r.get('state')!='installed']
        plan=[(r,linked_files(r['project'])) for r in waiting]
        for r,files in plan:
            if not files:self.links_separated.add(r['project'])
        plan=[(r,files) for r,files in plan if files]
        if plan and not self.confirm_separate_copies(plan):return
        problems=[]
        for r,files in plan:
            try:
                separate(r['project'],files);self.links_separated.add(r['project'])
            except (OSError,ValueError) as error:
                problems.append(f"{r.get('name','?')}: {error}")
        if problems:QMessageBox.information(self,'Make separate copies','\n'.join(problems))
        self.refresh_finish()

    def review_old_notes(self):
        """Show the exact lines first; remove only those, and only if the files did not change since."""
        from .old_instructions import remove_old_notes
        found=list(self.notes_found)
        if not found:return
        detail=[]
        for item in found:
            for entry in item['files']:
                for note in entry['notes']:
                    detail.append(f"{item['name']}: {entry['file']} lines {note['first_line']}-{note['last_line']}")
                    detail.extend('    '+line for line in note['lines'])
                    detail.append('')
        box=QMessageBox(self);box.setWindowTitle('Older Project Memory notes');box.setIcon(QMessageBox.Question)
        box.setText('Setup will remove only the lines listed under Show Details, from '+str(len(found))+' project(s). '
                    'A copy of each file is kept in the project’s project_memory/upgrade-audits folder. '
                    'Everything else in the files, including your own rules, stays as it is.')
        box.setDetailedText('\n'.join(detail))
        remove=box.addButton('Remove these lines',QMessageBox.AcceptRole);box.addButton('Not now',QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not remove:return
        problems=[]
        for item in found:
            try:
                changed=remove_old_notes(self.loc,item['project'],ENGINE_VERSION,expected=item['files'])
            except (OSError,SetupError) as error:
                problems.append(item['name']+': '+str(error));continue
            if any(c['state']=='removed' for c in changed):self.notes_removed.append({'name':item['name'],'changes':changed})
            if any(c['state']=='changed_since_review' for c in changed):problems.append(item['name']+': the file changed since you reviewed it; review again.')
        if problems:QMessageBox.information(self,'Older Project Memory notes','\n'.join(problems))
        self.refresh_finish()

    def skip_statusline(self):
        self.statusline_skipped=True;self.refresh_finish()

    def review_statusline(self):
        from .statusline_dialog import StatuslineReviewDialog
        dialog=StatuslineReviewDialog(self.loc,self)
        dialog.exec()
        self.engine.reload_state();self.refresh_finish()

    def hook_service(self,emit,cancel):
        from .hook_review import review_roots
        host=next((h for h in self.hosts if h.key=='codex'),None)
        return self.hook_service_factory(self.loc,host,emit=emit,cancel=cancel,
                                         project_roots=review_roots(self.loc,[p.path for p in self.selected_projects]))

    def check_inline_hooks(self):
        if self.hook_job and self.hook_job.isRunning():return
        self.hook_button.setEnabled(False);self.hook_button.setText('Checking…');self.hook_action=None
        self.step_hooks.set('working','Checking whether Codex already allows Project Memory’s hooks…')
        if self.pages.currentIndex()==3:self.update_finish_summary()
        self.start_hook_job(lambda emit,cancel:self.hook_service(emit,cancel).inspect())

    def start_hook_job(self,operation):
        self.hook_job=Job(operation,self)
        self.hook_job.done.connect(self.inline_hook_result)
        self.hook_job.failed.connect(self.inline_hook_failed)
        self.hook_job.start()

    def inline_hook_result(self,review):
        self.hook_review=review;trusted=review.get('status')=='trusted'
        action,self.hook_action=self.hook_action,None
        # 6.6.7 (F40): older Project Memory hooks inside projects make the new hooks stand
        # down there; Allow replaces them (backed up first), even when Codex already allows.
        reviews=review.get('project_reviews',[])
        old=[p for p in reviews if p.get('old_hook_count')]
        names=', '.join(Path(p['project']).name for p in old[:3])+('…' if len(old)>3 else '')
        self.hook_button.setText('Replace old hooks' if trusted and old else 'Allowed' if trusted else 'Allow Project Memory')
        self.hook_button.setEnabled(not trusted or bool(old))
        events=list(dict.fromkeys(EVENT_LABELS.get(h['eventName'],h['eventName']) for h in review.get('hooks',[])))
        count=f' ({len(events)})' if events else ''
        if trusted and old:detail=(f'Codex allows Project Memory’s automatic checks, but {names} still '
                                   f'{"has" if len(old)==1 else "have"} older Project Memory hooks, so the new ones stand down there. '
                                   'Click Replace old hooks: Setup backs them up and removes them. Other hooks are kept.')
        elif trusted and action=='allow':
            # 6.6.8: right after the click, say what was done (it said "Nothing to do here").
            detail=(f'Done: Codex now allows Project Memory’s automatic checks{count}. Start a new Codex chat in your '
                    'project to use them.')
        elif trusted and action=='replace':detail='Done: Codex allows Project Memory’s automatic checks.'
        elif trusted:detail='Codex already allows Project Memory’s automatic checks. Nothing to do here.'
        else:
            detail=('Codex needs your OK before it runs Project Memory’s updated automatic checks'+count+
                    '. Click Allow Project Memory; Setup saves your choice in Codex and checks it. What runs? lists them.')
            if old:detail+=(f' It also replaces the older Project Memory hooks in {names} '
                            '(backed up first; other hooks are kept).')
        replaced=[r for r in review.get('old_hooks_replaced') or [] if r.get('state')=='replaced']
        if replaced:
            done=list(dict.fromkeys(Path(r['project']).name for r in replaced))
            detail+=(' Replaced older Project Memory hooks in '+', '.join(done[:3])+('…' if len(done)>3 else '')+
                     ' (backed up first). Start a new Codex chat there.')
        extra=[p for p in reviews if p['status'] in ('review_required','unverified')]
        if extra:detail+=f' {len(extra)} project(s) also need a check inside Codex; How? shows where.'
        self.step_hooks.set('done' if trusted and not extra and not old else 'todo',detail)
        self.engine.reload_state()
        if self.pages.currentIndex()==3:self.update_finish_summary()

    def inline_hook_failed(self,code,message,remedy,action='retry'):
        self.hook_review=None;self.hook_action=None;self.hook_button.setEnabled(True);self.hook_button.setText('Check again')
        self.step_hooks.set('attention',message+' '+remedy)
        if self.pages.currentIndex()==3:self.update_finish_summary()

    def allow_inline_hooks(self):
        if self.hook_job and self.hook_job.isRunning():return
        if not self.hook_review:self.check_inline_hooks();return
        if self.hook_review.get('status')=='trusted' and not self.hook_review.get('old_project_hooks'):return
        reviewed=self.hook_review
        self.hook_button.setEnabled(False)
        self.hook_button.setText('Replacing old hooks…' if reviewed.get('status')=='trusted' else 'Saving your choice…')
        self.hook_action='replace' if reviewed.get('status')=='trusted' else 'allow'
        self.start_hook_job(lambda emit,cancel:self.hook_service(emit,cancel).allow(reviewed))

    def show_inline_hook_details(self):
        if not self.hook_review:
            QMessageBox.information(self,'Project Memory hooks','Click Check hooks first; Setup then lists exactly what would run.');return
        dialog=QDialog(self);dialog.setWindowTitle('Project Memory hook details');dialog.resize(760,560)
        layout=QVBoxLayout(dialog);icon=QLabel();icon.setPixmap(QIcon(str(self.loc.bundle/'assets/codex-hooks.svg')).pixmap(40,40));layout.addWidget(icon)
        # 6.6.8: when each check runs and which program it starts; the raw commands only on request.
        summary,technical=self.hook_details_text(self.hook_review['hooks'])
        dialog.summary=label(summary);layout.addWidget(dialog.summary)
        view=QTextEdit();view.setReadOnly(True);view.setPlainText(technical);view.hide();dialog.technical=view
        toggle=button('Show technical details',lambda:(view.setVisible(view.isHidden()),
            toggle.setText('Hide technical details' if not view.isHidden() else 'Show technical details')))
        dialog.toggle=toggle;layout.addWidget(toggle,0,Qt.AlignLeft);layout.addWidget(view,1)
        layout.addStretch();layout.addWidget(button('Back',dialog.accept));self.hook_details_dialog=dialog;dialog.exec()

    @staticmethod
    def hook_details_text(hooks):
        """(plain list, technical text) for What runs?: each event and the plain program path."""
        from .integrations import hook_program
        found=[(EVENT_LABELS.get(h['eventName'],h['eventName']),hook_program(h.get('command'))) for h in hooks]
        programs=list(dict.fromkeys(item[0] for _,item in found if item))
        pythons=list(dict.fromkeys(item[1] for _,item in found if item))
        if len(programs)==1 and all(item for _,item in found):
            lines=['Codex runs this Project Memory program at these moments:',programs[0],'']
            lines+=['• '+event for event,_ in found]
        else:
            lines=['Codex runs these Project Memory checks:','']
            lines+=['• '+event+': '+(item[0] if item else 'a command shown under technical details') for event,item in found]
        if pythons:lines+=['','It runs with Project Memory’s own Python: '+', '.join(pythons)]
        sources=list(dict.fromkeys(h.get('sourcePath','') for h in hooks if h.get('sourcePath')))
        if sources:lines+=['Set in: '+', '.join(sources)]
        technical='\n\n'.join(EVENT_LABELS.get(h['eventName'],h['eventName'])+'\n'+h.get('sourcePath','')+'\n'+h.get('command','')
                              for h in hooks)
        return '\n'.join(lines),technical

    def copy_prompt(self, host=None):
        host=host or next(iter(self.selected),'codex')
        QApplication.clipboard().setText(activation_prompt(self.loc,host))
        widget=self.copy_buttons.get(host)
        if widget:
            original=widget.text();widget.setText('Copied ✓')
            QTimer.singleShot(1800,lambda:widget.setText(original))

    def open_host_by_key(self,key,widget=None):
        host = next((h for h in self.hosts if h.key == key), None)
        if not host: return
        # 7.8.0: the button says the app was opened (the app's own window can take a moment to show).
        said = lambda: widget is not None and flash(widget, 'Opened ' + host.name + ' ✓')   # noqa: E731
        if host.app_id and self.loc.system == 'Windows':
            subprocess.Popen(['explorer.exe', 'shell:AppsFolder\\' + host.app_id]); said(); return
        if self.loc.system == 'Linux':
            # Linux: Codex and Claude Code are command lines, started in a terminal in the project's folder.
            QMessageBox.information(self, 'Open ' + HOST_NAMES.get(key,''), 'Open a terminal in the project you want '
                                    'to use and start ' + HOST_NAMES.get(key,'the app') + ' there.')
            return
        if host.location and Path(host.location).exists():
            if self.loc.system == 'Darwin' and host.location.endswith('.app'):
                from . import helper_guard
                subprocess.Popen(['open', host.location], env=helper_guard.for_opened_apps()); said(); return
            if host.key != 'claude-code':
                QDesktopServices.openUrl(QUrl.fromLocalFile(host.location)); said(); return
        QMessageBox.information(self, 'Open ' + HOST_NAMES.get(key,''), 'Open this app in the project you want to use. Claude Code runs in that project’s terminal or supported app session.')

    # 6.7.4: the Help menu's three documents, each in the same plain read-only window.
    DOCUMENTS = {'guide': ('docs/USER-GUIDE.md', 'Project Memory setup guide'),
                 'terms': ('docs/TERMS-OF-USE.md', 'Terms of Use'),
                 'notices': ('docs/THIRD-PARTY-NOTICES.md', 'Third-party notices')}

    def document_dialog(self, key):
        """A read-only window showing one of Setup's documents (Markdown), or None when it is missing."""
        relative, title = self.DOCUMENTS[key]
        path = self.loc.bundle / relative
        if not path.is_file():
            return None
        dialog = QDialog(self); dialog.setWindowTitle(title); dialog.resize(740, 650)
        layout = QVBoxLayout(dialog); view = QTextBrowser(); view.setObjectName('document')
        view.document().setBaseUrl(QUrl.fromLocalFile(str(path.parent) + os.sep))
        view.setMarkdown(path.read_text(encoding='utf-8')); view.setOpenExternalLinks(True)
        # A little air between lines: long text (the terms, the licences) reads more easily.
        spacing = QTextBlockFormat(); spacing.setLineHeight(125, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        everything = QTextCursor(view.document()); everything.select(QTextCursor.SelectionType.Document)
        everything.mergeBlockFormat(spacing)
        dialog.view = view; layout.addWidget(view)
        row = QHBoxLayout(); row.addStretch(); row.addWidget(button('Close', dialog.accept)); layout.addLayout(row)
        return dialog

    def open_document(self, key):
        dialog = self.document_dialog(key)
        if dialog is None:
            QMessageBox.information(self, self.DOCUMENTS[key][1], 'This copy of Setup does not include this document. '
                                    'Download Project Memory Setup again to get it.')
            return
        dialog.exec()

    def open_guide(self):
        self.open_document('guide')

    def open_terms(self):
        self.open_document('terms')

    def open_notices(self):
        self.open_document('notices')

    def show_hook_instructions(self):
        from .hook_dialog import HookReviewDialog
        host = next((h for h in self.hosts if h.key == 'codex'), None)
        from .hook_review import review_roots
        dialog = HookReviewDialog(self.loc, host, self, project_roots=review_roots(self.loc, [p.path for p in self.selected_projects]))
        dialog.exec()
        if dialog.trusted:
            self.engine.reload_state()
            self.check_inline_hooks()

    def show_connection_help(self, host=None):
        from .setup_help import HELP
        host = host or next(iter(self.selected), 'codex')
        content = HELP.get(host)
        if not content: return
        title, markdown = content
        dialog = QDialog(self); dialog.setWindowTitle(title); dialog.resize(760, 650)
        layout = QVBoxLayout(dialog)
        if host=='codex':
            picture=QLabel();picture.setPixmap(QIcon(str(self.loc.bundle/'assets/codex-hooks.svg')).pixmap(48,48));picture.setAccessibleName('Codex hooks');layout.addWidget(picture)
        view = QTextBrowser(); view.setMarkdown(markdown); view.setOpenExternalLinks(True)
        layout.addWidget(view)
        row = QHBoxLayout(); row.addWidget(button('Approval settings', lambda: self.show_approval_help(host)))
        row.addStretch(); row.addWidget(button('Back to setup', dialog.accept, True)); layout.addLayout(row)
        dialog.exec()

    def show_approval_help(self, host=None):
        from .setup_help import APPROVAL_HELP
        host = host or next(iter(self.selected), 'codex')
        content = APPROVAL_HELP['codex' if host == 'codex' else 'claude']
        dialog = QDialog(self)
        dialog.setWindowTitle(content['window_title'])
        dialog.resize(850, 670)
        outer = QVBoxLayout(dialog)
        outer.setContentsMargins(24, 22, 24, 20)
        outer.setSpacing(16)
        outer.addWidget(label(content['heading'], 'title'))
        outer.addWidget(label(content['subtitle'], 'subtitle'))
        outer.addWidget(label(content['intro']))
        frame, body = card()
        for step in content['steps']:
            body.addWidget(label(step))
        picture = QLabel()
        picture.setAlignment(Qt.AlignCenter)
        picture.setAccessibleName(content['alt'])
        pixmap = QPixmap(str(self.loc.bundle / 'assets' / content['image']))
        if not pixmap.isNull():
            picture.setPixmap(pixmap.scaled(764, 260, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            body.addWidget(picture)
        body.addWidget(label(content['caption'], 'muted'))
        outer.addWidget(frame)
        outer.addWidget(label(content['note'], 'muted'))
        outer.addStretch()
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(button('Back to setup', dialog.accept, True))
        outer.addLayout(row)
        dialog.exec()

    def reveal_plugin(self):
        path = self.loc.data / finish_steps.PLUGIN_ZIP
        # 7.8.0: the button says where it opened ("Opened in Finder", "Opened in File Explorer"): it showed no sign.
        if path.is_file() and self.loc.system == 'Darwin':
            subprocess.Popen(['open', '-R', str(path)]); flash(self.plugin_button, opened_in(self.loc.system) + ' ✓'); return
        if path.is_file() and self.loc.system == 'Windows':
            subprocess.Popen(['explorer.exe', '/select,', str(path)]); flash(self.plugin_button, opened_in(self.loc.system) + ' ✓'); return
        if QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))):
            flash(self.plugin_button, opened_in(self.loc.system) + ' ✓')

    def show_diagnostics(self):
        if self.pages.currentIndex() != 4:
            self.diagnostics_return = (self.pages.currentIndex(), self.mode)
        for key,b in self.nav: b.setChecked(key == 'diagnostics')
        self.pages.setCurrentIndex(4)
        if not self.job or not self.job.isRunning(): self.run_diagnostics()

    def back_from_diagnostics(self):
        if self.job and self.job.isRunning(): return
        page, self.mode = self.diagnostics_return
        for key,b in self.nav: b.setChecked(key == self.mode)
        if self.mode == 'install' and self.results_selection is not None:
            # 6.7.4: after a run in this window, back to Setup means back to its results.
            self.show_results(); return
        self.pages.setCurrentIndex(page)

    def diagnostics_failed(self, code, message, remedy, action='retry'):
        self.diagnostic_text.setPlainText(f'{code}\n{message}\n\n{remedy}')
        self.diagnostic_report = ''

    def run_diagnostics(self):
        if self.job and self.job.isRunning(): return
        self.diagnostic_run.setEnabled(False); self.diagnostic_back.setEnabled(False)
        self.diagnostic_text.setPlainText('Checking apps, hook observations and local semantic search…')
        self.job = Job(lambda emit,cancel: Engine(self.loc).diagnostics(), self)
        self.job.done.connect(self.display_diagnostics)
        self.job.failed.connect(self.diagnostics_failed)
        self.job.finished.connect(lambda: self.diagnostic_back.setEnabled(True))
        self.job.finished.connect(lambda: self.diagnostic_run.setEnabled(True)); self.job.start()

    # -- 7.8.0: Run the full check, in its own background job (never self.job, so Setup is never blocked)
    def toggle_full_check(self):
        if self.full_check_job and self.full_check_job.isRunning():
            # Every group stops after the test in hand; what ran is kept in its diagnostics folder.
            self.full_check_job.cancel.set()
            self.full_check_button.setEnabled(False); self.full_check_note.setText('Stopping after the test in hand…')
            return
        if (self.job and self.job.isRunning()) or (self.search_job and self.search_job.isRunning()):
            # Its tests are timed: beside an install, another check or Finish now they fail from the load alone.
            self.full_check_note.setText('Setup is busy with another step, a check or Finish now. Run the full check '
                                         'when that is done.')
            return
        self.full_check_job = Job(lambda emit, cancel: Engine(self.loc).full_check(emit, cancel), self)
        self.full_check_job.progress.connect(self.full_check_event)
        self.full_check_job.done.connect(self.full_check_done)
        self.full_check_job.failed.connect(self.full_check_failed)
        self.full_check_job.finished.connect(lambda: (self.full_check_button.setText('Run the full check'),
                                                      self.full_check_button.setEnabled(True)))
        self.full_check_job.finished.connect(lambda: self.full_check_switch(False))
        self.full_check_button.setText('Stop the full check')
        self.full_check_note.setText('Starting the full check…')
        self.full_check_job.start()
        self.full_check_switch(True)

    def full_check_switch(self, on):
        """7.8.0: while the full check runs, Install / update and Finish now are off and say why (FULL_CHECK_BUSY);
        when it is over they are back. Kept as the window's own flag: a thread can still count as running in the
        moment it reports that it has finished."""
        self.full_check_on = bool(on)
        if self.project_job and self.project_job.isRunning():
            self.next_button.setEnabled(False); self.update_project_count()   # the list is being read: it enables it
        else:
            self.enable_next()
        self.refresh_search_progress()

    def full_check_event(self, stage, text, percent=None):
        self.full_check_note.setText(text + (f' ({percent}%)' if isinstance(percent, int) else '') +
                                     '. Install / update and Finish now wait until it has finished.')

    def full_check_done(self, summary):
        self.full_check_note.setText(summary.get('line') or 'The full check finished.')

    def full_check_failed(self, code, message, remedy, action='retry'):
        if code == 'CANCELLED':
            # 7.8.0: a check the person stopped says so, with how far it got (it read "did not finish" before)
            from .engine import last_full_check
            try:
                last = last_full_check(self.loc.data)
            except Exception:  # noqa: BLE001 - the plain line below is always true
                last = None
            self.full_check_note.setText(last['line'] if last and last.get('status') == 'stopped'
                                         else 'You stopped the full check.')
            return
        self.full_check_note.setText(f'{message} {remedy}'.strip())

    def save_report(self):
        # 6.6.8: offered in Downloads (it opened in Setup's own folder) and the window says where it went.
        import time
        folder=self.loc.home/'Downloads'
        if not folder.is_dir():folder=self.loc.home
        suggested=folder/time.strftime('project-memory-diagnostics-%Y%m%d-%H%M.json')
        if not self.diagnostic_report:   # 7.8.0: said, instead of saving an empty file
            self.report_saved.setText('Nothing to save yet: the checks have not finished.');self.report_saved.show();return
        path,_ = QFileDialog.getSaveFileName(self, 'Save diagnostic report', str(suggested), 'JSON (*.json)')
        if not path:return
        try:
            Path(path).write_text(self.diagnostic_report, encoding='utf-8')
        except OSError as error:
            self.report_saved.setText(f'Not saved: {error}');self.report_saved.show();return
        # 7.8.0: where it went, the short way ("Saved to Downloads/..."), and the button says so for a moment.
        self.report_saved.setText('Saved to '+self.where_saved(path));self.report_saved.show()
        flash(self.save_report_button,'Saved ✓')

    def copy_report(self):
        """7.8.0: Copy report says it copied (it showed no sign), or that there is nothing to copy yet."""
        if not self.diagnostic_report:
            self.report_saved.setText('Nothing to copy yet: the checks have not finished.');self.report_saved.show();return
        QApplication.clipboard().setText(self.diagnostic_report)
        flash(self.copy_report_button,'Copied ✓')

    def where_saved(self, path):
        """7.8.0: a saved file named from the home folder when it is inside it ("Downloads/report.json"), else in full."""
        try:
            return str(Path(path).relative_to(self.loc.home))
        except ValueError:
            return str(Path(path))

    def stopped_summary(self):
        """7.8.0: Diagnostics' line for a last run the person stopped (it said only "Installation: Paused"): this
        window's own words when the run was here, else the step from the setup log kept for that run."""
        if getattr(self,'stopped_line',None):return self.stopped_line
        from .setup_log import STEPS, last_log
        from .system import stop_details, stopped_step, stopped_text
        step=stopped_step(last_log(self.loc))
        if not step:
            return ('You stopped the last Setup run before it finished. Nothing was changed after the step it was on, '
                    'and what was done is kept. Run Setup again when you are ready.')
        stage=next((key for key,title in STEPS.items() if title==step),None)
        try:
            self.engine.reload_state()
        except SetupError:
            pass
        state=self.engine.state if isinstance(self.engine.state,dict) else {}
        operation=state.get('operation') if isinstance(state.get('operation'),dict) else {}
        # The record the stopped run left says where the stop took effect and what each project had by then.
        details=stop_details(state,stage,operation.get('started'))
        details['apps']=[HOST_NAMES.get(k,k) for k in details['apps']]
        return stopped_text(step,**details)+' Run Setup again when you are ready.'

    def display_diagnostics(self, report):
        self.diagnostic_report = report
        data = json.loads(report)
        lines = ['Project Memory setup check', '']
        said_stop = False
        for item in data['checks']:
            # 7.8.0: a run the person stopped is said plainly, never only "Paused".
            stopped = item.get('component') == 'Installation' and item.get('status') == 'paused'
            status = 'Stopped by you' if stopped else item['status'].replace('_', ' ').capitalize()
            if item.get('component') == 'Claude Cowork plugin' and item.get('status') == 'done':
                # 7.8.0: a bare "Done" here read like a button that did nothing: say there is nothing to do
                status = ('Already imported. Nothing to do.' if str(item.get('detail') or '').startswith('Cowork plugin imported')
                          else 'Nothing to do.')
            lines.append(item['component'] + ': ' + status)
            if stopped: lines.append(self.stopped_summary()); said_stop = True
            detail = item.get('next') or item.get('detail') or item.get('message')
            if detail: lines.append(detail)
            failed_tests = [name for name in item.get('failed_tests') or [] if isinstance(name, str)]
            if failed_tests:
                # 7.8.0: the full check's tests that did not pass, by name (the saved report has them in full)
                lines.append('Did not pass: ' + ', '.join(name.rsplit('.', 1)[-1] for name in failed_tests[:6]) +
                             (f' and {len(failed_tests) - 6} more' if len(failed_tests) > 6 else '') + '.')
            # 6.6.8 (F57): one line per project: was its latest message recorded?
            for row in item.get('projects') or []: lines.append(f"{row['project']}: {row['line']}")
            if item.get('location'): lines.append(item['location'])
            if item.get('version'): lines.append('Version '+item['version'])
            lines.append('')
        last = data.get('last_error')
        if last and last.get('code') == 'CANCELLED':
            # 7.8.0: a stop is not an issue: said once, in plain words
            if not said_stop: lines += ['Last setup run', self.stopped_summary(), '']
        elif last:
            lines += ['Last setup issue', data['last_error']['message'], data['last_error']['remedy'], '']
        lines += ['Copy or save the report for technical details. Project memory content and credentials are excluded.']
        self.diagnostic_text.setPlainText('\n'.join(lines)); self.diagnostic_run.setEnabled(True)

    def closeEvent(self, event):
        if self.search_job and self.search_job.isRunning():
            # 6.7.1 (W29): the worker finishes the batch in hand and keeps it.
            self.search_job.cancel.set()
            if not self.search_job.wait(3000):
                self.search_job.finished.connect(self.close);event.ignore();return
        if self.hook_job and self.hook_job.isRunning():
            self.hook_job.cancel.set()
            if not self.hook_job.wait(3000):
                self.hook_job.finished.connect(self.close);event.ignore();return
        if self.project_job and self.project_job.isRunning():
            self.project_job.cancel.set()
            if not self.project_job.wait(3000):
                self.project_job.finished.connect(self.close);event.ignore();return
        if getattr(self, 'full_check_job', None) and self.full_check_job.isRunning():
            # 7.8.0: the full check stops after the test in hand (its groups clean up their own test folders). Said
            # before the wait, on the Diagnostics line and at the foot of the window: it used to wait in silence.
            self.full_check_job.cancel.set()
            footer=self.footer.text()
            self.full_check_button.setEnabled(False)
            for widget in (self.full_check_note,self.footer):
                widget.setText('Stopping the full check: the test in hand finishes first, then Setup closes.')
                widget.repaint()
            if not self.full_check_job.wait(3000):
                self.full_check_job.finished.connect(self.close);event.ignore();return
            self.footer.setText(footer)
        if self.job and self.job.isRunning():
            self.pause_setup()
            QMessageBox.information(self, 'Operation is still running', 'Setup stops at the next safe point. Keep this window open until the step that is running finishes.'); event.ignore()
        else:
            self.apply_desktop_icon_choice()   # the box on the last page is applied as Setup closes
            self.keep_size()            # 7.8.0: the size the person picked, for next time
            self.window_lock.release()  # 6.6.8 (F52): another copy opened now gets no warning
            event.accept()
