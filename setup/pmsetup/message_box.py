# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0 (Mac): Setup draws its own message windows instead of handing them to macOS.

On macOS 27 every message window that the toolkit (Qt) hands to macOS ends the program: macOS fails while it draws the
window's sign (seen with Qt 6.9 to 6.11). Setup asks before most things it does, so there it would close at the first
question. Qt can draw the same window itself; that is what Windows shows anyway. Choosing a file or a folder still opens
macOS's own window, which is not affected.

Called once, right after the application object is made and before any window. The class itself is changed, so every message
of Setup is covered, also the short forms (QMessageBox.question and its like), which make their window inside Qt.
"""
from __future__ import annotations

import platform

MARK = '_pm_draws_its_own'


def draw_our_own(system=None):
    """True when Setup's message windows are drawn by Setup from now on (a Mac only)."""
    if (system or platform.system()) != 'Darwin':
        return False
    from PySide6.QtWidgets import QMessageBox as Box
    if getattr(Box, MARK, False):
        return True
    as_made = Box.__init__

    def made(self, *args, **kwargs):
        as_made(self, *args, **kwargs)
        self.setOption(Box.Option.DontUseNativeDialog, True)

    def short(icon, usual):
        def show(parent, title, text, buttons=usual, defaultButton=Box.StandardButton.NoButton):
            box = Box(icon, title, text, buttons, parent)
            box.setOption(Box.Option.DontUseNativeDialog, True)
            if defaultButton != Box.StandardButton.NoButton:
                box.setDefaultButton(defaultButton)
            return Box.StandardButton(box.exec())
        return staticmethod(show)

    ok, answers = Box.StandardButton.Ok, Box.StandardButton.Yes | Box.StandardButton.No
    Box.__init__ = made
    for name, icon, usual in (('information', Box.Icon.Information, ok), ('warning', Box.Icon.Warning, ok),
                              ('critical', Box.Icon.Critical, ok), ('question', Box.Icon.Question, answers)):
        setattr(Box, name, short(icon, usual))
    setattr(Box, MARK, True)
    return True
