# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.1: a result's note is never cut off in Setup.

On a Windows PC the Note column of a project that needed attention ended
"...so nobody else can swap or…": a tree view wraps text only inside the row's existing height
and cuts the rest off, so the next step was lost. Rows now grow to their wrapped note.
"""
import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QApplication, QHeaderView, QTreeWidget, QTreeWidgetItem

from pmsetup.gui import fit_wrapped_rows

NOTE = ('This folder is not private enough: "Authenticated Users" can change it (inherited from C:\\). '
        'Next step: move the project into your user folder (C:\\Users\\<you>\\) or remove that write access, so '
        'only you, SYSTEM and administrators can change things, so nobody else can swap or delete it.')


def table(width):
    app = QApplication.instance() or QApplication([])
    tree = QTreeWidget()
    tree.setHeaderLabels(['Project', 'Result', 'Note'])
    tree.setRootIsDecorated(False)
    tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
    tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
    tree.setWordWrap(True)
    tree.resize(width, 400)
    tree.show()
    app.processEvents()
    return app, tree


def needed(tree, text, width=None):
    width = (tree.header().sectionSize(2) if width is None else width) - 10
    return tree.fontMetrics().boundingRect(QRect(0, 0, width, 1 << 20), int(Qt.TextFlag.TextWordWrap), text).height()


def test_a_long_note_gets_the_height_it_needs():
    app, tree = table(640)
    tree.addTopLevelItem(QTreeWidgetItem(['Lighthouse', 'Needs attention', NOTE]))
    tree.addTopLevelItem(QTreeWidgetItem(['trading', 'Updated and checked', 'Start a fresh chat to load it.']))
    app.processEvents()
    # 7.3.0: each row is checked against the width it was fitted at, a fixed 400 px. On Windows this bare tree's
    # columns went on changing width after the fit and its note column came out narrow (several hosted test runs: a 130 px
    # row where 222 were needed at the later width, then the short note on two lines); Setup's own table refits on
    # every resize, which test_setups_finish_page_fits_the_notes checks in the real window, on Windows too.
    width = 400
    fit_wrapped_rows(tree, 2, width=width)
    line = tree.fontMetrics().height()
    long_row = tree.topLevelItem(0).sizeHint(2).height()
    short_row = tree.topLevelItem(1).sizeHint(2).height()
    assert long_row >= needed(tree, NOTE, width) >= 3 * line
    assert short_row < 2 * line + 20       # one line and its padding: a short note keeps a short row


def test_rows_follow_the_column_width():
    app, tree = table(1000)
    tree.addTopLevelItem(QTreeWidgetItem(['Lighthouse', 'Needs attention', NOTE]))
    fit_wrapped_rows(tree, 2)
    app.processEvents()
    wide = tree.visualItemRect(tree.topLevelItem(0)).height()
    tree.resize(520, 400)
    app.processEvents()
    fit_wrapped_rows(tree, 2)
    app.processEvents()
    narrow = tree.visualItemRect(tree.topLevelItem(0)).height()
    assert narrow > wide and narrow >= needed(tree, NOTE)


def test_a_hidden_or_tiny_column_is_left_alone():
    app = QApplication.instance() or QApplication([])
    tree = QTreeWidget()
    tree.setHeaderLabels(['Project', 'Result', 'Note'])
    tree.addTopLevelItem(QTreeWidgetItem(['Lighthouse', 'Needs attention', NOTE]))
    tree.header().resizeSection(2, 20)
    fit_wrapped_rows(tree, 2)                 # never raises, sets nothing
    assert tree.topLevelItem(0).sizeHint(2).height() == -1


def test_setups_finish_page_fits_the_notes(loc, monkeypatch):
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr('pmsetup.gui.discover_projects', lambda *a, **k: ([], []))
    win = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    try:
        win.project_job.wait(5000)
        app.processEvents()
        win.selected_projects = [object()]
        # The refusal as Setup shows it (memory_v62_fs.plain_reason, W23).
        win.engine.state['project_results'] = [
            {'name': 'Lighthouse', 'project': 'C:\\Lighthouse', 'state': 'failed',
             'message': ('Windows lets other accounts on this PC change or delete the folder C:\\Lighthouse '
                         '(Authenticated Users has write access). Project Memory keeps its notebook only where just '
                         'you, Windows and administrators can change things, so nobody else can swap or delete it.'),
             'remedy': ('Move the project into your own user folder (C:\\Users\\<you>\\...) and set it up there, '
                        "or open that folder's Properties > Security and remove write access for Authenticated "
                        'Users. Folders straight under C:\\ get this access from Windows by default.')}]
        win.resize(760, 700)
        win.show()
        win.pages.setCurrentIndex(3)               # the finish page, as after Install / update
        win.refresh_finish()
        app.processEvents()
        table = win.result_table
        assert table.isVisible()
        note = table.topLevelItem(0).text(2)
        assert note.endswith('get this access from Windows by default.')
        assert table.visualItemRect(table.topLevelItem(0)).height() >= needed(table, note)
        # A narrower window after the page was laid out: the row grows with its note.
        win.resize(560, 700)
        app.processEvents()
        assert table.visualItemRect(table.topLevelItem(0)).height() >= needed(table, note)
    finally:
        win.window_lock.release()
        win.close()
