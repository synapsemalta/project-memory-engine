# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: the family search across a link made by hand (search-server/project_memory_family.py).

Lantern is linked under Harbour on the control panel (their folders are not inside each other). Lantern's chats read
Harbour as family and Harbour's read Lantern, read-only, nearest first, each row saying linked_by_hand; nothing is
saved across; Mosaic stays separate; unlinking ends it at the next call. Fake disposable projects only (the shared
transport runs on a native Mac or Windows host).
"""
import asyncio
import sys
import uuid

import pytest

from pmsetup import families as fam
from pmsetup.system import read_json, write_json

from fixture_paths import APPLICATION_ROOT
for folder in (APPLICATION_ROOT / 'cowork-server', APPLICATION_ROOT / 'search-server'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
import project_memory_family as family  # noqa: E402
from project_memory_search_roots import FamilyRegistry  # noqa: E402
import test_search_server_720 as search_cases  # noqa: E402

native = search_cases.native


@pytest.fixture
def linked(loc):
    harbour = search_cases.fake_project(loc, 'Harbour', host='codex')
    lantern = search_cases.fake_project(loc, 'Lantern', host='claude-code')
    mosaic = search_cases.fake_project(loc, 'Mosaic', host='codex')
    state = read_json(loc.state_file)
    state.pop('search_access', None)                  # the family search never relies on other apps' lists
    fam.link(state, lantern, harbour)
    write_json(loc.state_file, state)
    return {'harbour': harbour, 'lantern': lantern, 'mosaic': mosaic}


def ask(loc, reader, operation, **extra):
    request = {'format': 1, 'reader': str(reader), 'operation': operation, 'chat': 'claude-code:chat-780', **extra}
    return asyncio.run(family.run(request, registry_file=loc.state_file))


@native
def test_a_family_made_by_hand_is_listed_and_marked(loc, linked):
    out = ask(loc, linked['lantern'], 'family')
    assert out['ok'] and out['read_only']
    assert [(r['name'], r['relation'], r['linked_by_hand']) for r in out['family']] == [('Harbour', 'parent', True)]
    assert out['line'].startswith('Memory: Lantern, linked under Harbour.')
    assert out['other_projects'] == ['Mosaic']
    back = ask(loc, linked['harbour'], 'family')
    assert [(r['name'], r['relation'], r['linked_by_hand']) for r in back['family']] == [('Lantern', 'child', True)]


@native
def test_family_search_reads_across_the_link_read_only_both_ways(loc, linked):
    out = ask(loc, linked['lantern'], 'family_search', query='what did we decide')
    assert out['ok'], out
    assert [(r['from'], r['linked_by_hand'], r['result']['data']['engine']) for r in out['results']] == [
        ('Harbour (parent)', True, 'Harbour')]
    assert search_cases.ran(linked['harbour']) == ['discover', 'search_memory']
    assert search_cases.ran(linked['lantern']) == [] and search_cases.ran(linked['mosaic']) == []
    back = ask(loc, linked['harbour'], 'family_search', query='and back')
    assert [(r['from'], r['linked_by_hand']) for r in back['results']] == [('Lantern (child)', True)]
    assert search_cases.ran(linked['mosaic']) == [], 'a separate project is never read without the OK'


@native
def test_saving_never_crosses_the_link(loc, linked):
    router = family.FamilyDispatcher(loc.state_file, str(linked['lantern']))
    refused = asyncio.run(router.call(str(linked['harbour']), 'commit_memory',
                                      {'api_version': 2, 'request_id': str(uuid.uuid4())}))
    assert refused['ok'] is False and refused['error']['code'] == 'READ_ONLY'
    assert search_cases.ran(linked['harbour']) == []


def test_the_worker_checks_the_link_again_and_unlinking_ends_it(loc, linked):
    admitted = lambda reader: sorted(FamilyRegistry(loc.state_file, reader=str(reader)).read()[0]['projects'])  # noqa: E731
    assert admitted(linked['lantern']) == [str(linked['harbour'])]
    assert admitted(linked['harbour']) == [str(linked['lantern'])]
    assert admitted(linked['mosaic']) == []
    state = read_json(loc.state_file)
    assert fam.unlink(state, linked['harbour'], linked['lantern'])
    write_json(loc.state_file, state)
    assert admitted(linked['lantern']) == [] and admitted(linked['harbour']) == []


def test_the_worker_follows_a_link_put_back_the_other_way_round(loc, linked):
    """Linking the same two the other way round leaves one link, never two: Harbour under Lantern after an unlink."""
    state = read_json(loc.state_file)
    fam.unlink(state, linked['harbour'], linked['lantern'])
    assert fam.link(state, linked['harbour'], linked['lantern'])['changed'] is True
    write_json(loc.state_file, state)
    admitted = lambda reader: sorted(FamilyRegistry(loc.state_file, reader=str(reader)).read()[0]['projects'])  # noqa: E731
    assert admitted(linked['lantern']) == [str(linked['harbour'])] and admitted(linked['harbour']) == [str(linked['lantern'])]
    assert len(read_json(loc.state_file)['families']['links']) == 1 and admitted(linked['mosaic']) == []


def test_a_private_project_linked_by_hand_shares_nothing(loc, linked):
    state = read_json(loc.state_file)
    state['projects'][str(linked['harbour'])]['private'] = True
    write_json(loc.state_file, state)
    admitted = lambda reader: sorted(FamilyRegistry(loc.state_file, reader=str(reader)).read()[0]['projects'])  # noqa: E731
    assert admitted(linked['lantern']) == [] and admitted(linked['harbour']) == []
    assert fam.hand_link(read_json(loc.state_file), linked['lantern']) == str(linked['harbour']), 'the link is kept'
