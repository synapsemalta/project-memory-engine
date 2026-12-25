# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0: Setup's Families window and the tidy-up of other memories.

A child is switched to separate and back; an ask is allowed once, always, or refused; Retire backs up another memory
and moves it into Setup's archive folder, never deleting it, and never touches a project set up here. Fake disposable
folders only; no memory store is opened.
"""
import os
from pathlib import Path
import time
import zipfile

import pytest

from pmsetup import families as fam
from pmsetup import family_actions as actions
from pmsetup.system import SetupError, read_json, write_json


def nest(loc):
    codex = loc.home / 'Codex'
    projects = codex / 'Packages' / 'Projects'
    greenery = loc.home / 'Greenery'
    for folder in (codex, projects, greenery):
        (folder / 'project_memory').mkdir(parents=True, exist_ok=True)
    old = projects / 'ProjectMemory' / 'project_memory'
    old.mkdir(parents=True)
    (old / 'memory.sqlite').write_bytes(b'old 6.0.2 memory')
    (old / 'notes').mkdir(); (old / 'notes' / 'a.md').write_text('kept')
    long_ago = time.time() - 30 * 86400
    os.utime(old / 'memory.sqlite', (long_ago, long_ago))
    state = read_json(loc.state_file, {}) or {}
    state['projects'] = {str(codex): {'hosts': ['codex'], 'name': 'Codex'},
                         str(projects): {'hosts': ['claude-code'], 'name': 'Project Memory'},
                         str(greenery): {'hosts': ['codex'], 'name': 'Greenery'}}
    write_json(loc.state_file, state)
    return codex, projects, greenery, projects / 'ProjectMemory'


def test_the_choices_are_written_to_setups_state(loc):
    codex, projects, greenery, _ = nest(loc)
    assert actions.set_separate(loc, projects, True) == {'changed': True}
    assert fam.family(read_json(loc.state_file), codex) == []
    actions.set_separate(loc, projects, False)
    fam.record_ask(loc.data, projects, greenery)
    actions.allow(loc, projects, greenery, 'always')
    assert fam.decision(read_json(loc.state_file), projects, greenery) == 'always'
    assert fam.read_asks(loc.data) == []                        # the answered ask is gone
    actions.revoke(loc, projects, greenery)
    fam.record_ask(loc.data, projects, greenery)
    actions.dismiss(loc, projects, greenery)
    assert fam.read_asks(loc.data) == [] and fam.decision(read_json(loc.state_file), projects, greenery) == 'ask'
    with pytest.raises(SetupError):
        actions.allow(loc, projects, loc.home / 'nowhere', 'once')


def test_retire_backs_up_then_moves_into_the_archive_and_deletes_nothing(loc):
    _, projects, _, old = nest(loc)
    view = actions.overview(loc)
    assert [Path(o['path']).name for o in view['others']] == ['ProjectMemory']
    out = actions.retire(loc, old)
    assert not (old / 'project_memory').exists() and old.is_dir()        # the folder stays, only its memory moved
    archived = Path(out['archive']) / 'project_memory'
    assert (archived / 'memory.sqlite').read_bytes() == b'old 6.0.2 memory' and (archived / 'notes' / 'a.md').read_text() == 'kept'
    with zipfile.ZipFile(out['backup']) as backup:
        assert sorted(backup.namelist()) == ['project_memory/memory.sqlite', 'project_memory/notes/a.md']
    assert Path(out['archive']).parent == loc.data / actions.ARCHIVE
    assert actions.overview(loc)['others'] == []
    with pytest.raises(SetupError) as refused:
        actions.retire(loc, projects)                                     # never a project set up here
    assert refused.value.code == 'NOT_AN_OTHER_MEMORY'


def test_retire_waits_while_a_memory_looks_in_use(loc):
    _, _, _, old = nest(loc)
    os.utime(old / 'project_memory' / 'memory.sqlite', None)                # written just now
    with pytest.raises(SetupError) as refused:
        actions.retire(loc, old)
    assert refused.value.code == 'MEMORY_IN_USE' and (old / 'project_memory' / 'memory.sqlite').is_file()


def test_the_families_window(loc):
    from PySide6.QtWidgets import QApplication, QCheckBox
    from pmsetup.family_dialog import FamiliesDialog
    app = QApplication.instance() or QApplication([])
    codex, projects, greenery, old = nest(loc)
    fam.record_ask(loc.data, projects, greenery)
    added = []
    dialog = FamiliesDialog(loc, set_up=added.append, move=lambda: None)
    boxes = [b for b in dialog.findChildren(QCheckBox) if b.objectName() == 'family_share']
    assert [b.text().strip() for b in boxes] == ['↳ Project Memory: shares with its family'] and boxes[0].isChecked()
    texts = ' '.join(w.text() for w in dialog.findChildren(type(dialog.status)))
    # 7.8.0: the other memories are grouped under the project they sit in ("Inside Project Memory")
    assert 'Project Memory asked to read Greenery' in texts and 'ProjectMemory: not set up, last used' in texts
    assert 'Inside Project Memory' in texts
    boxes[0].setChecked(False); app.processEvents()
    assert fam.tree(read_json(loc.state_file))[str(projects)]['separate'] is True
    dialog.allow(str(projects), str(greenery), 'once')
    assert fam.decision(read_json(loc.state_file), projects, greenery) == 'once'
    dialog.do_set_up(str(old))
    assert added == [str(old)]
    dialog.close(); app.processEvents()
