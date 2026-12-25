# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: Setup's Families window says where families come from and what the "other memories" are.

At the top: families come from folders inside folders, or from links made on a project's page in the control panel.
"Other memories" (hard to read) becomes "Old copies and backups (not part of any family)", folded until opened, with
one sentence on what they are and that Retire archives after a backup and deletes nothing, grouped under the project
each sits in. Links made by hand are shown, read only, as "Linked by hand in the control panel". Fake disposable folders
only; no memory store is opened.
"""
import os

import pytest
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QPushButton

from pmsetup import family_actions, family_dialog
from pmsetup.family_dialog import COPY_NOTE, HAND_LINKS, HAND_NOTE, OLD_COPIES, ORIGIN, FamiliesDialog, link_rows
from pmsetup.system import read_json, write_json


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def key(path):
    return os.path.normcase(os.path.abspath(str(path)))


def projects(loc, *folders, links=None):
    """Set-up projects (each folder made, with an empty project_memory) and, optionally, links made by hand."""
    for folder in folders:
        (folder / 'project_memory').mkdir(parents=True, exist_ok=True)
    state = read_json(loc.state_file, {}) or {}
    state['format'] = 2
    state['projects'] = {str(f): {'hosts': ['codex'], 'name': f.name} for f in folders}
    if links is not None:
        state['families'] = {'links': links}
    write_json(loc.state_file, state)


def texts(dialog):
    return [w.text() for w in dialog.findChildren(QLabel)]


def shown_texts(dialog):
    return [w.text() for w in dialog.findChildren(QLabel) if w.isVisibleTo(dialog)]


def test_the_top_says_where_families_come_from_and_the_copies_are_folded_and_grouped(loc, app):
    site = loc.home / 'Studio'
    copy = site / '.project-memory-backups' / 'pre-update-copy'
    (copy / 'project_memory').mkdir(parents=True)
    projects(loc, site, loc.home / 'Other')
    dialog = FamiliesDialog(loc)
    try:
        dialog.show(); app.processEvents()
        assert ORIGIN == ('Families come from folders inside folders, or from links made on a project’s page in the '
                          'control panel.')
        assert ORIGIN in shown_texts(dialog)
        toggle = [b for b in dialog.findChildren(QPushButton) if b.objectName() == 'family_others']
        assert [b.text() for b in toggle] == [f'▸ {OLD_COPIES} (1)'], 'folded by default'
        assert OLD_COPIES == 'Old copies and backups (not part of any family)'
        assert COPY_NOTE in shown_texts(dialog), 'what they are is said even while folded'
        assert 'Retire moves' in COPY_NOTE and 'deletes nothing' in COPY_NOTE and 'after a backup' in COPY_NOTE
        row = 'pre-update-copy: a copy, never used.'
        assert row in texts(dialog) and row not in shown_texts(dialog)
        assert 'Other memories' not in ' '.join(texts(dialog))
        toggle[0].click(); app.processEvents()
        assert 'Inside Studio' in shown_texts(dialog) and row in shown_texts(dialog)
        assert 'Inside Other' not in texts(dialog), 'only the projects that hold one'
    finally:
        dialog.close(); app.processEvents()


def test_a_link_made_by_hand_is_shown_read_only(loc, app):
    parent, child = loc.home / 'Clients', loc.home / 'Elsewhere' / 'Site'
    projects(loc, parent, child, links={key(child): key(parent)})
    dialog = FamiliesDialog(loc)
    try:
        dialog.show(); app.processEvents()
        assert HAND_LINKS in shown_texts(dialog)
        assert 'Site is linked under Clients.' in shown_texts(dialog)
        boxes = [b for b in dialog.findChildren(QCheckBox) if b.objectName() == 'family_share']
        assert [b.text().strip() for b in boxes] == ['↳ Site: shares with its family (linked by hand)']
        # Read only here: no button to make or undo a link (that is on the control panel's Family card).
        assert not [b for b in dialog.findChildren(QPushButton) if 'link' in b.text().lower()]
    finally:
        dialog.close(); app.processEvents()


def test_a_link_on_hold_says_what_holds_it_and_that_unlink_removes_it_for_good(loc, app):
    outer = loc.home / 'Codex'
    inner = outer / 'Projects'                      # inside Codex's folder: Codex is its parent, folders win
    other = loc.home / 'Clients'
    projects(loc, outer, inner, other, links={key(inner): key(other)})
    dialog = FamiliesDialog(loc)
    try:
        line = [t for t in texts(dialog) if t.startswith('Projects is linked under Clients')]
        assert line == ['Projects is linked under Clients, but that link is on hold while Projects is inside Codex’s '
                        'folder (folders win): Codex is its parent now. To remove it for good, use Unlink on either '
                        'project’s page in the control panel.']
        assert not [t for t in texts(dialog) if 'no longer counts' in t or 'not used' in t], 'on hold is not gone'
        assert HAND_NOTE == 'Shown here only: a link is made or undone on a project’s page in the control panel.'
        assert HAND_NOTE in texts(dialog) and '—' not in line[0] + HAND_NOTE
        boxes = [b for b in dialog.findChildren(QCheckBox) if b.objectName() == 'family_share']
        assert [b.text().strip() for b in boxes] == ['↳ Projects: shares with its family'], 'its family is the folder one'
    finally:
        dialog.close(); app.processEvents()


def test_the_windows_links_come_from_the_family_rules_alone(loc):
    """One source of truth: the window shows what families.hand_links says (through the overview), and reads no
    stored link itself. A link whose chosen parent sits below its child is on hold too, in its own words."""
    one, two, inner = loc.home / 'One', loc.home / 'Two', loc.home / 'One' / 'Inner'
    projects(loc, one, two, inner, links={key(two): key(one), key(one): key(inner)})
    view = family_actions.overview(loc, scan=False)
    rows = link_rows(view)
    assert rows == [{'child': str(one), 'child_name': 'One', 'parent_name': 'Inner', 'counts': False,
                     'why': 'Inner is under One in the same family'},
                    {'child': str(two), 'child_name': 'Two', 'parent_name': 'One', 'counts': True, 'why': ''}]
    assert [(r['child'], r['state'] == 'hand') for r in view['links']] == [(r['child'], r['counts']) for r in rows]
    assert not hasattr(family_dialog, 'stored_links') and not hasattr(family_dialog, 'stored_link_rows')
    # what the file holds that is no link between two projects set up here is no row at all
    state = read_json(loc.state_file)
    state['families']['links'] = {key(two): 3, key(loc.home / 'Nowhere'): key(one), key(one): key(one)}
    write_json(loc.state_file, state)
    assert link_rows(family_actions.overview(loc, scan=False)) == []
    state['families']['links'] = ['not', 'a', 'map']
    write_json(loc.state_file, state)
    assert link_rows(family_actions.overview(loc, scan=False)) == []


def test_what_a_click_did_is_said_in_green_or_amber(loc, app):
    outer, inner = loc.home / 'Codex', loc.home / 'Codex' / 'Projects'
    projects(loc, outer, inner)
    dialog = FamiliesDialog(loc)
    try:
        dialog.share(str(inner), False)
        assert dialog.status.text().startswith('Saved.') and dialog.status.objectName() == 'good'
        dialog.allow(str(inner), str(loc.home / 'nowhere'), 'once')
        assert dialog.status.objectName() == 'attention_status' and dialog.status.text()
    finally:
        dialog.close(); app.processEvents()


def test_the_window_still_opens_when_the_links_cannot_be_read(loc, app, monkeypatch):
    projects(loc, loc.home / 'One')
    monkeypatch.setattr(family_dialog, 'link_rows', lambda view: 1 / 0)
    dialog = FamiliesDialog(loc)
    try:
        assert HAND_LINKS not in texts(dialog) and 'Families' in texts(dialog)
    finally:
        dialog.close(); app.processEvents()
