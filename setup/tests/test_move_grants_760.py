# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: Move carries "save without asking" to the new place."""
import json
import uuid

from pmsetup import move_grants
from pmsetup.system import read_json, write_json


def moved_in(new_root, old_root):
    record = new_root / 'project_memory' / 'runtime' / 'move-in.json'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'state': 'complete', 'origin': {'from_root': str(old_root), 'from_system': 'Darwin'}}))


def setup(loc, tmp_path, *, new_grants=None):
    old = tmp_path.resolve() / 'Downloads' / 'Lena Personal'
    new = tmp_path.resolve() / 'Personal Papers'
    moved_in(new, old)
    claude_id = str(uuid.uuid4())
    state = {'format': 2, 'projects': {
        str(old): {'hosts': ['claude-code', 'cowork'],
                   'claude_code_grant': {'state': 'active', 'grant_id': claude_id, 'granted_ms': 1, 'granted_by': 'project_memory_setup'},
                   'cowork_grant_history': [{'grant_id': str(uuid.uuid4()), 'granted_ms': 1, 'revoked_ms': 2}]},
        str(new): dict({'hosts': ['claude-code', 'cowork']}, **(new_grants or {}))}}
    loc.data.mkdir(parents=True, exist_ok=True)
    write_json(loc.state_file, state)
    return old, new, claude_id


def test_on_stays_on_with_a_new_grant_and_off_stays_off(loc, tmp_path):
    old, new, claude_id = setup(loc, tmp_path)
    carried = move_grants.carry(loc, [str(new)], now=1793700000)
    assert sorted(carried) == [(str(new), 'claude-code', True), (str(new), 'cowork', False)]
    entry = read_json(loc.state_file)['projects'][str(new)]
    grant = entry['claude_code_grant']
    assert grant['state'] == 'active' and grant['granted_by'] == 'move' and grant['moved_from_grant'] == claude_id
    assert grant['grant_id'] != claude_id, 'a new grant: nothing prepared under the old one is accepted'
    assert 'cowork_grant' not in entry and len(entry['cowork_grant_history']) == 1, 'off stays off'
    assert move_grants.carry(loc, [str(new)]) == [], 'once'


def test_a_choice_made_at_the_new_place_stands(loc, tmp_path):
    own = {'claude_code_grant_history': [{'grant_id': str(uuid.uuid4()), 'granted_ms': 5, 'revoked_ms': 6}]}
    old, new, _ = setup(loc, tmp_path, new_grants=own)
    assert move_grants.carry(loc, [str(new)]) == [(str(new), 'cowork', False)]
    assert 'claude_code_grant' not in read_json(loc.state_file)['projects'][str(new)]


def test_a_project_that_was_not_moved_in_is_left_alone(loc, tmp_path):
    old, new, _ = setup(loc, tmp_path)
    (new / 'project_memory' / 'runtime' / 'move-in.json').unlink()
    assert move_grants.carry(loc, [str(new)]) == []


def test_a_copy_of_a_project_that_still_works_at_its_old_folder_does_not_get_saving_switched_on(loc, tmp_path):
    """7.8.0: the Move-in record sits in the project folder (a copy has it, a chat can write one), so it switches
    saving on only for a real move. Off still comes along: it only narrows."""
    old, new, _ = setup(loc, tmp_path)
    (old / 'project_memory' / 'runtime').mkdir(parents=True)          # the old place still holds a working memory
    assert move_grants.carry(loc, [str(new)]) == [(str(new), 'cowork', False)]
    entry = read_json(loc.state_file)['projects'][str(new)]
    assert 'claude_code_grant' not in entry and len(entry['cowork_grant_history']) == 1


def test_a_memory_moved_out_at_its_old_folder_is_a_real_move(loc, tmp_path):
    old, new, claude_id = setup(loc, tmp_path)
    runtime = old / 'project_memory' / 'runtime'
    runtime.mkdir(parents=True)
    (runtime / 'moved-out.json').write_text(json.dumps({'format': 1, 'moved_out_at_ms': 1793170000000}))
    carried = move_grants.carry(loc, [str(new)], now=1793700000)
    assert (str(new), 'claude-code', True) in carried
    assert read_json(loc.state_file)['projects'][str(new)]['claude_code_grant']['moved_from_grant'] == claude_id


def test_a_doubt_about_the_old_folder_never_switches_saving_on(loc, tmp_path, monkeypatch):
    old, new, _ = setup(loc, tmp_path)
    (old / 'project_memory').mkdir(parents=True)
    import pmsetup.memory_v67_location as location
    monkeypatch.setattr(location, 'file_location', lambda *a, **k: (_ for _ in ()).throw(OSError('unreadable')))
    assert (str(new), 'claude-code', True) not in move_grants.carry(loc, [str(new)])
