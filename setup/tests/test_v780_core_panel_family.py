# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: the control panel's family data and its link and unlink actions (panel.py /api/family).

The Family card links a project under a parent ("as": "parent") or adds a child ("as": "child") and undoes a link made
by hand; refusals come back as 409 with the plain reason. Each project's family data says how its parent is known
(link_state), marks what was linked by hand (the project, each family row and each parent and child edge, with the
link's token) and offers only the projects that may be chosen. Unlink by token, links to projects the panel does not
list and links on hold: tests/test_v780_core_links2.py. Disposable folders and made-up names; no memory store is
needed for these.
"""
import json
import os
from pathlib import Path
import threading

import pytest

ROOT = Path(__file__).resolve().parents[1]
import panel  # noqa: E402
from pmsetup import families as fam  # noqa: E402
from test_panel_700 import Browser  # noqa: E402


@pytest.fixture(scope='module')
def engine_tree(request):
    configured = os.environ.get('PM_PANEL_TEST_ENGINE')
    return Path(configured) if configured else Path(request.getfixturevalue('package'))


@pytest.fixture
def panel_with(tmp_path, engine_tree):
    home = tmp_path.resolve() / 'home'
    folders = {name: home / name for name in ('Harbour', 'Lantern', 'Mosaic', 'Quiet', 'Unlisted')}
    folders['Inner'] = folders['Harbour'] / 'Inner'
    for folder in folders.values():
        folder.mkdir(parents=True, exist_ok=True)
    state = {'format': 2, 'projects': {str(f): {'hosts': ['codex'], 'name': n} for n, f in folders.items()}}
    state['projects'][str(folders['Quiet'])]['private'] = True
    state['projects'][str(folders['Unlisted'])]['hosts'] = []          # in Setup's list, not on the panel
    data = tmp_path / 'data'
    data.mkdir(mode=0o700)
    (data / 'installation.json').write_text(json.dumps(state))
    if os.name != 'nt':
        os.chmod(data / 'installation.json', 0o600)
    server = panel.Panel(data, panel.Engine(engine_tree), ROOT / 'panel', idle_seconds=3600)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    ids = {name: panel.project_id(str(folder)) for name, folder in folders.items()}
    yield server, ids, data, folders
    server.shutdown()
    server.server_close()


def families(b):
    status, out = b.json('GET', '/api/workspace')
    assert status == 200, out
    return {p['name']: p['family'] for p in out['projects']}


def test_every_project_says_how_its_parent_is_known_and_what_may_be_linked(panel_with):
    server, ids, _, _ = panel_with
    b = Browser(server).open()
    fams = families(b)
    assert 'Unlisted' not in fams
    inner, mosaic = fams['Inner'], fams['Mosaic']
    assert (inner['link_state'], inner['linked_by_hand'], inner['parent']) == ('folder', False, ids['Harbour'])
    assert inner['parent_edge'] == {'id': ids['Harbour'], 'name': 'Harbour', 'linked_by_hand': False}
    assert inner['parent_choices'] == [], 'folders win: a project inside another project keeps that parent'
    assert fams['Harbour']['child_edges'] == [{'id': ids['Inner'], 'name': 'Inner', 'linked_by_hand': False}]
    assert (mosaic['link_state'], mosaic['hand_parent'], mosaic['parent_edge']) == ('none', None, None)
    assert mosaic['link_hold'] is None and mosaic['held_child_edges'] == []
    names = lambda rows: [r['name'] for r in rows]  # noqa: E731
    assert names(mosaic['parent_choices']) == ['Harbour', 'Inner', 'Lantern'], 'never itself, a private or unlisted one'
    assert names(mosaic['child_choices']) == ['Harbour', 'Lantern']
    assert names(fams['Harbour']['parent_choices']) == ['Lantern', 'Mosaic'], 'never its own child'
    assert fams['Quiet']['parent_choices'] == [] and fams['Quiet']['child_choices'] == []
    assert all(set(row) == {'id', 'name'} for row in mosaic['parent_choices'] + mosaic['child_choices'])


def test_link_as_parent_then_as_child_and_both_ends_are_marked(panel_with):
    server, ids, data, folders = panel_with
    b = Browser(server).open()
    status, out = b.json('POST', '/api/family', {'project': ids['Lantern'], 'action': 'link', 'other': ids['Harbour'],
                                                 'as': 'parent'})
    assert status == 200 and out['ok'], out
    assert out['result'] == {'changed': True, 'child': ids['Lantern'], 'parent': ids['Harbour'],
                             'separate_cleared': False, 'removed': []}
    lantern = out['family']
    token = fam.link_token(folders['Lantern'], folders['Harbour'])
    assert (lantern['parent'], lantern['link_state'], lantern['linked_by_hand']) == (ids['Harbour'], 'hand', True)
    assert lantern['hand_parent'] == {'id': ids['Harbour'], 'name': 'Harbour', 'link_token': token}
    assert lantern['parent_edge'] == {'id': ids['Harbour'], 'name': 'Harbour', 'linked_by_hand': True, 'link_token': token}
    assert {'id': ids['Harbour'], 'name': 'Harbour', 'relation': 'parent', 'linked_by_hand': True} in lantern['family']
    assert lantern['sharing'] == 'family' and lantern['parent_choices'] == [] and lantern['link_hold'] is None
    assert {'id': ids['Lantern'], 'name': 'Lantern', 'linked_by_hand': True, 'link_token': token} in out['other_family']['child_edges']
    assert json.dumps(str(folders['Lantern']))[1:-1] not in json.dumps(out), 'ids, names and tokens: never a folder'
    stored = json.loads((data / 'installation.json').read_text())['families']['links']
    assert stored == {os.path.normcase(os.path.abspath(str(folders['Lantern']))):
                      os.path.normcase(os.path.abspath(str(folders['Harbour'])))}, 'Setup keys: letter case ignored on Windows'
    # from Harbour's own card: add Mosaic as a child
    status, out = b.json('POST', '/api/family', {'project': ids['Harbour'], 'action': 'link', 'other': ids['Mosaic'],
                                                 'as': 'child'})
    assert status == 200 and out['result']['child'] == ids['Mosaic'] and out['result']['parent'] == ids['Harbour']
    fams = families(b)                                  # the cache was dropped: the change shows at once
    assert fams['Mosaic']['parent'] == ids['Harbour'] and fams['Mosaic']['linked_by_hand'] is True
    assert [e['name'] for e in fams['Harbour']['child_edges'] if e['linked_by_hand']] == ['Lantern', 'Mosaic']
    rows = {r['name']: r for r in fams['Lantern']['family']}
    assert rows['Mosaic']['relation'] == 'sibling' and rows['Mosaic']['linked_by_hand'] is True
    assert rows['Inner']['linked_by_hand'] is True, 'the way to Inner crosses a link made by hand'


def test_refusals_are_plain_and_change_nothing(panel_with):
    server, ids, data, _ = panel_with
    b = Browser(server).open()
    before = (data / 'installation.json').read_bytes()
    status, out = b.json('POST', '/api/family', {'project': ids['Inner'], 'action': 'link', 'other': ids['Mosaic'],
                                                 'as': 'parent'})
    assert status == 409 and out['code'] == 'FAMILY_CHOICE_REFUSED' and "inside Harbour's folder" in out['message']
    status, out = b.json('POST', '/api/family', {'project': ids['Mosaic'], 'action': 'link', 'other': ids['Quiet'],
                                                 'as': 'parent'})
    assert status == 409 and 'Quiet is private' in out['message']
    status, out = b.json('POST', '/api/family', {'project': ids['Harbour'], 'action': 'link', 'other': ids['Inner'],
                                                 'as': 'parent'})
    assert status == 409 and "child or grandchild" in out['message']
    assert b.json('POST', '/api/family', {'project': ids['Mosaic'], 'action': 'link', 'other': ids['Harbour']})[0] == 400
    assert b.json('POST', '/api/family', {'project': ids['Mosaic'], 'action': 'link', 'other': ids['Harbour'],
                                          'as': 'sibling'})[0] == 400
    assert b.json('POST', '/api/family', {'project': ids['Mosaic'], 'action': 'link', 'other': ids['Unlisted'],
                                          'as': 'parent'})[0] == 404, 'only projects this panel lists'
    for bad in ('nope', 'A' * 32, 7, ['a' * 32]):
        assert b.json('POST', '/api/family', {'project': ids['Mosaic'], 'action': 'unlink', 'link': bad})[0] == 400
    assert b.json('POST', '/api/family', {'project': ids['Mosaic'], 'action': 'link', 'other': ids['Harbour'],
                                          'as': 'parent', 'link': 'a' * 32})[0] == 400, 'a token only undoes'
    assert b.json('POST', '/api/family', {'project': ids['Mosaic'], 'action': 'unlink'})[0] == 400
    assert (data / 'installation.json').read_bytes() == before


def test_unlink_undoes_the_link_made_by_hand_from_either_card(panel_with):
    server, ids, data, _ = panel_with
    b = Browser(server).open()
    b.json('POST', '/api/family', {'project': ids['Lantern'], 'action': 'link', 'other': ids['Harbour'], 'as': 'parent'})
    status, out = b.json('POST', '/api/family', {'project': ids['Harbour'], 'action': 'unlink', 'other': ids['Lantern']})
    removed = [{'child': {'id': ids['Lantern'], 'name': 'Lantern'}, 'parent': {'id': ids['Harbour'], 'name': 'Harbour'},
                'state': 'hand'}]
    assert status == 200 and out['result'] == {'changed': True, 'removed': removed, 'still_family': False}
    assert out['other_family']['link_state'] == 'none' and out['other_family']['parent'] is None
    assert [e['name'] for e in out['family']['child_edges']] == ['Inner']
    status, out = b.json('POST', '/api/family', {'project': ids['Lantern'], 'action': 'unlink', 'other': ids['Harbour']})
    assert status == 200 and out['result'] == {'changed': False, 'removed': [], 'still_family': False}, \
        'nothing left to undo is no error'
    assert 'families' not in json.loads((data / 'installation.json').read_text())
