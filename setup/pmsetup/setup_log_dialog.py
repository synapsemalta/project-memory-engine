# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2: the last setup log in a window: read it, copy it or save it (Diagnostics and the finish screen)."""
from __future__ import annotations
from pathlib import Path
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QHBoxLayout, QPlainTextEdit, QVBoxLayout
from .gui import button, label, show_done, show_failed
from .setup_log import last_log, suggested_name


class SetupLogDialog(QDialog):
    def __init__(self, loc, parent=None, *, text=None, save_dialog=QFileDialog.getSaveFileName):
        super().__init__(parent)
        self.loc = loc; self.save_dialog = save_dialog
        self.text = text if text is not None else last_log(loc)
        self.setWindowTitle('Last setup log'); self.resize(720, 640)
        layout = QVBoxLayout(self); layout.setContentsMargins(26, 24, 26, 22); layout.setSpacing(12)
        layout.addWidget(label('Last setup log', 'title'))
        layout.addWidget(label('How long each step of the last Install / update took, and this computer. It names '
                               'projects and apps but nothing saved in them, so it is safe to send to whoever is helping you.',
                               'subtitle'))
        self.view = QPlainTextEdit(); self.view.setReadOnly(True); self.view.setAccessibleName('Setup log')
        # Fixed width so the times line up; the app style sheet sets a font, so this one is the widget's own.
        fixed=QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
        self.view.setStyleSheet(f'QPlainTextEdit {{ font-family: "{fixed}", Menlo, Consolas, monospace; font-size: 12px; }}')
        self.view.setPlainText(self.text or 'No setup log yet. One is kept after each Install / update.')
        layout.addWidget(self.view, 1)
        row = QHBoxLayout(); row.addWidget(button('Close', self.accept)); row.addStretch()
        self.copy_button = button('Copy', self.copy); row.addWidget(self.copy_button)
        self.save_button = button('Save…', self.save, True); row.addWidget(self.save_button)
        for widget in (self.copy_button, self.save_button):
            widget.setEnabled(bool(self.text))
        layout.addLayout(row)
        # 7.8.0: where Save put the log ("Saved to Desktop/..."), under the buttons
        self.saved_line = label('', 'muted'); self.saved_line.hide(); layout.addWidget(self.saved_line)

    def copy(self):
        QApplication.clipboard().setText(self.text or '')
        show_done(self.copy_button, 'Copied'); self.copy_button.setEnabled(True)

    def save(self):
        start = Path.home() / 'Desktop'
        start = start if start.is_dir() else Path.home()
        path, _ = self.save_dialog(self, 'Save the setup log', str(start / suggested_name(self.loc)), 'Text (*.txt)')
        if not path:
            return
        try:
            Path(path).write_text(self.text or '', encoding='utf-8')
        except OSError as error:
            show_failed(self.save_button, 'Not saved: try again')
            self.saved_line.setText(f'Not saved: {error}'); self.saved_line.show(); return
        show_done(self.save_button, 'Saved')
        try:
            where = str(Path(path).relative_to(self.loc.home))
        except ValueError:
            where = str(Path(path))
        self.saved_line.setText(f'Saved to {where}'); self.saved_line.show()
