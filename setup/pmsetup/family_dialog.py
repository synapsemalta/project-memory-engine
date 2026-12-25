# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0: Setup's Families window.

Each family (a project with projects inside its folder, or linked under it by hand on the control panel) with a switch
per child, what projects asked to read outside their family (Allow once, Always, No), the pairs allowed outside
families (Undo), the links made by hand (read only here: they are made and undone on a project's page in the control
panel), and the old copies and backups inside the projects' folders, folded under one line and grouped by the project
they sit in (Set up, Move, Retire). Every choice is written at once to Setup's state; chats follow it from their next
memory call.
"""
from __future__ import annotations
import time
from pathlib import Path

from PySide6.QtWidgets import QCheckBox, QDialog, QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget
from .gui import _restyle, button, label
from . import families, family_actions
from .system import SetupError

ORIGIN = 'Families come from folders inside folders, or from links made on a project’s page in the control panel.'
EXPLAIN = ('A project inside another project’s folder, or linked under it, is its child. Inside a family, chats read '
           'each other’s memory, read-only, nearest first, and say where an answer came from; saving never crosses. A '
           'project outside the family is read only after you allow it here or in the control panel. A private project '
           'never shares.')
OLD_COPIES = 'Old copies and backups (not part of any family)'
COPY_NOTE = ('These are backups, copies and memories not set up here, found inside your projects’ folders; Retire moves '
             'one into Project Memory’s archive folder after a backup and deletes nothing.')
HAND_LINKS = 'Linked by hand in the control panel'
HAND_NOTE = 'Shown here only: a link is made or undone on a project’s page in the control panel.'
ON_HOLD = ('{child} is linked under {parent}, but that link is on hold while {why}. To remove it for good, use Unlink '
           'on either project’s page in the control panel.')


def when(ms):
    if type(ms) is not int:
        return 'never used'
    return time.strftime('%d %b %Y', time.localtime(ms / 1000)).lstrip('0')


def _short(path):
    return str(path).rstrip('/\\').replace('\\', '/').rsplit('/', 1)[-1] or str(path)


def link_rows(view):
    """Links made by hand on the control panel, for the window to show (read only): [{'child', 'child_name',
    'parent_name', 'counts', 'why'}], from the overview's own list (families.hand_links: the one place that judges
    them). For a link on hold, `why` says what holds it, in the words that follow "on hold while"."""
    out = []
    for row in view['links']:
        counts = row['state'] == families.HAND
        why = ''
        if not counts and row['hold'] == families.INSIDE:
            why = (f'{row["child_name"]} is inside {row["holder_name"]}’s folder (folders win): {row["holder_name"]} '
                   'is its parent now')
        elif not counts:
            why = f'{row["parent_name"]} is under {row["child_name"]} in the same family'
        out.append({'child': row['child'], 'child_name': row['child_name'], 'parent_name': row['parent_name'],
                    'counts': counts, 'why': why})
    return out


class FamiliesDialog(QDialog):
    def __init__(self, loc, parent=None, *, set_up=None, move=None):
        super().__init__(parent)
        # 7.4.1 fix: never reuse a name Qt itself calls. A method named done(text) replaced QDialog.done(int), so
        # every way of closing raised TypeError and the window (and Setup) could not be closed; move is QWidget's own.
        self.loc = loc; self.set_up = set_up; self.open_move = move; self.others_open = False
        self.setWindowTitle('Families'); self.resize(780, 700)
        outer = QVBoxLayout(self); outer.setContentsMargins(24, 24, 24, 24); outer.setSpacing(12)
        outer.addWidget(label('Families', 'title'))
        outer.addWidget(label(ORIGIN, 'subtitle'))      # 7.8.0: where families come from, first
        outer.addWidget(label(EXPLAIN, 'muted'))
        self.holder = QWidget(); self.list = QVBoxLayout(self.holder)
        self.list.setContentsMargins(4, 4, 4, 4); self.list.setSpacing(10)
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.NoFrame); scroll.setWidget(self.holder)
        outer.addWidget(scroll, 1)
        self.status = label('', 'muted'); outer.addWidget(self.status)
        row = QHBoxLayout(); row.addWidget(button('Close', self.accept)); row.addStretch(); outer.addLayout(row)
        self.refresh()

    # ── building the list ──────────────────────────────────────────────────────────────────────────────

    def clear(self):
        def drop(layout):
            while layout.count():
                item = layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
                elif item.layout():
                    drop(item.layout())
        drop(self.list)

    def line(self, text, *actions, kind='muted', folder=None, into=None):
        """7.5.0: one row: what it is, its folder in grey under it, and only the buttons that fit it."""
        row = QHBoxLayout(); row.setSpacing(8)
        words = QVBoxLayout(); words.setSpacing(1)
        words.addWidget(label(text, kind))
        if folder:
            grey = label(folder, 'muted'); grey.setObjectName('family_folder'); words.addWidget(grey)
        row.addLayout(words, 1)
        for title, callback in actions:
            row.addWidget(button(title, callback))
        (into or self.list).addLayout(row)

    def refresh(self):
        self.clear()
        try:
            view = family_actions.overview(self.loc)
        except (OSError, ValueError, SetupError) as error:
            self.list.addWidget(label(f'The families could not be read: {error}', 'attention_status')); return
        projects = view['projects']
        try:
            links = link_rows(view)
        except Exception:   # never in the way of the rest of the window: no links shown
            links = []
        by_hand = {name for name, node in projects.items() if node['linked_by_hand']}
        self.list.addWidget(label('Families', 'section', False))
        tops = [f for f in view['families']]
        if not tops and not any(p['parent'] for p in projects.values()):
            self.list.addWidget(label('No project sits inside another one or is linked under one, so there are no '
                                      'families yet.', 'muted'))
        shown = set()
        for name, node in sorted(projects.items(), key=lambda item: item[1]['name'].casefold()):
            if node['parent'] is None and node['children']:
                gone = not Path(name).exists()      # 7.6.0: a project whose folder moved or was deleted
                self.line(node['name'] + (' (private)' if node['sharing'] == 'private' else '') + (': folder gone' if gone else ''),
                          *([('Forget…', lambda checked=False, name=name: self.forget(name))] if gone else []),
                          kind='body', folder=name)
                self.child_rows(projects, name, 1, shown, by_hand)
        self.links(links)
        self.asks(view)
        self.allowed(view)
        self.others(view)
        self.list.addStretch()

    def child_rows(self, projects, name, depth, shown, by_hand=frozenset()):
        # 7.5.0: not 'children' (QObject's own children()); tests/test_windows_close_750.py checks every window
        for child in projects[name]['children']:
            if child in shown:
                continue
            shown.add(child)
            node = projects[child]
            hand = ' (linked by hand)' if child in by_hand else ''      # 7.8.0: its folder is elsewhere
            box = QCheckBox(('    ' * depth) + '↳ ' + node['name'] + ': shares with its family' + hand)
            box.setObjectName('family_share'); box.setToolTip(child); box.setAccessibleName(node['name'] + ' shares with its family')
            box.setChecked(node['sharing'] == 'family'); box.setEnabled(node['sharing'] != 'private')
            if node['sharing'] == 'private':
                box.setText(('    ' * depth) + '↳ ' + node['name'] + ': private, never shares' + hand)
            box.toggled.connect(lambda on, child=child: self.share(child, on))
            row = QHBoxLayout(); row.setSpacing(10); row.addWidget(box)
            grey = label(child, 'muted'); grey.setObjectName('family_folder'); row.addWidget(grey, 1)
            if not Path(child).exists():            # 7.6.0: its folder moved or was deleted
                grey.setText(child + ' (folder gone)')
                row.addWidget(button('Forget…', lambda checked=False, child=child: self.forget(child)))
            self.list.addLayout(row)
            self.child_rows(projects, child, depth + 1, shown, by_hand)

    def links(self, links):
        """7.8.0: the links made by hand on the control panel, read only. One on hold says what holds it (it counts
        again when that ends) and that Unlink removes it for good."""
        if not links:
            return
        self.list.addWidget(label(HAND_LINKS, 'section', False))
        self.list.addWidget(label(HAND_NOTE, 'muted'))
        for row in links:
            text = f'{row["child_name"]} is linked under {row["parent_name"]}.'
            if not row['counts']:
                text = ON_HOLD.format(child=row['child_name'], parent=row['parent_name'], why=row['why'])
            self.line(text, kind='chosen', folder=row['child'])

    def asks(self, view):
        if not view['asks']:
            return
        self.list.addWidget(label('Asked to read outside its family', 'section', False))
        for ask in view['asks']:
            self.line(f'{ask["from_name"]} asked to read {ask["to_name"]} ({when(ask["at_ms"])}).',
                      ('Allow once', lambda a=ask: self.allow(a['from'], a['to'], 'once')),
                      ('Always', lambda a=ask: self.allow(a['from'], a['to'], 'always')),
                      ('No', lambda a=ask: self.dismiss(a['from'], a['to'])))

    def allowed(self, view):
        if not view['allowances']:
            return
        self.list.addWidget(label('Allowed outside families', 'section', False))
        for row in view['allowances']:
            how = 'may always read' if row['mode'] == 'always' else 'may read once (until ' + when(row.get('expires_ms')) + ')'
            self.line(f'{row["reader_name"]} {how} {row["target_name"]}.',
                      ('Undo', lambda r=row: self.revoke(r['reader'], r['target'])))

    def others(self, view):
        """7.8.0: the old copies and backups (and memories not set up) inside the projects' folders: one line saying
        what they are, the rest folded until opened and grouped under the project each sits in. Never family."""
        if not view['others']:
            return
        names = {name: node['name'] for name, node in view['projects'].items()}
        count = len(view['others'])
        toggle = button(('▾ ' if self.others_open else '▸ ') + f'{OLD_COPIES} ({count})', self.toggle_others)
        toggle.setObjectName('family_others'); toggle.setFlat(True)
        self.list.addWidget(toggle)
        self.list.addWidget(label(COPY_NOTE, 'muted'))
        holder = QWidget(); inner = QVBoxLayout(holder); inner.setContentsMargins(0, 0, 0, 0); inner.setSpacing(8)
        groups = {}
        for row in view['others']:
            groups.setdefault(row['inside'], []).append(row)
        for inside in sorted(groups, key=lambda folder: (names.get(folder, _short(folder)).casefold(), folder)):
            heading = label('Inside ' + names.get(inside, _short(inside)), 'field', False)
            heading.setObjectName('family_inside'); heading.setToolTip(inside); inner.addWidget(heading)
            for row in groups[inside]:
                kind = 'a copy' if row['kind'] == 'copy' else 'not set up'
                actions = []
                if row['kind'] != 'copy' and self.set_up is not None:
                    actions.append(('Set up…', lambda r=row: self.do_set_up(r['path'])))
                if row['kind'] == 'copy' and self.open_move is not None:
                    actions.append(('Move…', self.do_move))
                actions.append(('Retire…', lambda r=row: self.retire(r)))
                used = when(row['last_used_ms'])
                self.line(f'{_short(row["path"])}: {kind}, {"never used" if used == "never used" else "last used " + used}.',
                          *actions, folder=row['path'], into=inner)
        holder.setVisible(self.others_open)
        self.list.addWidget(holder)

    def toggle_others(self):
        self.others_open = not self.others_open
        self.refresh()

    # ── the choices ────────────────────────────────────────────────────────────────────────────────────

    def say(self, text, ok=True):
        """7.8.0: what a click did, in green, or in amber when it did not go through, under the list."""
        self.status.setText(text); self.status.setObjectName('good' if ok else 'attention_status'); _restyle(self.status)

    def show_result(self, text):
        self.say(text); self.refresh()

    def failed(self, error):
        self.say(f'{error} {getattr(error, "remedy", "")}'.strip(), ok=False)

    def share(self, child, on):
        try:
            family_actions.set_separate(self.loc, child, not on)
        except SetupError as error:
            self.failed(error); return
        self.show_result('Saved. Chats follow it from their next memory call.')

    def allow(self, reader, target, mode):
        try:
            family_actions.allow(self.loc, reader, target, mode)
        except SetupError as error:
            self.failed(error); return
        self.show_result('Allowed once: the next search, within a day.' if mode == 'once' else 'Allowed always for these two projects (Undo takes it back).')

    def dismiss(self, reader, target):
        family_actions.dismiss(self.loc, reader, target)
        self.show_result('Not allowed. Nothing was read.')

    def revoke(self, reader, target):
        family_actions.revoke(self.loc, reader, target)
        self.show_result('Taken back. It asks first again.')

    def forget(self, path):
        """7.6.0: take a project whose folder is gone off Setup's list. Its memory is never touched
        (it is not at that place any more); a folder that is there is never forgotten (project_links.forget_missing)."""
        from PySide6.QtWidgets import QMessageBox
        from .project_links import forget_missing
        answer = QMessageBox.question(self, 'Forget this project?',
            f'{path}\n\nThis folder is not there any more. Setup takes it off its list; its memory is not touched. If '
            'you moved the project, choose Move in at its new place instead (Move tab).')
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            forgotten = forget_missing(self.loc, [path])
        except SetupError as error:
            self.failed(error); return
        self.show_result('Forgotten: it is off Setup’s list. Its memory was not touched.' if forgotten else
                         'Not forgotten: the folder is there again.')

    def do_set_up(self, path):
        self.set_up(path)
        self.say('Added to Setup’s list and ticked: choose Install / update to set it up.')

    def do_move(self):
        self.accept(); self.open_move()

    def retire(self, row):
        from PySide6.QtWidgets import QMessageBox
        answer = QMessageBox.question(self, 'Retire this memory?',
            f'{row["path"]}\n\nSetup backs up its project_memory folder first, then moves it into Project Memory’s archive '
            'folder (Retired memories). Nothing is deleted. The project folder and its other files stay where they are.')
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            out = family_actions.retire(self.loc, row['path'])
        except SetupError as error:
            self.failed(error); return
        self.show_result(f'Retired into {out["archive"]}. Backup: {out["backup"]}.')
