# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2.1: the person's two project-access choices, written straight to Setup's state.

PrivateProjectsDialog: per project, "Private": never given to other apps' search or to Cowork.
SearchProjectsDialog: per app, which projects Project Memory search in that app may read (none until ticked).
"""
from __future__ import annotations
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget
from .gui import label, button, show_done, show_failed, show_ready
from . import project_access
from .system import SetupError, read_json

PRIVATE_EXPLAIN = ('A private project’s memory is used only by its own Claude Code and Codex chats. Other AI apps '
                   'cannot search it, and Cowork cannot use it: Cowork cannot tell which project a chat belongs to, so '
                   'a private project is left out of Cowork. Nothing saved is deleted, and you can turn it off again.')
NOT_A_LOCK = ('This decides what Project Memory hands out. It is not a lock: an app that can open your files could '
              'still open the project’s folder.')
SEARCH_EXPLAIN = ('Choose which projects each app may search, read-only. An app sees only the projects ticked for it, '
                  'nothing until you tick one, and never a private project. What it reads goes to that app’s AI.')


def _scroll(holder):
    scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.NoFrame); scroll.setWidget(holder)
    return scroll


class _Dialog(QDialog):
    def changed(self, *_):
        # Something new to save: back to an ordinary Save button.
        if self.save_button.objectName() != 'primary' or not self.save_button.isEnabled():
            show_ready(self.save_button, 'Save'); self.save_button.setEnabled(True); self.status.setText('')

    def saved(self, changed):
        """7.8.0: Save shows it worked; when nothing changed it says so and waits for a change (it said "Saved")."""
        if changed:
            show_done(self.save_button, 'Saved')
        else:
            show_ready(self.save_button, 'Save'); self.save_button.setEnabled(False)

    def footer(self, layout, enabled):
        self.status = label('', 'muted'); layout.addWidget(self.status)
        buttons = QHBoxLayout(); buttons.addWidget(button('Close', self.reject)); buttons.addStretch()
        self.save_button = button('Save', self.save, True); self.save_button.setEnabled(enabled)
        buttons.addWidget(self.save_button); layout.addLayout(buttons)


class PrivateProjectsDialog(_Dialog):
    def __init__(self, loc, parent=None):
        super().__init__(parent)
        self.loc = loc; self.boxes = {}
        self.setWindowTitle('Private projects'); self.resize(680, 600)
        layout = QVBoxLayout(self); layout.setContentsMargins(24, 24, 24, 24); layout.setSpacing(12)
        layout.addWidget(label('Private projects', 'title'))
        layout.addWidget(label(PRIVATE_EXPLAIN, 'subtitle'))
        layout.addWidget(label(NOT_A_LOCK, 'muted'))
        rows = project_access.projects(read_json(self.loc.state_file))
        if not rows:
            layout.addWidget(label('No project is set up here yet.', 'muted'))
        holder = QWidget(); boxes = QVBoxLayout(holder); boxes.setContentsMargins(4, 4, 4, 4); boxes.setSpacing(10)
        for row in rows:
            box = QCheckBox(row['name'] + ': private'); box.setObjectName('project_private')
            box.setToolTip(row['project']); box.setAccessibleName(row['name'] + ' private')
            box.setChecked(row['private']); box.toggled.connect(self.changed); self.boxes[row['project']] = box
            boxes.addWidget(box)
        boxes.addStretch(); layout.addWidget(_scroll(holder), 1)
        self.footer(layout, bool(rows))

    def save(self):
        changed = 0
        try:
            for project, box in self.boxes.items():
                changed += bool(project_access.set_private(self.loc, project, box.isChecked())['changed'])
        except SetupError as error:
            self.status.setText(f'{error} {error.remedy}'); show_failed(self.save_button, 'Not saved: try again'); return
        self.status.setText('Saved. Other apps and Cowork follow it from their next memory call.' if changed else 'Nothing changed.')
        self.saved(changed)


class SearchProjectsDialog(_Dialog):
    def __init__(self, loc, apps, parent=None):
        super().__init__(parent)
        self.loc = loc; self.boxes = {}
        self.apps = [a for a in apps if a in project_access.APP_NAMES] or [project_access.OTHER]
        self.setWindowTitle('Projects other apps may search'); self.resize(680, 620)
        layout = QVBoxLayout(self); layout.setContentsMargins(24, 24, 24, 24); layout.setSpacing(12)
        layout.addWidget(label('Projects other apps may search', 'title'))
        layout.addWidget(label(SEARCH_EXPLAIN, 'subtitle'))
        self.app_choice = QComboBox(); self.app_choice.setAccessibleName('App')
        for app in self.apps:
            self.app_choice.addItem(project_access.APP_NAMES[app], app)
        self.app_choice.currentIndexChanged.connect(self.show_app); layout.addWidget(self.app_choice)
        self.holder = QWidget(); self.list = QVBoxLayout(self.holder)
        self.list.setContentsMargins(4, 4, 4, 4); self.list.setSpacing(10)
        layout.addWidget(_scroll(self.holder), 1)
        self.footer(layout, False)
        self.show_app()

    def app(self):
        return self.app_choice.currentData()

    def show_app(self, *_):
        while self.list.count():
            item = self.list.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.boxes = {}
        state = read_json(self.loc.state_file)
        ticked = set(project_access.allowed(state, self.app()))
        rows = project_access.projects(state)
        if not rows:
            self.list.addWidget(label('No project is set up here yet.', 'muted'))
        for row in rows:
            box = QCheckBox(row['name'] + (' (private)' if row['private'] else '')); box.setObjectName('search_project')
            box.setToolTip(row['project']); box.setAccessibleName(row['name'] + ' searchable')
            box.setChecked(row['project'] in ticked); box.setEnabled(not row['private'])
            box.toggled.connect(self.changed); self.boxes[row['project']] = box; self.list.addWidget(box)
        self.list.addStretch()
        show_ready(self.save_button, 'Save'); self.save_button.setEnabled(False); self.status.setText('')

    def save(self):
        chosen = [project for project, box in self.boxes.items() if box.isChecked() and box.isEnabled()]
        try:
            done = project_access.set_allowed(self.loc, self.app(), chosen)
        except SetupError as error:
            self.status.setText(f'{error} {error.remedy}'); show_failed(self.save_button, 'Not saved: try again'); return
        name = project_access.APP_NAMES[self.app()]
        self.status.setText((f'Saved. {name} searches {len(done["projects"])} project'
                             f'{"s" if len(done["projects"]) != 1 else ""} from its next search.') if done['changed'] else 'Nothing changed.')
        self.saved(done['changed'])
