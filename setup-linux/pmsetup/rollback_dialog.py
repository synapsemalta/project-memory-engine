# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2: the "Go back to <previous version>" window (Uninstall page). See rollback.py."""
from __future__ import annotations
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QVBoxLayout
from . import VERSION
from .gui import Job, button, card, label, show_done, show_failed, show_ready
from .rollback import Rollback, find_setup, open_setup, plan as rollback_plan
from .integrations import HOST_NAMES


def names(items):
    items = list(items)
    return items[0] if len(items) == 1 else ', '.join(items[:-1]) + ' and ' + items[-1] if items else ''


class RollbackDialog(QDialog):
    def __init__(self, loc, parent=None, *, plan=None, service=Rollback, finder=find_setup, opener=open_setup):
        super().__init__(parent)
        self.loc = loc; self.service = service; self.finder = finder; self.opener = opener
        self.review = plan if plan is not None else rollback_plan(loc)
        self.job = None; self.busy = False; self.completed = False; self.close_requested = False
        target = self.review.get('to') or 'the previous version'
        self.target = target
        self.setWindowTitle(f'Go back to Project Memory {target}')
        layout = QVBoxLayout(self); layout.setContentsMargins(26, 24, 26, 22); layout.setSpacing(12)
        self.setMinimumWidth(680)
        layout.addWidget(label(f'Go back to Project Memory {target}', 'title'))
        layout.addWidget(label(f'For when {VERSION} broke something or works less well for you. Everything saved '
                               'since the update stays: only Project Memory\'s own files go back.', 'subtitle'))
        frame, body = card()
        projects = [p['name'] for p in self.review.get('projects', [])]
        hosts = sorted({HOST_NAMES.get(h, h) for p in self.review.get('projects', []) for h in p['hosts']})
        if self.review.get('available'):
            body.addWidget(label(f'Projects going back: {names(projects)}.', 'subtitle'))
            if hosts:
                body.addWidget(label(f'Close {names(hosts)} first; Setup waits for them.', 'muted'))
            unchanged = [p['name'] for p in self.review.get('unchanged', [])]
            if unchanged:
                body.addWidget(label(f'Already on an earlier version, left as they are: {names(unchanged)}.', 'muted'))
        else:
            body.addWidget(label(self.review.get('reason') or 'Going back is not possible here.', 'subtitle'))
        layout.addWidget(frame)
        self.steps = label(
            f'1. Each project gets back its {target} files from the copy Setup made before the update. Its memory '
            f'is not touched.\n'
            f'2. Setup reconnects each project the {target} way.\n'
            f'3. Then open Project Memory Setup {target} and choose Install / update, so Codex, Claude Code and '
            f'Cowork use {target} too.', 'muted')
        layout.addWidget(self.steps)
        self.status = label('', 'subtitle'); self.status.hide(); layout.addWidget(self.status)
        layout.addStretch()
        row = QHBoxLayout(); self.close_button = button('Not now', self.reject); row.addWidget(self.close_button)
        row.addStretch()
        self.open_button = button(f'Open Setup {target}', self.open_previous); self.open_button.hide(); row.addWidget(self.open_button)
        self.go_button = button(f'Go back to {target}', self.go, True)
        self.go_button.setEnabled(bool(self.review.get('available'))); row.addWidget(self.go_button)
        layout.addLayout(row)

    def say(self, text):
        self.status.setText(text); self.status.show()

    def go(self):
        if self.busy or self.completed:
            return
        if self.go_button.objectName() == 'failed':
            show_ready(self.go_button, f'Go back to {self.target}')
        self.busy = True; self.go_button.setEnabled(False); self.close_button.setText('Stop')
        self.say('Starting…')
        reviewed = self.review
        self.job = Job(lambda emit, cancel: self.service(self.loc, emit, cancel).apply(reviewed), self)
        self.job.progress.connect(lambda stage, message, percent: self.say(message))
        self.job.done.connect(self.on_done); self.job.failed.connect(self.on_failed)
        self.job.finished.connect(self.on_ended); self.job.start()

    def on_done(self, result):
        self.completed = True
        show_done(self.go_button, f'Back on {self.target}')
        self.close_button.setText('Close')
        self.copy = self.finder(self.loc, self.target)
        where = (f'It is at {self.copy}.' if self.copy is not None else
                 f'Setup did not find it on this computer: choose Open Setup {self.target} to pick it, or ask whoever '
                 'sent you Project Memory for it.')
        self.say(f'Done: {names(result.get("projects", []))} are back on {self.target}, with everything saved kept. '
                 f'Last step: open Project Memory Setup {self.target} and choose Install / update to reconnect your apps. '
                 + where)
        self.open_button.show()

    def on_failed(self, code, message, remedy, action='retry'):
        if code == 'CANCELLED':
            self.say('Stopped. Nothing more was changed; projects already done stay on '
                     f'{self.target} and you can go back again later for the rest.')
        else:
            self.say(f'{message} {remedy}')
        show_failed(self.go_button, 'Did not finish: try again')

    def on_ended(self):
        self.busy = False
        if not self.completed:
            self.close_button.setText('Not now')
            if self.go_button.objectName() == 'failed':
                self.go_button.setEnabled(True)
        if self.close_requested:
            super().reject()

    def open_previous(self):
        path = getattr(self, 'copy', None)
        if path is None:
            if self.loc.system == 'Darwin':
                chosen = QFileDialog.getExistingDirectory(self, f'Choose Project Memory Setup {self.target}', '/Applications')
            elif self.loc.system == 'Linux':
                # Linux: the start script at the top of that version's unpacked download.
                chosen, _ = QFileDialog.getOpenFileName(self, f'Choose project-memory-setup of Project Memory {self.target}',
                                                        str(self.loc.home / 'Downloads'), 'Start script (project-memory-setup)')
            else:
                chosen, _ = QFileDialog.getOpenFileName(self, f'Choose the Project Memory {self.target} installer',
                                                        str(self.loc.home / 'Downloads'), 'Programs (*.exe)')
            if not chosen:
                return
            path = chosen
        self.opener(self.loc, path)
        show_done(self.open_button, f'Opened Setup {self.target}')

    def reject(self):
        if self.busy:
            self.close_requested = True; self.job.cancel.set()
            self.say('Stopping after the current project…'); return
        super().reject()

    def closeEvent(self, event):
        if self.busy:
            self.reject(); event.ignore()
        else:
            event.accept()
