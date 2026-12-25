# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: the control panel's side of a project's own copy of its chats (panel.py).

The person decides once per project: /api/workspace says who was never asked, /api/chat-copy-answer saves the choice
with the mark that it was given, beside Setup's state and never in the project folder. A project's page gets numbers
only (how many, how far back, how big, which chats), and /api/chat-copy-forget removes one exchange, one chat or
everything after an explicit confirm. No text of a chat passes through the panel. Disposable folders and made-up
stores only.
"""
import json
import os
from pathlib import Path
import threading

import pytest

ROOT = Path(__file__).resolve().parents[1]
import panel  # noqa: E402
from test_panel_700 import Browser, engine_tree, seed  # noqa: E402,F401

CHAT = 'codex:11111111-2222-4333-8444-555555555555'
KEEP, ASKED = 'continuity.chat_copy_enabled', 'continuity.chat_copy_asked'


@pytest.fixture
def running(tmp_path, engine_tree):  # noqa: F811
    engine = panel.Engine(engine_tree)
    data = tmp_path / 'data'
    data.mkdir(mode=0o700)
    tide = seed(engine, tmp_path / 'home' / 'Tide Notes')
    lantern = seed(engine, tmp_path / 'home' / 'Lantern')
    older = seed(engine, tmp_path / 'home' / 'Old Project')
    (older / 'project_memory' / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': '6.7.5'}))
    state = {'format': 2, 'projects': {str(tide): {'hosts': ['codex'], 'name': 'Tide Notes'},
                                       str(lantern): {'hosts': ['codex'], 'name': 'Lantern'},
                                       str(older): {'hosts': ['claude-code'], 'name': 'Old Project'}}}
    (data / 'installation.json').write_text(json.dumps(state))
    if os.name != 'nt':
        os.chmod(data / 'installation.json', 0o600)
    server = panel.Panel(data, engine, ROOT / 'panel', idle_seconds=3600)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    yield server, engine, {'Tide Notes': tide, 'Lantern': lantern, 'Old Project': older}
    server.shutdown()
    server.server_close()


def projects(b):
    status, out = b.json('GET', '/api/workspace')
    assert status == 200, out
    return {p['name']: p for p in out['projects']}


def keep_some(engine, folder):
    """Two exchanges in one chat and one in another, written by the engine's own module."""
    memory = folder / 'project_memory'
    project = engine.move.read_meta(memory / 'memory.sqlite', 'durable')['pm_project_id']
    for number, (key, who, text) in enumerate((
            (CHAT, 'person', 'Please reconcile the harbour ledger before Friday'),
            (CHAT, 'ai', 'Done: the harbour ledger totals agree with the manifest'),
            ('claude-code:99999999-2222-4333-8444-555555555555', 'person', 'Paint the lighthouse door teal'))):
        out = engine.chat.add(memory, project_id=project, chat_key=key, who=who, text=text, redact=engine.L.redact_text,
                              at_ms=1790000000000 + number * 60000)
        assert out['state'] == 'kept', out


def test_the_engine_brings_the_chat_copy_and_older_engines_do_without(running):
    server, engine, _ = running
    assert engine.chat is not None and engine.move is not None
    b = Browser(server).open()
    listed = projects(b)
    assert listed['Tide Notes']['chat_copy'] == {'keeps': False, 'asked': False}
    assert listed['Lantern']['chat_copy'] == {'keeps': False, 'asked': False}
    assert listed['Old Project']['chat_copy'] is None, 'a project that cannot be changed here is not asked about'
    server.engine.chat = None
    try:
        assert projects(b)['Tide Notes']['chat_copy'] is None
        status, out = b.json('POST', '/api/chat-copy-answer', {'choices': {listed['Tide Notes']['id']: True}})
        assert status == 400
    finally:
        server.engine.chat = engine.chat


