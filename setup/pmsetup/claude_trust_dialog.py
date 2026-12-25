# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Per-project switch: "Claude Code may save without asking" (6.6.2, on by default, revocable)."""
from __future__ import annotations
from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QCheckBox, QScrollArea, QWidget, QFrame
from .gui import label, button, show_done, show_failed, show_ready
from .claude_grant import claude_projects, set_grant
from .system import SetupError, read_json

EXPLAIN = ('When this is on for a project, Claude Code saves memory there without asking you each time: '
           'progress, notes and task records. Claude Code cannot prove to Project Memory which chat a memory '
           'call comes from, so without this switch it can search and keep checkpoints but cannot save records. '
           'It still cannot accept or change decisions and rules on its own; it saves those as proposals for you '
           'to approve. Turning it off stops the next save. Nothing already saved is deleted.')
DEFAULT_NOTE = ('Setup turns it on for the projects it sets up for Claude Code, unless you turned it off there '
                'before. Your choice here always stands.')


class ClaudeCodeSavingDialog(QDialog):
    def __init__(self, loc, parent=None):
        super().__init__(parent)
        self.loc = loc; self.boxes = {}
        self.setWindowTitle('Claude Code saving'); self.resize(680, 620)
        layout = QVBoxLayout(self); layout.setContentsMargins(24, 24, 24, 24); layout.setSpacing(12)
        layout.addWidget(label('Claude Code saving', 'title'))
        layout.addWidget(label(EXPLAIN, 'subtitle'))
        layout.addWidget(label(DEFAULT_NOTE, 'muted'))
        rows = claude_projects(read_json(loc.state_file))
        if not rows:
            layout.addWidget(label('No project is set up for Claude Code yet. Set one up with Claude Code selected first.', 'muted'))
        holder = QWidget(); boxes = QVBoxLayout(holder); boxes.setContentsMargins(4, 4, 4, 4); boxes.setSpacing(10)
        for row in rows:
            box = QCheckBox(row['name'] + ': may save without asking'); box.setObjectName('claude_code_grant')
            box.setToolTip(row['project']); box.setAccessibleName(row['name'] + ' Claude Code saving')
            box.setChecked(row['allowed']); box.toggled.connect(self.changed); self.boxes[row['project']] = box; boxes.addWidget(box)
        boxes.addStretch()
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.NoFrame); scroll.setWidget(holder)
        layout.addWidget(scroll, 1)
        self.status = label('', 'muted'); layout.addWidget(self.status)
        buttons = QHBoxLayout(); buttons.addWidget(button('Close', self.reject)); buttons.addStretch()
        self.save_button = button('Save', self.save, True); self.save_button.setEnabled(bool(rows))
        buttons.addWidget(self.save_button); layout.addLayout(buttons)

    def save(self):
        changed = 0
        try:
            for project, box in self.boxes.items():
                changed += bool(set_grant(self.loc, project, box.isChecked())['changed'])
        except SetupError as error:
            self.status.setText(f'{error} {error.remedy}'); show_failed(self.save_button, 'Not saved: try again'); return
        self.status.setText('Saved. Claude Code uses this from its next memory call.' if changed else 'Nothing changed.')
        if changed:
            show_done(self.save_button, 'Saved')  # 6.7.2 (S2): the button shows it worked
        else:
            # 7.8.0: nothing to save is said, not shown as "Saved": the button waits for a change
            show_ready(self.save_button, 'Save'); self.save_button.setEnabled(False)

    def changed(self, *_):
        # Something new to save: back to an ordinary Save button.
        if self.save_button.objectName() != 'primary' or not self.save_button.isEnabled():
            show_ready(self.save_button, 'Save'); self.save_button.setEnabled(True); self.status.setText('')
