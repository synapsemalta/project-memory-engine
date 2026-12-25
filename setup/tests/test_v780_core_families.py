# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: families linked by hand on the control panel (Setup side: families.py, family_actions.py).

A project that no other project's folder holds can be linked under a parent by hand. Folders win: a link is on hold
while its project sits inside another project's folder (or the chosen parent sits below this one), it counts again
when that ends, and unlinking removes it for good. One link per project, no loops, both set up here, never a private
project. Reading in a family made by hand is read-only, both ways and nearest first, as in a folder family; saving
never crosses. Links live in Setup's private state, keyed through families._key; forgetting a project drops them, and
a move never brings one along (tests/test_v780_core_links2.py). Made-up projects in disposable folders only.
"""
import json
import os

import pytest

from pmsetup import families as fam
from pmsetup import family_actions
from pmsetup.system import SetupError, read_json, write_json


def project(state, folder, name, **extra):
    folder.mkdir(parents=True, exist_ok=True)
    state.setdefault('projects', {})[str(folder)] = dict({'hosts': ['codex'], 'name': name}, **extra)
    return str(folder)


@pytest.fixture
def layout(tmp_path):
    root = tmp_path.resolve()
    state = {'format': 2, 'projects': {}}
    names = {
        'harbour': project(state, root / 'Harbour', 'Harbour'),
        'inner': project(state, root / 'Harbour' / 'Inner', 'Inner'),           # a folder child of Harbour
        'lantern': project(state, root / 'Lantern', 'Lantern'),
        'mosaic': project(state, root / 'Mosaic', 'Mosaic'),
        'quiet': project(state, root / 'Quiet', 'Quiet', private=True),
    }
    return dict(names, root=root, state=state)


def rows(members):
    return [(row['name'], row['relation'], row['linked_by_hand']) for row in members]


def test_a_project_no_folder_holds_is_linked_under_a_parent_and_reads_both_ways(layout):
    state = layout['state']
    assert fam.link(state, layout['lantern'], layout['harbour']) == {'changed': True, 'separate_cleared': False,
                                                                      'removed': []}
    assert state['families']['links'] == {fam._key(layout['lantern']): fam._key(layout['harbour'])}
    nodes = fam.tree(state)
    lantern = nodes[layout['lantern']]
    assert lantern['parent'] == layout['harbour'] and lantern['link_state'] == 'hand' and lantern['linked_by_hand']
    assert lantern['hand_parent'] == layout['harbour'] and lantern['link_hold'] is None
    assert nodes[layout['inner']]['link_state'] == 'folder' and not nodes[layout['inner']]['linked_by_hand']
    assert nodes[layout['mosaic']]['link_state'] == 'none' and nodes[layout['mosaic']]['hand_parent'] is None
    assert nodes[layout['harbour']]['children'] == [layout['inner'], layout['lantern']]
    # read-only both ways, nearest first; a parent linked by hand is still 'parent'
    assert rows(fam.family(state, layout['lantern'])) == [('Harbour', 'parent', True), ('Inner', 'sibling', True)]
    assert rows(fam.family(state, layout['harbour'])) == [('Inner', 'child', False), ('Lantern', 'child', True)]
    assert fam.decision(state, layout['harbour'], layout['lantern']) == 'family'
    assert [f['name'] for f in fam.families(state)] == ['Harbour']
    assert fam.place_line(state, layout['lantern']) == ('Memory: Lantern, linked under Harbour. Also reads its family, '
                                                        'read-only: Harbour (parent), Inner (sibling).')
    assert fam.place_line(state, layout['inner']).startswith('Memory: Inner, inside Harbour.')
    assert fam.link(state, layout['lantern'], layout['harbour'])['changed'] is False, 'already linked there'


def test_refusals_say_why_in_plain_words(layout):
    state = layout['state']
    fam.link(state, layout['lantern'], layout['harbour'])
    cases = [((layout['mosaic'], layout['mosaic']), 'its own parent'),
             ((str(layout['root'] / 'Nowhere'), layout['harbour']), 'set up on this computer'),
             ((layout['mosaic'], layout['quiet']), 'Quiet is private'),
             ((layout['quiet'], layout['mosaic']), 'Quiet is private'),
             ((layout['inner'], layout['mosaic']), "inside Harbour's folder"),
             ((layout['lantern'], layout['mosaic']), 'already linked under Harbour. Unlink it first'),
             ((layout['harbour'], layout['lantern']), "Lantern is Harbour's child or grandchild"),
             ((layout['harbour'], layout['inner']), "Inner is Harbour's child or grandchild")]
    before = json.dumps(state, sort_keys=True)
    for (child, parent), words in cases:
        with pytest.raises(ValueError, match=words):
            fam.link(state, child, parent)
    assert json.dumps(state, sort_keys=True) == before, 'a refusal changes nothing'


def test_no_loop_through_a_grandchild(layout):
    state = layout['state']
    fam.link(state, layout['lantern'], layout['harbour'])
    fam.link(state, layout['mosaic'], layout['lantern'])
    assert rows(fam.family(state, layout['mosaic']))[:2] == [('Lantern', 'parent', True), ('Harbour', 'grandparent', True)]
    with pytest.raises(ValueError, match="Mosaic is Harbour's child or grandchild"):
        fam.link(state, layout['harbour'], layout['mosaic'])


def test_folders_win_and_the_link_is_on_hold_while_its_project_is_inside_a_folder(layout):
    state = layout['state']
    wren = project(state, layout['root'] / 'Atlas' / 'Wren', 'Wren')     # no project holds its folder yet
    fam.link(state, wren, layout['harbour'])
    assert fam.tree(state)[wren]['link_state'] == 'hand'
    atlas = project(state, layout['root'] / 'Atlas', 'Atlas')            # the folder around it is set up later
    node = fam.tree(state)[wren]
    assert node['link_state'] == 'hand_on_hold' and node['link_hold'] == 'inside' and node['parent'] == atlas
    assert node['hand_parent'] == layout['harbour'] and not node['linked_by_hand']
    assert [r['name'] for r in fam.family(state, wren)] == ['Atlas'], 'the folder parent, not the link'
    assert [(r['child_name'], r['parent_name'], r['state'], r['hold'], r['holder_name']) for r in fam.hand_links(state)] == [
        ('Wren', 'Harbour', 'hand_on_hold', 'inside', 'Atlas')]
    assert fam.overview(state, scanned=[])['projects'][layout['harbour']]['children_on_hold'] == [wren]
    with pytest.raises(ValueError, match="Wren is inside Atlas's folder"):
        fam.link(state, wren, layout['mosaic'])
    # on hold, not gone: it counts again when its project is no longer inside a project's folder
    state['projects'].pop(atlas)
    fam.drop_links(state, [atlas])
    node = fam.tree(state)[wren]
    assert node['link_state'] == 'hand' and node['parent'] == layout['harbour'] and node['link_hold'] is None
    # and unlinking removes it for good, whichever it was
    state['projects'][atlas] = {'hosts': ['codex'], 'name': 'Atlas'}
    assert fam.unlink(state, layout['harbour'], wren) == [{'child': wren, 'parent': layout['harbour'],
                                                          'state': 'hand_on_hold'}]
    state['projects'].pop(atlas)
    assert fam.hand_links(state) == [] and fam.tree(state)[wren]['link_state'] == 'none'


def test_a_chosen_parent_that_sits_below_its_child_puts_the_link_on_hold(layout):
    state = layout['state']
    # only a file written by hand can say it: Harbour linked under Inner, which sits inside Harbour's own folder
    state['families'] = {'links': {fam._key(layout['harbour']): fam._key(layout['inner'])}}
    nodes = fam.tree(state)
    harbour = nodes[layout['harbour']]
    assert (harbour['link_state'], harbour['link_hold'], harbour['parent']) == ('hand_on_hold', 'below', None)
    assert harbour['hand_parent'] == layout['inner']
    assert nodes[layout['inner']]['parent'] == layout['harbour'] and nodes[layout['inner']]['link_state'] == 'folder'
    assert [(r['state'], r['hold'], r['holder']) for r in fam.hand_links(state)] == [('hand_on_hold', 'below', None)]
    with pytest.raises(ValueError, match=r'Harbour is already linked under Inner \(that link is on hold\). Unlink it first'):
        fam.link(state, layout['harbour'], layout['mosaic'])
    assert fam.link_choices(state, layout['harbour'])['parents'] == [], 'one link per project: undo the one on hold first'
    assert layout['harbour'] not in fam.link_choices(state, layout['mosaic'])['children']


def test_a_link_made_private_later_is_kept_and_shares_nothing(layout):
    state = layout['state']
    fam.link(state, layout['lantern'], layout['harbour'])
    state['projects'][layout['lantern']]['private'] = True
    assert fam.family(state, layout['lantern']) == []
    assert [r['name'] for r in fam.family(state, layout['harbour'])] == ['Inner']
    assert fam.decision(state, layout['harbour'], layout['lantern']) == 'private'
    assert fam.hand_link(state, layout['lantern']) == layout['harbour'], 'kept'
    assert fam.link_choices(state, layout['lantern']) == {'parents': [], 'children': []}


def test_the_separate_switch_works_for_a_child_linked_by_hand(layout):
    state = layout['state']
    fam.link(state, layout['lantern'], layout['harbour'])
    assert fam.set_separate(state, layout['lantern'], True)
    assert fam.family(state, layout['lantern']) == []
    view = fam.overview(state, scanned=[])
    assert view['projects'][layout['lantern']]['sharing'] == 'separate'
    assert fam.place_line(state, layout['lantern']) == ('Memory: Lantern, linked under Harbour (separate: it does not '
                                                        'share with its family).')


def test_unlink_and_nothing_left_behind(layout):
    state = layout['state']
    fam.link(state, layout['lantern'], layout['harbour'])
    assert fam.has_links(state, layout['lantern']) and fam.has_links(state, layout['harbour'])
    assert not fam.has_links(state, layout['mosaic'])
    assert fam.unlink(state, layout['mosaic'], layout['harbour']) == [], 'no link between those two'
    removed = [{'child': layout['lantern'], 'parent': layout['harbour'], 'state': 'hand'}]
    assert fam.unlink(state, layout['harbour'], layout['lantern']) == removed, 'from either end'
    assert fam.unlink(state, layout['lantern'], layout['harbour']) == []
    assert 'families' not in state
    assert fam.tree(state)[layout['lantern']]['link_state'] == 'none'


def test_what_the_control_panel_may_offer(layout):
    state = layout['state']
    fam.link(state, layout['lantern'], layout['harbour'])
    offer = fam.link_choices(state, layout['mosaic'])
    assert offer['parents'] == [layout['harbour'], layout['inner'], layout['lantern']], 'never itself or a private one'
    assert offer['children'] == [layout['harbour']], 'only a project with no parent at all'
    harbour = fam.link_choices(state, layout['harbour'])
    assert harbour['parents'] == [layout['mosaic']], 'never its own child or grandchild'
    assert harbour['children'] == [layout['mosaic']]
    assert fam.link_choices(state, layout['lantern'])['parents'] == [], 'it has a parent'
    assert fam.link_choices(state, layout['inner'])['parents'] == [], 'folders win'
    assert fam.link_choices(state, layout['quiet']) == {'parents': [], 'children': []}
    view = fam.overview(state, scanned=[])
    entry = view['projects'][layout['lantern']]
    assert (entry['linked_by_hand'], entry['link_state'], entry['hand_parent'], entry['hand_parent_name']) == (
        True, 'hand', layout['harbour'], 'Harbour')
    assert view['projects'][layout['harbour']]['children_linked_by_hand'] == [layout['lantern']]
    assert view['projects'][layout['mosaic']]['parent_choices'] == offer['parents']
    token = fam.link_token(layout['lantern'], layout['harbour'])
    assert len(token) == 32 and token == entry['link_token'] and entry['link_hold'] is None
    assert view['projects'][layout['harbour']]['link_token'] is None, 'only the child end carries its own link'
    assert view['projects'][layout['harbour']]['children_on_hold'] == []
    assert view['links'] == [{'child': layout['lantern'], 'child_name': 'Lantern', 'parent': layout['harbour'],
                              'parent_name': 'Harbour', 'state': 'hand', 'hold': None, 'holder': None,
                              'holder_name': None, 'token': token}]
    assert fam.link_by_token(state, token) == (layout['lantern'], layout['harbour'])
    assert fam.link_by_token(state, fam.link_token(layout['harbour'], layout['lantern'])) is None, 'the other way is another link'
    assert fam.link_token(layout['lantern'] + os.sep, layout['harbour']) == token, 'by folder key, however it is spelt'


def test_forgetting_a_project_drops_its_links(loc, layout):
    from pmsetup.project_links import forget_missing
    state = layout['state']
    fam.link(state, layout['lantern'], layout['harbour'])
    fam.link(state, layout['mosaic'], layout['lantern'])
    loc.data.mkdir(parents=True, exist_ok=True)
    write_json(loc.state_file, state)
    os.rename(layout['lantern'], layout['lantern'] + ' gone')            # its folder is gone
    assert forget_missing(loc, [layout['lantern']]) == [layout['lantern']]
    saved = read_json(loc.state_file)
    assert 'families' not in saved, 'as child and as parent'
    assert fam.tree(saved)[layout['mosaic']]['link_state'] == 'none'


def test_removing_a_project_from_setups_list_drops_its_links(layout):
    state = layout['state']
    fam.link(state, layout['lantern'], layout['harbour'])
    assert fam.drop_links(state, [layout['harbour']]) is True and 'families' not in state
    assert fam.drop_links(state, [layout['harbour']]) is False


def test_letter_case_never_splits_a_link(layout, monkeypatch):
    """Windows folders ignore letter case: every key goes through _key (normcase there). Forced here on any system."""
    monkeypatch.setattr(fam, '_key', lambda path: os.path.abspath(str(path)).lower())
    state = layout['state']
    assert fam.link(state, layout['lantern'].upper(), layout['harbour'].swapcase())['changed'] is True
    assert list(state['families']['links'].items()) == [(layout['lantern'].lower(), layout['harbour'].lower())]
    node = fam.tree(state)[layout['lantern']]
    assert node['parent'] == layout['harbour'] and node['link_state'] == 'hand'
    assert fam.link(state, layout['lantern'], layout['harbour'])['changed'] is False
    assert fam.link_token(layout['lantern'].upper(), layout['harbour'].lower()) == fam.link_token(layout['lantern'], layout['harbour'])
    assert len(fam.unlink(state, layout['harbour'].upper(), layout['lantern'].swapcase())) == 1
    assert 'families' not in state


def test_a_hand_edited_loop_of_links_never_counts(layout):
    state = layout['state']
    state['families'] = {'links': {fam._key(layout['lantern']): fam._key(layout['mosaic']),
                                   fam._key(layout['mosaic']): fam._key(layout['lantern'])}}
    nodes = fam.tree(state)
    counted = [name for name in (layout['lantern'], layout['mosaic']) if nodes[name]['linked_by_hand']]
    assert len(counted) == 1, 'one of the two counts, never a loop'
    assert fam.family(state, layout['lantern']) and fam.family(state, layout['mosaic'])
    held = next(name for name in (layout['lantern'], layout['mosaic']) if name not in counted)
    assert (nodes[held]['link_state'], nodes[held]['link_hold']) == ('hand_on_hold', 'below'), 'kept in sight, on hold'
    assert len(fam.hand_links(state)) == 2, 'every stored link is shown, so each can be undone'


def test_the_choices_go_through_setups_lock_and_refusals_are_plain(loc, layout):
    loc.data.mkdir(parents=True, exist_ok=True)
    write_json(loc.state_file, layout['state'])
    out = family_actions.link(loc, layout['lantern'], layout['harbour'])
    assert out['changed'] is True
    assert fam.hand_link(read_json(loc.state_file), layout['lantern']) == layout['harbour']
    with pytest.raises(SetupError) as refused:
        family_actions.link(loc, layout['harbour'], layout['lantern'])
    assert refused.value.code == 'FAMILY_CHOICE_REFUSED' and "Lantern is Harbour's child" in str(refused.value)
    removed = [{'child': layout['lantern'], 'parent': layout['harbour'], 'state': 'hand'}]
    assert family_actions.unlink(loc, layout['harbour'], layout['lantern']) == {
        'changed': True, 'removed': removed, 'other': layout['lantern'], 'still_family': False}
    assert family_actions.unlink(loc, layout['harbour'], layout['lantern']) == {
        'changed': False, 'removed': [], 'other': layout['lantern'], 'still_family': False}
    assert 'families' not in read_json(loc.state_file)


def test_a_new_chat_is_told_its_family_made_by_hand(layout):
    import importlib.util
    from fixture_paths import APPLICATION_ROOT
    spec = importlib.util.spec_from_file_location('pm_hook_780_core', APPLICATION_ROOT / 'hook.py')
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    state = layout['state']
    fam.link(state, layout['lantern'], layout['harbour'])
    engine = json.dumps({'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': 'ENGINE'}}).encode()
    told = json.loads(hook.with_place_line(engine, state, layout['lantern']))['hookSpecificOutput']['additionalContext']
    assert told.startswith('Project Memory for this chat. Memory: Lantern, linked under Harbour. Also reads its family')
    assert 'memory_family_search' in told and told.endswith('\nENGINE')
