# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: what moving a project's folder showed about the watcher.

- The old Downloads place kept its red flags after the projects moved: flags of a project no longer in Setup's list
  are dropped (each drop logged).
- A Codex chat edited Setup's state file with a script, and nothing said so: Setup now seals each of its own writes,
  and the watcher says when the file changed outside Setup (the person can accept it).
"""
import json

from pmsetup import hook_outcomes, watcher
from pmsetup.system import write_json

NOW = 1793700000000


def red(rule='W5'):
    return {'rule': rule, 'level': 'red', 'chat': None, 'evidence': {}}


def test_flags_of_a_project_that_left_setup_are_dropped(tmp_path):
    data = tmp_path / 'data'
    here, gone = tmp_path.resolve() / 'Personal Papers', tmp_path.resolve() / 'Downloads' / 'Lena Personal'
    here.mkdir(parents=True)
    for root in (here, gone):
        watcher.apply(data, 'codex', hook_outcomes.project_key(str(root)), [red()], NOW)
    gone_digest = watcher.project_digest(hook_outcomes.project_key(str(gone)))
    (data / 'watch' / 'unheard.json').write_text(json.dumps({'format': 1, 'first': {gone_digest + ':codex': NOW}}))
    assert watcher.drop_unlisted(data, {'projects': {}}, NOW) == [], 'an empty list never drops anything'
    dropped = watcher.drop_unlisted(data, {'projects': {str(here): {'hosts': ['codex']}}}, NOW)
    assert dropped == [('codex', gone_digest)]
    assert watcher.current_flags(data, 'codex', hook_outcomes.project_key(str(gone))) == []
    assert [f['rule'] for f in watcher.current_flags(data, 'codex', hook_outcomes.project_key(str(here)))] == ['W5']
    assert json.loads((data / 'watch' / 'unheard.json').read_text())['first'] == {}
    assert any(e.get('change') == 'dropped' for e in watcher.read_log(data, now_ms=NOW))


def test_an_edit_outside_setup_is_seen_and_can_be_accepted(tmp_path):
    data = tmp_path / 'data'
    data.mkdir()
    state_file = data / 'installation.json'
    assert watcher.outside_change(data) is None, 'nothing sealed yet: an older Setup wrote last'
    write_json(state_file, {'format': 2, 'projects': {'/Users/someone/Project': {'hosts': ['codex']}}})
    assert (data / 'watch' / 'state-seal.json').is_file() and watcher.outside_change(data) is None
    edited = json.loads(state_file.read_text())
    edited['projects']['/Users/someone/Project']['claude_code_grant'] = {'state': 'active'}
    state_file.write_text(json.dumps(edited))                     # a script changed it
    seen = watcher.outside_change(data)
    assert seen is not None and type(seen['at_ms']) is int
    watcher.reseal(data, NOW)
    assert watcher.outside_change(data) is None
    assert any(e.get('change') == 'accepted_outside_change' for e in watcher.read_log(data, now_ms=NOW))
    write_json(state_file, edited)                                # Setup writing again keeps it sealed
    assert watcher.outside_change(data) is None


def test_the_panel_shows_it_and_accepts_it(running):
    from test_panel_700 import Browser
    server, engine, current, older = running
    state_file = server.data / 'installation.json'
    write_json(state_file, json.loads(state_file.read_text()))
    b = Browser(server).open()
    assert b.json('GET', '/api/watcher-board')[1]['outside_change'] is None
    state_file.write_text(state_file.read_text().replace('"Tide Notes"', '"Tide Notes (edited)"'))
    assert b.json('GET', '/api/watcher-board')[1]['outside_change'] is not None
    status, out = b.json('POST', '/api/watcher-reseal', {})
    assert status == 200 and out['outside_change'] is None


from test_panel_700 import engine_tree, running  # noqa: E402,F401 - pytest fixtures