def test_the_choice_is_saved_once_per_project_beside_setups_state(running):
    server, engine, folders = running
    b = Browser(server).open()
    ids = {name: p['id'] for name, p in projects(b).items()}
    status, out = b.json('POST', '/api/chat-copy-answer', {'choices': {ids['Tide Notes']: True, ids['Lantern']: False,
                                                                       ids['Old Project']: True}})
    assert status == 200 and out['ok'], out
    assert sorted(out['saved']) == sorted([ids['Tide Notes'], ids['Lantern']]) and out['skipped'] == [ids['Old Project']]
    saved = json.loads((server.data / 'settings.json').read_text())['projects']
    assert saved[os.path.realpath(folders['Tide Notes'])]['values'] == {KEEP: True, ASKED: True, 'embeddings.mode': 'off'}
    assert saved[os.path.realpath(folders['Lantern'])]['values'] == {ASKED: True, 'embeddings.mode': 'off'}
    assert os.path.realpath(folders['Old Project']) not in saved
    listed = projects(b)
    assert listed['Tide Notes']['chat_copy'] == {'keeps': True, 'asked': True}
    assert listed['Lantern']['chat_copy'] == {'keeps': False, 'asked': True}
    # nothing was written into a project folder, and no copy exists before a chat said something
    for folder in folders.values():
        assert not (folder / 'project_memory' / 'runtime' / 'chat-copy.sqlite').exists()
    # changing the mind later: the same call, one project
    status, out = b.json('POST', '/api/chat-copy-answer', {'choices': {ids['Tide Notes']: False}})
    assert status == 200 and out['saved'] == [ids['Tide Notes']]
    assert projects(b)['Tide Notes']['chat_copy'] == {'keeps': False, 'asked': True}
    # the engine takes it from the person's entry only: a chat cannot switch it on by editing config.yaml,
    # neither for a project the person answered no for, nor for one that was never asked
    for name in ('Lantern', 'Old Project'):
        memory = folders[name] / 'project_memory'
        config = memory / 'config.yaml'
        config.write_text(config.read_text() + 'continuity:\n  chat_copy_enabled: true\n  chat_copy_asked: true\n')
        raw = engine.L.read_config_file_block(str(memory), 'continuity')
        assert raw.get('chat_copy_enabled') == 'true'
        seen_by_engine = engine.settings.overlay(str(memory), 'continuity', raw, path=server.data / 'settings.json')
        assert 'chat_copy_enabled' not in seen_by_engine, name          # config.yaml's "true" never arrives
        # the mark comes from the person's own entry where they answered, and from nowhere else
        assert seen_by_engine.get('chat_copy_asked') == ('true' if name == 'Lantern' else None), name
    status, out = b.json('GET', '/api/settings?project=' + ids['Lantern'])
    assert out['settings']['settings'][KEEP]['value'] is False


@pytest.mark.parametrize('body', [{}, {'choices': {}}, {'choices': []}, {'choices': {'x': 'yes'}}, {'choices': {'x': 1}}])
def test_a_malformed_choice_is_refused(running, body):
    server, _, _ = running
    b = Browser(server).open()
    assert b.json('POST', '/api/chat-copy-answer', body)[0] == 400


def test_an_unknown_project_in_a_choice_changes_nothing(running):
    server, _, _ = running
    b = Browser(server).open()
    ids = {name: p['id'] for name, p in projects(b).items()}
    status, out = b.json('POST', '/api/chat-copy-answer', {'choices': {'0' * 24: True}})
    assert status == 404
    assert projects(b)['Tide Notes']['chat_copy'] == {'keeps': False, 'asked': False} and ids


def test_the_projects_page_gets_numbers_and_never_text(running):
    server, engine, folders = running
    b = Browser(server).open()
    ids = {name: p['id'] for name, p in projects(b).items()}
    status, out = b.json('GET', '/api/project?project=' + ids['Tide Notes'])
    assert status == 200
    assert out['chat_copy'] == {'keeps': False, 'asked': False, 'present': False, 'chats': 0, 'exchanges': 0, 'since': None,
                                'until': None, 'bytes': 0, 'cap_bytes': 500 * 1024 * 1024, 'near_cap': False, 'chat_list': [],
                                'problem': False}
    b.json('POST', '/api/chat-copy-answer', {'choices': {ids['Tide Notes']: True}})
    keep_some(engine, folders['Tide Notes'])
    status, out = b.json('GET', '/api/project?project=' + ids['Tide Notes'])
    card = out['chat_copy']
    assert (card['keeps'], card['asked'], card['present'], card['chats'], card['exchanges']) == (True, True, True, 2, 3)
    assert (card['since'], card['until'], card['cap_bytes'], card['near_cap']) == (1790000000000, 1790000120000, 500 * 1024 * 1024, False)
    assert card['bytes'] > 0 and card.get('problem') is False
    assert [(c['app'], c['exchanges']) for c in card['chat_list']] == [('claude-code', 1), ('codex', 2)]
    assert all(set(c) == {'chat_key', 'app', 'from_ms', 'to_ms', 'exchanges'} for c in card['chat_list'])
    text = json.dumps(out)
    assert 'harbour ledger' not in text and 'lighthouse' not in text, 'numbers only: no text of a chat'
    status, out = b.json('GET', '/api/project?project=' + ids['Old Project'])
    assert out['chat_copy'] is None


