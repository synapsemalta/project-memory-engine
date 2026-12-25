# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.4.1 fix: Setup's Families window closes.

Its own done(text) replaced QDialog.done(int), so Close, the window's close button and Move... called it with a
number: QLabel.setText(int) raised TypeError, the window stayed open and Setup could not be quit (the
same code shipped in 7.3.0). Fake disposable folders only; no memory store is opened.
"""
from PySide6.QtWidgets import QApplication, QDialog

from pmsetup.family_dialog import FamiliesDialog
from test_family_dialog_730 import nest


def app():
    return QApplication.instance() or QApplication([])


def test_close_the_close_button_and_reject_all_close_the_window(loc):
    app()
    nest(loc)
    for how in ('accept', 'reject', 'close'):
        dialog = FamiliesDialog(loc)
        dialog.show()
        getattr(dialog, how)()
        assert not dialog.isVisible(), how
    assert FamiliesDialog.done is QDialog.done                 # never replaced again


def test_move_closes_the_window_before_opening_move(loc):
    app()
    nest(loc)
    opened = []
    dialog = FamiliesDialog(loc, move=lambda: opened.append(True))
    dialog.show()
    dialog.do_move()
    assert opened == [True] and not dialog.isVisible()
    assert 'move' not in vars(dialog)                          # the window's own move is not shadowed


def test_a_choice_still_says_what_happened(loc):
    app()
    codex, projects, _, _ = nest(loc)
    dialog = FamiliesDialog(loc)
    dialog.share(projects, False)
    assert dialog.status.text().startswith('Saved.')
    dialog.share(projects, True)
    dialog.close()
    assert not dialog.isVisible()
