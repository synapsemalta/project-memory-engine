# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0: the family search, read-only, for one project's chats.

Projects (inside Codex) reads Codex as family, in a worker of its own from Codex's own engine, never its own memory
and never a private project; a separate project (Greenery) is read only after the person allows it, once or always,
and asking first is recorded for Setup and the panel. Fake disposable projects only (the shared transport runs on a
native Mac or Windows host).
"""
import asyncio
import json
import sys

import pytest

from pmsetup import families as fam
from pmsetup import project_access as access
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
def tree(loc):
    codex = search_cases.fake_project(loc, 'Codex', host='codex')
    projects = search_cases.fake_project(loc, 'Codex/Packages/Projects', host='claude-code')
    secret = search_cases.fake_project(loc, 'Codex/Secret', host='codex')
    greenery = search_cases.fake_project(loc, 'Greenery', host='codex')
    state = read_json(loc.state_file)
    state.pop('search_access', None)                  # the family search never relies on other apps' lists
    state['projects'][str(secret)]['private'] = True
    write_json(loc.state_file, state)
    return {'codex': codex, 'projects': projects, 'secret': secret, 'greenery': greenery}


def ask(loc, reader, operation, **extra):
    request = {'format': 1, 'reader': str(reader), 'operation': operation, 'chat': 'claude-code:chat-730', **extra}
    return asyncio.run(family.run(request, registry_file=loc.state_file))


@native
def test_the_family_is_listed_with_who_may_be_asked(loc, tree):
    out = ask(loc, tree['projects'], 'family')
    assert out['ok'] and out['read_only']
    assert [(r['name'], r['relation']) for r in out['family']] == [('Codex', 'parent')]
    assert out['other_projects'] == ['Greenery']              # never the private one
    assert out['line'].startswith('Memory: Projects, inside Codex.')


@native
def test_family_search_reads_the_family_only_and_logs_who_read(loc, tree):
    out = ask(loc, tree['projects'], 'family_search', query='what did we decide')
    assert out['ok'], out
    assert [(r['from'], r['result']['data']['engine']) for r in out['results']] == [('Codex (parent)', 'Codex')]
    assert search_cases.ran(tree['codex']) == ['discover', 'search_memory']   # the transport looks the project up first
    for other in ('projects', 'secret', 'greenery'):
        assert search_cases.ran(tree[other]) == []
    log = json.loads(access.read_log_path(loc.data, tree['codex']).read_text())['reads']
    assert [(e['by'], e['from']) for e in log] == [('family', str(tree['projects']))]
    assert out['results'][0]['result']['data']['asked']['host_session_key'] == 'claude-code:chat-730'


@native
def test_a_separate_project_is_read_only_after_the_persons_ok(loc, tree):
    out = ask(loc, tree['projects'], 'project_search', project='Greenery', query='invoices')
    assert not out['ok'] and out['error']['code'] == 'ASK_FIRST' and 'Greenery' in out['error']['message']
    assert search_cases.ran(tree['greenery']) == []
    state = read_json(loc.state_file)
    assert [(a['from_name'], a['to_name']) for a in fam.open_asks(state, loc.data)] == [('Projects', 'Greenery')]
    fam.allow(state, tree['projects'], tree['greenery'], 'once')
    write_json(loc.state_file, state)
    out = ask(loc, tree['projects'], 'project_search', project=str(tree['greenery']), query='invoices')
    assert out['ok'] and out['how'] == 'once' and out['from'] == 'Greenery', out
    assert search_cases.ran(tree['greenery']) == ['discover', 'search_memory']
    assert fam.decision(read_json(loc.state_file), tree['projects'], tree['greenery']) == 'ask'   # used up
    out = ask(loc, tree['projects'], 'project_search', project='Greenery', query='again')
    assert out['error']['code'] == 'ASK_FIRST' and search_cases.ran(tree['greenery']) == ['discover', 'search_memory']


@native
def test_never_its_own_memory_never_a_private_one(loc, tree):
    assert ask(loc, tree['projects'], 'project_search', project='Projects', query='x')['error']['code'] == 'OWN_PROJECT'
    assert ask(loc, tree['projects'], 'project_search', project='Secret', query='x')['error']['code'] == 'ROOT_PRIVATE'
    assert ask(loc, tree['projects'], 'project_search', project='Nowhere', query='x')['error']['code'] == 'NOT_A_PROJECT'
    assert ask(loc, tree['secret'], 'family_search', query='x')['results'] == []    # a private project reads no family
    for other in tree.values():
        if other != tree['codex']:
            assert search_cases.ran(other) == []


def test_the_rules_are_checked_again_where_the_worker_runs(loc, tree):
    admitted = lambda reader: sorted(FamilyRegistry(loc.state_file, reader=str(reader)).read()[0]['projects'])  # noqa: E731
    assert admitted(tree['projects']) == [str(tree['codex'])]
    assert admitted(tree['greenery']) == []
    assert admitted(tree['codex']) == [str(tree['projects'])]           # both ways; the private child never
    state = read_json(loc.state_file)
    fam.set_separate(state, tree['projects'], True)
    write_json(loc.state_file, state)
    assert admitted(tree['codex']) == [] and admitted(tree['projects']) == []


def test_a_folder_that_is_not_set_up_reads_nothing(loc, tree):
    out = asyncio.run(family.run({'format': 1, 'reader': str(loc.home), 'operation': 'family'}, registry_file=loc.state_file))
    assert out['error']['code'] in ('READER_NOT_SET_UP', 'PATH_INVALID', 'ROOT_UNAVAILABLE')


def test_the_installed_helper_reads_setups_own_state_file_never_one_found_through_home(tmp_path, monkeypatch):
    """The connection starts the helper from Setup's own state file; the helper keeps to the data folder it is installed
    in (as hook.py does), so a HOME the launching app set elsewhere can neither hide Setup's list nor offer another."""
    data = tmp_path / 'Project Memory'
    helper = data / 'releases' / '7.3.0' / 'app' / 'search-server' / 'project_memory_family.py'
    monkeypatch.setenv('HOME', str(tmp_path / 'elsewhere'))
    assert family.own_registry(helper) == (data / 'installation.json').resolve()
    assert family.own_registry(tmp_path / 'source' / 'search-server' / 'project_memory_family.py') == family.default_registry()