def test_forgetting_needs_a_confirm_and_removes_what_was_named(running):
    server, engine, folders = running
    b = Browser(server).open()
    ids = {name: p['id'] for name, p in projects(b).items()}
    b.json('POST', '/api/chat-copy-answer', {'choices': {ids['Tide Notes']: True}})
    keep_some(engine, folders['Tide Notes'])
    pid = ids['Tide Notes']
    for body in ({'project': pid, 'scope': 'everything'}, {'project': pid, 'scope': 'everything', 'confirm': 'yes'},
                 {'project': pid, 'scope': 'all', 'confirm': True}, {'project': pid, 'scope': 'exchange', 'confirm': True},
                 {'project': pid, 'scope': 'exchange', 'exchange': '1', 'confirm': True},
                 {'project': pid, 'scope': 'chat', 'confirm': True}):
        assert b.json('POST', '/api/chat-copy-forget', body)[0] == 400, body
    status, out = b.json('POST', '/api/chat-copy-forget', {'project': ids['Old Project'], 'scope': 'everything', 'confirm': True})
    assert status == 200 and out['forgotten'] == 0 and out['chat_copy'] is None, 'nothing there: nothing forgotten, no card'
    status, out = b.json('POST', '/api/chat-copy-forget', {'project': pid, 'scope': 'exchange', 'exchange': 1, 'confirm': True})
    assert status == 200 and out['forgotten'] == 1 and out['chat_copy']['exchanges'] == 2, out
    status, out = b.json('POST', '/api/chat-copy-forget', {'project': pid, 'scope': 'exchange', 'exchange': 1, 'confirm': True})
    assert status == 200 and out['forgotten'] == 0
    status, out = b.json('POST', '/api/chat-copy-forget', {'project': pid, 'scope': 'chat', 'chat_key': CHAT, 'confirm': True})
    assert status == 200 and out['forgotten'] == 1 and [c['app'] for c in out['chat_copy']['chat_list']] == ['claude-code']
    status, out = b.json('POST', '/api/chat-copy-forget', {'project': pid, 'scope': 'everything', 'confirm': True})
    assert status == 200 and out['forgotten'] == 1 and out['chat_copy']['present'] is False and out['chat_copy']['exchanges'] == 0
    runtime = folders['Tide Notes'] / 'project_memory' / 'runtime'
    assert b'harbour' not in b''.join(p.read_bytes() for p in runtime.glob('chat-copy.sqlite*')), 'no word of it is left'
    assert out['chat_copy']['keeps'] is True, 'forgetting does not switch it off'


def test_a_read_only_project_still_shows_and_forgets_what_this_computer_kept(running):
    # Moved out, a copy, or on an older version: nothing is added and no chat reads it, but what was kept on this
    # computer is still the person's to see (numbers) and to forget.
    server, engine, folders = running
    b = Browser(server).open()
    listed = projects(b)
    pid = listed['Old Project']['id']
    assert listed['Old Project']['writable'] is False and listed['Old Project']['chat_copy'] is None    # never asked about
    assert b.json('GET', '/api/project?project=' + pid)[1]['chat_copy'] is None                          # no copy: no card
    keep_some(engine, folders['Old Project'])
    status, out = b.json('GET', '/api/project?project=' + pid)
    card = out['chat_copy']
    assert (card['read_only'], card['keeps'], card['present'], card['chats'], card['exchanges']) == (True, False, True, 2, 3)
    assert 'harbour ledger' not in json.dumps(out)
    status, out = b.json('POST', '/api/chat-copy-answer', {'choices': {pid: True}})
    assert status == 200 and out == {'ok': True, 'saved': [], 'skipped': [pid]}, 'it can be forgotten here, not switched on'
    assert b.json('POST', '/api/chat-copy-forget', {'project': pid, 'scope': 'everything'})[0] == 400
    status, out = b.json('POST', '/api/chat-copy-forget', {'project': pid, 'scope': 'chat', 'chat_key': CHAT, 'confirm': True})
    assert status == 200 and out['forgotten'] == 2 and out['chat_copy']['read_only'] is True and out['chat_copy']['exchanges'] == 1
    status, out = b.json('POST', '/api/chat-copy-forget', {'project': pid, 'scope': 'everything', 'confirm': True})
    assert status == 200 and out['forgotten'] == 1 and out['chat_copy'] is None
    runtime = folders['Old Project'] / 'project_memory' / 'runtime'
    assert b'harbour' not in b''.join(p.read_bytes() for p in runtime.glob('chat-copy.sqlite*'))
    # every other change to a read-only project is still refused
    status, out = b.json('POST', '/api/settings', {'project': pid, 'changes': {}})
    assert status == 409 and out['code'] == 'READ_ONLY'


def test_the_page_carries_the_question_and_the_card():
    page = ROOT / 'panel' / 'app.js'
    if not page.is_file():
        pytest.skip('the built page is not beside this copy')
    text = page.read_text(encoding='utf-8')
    for needed in ('Keep a copy of your chats?', '/api/chat-copy-answer', '/api/chat-copy-forget', 'Nothing is kept until you save',
                   'Decide later', 'data-copy="1"', 'Forget the kept chats', 'gone for good'):
        assert needed in text, needed
    assert '\u2014' not in text
