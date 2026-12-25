# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.5.0: every Setup window can be closed, every way.

In 7.3.0 to 7.4.0 the Families window had a method named done(text): it replaced Qt's own QDialog.done(int), so
Close, the window's close button and Escape all raised and the window (and Setup) could not be closed. This checks
every window and widget class in Setup for that kind of clash (no name Qt itself calls is reused, except the event
handlers and slots meant to be replaced), and opens and closes the windows that open without a running Setup.
"""
import importlib
import inspect
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PySide6 = pytest.importorskip('PySide6')
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QFrame, QMainWindow, QMenu, QWidget  # noqa: E402

MODULES = ('claude_trust_dialog', 'cowork_trust_dialog', 'family_dialog', 'hook_dialog', 'model_dialog', 'gui',
           'rollback_dialog', 'setup_log_dialog', 'project_access_dialog', 'statusline_dialog')
# Replacing these is how Qt is meant to be used (event handlers, the dialog's own outcome slots, size hints).
MEANT = {'accept', 'reject', 'exec', 'sizeHint', 'minimumSizeHint', 'setVisible', 'closeEvent', 'keyPressEvent',
         'showEvent', 'hideEvent', 'resizeEvent', 'changeEvent', 'event', 'eventFilter', 'paintEvent', 'moveEvent',
         'mousePressEvent', 'mouseReleaseEvent', 'mouseMoveEvent', 'wheelEvent', 'focusInEvent', 'focusOutEvent',
         'contextMenuEvent', 'timerEvent', 'dragEnterEvent', 'dropEvent', 'enterEvent', 'leaveEvent',
         'staticMetaObject'}   # PySide6 adds this to every subclass itself


def classes():
    found = []
    for name in MODULES:
        module = importlib.import_module('pmsetup.' + name)
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ == module.__name__ and issubclass(cls, (QDialog, QMainWindow, QFrame, QMenu, QWidget)):
                found.append(cls)
    return found


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


def test_no_window_reuses_a_name_qt_itself_calls(app):
    clashes = []
    for cls in classes():
        qt_names = {n for base in cls.__mro__ if base.__module__.startswith('PySide6') for n in vars(base)}
        for name, value in vars(cls).items():
            if name.startswith('__') or name in MEANT:
                continue
            if name in qt_names:
                clashes.append(cls.__name__ + '.' + name)
    assert clashes == []
    assert len(classes()) >= 12


def test_the_families_window_closes_every_way(app, tmp_path):
    from pmsetup.family_dialog import FamiliesDialog
    from pmsetup.system import Locations
    loc = Locations.current(data=tmp_path.resolve() / 'data')
    for way in ('close', 'reject', 'accept', 'escape'):
        dialog = FamiliesDialog(loc, set_up=lambda path: None, move=lambda: None)
        dialog.show(); app.processEvents()
        if way == 'escape':
            from PySide6.QtGui import QKeyEvent
            from PySide6.QtCore import QEvent
            QApplication.sendEvent(dialog, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
        else:
            getattr(dialog, way)()
        app.processEvents()
        assert not dialog.isVisible(), way
        dialog.deleteLater()
