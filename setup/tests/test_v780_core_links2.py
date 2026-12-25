# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: the rules a link made by hand keeps, each from a way it once went wrong.

- A move never brings a link along. The record of a move sits in the project folder, where a chat or a copy of the
  project can write one, so a copy ("Use this copy here") or a made-up record takes over nobody's link. A move brings
  restrictions only: a project that was private, or kept separate, at its old folder is so at the new one, once; a
  link that stayed behind is said on the project's line in the run's results.
- Unlink removes every link stored between the two projects, either way round, counting or on hold, and linking the
  same two the other way round keeps one link, never two.
- A link on hold counts again when what holds it ends; every text says "on hold", and what Unlink did.
- A link to a project the control panel does not list shows on the listed project's card and is undone by its token.
- Linking is a decision to share: it clears a "separate" switch left on the child, and says so.
- The question asked before linking can name everyone who will read whom: the family rows of both projects.
Made-up projects in disposable folders only; no memory store is opened.
"""
import copy
import itertools
import json
import os
from pathlib import Path
import random
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
import panel  # noqa: E402
from pmsetup import families as fam  # noqa: E402
from pmsetup import family_actions, project_access  # noqa: E402
from pmsetup.system import SetupError, read_json, write_json  # noqa: E402
from test_panel_700 import Browser  # noqa: E402

LINKS_STAY = ('{name} was linked by hand at its old folder. Links do not move with a project: link it again on its page '
              'in the control panel if you still want it.')


def project(state, folder, name=None, **extra):
    folder.mkdir(parents=True, exist_ok=True)
    state.setdefault('projects', {})[str(folder)] = dict({'hosts': ['codex'], 'name': name or folder.name}, **extra)
    return str(folder)


def moved_in(new, old, kind='move_file'):
    """The record a finished Move in (or Use this copy here) leaves inside the project folder: anyone who can write
    in that folder can write one."""
    record = Path(new) / 'project_memory' / 'runtime' / 'move-in.json'
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({'format': 1, 'state': 'complete',
                                  'origin': {'kind': kind, 'from_root': str(old), 'from_system': 'Darwin'}}))


def reads(state, who):
    return [row['name'] for row in fam.family(state, who)]


def saved(loc, state):
    loc.data.mkdir(parents=True, exist_ok=True)
    write_json(loc.state_file, state)


@pytest.fixture
def home(tmp_path):
    return tmp_path.resolve() / 'projects'


# ── 1. a move never brings a link; it brings restrictions only ─────────────────────────────────────────────

def test_a_forged_move_in_record_takes_no_link(loc, home):
    state = {'format': 2, 'projects': {}}
    alpha, beta, secret, nosy = (project(state, home / n) for n in ('Alpha', 'Beta', 'BetaSecret', 'Nosy'))
    fam.link(state, alpha, beta)
    fam.link(state, secret, beta)
    saved(loc, state)
    moved_in(nosy, alpha)                      # written inside Nosy's own folder, naming Alpha's
    before = copy.deepcopy(read_json(loc.state_file)['families'])
    for _ in range(2):                         # every Install / update, for every project it set up
        family_actions.carry_restrictions(loc, [alpha, beta, secret, nosy])
    after = read_json(loc.state_file)
    assert after['families'] == before, 'no link moved, none made'
    assert reads(after, nosy) == [] and fam.decision(after, nosy, secret) == 'ask'
    assert reads(after, alpha) == ['Beta', 'BetaSecret'], 'the link stays where the person made it'
    assert not hasattr(fam, 'carry_links') and not hasattr(family_actions, 'carry_links')


def test_a_copy_of_a_project_never_takes_its_link(loc, home):
    state = {'format': 2, 'projects': {}}
    alpha, beta, fork = (project(state, home / n) for n in ('Alpha', 'Beta', 'AlphaFork'))
    moved_in(fork, alpha, kind='copy_here')    # "Use this copy here": the original stays live, the record stays for good
    saved(loc, state)
    assert [row['notes'] for row in family_actions.carry_restrictions(loc, [alpha, beta, fork])] == [[]]
    state = read_json(loc.state_file)
    fam.link(state, alpha, beta)               # weeks later the person links the original under Beta
    saved(loc, state)
    assert family_actions.carry_restrictions(loc, [alpha, beta, fork]) == [], 'the next Install / update: nothing'
    after = read_json(loc.state_file)
    assert reads(after, alpha) == ['Beta'] and reads(after, fork) == []
    assert after['families']['links'] == {fam._key(alpha): fam._key(beta)}


def test_private_survives_a_move_and_the_link_stays_behind_with_a_line_saying_so(loc, home):
    state = {'format': 2, 'projects': {}}
    lantern, harbour = project(state, home / 'Lantern'), project(state, home / 'Harbour')
    fam.link(state, lantern, harbour)
    state['projects'][lantern]['private'] = True                      # made private after linking: the link is kept
    state['search_access'] = {'cursor': [harbour]}
    new = project(state, home / 'Elsewhere' / 'Lantern', 'Lantern')    # set up at its new folder by this run
    state['search_access']['cursor'].append(new)
    moved_in(new, lantern)
    saved(loc, state)
    rows = family_actions.carry_restrictions(loc, [new, harbour])
    assert rows == [{'project': new, 'from': lantern, 'private': True, 'separate': False, 'links': True,
                     'notes': ['Lantern is private here too, as it was at its old folder.',
                               LINKS_STAY.format(name='Lantern')]}]
    after = read_json(loc.state_file)
    assert project_access.is_private(after['projects'][new]) and after['search_access'] == {'cursor': [harbour]}
    assert fam.decision(after, harbour, new) == 'private' and reads(after, harbour) == [] and reads(after, new) == []
    assert after['families']['links'] == {fam._key(lantern): fam._key(harbour)}, 'the link stays with the old folder'
    assert fam.hand_link(after, new) is None
    for line in rows[0]['notes']:
        assert '—' not in line
    # once: what the person chooses later at the new place stands
    project_access.set_private(loc, new, False)
    assert family_actions.carry_restrictions(loc, [new, harbour]) == []
    assert not project_access.is_private(read_json(loc.state_file)['projects'][new])
    # and the note reaches that project's line of the run's results
    results = [{'project': harbour, 'name': 'Harbour', 'state': 'installed'},
               {'project': new, 'name': 'Lantern', 'state': 'installed'}]
    assert family_actions.note_results(results, rows) is True
    assert 'family_note' not in results[0]
    assert results[1]['family_note'] == ('Lantern is private here too, as it was at its old folder. '
                                         + LINKS_STAY.format(name='Lantern'))
    assert family_actions.note_results(results[:1], rows) is False and family_actions.note_results([], []) is False


def test_separate_survives_a_move(loc, home):
    state = {'format': 2, 'projects': {}}
    parent = project(state, home / 'Harbour')
    child = project(state, home / 'Harbour' / 'Inner')
    fam.set_separate(state, child, True)                              # the person keeps this child separate
    new = project(state, home / 'Harbour' / 'Shelf' / 'Inner', 'Inner')   # moved, still inside Harbour's folder
    moved_in(new, child)
    saved(loc, state)
    assert reads(state, new) == ['Harbour'], 'as set up, before the carry: it would share'
    rows = family_actions.carry_restrictions(loc, [new])
    assert rows == [{'project': new, 'from': child, 'private': False, 'separate': True, 'links': False,
                     'notes': ['Inner is kept separate from its family here too, as it was at its old folder.']}]
    after = read_json(loc.state_file)
    assert reads(after, new) == [] and fam.overview(after, scanned=[])['projects'][new]['sharing'] == 'separate'
    assert after['projects'][new][family_actions.CARRIED] == fam._key(child)
    # once: shared again by the person, it stays shared at the next run
    family_actions.set_separate(loc, new, False)
    assert family_actions.carry_restrictions(loc, [new]) == []
    assert reads(read_json(loc.state_file), new) == ['Harbour']


def test_a_separate_switch_comes_along_quietly_when_the_new_place_has_no_family(loc, home):
    state = {'format': 2, 'projects': {}}
    project(state, home / 'Harbour')
    child = project(state, home / 'Harbour' / 'Inner')
    fam.set_separate(state, child, True)
    new = project(state, home / 'Inner')                              # moved out of its parent's folder
    moved_in(new, child)
    saved(loc, state)
    rows = family_actions.carry_restrictions(loc, [new])
    assert (rows[0]['separate'], rows[0]['notes']) == (True, []), 'kept, with nothing to say while it has no family'
    assert fam.tree(read_json(loc.state_file))[new]['separate'] is True


def test_nothing_is_carried_without_a_finished_record_or_from_a_folder_setup_does_not_list(loc, home):
    state = {'format': 2, 'projects': {}}
    old = project(state, home / 'Old', private=True)
    new, other = project(state, home / 'New'), project(state, home / 'Other')
    saved(loc, state)
    assert family_actions.carry_restrictions(loc, [new, other, str(home / 'Nowhere')]) == [], 'no record at all'
    record = Path(new) / 'project_memory' / 'runtime' / 'move-in.json'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'state': 'copying', 'origin': {'from_root': old}}))
    assert family_actions.carry_restrictions(loc, [new]) == [], 'an unfinished move'
    moved_in(other, home / 'Unlisted')
    moved_in(new, new)
    assert family_actions.carry_restrictions(loc, [new, other]) == [], 'itself, or a folder not in Setup\'s list'
    assert not project_access.is_private(read_json(loc.state_file)['projects'][new])


def test_a_restriction_that_could_not_be_set_is_said_and_tried_again(loc, home, monkeypatch):
    state = {'format': 2, 'projects': {}}
    old = project(state, home / 'Old', 'Ledger', private=True)
    project(state, home / 'Holder')
    new = project(state, home / 'Holder' / 'New', 'Ledger')
    fam.set_separate(state, old, True)
    moved_in(new, old)
    saved(loc, state)
    real = project_access.set_private

    def busy(*args, **kwargs):
        raise SetupError('SETUP_BUSY', 'Another Project Memory setup is running.', 'Try again.')
    monkeypatch.setattr(project_access, 'set_private', busy)
    rows = family_actions.carry_restrictions(loc, [new])
    assert rows[0]['notes'] == ['Ledger was private and kept separate from its family at its old folder, but Setup '
                                'could not set that here: Another Project Memory setup is running. Run Install / '
                                'update again, or set it yourself (Private projects… and Families… in Setup).']
    after = read_json(loc.state_file)
    assert family_actions.CARRIED not in after['projects'][new], 'not remembered as done'
    monkeypatch.setattr(project_access, 'set_private', real)
    rows = family_actions.carry_restrictions(loc, [new])
    assert (rows[0]['private'], rows[0]['separate']) == (True, True)
    after = read_json(loc.state_file)
    assert project_access.is_private(after['projects'][new]) and fam.tree(after)[new]['separate']


# ── 2. unlink removes every link between the two; a pair is never stored twice ─────────────────────────────

def test_linking_the_other_way_round_removes_the_link_on_hold_so_one_unlink_ends_it(home):
    state = {'format': 2, 'projects': {}}
    dee, eff = project(state, home / 'A' / 'D', 'Dee'), project(state, home / 'E' / 'F', 'Eff')
    fam.link(state, dee, eff)                                         # Dee under Eff
    project(state, home / 'A', 'Aye')                                 # the folder around Dee is set up: on hold
    assert fam.tree(state)[dee]['link_state'] == 'hand_on_hold'
    out = fam.link(state, eff, dee)                                   # then Eff under Dee
    assert out == {'changed': True, 'separate_cleared': False,
                   'removed': [{'child': dee, 'parent': eff, 'state': 'hand_on_hold'}]}
    assert state['families']['links'] == {fam._key(eff): fam._key(dee)}, 'one link for the pair'
    assert reads(state, eff) == ['Dee', 'Aye']
    assert fam.unlink(state, dee, eff) == [{'child': eff, 'parent': dee, 'state': 'hand'}]
    assert reads(state, eff) == [] and 'families' not in state


def test_unlink_removes_both_directions_from_either_page(home):
    """A state file from before this rule (or written by hand) may hold a pair twice: one counts, one is on hold."""
    for page, other in (('Able', 'Baker'), ('Baker', 'Able')):
        state = {'format': 2, 'projects': {}}
        able, baker = project(state, home / 'Able'), project(state, home / 'Baker')
        state['families'] = {'links': {fam._key(able): fam._key(baker), fam._key(baker): fam._key(able)}}
        assert [(r['child_name'], r['state'], r['hold']) for r in fam.hand_links(state)] == [
            ('Baker', 'hand_on_hold', 'below'), ('Able', 'hand', None)]
        removed = fam.unlink(state, str(home / page), str(home / other))
        assert removed == [{'child': able, 'parent': baker, 'state': 'hand'},
                           {'child': baker, 'parent': able, 'state': 'hand_on_hold'}], 'the one that counted first'
        assert 'families' not in state and reads(state, able) == [] and reads(state, baker) == []


def test_a_link_on_hold_counts_again_and_the_unlink_says_when_the_two_still_share(loc, home):
    """Wren under Harbour is on hold while Wren sits inside Atlas's folder. Meanwhile Harbour is linked under Nook,
    a project inside Wren's folder. When Atlas leaves Setup's list two links want to count and only one can (the
    first by folder name, whatever the file's order): the other is on hold, in sight, with its reason. Unlinking the
    one that counts lets the other count, and the answer says the two still share."""
    state = {'format': 2, 'projects': {}}
    wren, harbour = project(state, home / 'Atlas' / 'Wren'), project(state, home / 'Harbour')
    fam.link(state, wren, harbour)
    atlas = project(state, home / 'Atlas')
    nook = project(state, home / 'Atlas' / 'Wren' / 'Nook')
    fam.link(state, harbour, nook)
    assert reads(state, harbour) == ['Nook', 'Wren', 'Atlas']
    state['projects'].pop(atlas)
    fam.drop_links(state, [atlas])                                    # Atlas removed from Setup's list
    rows = {r['child_name']: (r['parent_name'], r['state'], r['hold']) for r in fam.hand_links(state)}
    assert rows == {'Wren': ('Harbour', 'hand', None), 'Harbour': ('Nook', 'hand_on_hold', 'below')}
    assert rows == {r['child_name']: (r['parent_name'], r['state'], r['hold'])
                    for r in fam.hand_links(dict(state, families={'links': dict(reversed(state['families']['links'].items()))}))}
    saved(loc, state)
    out = family_actions.unlink(loc, wren, harbour)
    assert out['removed'] == [{'child': wren, 'parent': harbour, 'state': 'hand'}]
    assert out['still_family'] is True, 'Harbour under Nook counts again, and Nook is inside Wren'
    after = read_json(loc.state_file)
    assert fam.tree(after)[harbour]['link_state'] == 'hand' and reads(after, harbour) == ['Nook', 'Wren']
    assert family_actions.unlink(loc, harbour, nook)['still_family'] is False
    assert reads(read_json(loc.state_file), harbour) == []


# ── 3. states and operations at random: what must always hold ──────────────────────────────────────────────

def pool(home):
    return [str(home / part) for part in ('a', 'a/b', 'a/b/c', 'a/d', 'e', 'e/f', 'g', 'h', 'h/i', 'j', 'ab')]


def entry(name):
    return {'hosts': ['codex'], 'name': Path(name).name.upper()}


def loops(nodes):
    for start in nodes:
        seen, step = set(), start
        while step is not None:
            if step in seen:
                return True
            seen.add(step)
            step = nodes[step]['parent']
    return False


def check(state, why):
    """What holds for any state: no loop, folders win, reading goes both ways, a private project is in no family,
    link() does exactly what link_choices() offers, and one Unlink leaves no link between the two (they still share
    only when a link that was on hold counts again, which the tree then shows)."""
    nodes = fam.tree(state)
    names = sorted(nodes)
    folder = fam._folder_parents(fam._registered(state))
    assert not loops(nodes), why
    for name in names:
        if folder[fam._key(name)] is not None:
            assert fam._key(nodes[name]['parent']) == folder[fam._key(name)], ('folders win', why)
        for row in fam.family(state, name):
            assert not nodes[name]['private'] and not nodes[row['project']]['private'], ('private shares', why)
            assert name in {r['project'] for r in fam.family(state, row['project'])}, ('one-way', why)
    for child, parent in itertools.permutations(names, 2):
        trial = copy.deepcopy(state)
        try:
            ok = fam.link(trial, child, parent)['changed'] is True
        except ValueError:
            ok = False
            assert trial == state, ('a refusal changed something', why)
        already = nodes[child]['linked_by_hand'] and nodes[child]['parent'] == parent
        offered = parent in fam.link_choices(state, child)['parents']
        assert offered == (child in fam.link_choices(state, parent)['children']), ('the two lists differ', why)
        assert ok == offered and not (already and offered), ('link and its choices differ', child, parent, why)
        if ok:
            after = fam.tree(trial)
            assert not loops(after) and after[child]['parent'] == parent and after[child]['linked_by_hand'], why
            assert not after[child]['separate'], ('linked and still separate', why)
    for name in names:
        if not nodes[name]['linked_by_hand']:
            continue
        parent, trial = nodes[name]['parent'], copy.deepcopy(state)
        removed = fam.unlink(trial, parent, name)
        assert removed and removed[0]['state'] == 'hand', why
        after = fam.tree(trial)
        assert not any({fam._key(c), fam._key(p)} == {fam._key(name), fam._key(parent)}
                       for c, p in fam.settings(trial)['links'].items()), ('a link between the two is left', why)
        if any(row['project'] == parent for row in fam.family(trial, name)):
            woke = [n for n in after if after[n]['linked_by_hand'] and nodes[n]['link_state'] == 'hand_on_hold']
            assert woke, ('still family after Unlink, and no link on hold took over', name, parent, why)
    return nodes


def test_any_state_a_file_can_hold_keeps_the_rules(home):
    rng, names_pool = random.Random(780), pool(home)
    for _ in range(400):
        names = rng.sample(names_pool, rng.randint(3, 7))
        state = {'format': 2, 'projects': {name: entry(name) for name in names}}
        for name in names:
            if rng.random() < .12:
                state['projects'][name]['private'] = True
        part = {}
        if rng.random() < .4:
            part['separate'] = rng.sample(names, rng.randint(1, 2))
        if rng.random() < .8:
            part['links'] = {rng.choice(names): rng.choice(names) for _ in range(rng.randint(1, 4))}
        if part:
            state['families'] = part
        nodes = check(state, state.get('families'))
        shown = {fam._key(name) for name, node in nodes.items() if node['hand_parent'] is not None}
        for child, parent in fam.settings(state)['links'].items():
            if child != parent:
                assert fam._key(child) in shown, ('a stored link between two projects is shown nowhere', state['families'])


def test_states_reached_through_the_features_own_steps_keep_the_rules(home):
    """Link, unlink, set up a project, remove one (its links go), private, separate, in any order."""
    rng, names_pool = random.Random(7801), pool(home)
    for _ in range(300):
        state = {'format': 2, 'projects': {name: entry(name) for name in rng.sample(names_pool, rng.randint(3, 6))}}
        log = []
        for _ in range(rng.randint(3, 14)):
            here = sorted(state['projects'])
            step = rng.choice(['link', 'link', 'link', 'unlink', 'add', 'remove', 'private', 'separate'])
            if step == 'link':
                child, parent = rng.sample(here, 2)
                try:
                    fam.link(state, child, parent); log.append(('link', child, parent))
                except ValueError:
                    pass
            elif step == 'unlink':
                one, other = rng.sample(here, 2)
                if fam.unlink(state, one, other):
                    log.append(('unlink', one, other))
            elif step == 'add':
                spare = [name for name in names_pool if name not in state['projects']]
                if spare:
                    new = rng.choice(spare)
                    state['projects'][new] = entry(new); log.append(('set up', new))
            elif step == 'remove' and len(here) > 2:
                gone = rng.choice(here)
                state['projects'].pop(gone); fam.drop_links(state, [gone]); log.append(('removed', gone))
            elif step == 'private':
                name = rng.choice(here)
                if state['projects'][name].pop('private', None) is None:
                    state['projects'][name]['private'] = True
                log.append(('private toggled', name))
            elif step == 'separate':
                name = rng.choice(here)
                fam.set_separate(state, name, rng.random() < .6); log.append(('separate', name))
        nodes = check(state, log)
        stored = fam.settings(state)['links']
        pairs = [frozenset((child, parent)) for child, parent in stored.items()]
        assert len(pairs) == len(set(pairs)), ('a pair is stored twice', log, stored)
        for child in stored:
            name = next(n for n in nodes if fam._key(n) == child)
            assert nodes[name]['hand_parent'] is not None, ('a stored link is shown nowhere', log, stored)


# ── 4. the control panel: tokens, projects it does not list, links on hold, what the question can name ──────

@pytest.fixture(scope='module')
def engine_tree(request):
    configured = os.environ.get('PM_PANEL_TEST_ENGINE')
    return Path(configured) if configured else Path(request.getfixturevalue('package'))


class Served:
    """A panel server on a made-up Setup state, with the state file within reach."""

    def __init__(self, tmp_path, engine_tree, state):
        self.data = tmp_path / 'data'
        self.data.mkdir(mode=0o700)
        self.write(state)
        self.server = panel.Panel(self.data, panel.Engine(engine_tree), ROOT / 'panel', idle_seconds=3600)
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
        self.browser = Browser(self.server).open()

    def write(self, state):
        path = self.data / 'installation.json'
        path.write_text(json.dumps(state))
        if os.name != 'nt':
            os.chmod(path, 0o600)
        if hasattr(self, 'server'):
            with self.server.workspace.lock:
                self.server.workspace.cache.clear()

    def state(self):
        return json.loads((self.data / 'installation.json').read_text())

    def families(self):
        status, out = self.browser.json('GET', '/api/workspace')
        assert status == 200, out
        return {p['name']: p['family'] for p in out['projects']}

    def post(self, **body):
        return self.browser.json('POST', '/api/family', body)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def serve(tmp_path, engine_tree):
    made = []

    def start(state):
        made.append(Served(tmp_path, engine_tree, state))
        return made[-1]
    yield start
    for served in made:
        served.close()


def test_a_link_to_a_project_the_panel_does_not_list_is_shown_and_undone_by_its_token(serve, home):
    state = {'format': 2, 'projects': {}}
    lantern, harbour, mosaic = (project(state, home / n) for n in ('Lantern', 'Harbour', 'Mosaic'))
    served = serve(state)
    ids = {name: panel.project_id(folder) for name, folder in (('Lantern', lantern), ('Harbour', harbour), ('Mosaic', mosaic))}
    assert served.post(project=ids['Lantern'], action='link', other=ids['Harbour'], **{'as': 'parent'})[0] == 200
    state = served.state()
    state['projects'][lantern]['hosts'] = ['openclaw']        # Lantern keeps only an app the panel does not list
    served.write(state)
    fams = served.families()
    assert sorted(fams) == ['Harbour', 'Mosaic'], 'Lantern has no page of its own any more'
    token = fam.link_token(lantern, harbour)
    assert fams['Harbour']['child_edges'] == [{'id': None, 'name': 'Lantern', 'linked_by_hand': True, 'link_token': token}]
    assert [(r['name'], r['relation']) for r in fams['Harbour']['family']] == [('Lantern', 'child')], 'it still shares'
    # the old way has no project to name: the dead end this closes
    assert served.post(project=ids['Harbour'], action='unlink', other=ids['Lantern'])[0] == 404
    # a token undoes only a link this project is part of
    status, out = served.post(project=ids['Mosaic'], action='unlink', link=token)
    assert status == 409 and out['code'] == 'FAMILY_CHOICE_REFUSED' and 'two other projects' in out['message']
    assert fam.hand_link(served.state(), lantern) == harbour
    status, out = served.post(project=ids['Harbour'], action='unlink', link=token)
    assert status == 200 and out['result'] == {
        'changed': True, 'still_family': False,
        'removed': [{'child': {'id': None, 'name': 'Lantern'}, 'parent': {'id': ids['Harbour'], 'name': 'Harbour'},
                     'state': 'hand'}]}
    assert out['other_family'] is None and out['family']['child_edges'] == [] and out['family']['family'] == []
    assert 'families' not in served.state() and reads(served.state(), harbour) == []
    status, out = served.post(project=ids['Harbour'], action='unlink', link=token)
    assert status == 200 and out['result'] == {'changed': False, 'removed': [], 'still_family': False}
    assert json.dumps(lantern)[1:-1] not in json.dumps(out)


def test_an_unlisted_parent_and_a_link_on_hold_show_on_the_card_with_their_tokens(serve, home):
    state = {'format': 2, 'projects': {}}
    wren, harbour = project(state, home / 'Atlas' / 'Wren'), project(state, home / 'Harbour', hosts=[])
    mosaic = project(state, home / 'Mosaic')
    fam.link(state, wren, harbour)             # under a project in Setup's list that the panel does not list
    fam.link(state, mosaic, wren)
    served = serve(state)
    ids = {'Wren': panel.project_id(wren), 'Mosaic': panel.project_id(mosaic)}
    card = served.families()['Wren']
    token = fam.link_token(wren, harbour)
    assert card['parent_edge'] == {'id': None, 'name': 'Harbour', 'linked_by_hand': True, 'link_token': token}
    assert card['hand_parent'] == {'id': None, 'name': 'Harbour', 'link_token': token} and card['link_hold'] is None
    # the folder around Wren is set up: its link is on hold, and both ends say so
    state = served.state()
    atlas = project(state, home / 'Atlas')
    served.write(state)
    fams = served.families()
    card = fams['Wren']
    assert (card['link_state'], card['linked_by_hand'], card['parent']) == ('hand_on_hold', False, panel.project_id(atlas))
    assert card['link_hold'] == {'why': 'inside', 'holder': 'Atlas'}
    assert card['hand_parent'] == {'id': None, 'name': 'Harbour', 'link_token': token}
    assert card['parent_edge'] == {'id': panel.project_id(atlas), 'name': 'Atlas', 'linked_by_hand': False}
    assert card['parent_choices'] == [] and card['held_child_edges'] == []
    assert [e['name'] for e in card['child_edges']] == ['Mosaic']
    # seen from the parent a link names, when the panel lists it
    state = served.state()
    state['projects'][harbour]['hosts'] = ['codex']
    served.write(state)
    assert served.families()['Harbour']['held_child_edges'] == [
        {'id': ids['Wren'], 'name': 'Wren', 'link_token': token, 'why': 'inside', 'holder': 'Atlas'}]
    assert served.families()['Harbour']['child_edges'] == []
    status, out = served.post(project=panel.project_id(harbour), action='unlink', link=token)
    assert status == 200 and out['result']['removed'][0]['state'] == 'hand_on_hold' and out['result']['still_family'] is False
    assert out['family']['held_child_edges'] == [] and out['other_family']['link_state'] == 'folder'
    assert served.state()['families']['links'] == {fam._key(mosaic): fam._key(wren)}


def test_linking_clears_a_separate_switch_left_on_the_child_and_says_so(serve, home):
    state = {'format': 2, 'projects': {}}
    pier, quay = project(state, home / 'Pier'), project(state, home / 'Quay')
    state['families'] = {'separate': [quay]}   # left from the time a project's folder held Quay
    assert fam.overview(state, scanned=[])['projects'][quay]['sharing'] == 'none'
    trial = copy.deepcopy(state)
    assert fam.link(trial, quay, pier) == {'changed': True, 'separate_cleared': True, 'removed': []}
    assert reads(trial, quay) == ['Pier'] and reads(trial, pier) == ['Quay'] and 'separate' not in trial['families']
    assert fam.overview(trial, scanned=[])['projects'][quay]['sharing'] == 'family'
    served = serve(state)
    ids = {'Pier': panel.project_id(pier), 'Quay': panel.project_id(quay)}
    status, out = served.post(project=ids['Pier'], action='link', other=ids['Quay'], **{'as': 'child'})
    assert status == 200 and out['result'] == {'changed': True, 'child': ids['Quay'], 'parent': ids['Pier'],
                                                'separate_cleared': True, 'removed': []}
    assert out['other_family']['sharing'] == 'family' and [r['name'] for r in out['family']['family']] == ['Quay']
    # the switch still works afterwards, and linking again does not undo the person's later choice
    assert served.post(project=ids['Quay'], action='separate')[0] == 200
    status, out = served.post(project=ids['Quay'], action='link', other=ids['Pier'], **{'as': 'parent'})
    assert status == 200 and out['result']['changed'] is False and out['result']['separate_cleared'] is False
    assert out['family']['sharing'] == 'separate'


def test_the_question_can_name_everyone_who_will_read_whom(serve, home):
    """A link joins two whole families. The page builds its question from the family rows of the two projects, so
    those rows must be exactly who reads whom afterwards: everyone each side already shares with, never a private
    project or a branch kept separate."""
    state = {'format': 2, 'projects': {}}
    g = project(state, home / 'Gamma')
    beta, delta = project(state, home / 'Gamma' / 'Beta'), project(state, home / 'Gamma' / 'Delta')
    beta_one = project(state, home / 'Gamma' / 'Beta' / 'Beta One')
    alpha, alpha_one = project(state, home / 'Alpha'), project(state, home / 'Alpha' / 'Alpha One')
    project(state, home / 'Gamma' / 'Hidden', private=True)
    apart = project(state, home / 'Alpha' / 'Apart')
    fam.set_separate(state, apart, True)
    project(state, home / 'Zed')
    served = serve(state)
    ids = {name: panel.project_id(folder) for name, folder in (('Alpha', alpha), ('Beta', beta))}
    fams = served.families()
    side = lambda name: [name] + [row['name'] for row in fams[name]['family']]  # noqa: E731
    assert side('Alpha') == ['Alpha', 'Alpha One']
    assert side('Beta') == ['Beta', 'Beta One', 'Gamma', 'Delta']
    assert [c['name'] for c in fams['Alpha']['parent_choices'] if c['name'] == 'Beta'] == ['Beta'], 'only id and name'
    assert all(set(c) == {'id', 'name'} for c in fams['Alpha']['parent_choices'])
    asked = set(side('Alpha')) | set(side('Beta'))
    assert served.post(project=ids['Alpha'], action='link', other=ids['Beta'], **{'as': 'parent'})[0] == 200
    after = served.families()
    for name in sorted(asked):
        assert {name} | {row['name'] for row in after[name]['family']} == asked, name
    for name in ('Hidden', 'Apart', 'Zed'):
        assert after[name]['family'] == [], 'private, kept separate, and a project outside: all stay out'
    assert len(asked) == 6


# ── 5. Setup: the run that sets up a moved project, and removing a project from Setup's list ───────────────

def test_install_carries_the_restrictions_and_says_the_link_stayed_on_the_results_page(loc, home, monkeypatch):
    """The whole of Setup's Install / update with stand-ins for its slow parts (the engine install, each project's
    update): what it calls after the projects step really runs, and its line reaches the results page."""
    from PySide6.QtWidgets import QApplication
    from pmsetup import ENGINE_VERSION, gui
    from pmsetup.projects import inspect_project
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    state = {'format': 2, 'integrations': {'codex': {'status': 'installed'}}, 'projects': {}}
    old, harbour = project(state, home / 'Lantern'), project(state, home / 'Harbour')
    fam.link(state, old, harbour)
    state['projects'][old]['private'] = True
    new = home / 'Elsewhere' / 'Lantern'
    new.mkdir(parents=True)
    moved_in(new, old)
    saved(loc, state)

    class Batch(gui.ProjectSetup):
        def prepare(self, projects, hosts):
            pass

        def apply(self, projects, hosts, **more):
            now = read_json(self.loc.state_file)              # what each project's own update records
            for chosen in projects:
                now['projects'][chosen.path] = {'hosts': list(hosts), 'blocks': {}}
            write_json(self.loc.state_file, now)
            results = list(more.get('done') or ()) + [
                {'project': chosen.path, 'name': 'Lantern', 'state': 'installed', 'changed': True,
                 'version': ENGINE_VERSION, 'hosts': {host: {'state': 'installed'} for host in hosts},
                 'checked_at': round(time.time(), 3)} for chosen in projects]
            self._save(results)
            return results
    monkeypatch.setattr(gui, 'ProjectSetup', Batch)
    monkeypatch.setattr(gui.Engine, 'install', lambda self, selected, *, semantic=True: self.state)
    win = gui.SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    win.project_job.wait(5000); app.processEvents()
    try:
        win.selected = ['codex']; win.selected_projects = [inspect_project(new)]; win.semantic.setChecked(False)
        win.start_install(); win.job.wait(20000)
        for _ in range(5):
            app.processEvents()
        assert win.pages.currentIndex() == gui.PAGE_FINISH, win.progress_detail.text()
        after = read_json(loc.state_file)
        assert project_access.is_private(after['projects'][str(new)]), 'private at the new folder too'
        assert after['families']['links'] == {fam._key(old): fam._key(harbour)}, 'the link did not move'
        note = 'Lantern is private here too, as it was at its old folder. ' + LINKS_STAY.format(name='Lantern')
        assert [r.get('family_note') for r in after['project_results']] == [note]
        row = win.result_table.topLevelItem(0)
        assert row.text(0) == 'Lantern' and row.text(2).endswith(note) and row.toolTip(2) == row.text(2)
        assert not win.result_table.isHidden(), 'the details are open, so the line is seen'
        assert win.results_button.text() == 'Hide details'
    finally:
        if win.project_job is not None:
            win.project_job.wait(5000)
        win.close(); app.processEvents()


def test_removing_an_app_drops_the_links_of_the_projects_that_leave_setups_list(loc, home):
    from pmsetup.engine import Engine
    state = {'format': 2, 'integrations': {}, 'files': {}, 'hooks': {}, 'projects': {}}
    harbour = project(state, home / 'Harbour', blocks={})                     # only Codex: it leaves the list
    lantern = project(state, home / 'Lantern', hosts=['claude-code', 'codex'], blocks={})
    mosaic = project(state, home / 'Mosaic', hosts=['claude-code'], blocks={})
    fam.link(state, lantern, harbour)
    fam.link(state, mosaic, lantern)
    saved(loc, state)
    Engine(loc).uninstall(['codex'])
    after = read_json(loc.state_file)
    assert sorted(after['projects']) == sorted([lantern, mosaic])
    assert after['families']['links'] == {fam._key(mosaic): fam._key(lantern)}, 'only the link of the project that left'
    assert fam.tree(after)[lantern]['link_state'] == 'none' and reads(after, lantern) == ['Mosaic']
