# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: the control panel's hand-over pack route (POST /api/handover), on stores saved through the packaged engine.

The same doors as every panel request: 127.0.0.1 only, the session key the page keeps in its tab, this panel's
Origin and JSON. The route only reads (the stores are the same afterwards), works for a project that can't change
here, takes out what looks private unless the person keeps it, and refuses anything it does not expect.
Needs an engine with memory_v77_handover.py: this release's package, or PM_PANEL_TEST_ENGINE while building.
"""
import contextlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import panel  # noqa: E402
from test_panel_700 import Browser  # noqa: E402

EMAIL = 'robin.vale@example.org'


@pytest.fixture(scope='module')
def engine_tree(request):
    configured = os.environ.get('PM_PANEL_TEST_ENGINE')
    tree = Path(configured) if configured else Path(request.getfixturevalue('package'))
    assert (tree / 'codex-skills-folder/project-memory/scripts/memory_v77_handover.py').is_file(), \
        'the engine has no hand-over pack module (memory_v77_handover.py)'
    return tree


def seed(engine, folder, extra=()):
    """A store with a proposed decision, an accepted decision and the extra accepted records (engine API only)."""
    memory = folder / 'project_memory'
    memory.mkdir(parents=True)
    (memory / 'config.yaml').write_text('embeddings:\n  mode: off\n')
    (memory / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': engine.version}))
    with contextlib.closing(sqlite3.connect(memory / 'memory.sqlite')) as c:
        c.executescript(engine.L.DEFAULT_SCHEMA)
        c.execute("INSERT INTO meta(key,value) VALUES('schema_version','6')")
        c.commit()
    core = engine.V.Core(engine.L, str(memory / 'memory.sqlite'), direct_io=True)
    ident = {'host_session_key': 'codex:chat-a', 'agent_id': 'root'}

    def req(**values):
        return {'api_version': 1, 'request_id': str(uuid.uuid4()), **ident, **values}

    def mutate(op, **values):
        out = core.execute(op, req(operation_id=str(uuid.uuid4()), **values))
        assert out['ok'], out
        return out
    migrated = mutate('migrate_project', confirmed=True, quiesced=True)
    ident.update(project_id=migrated['project_id'], store_epoch=migrated['store_epoch'])
    opened = mutate('task_open', task_id='TASK-A', worktree_id='WT-main', objective='Seed the hand-over test',
                    scope={'project_id': ident['project_id'], 'level': 'project'})
    ident.update(task_run_id=opened['data']['task_run_id'], context_generation=opened['data']['context_generation'])
    c1 = core.execute('prepare_context', req(query='Seed', budget={'max_bytes': 65536}))
    mutate('commit_memory', context_id=c1['data']['context_id'], mutations=[
        {'action': 'create', 'kind': 'decision', 'id': 'DEC-PROPOSED', 'expected_version': 0,
         'content': {'summary': 'Use pure black on OLED phones', 'body': 'Saves battery.'}}])
    core.approval_attestor = lambda mutation, actor: {'approved': True, 'actor': 'fixture', 'source_ref': 'fixture:seed'}
    c2 = core.execute('prepare_context', req(query='Seed', budget={'max_bytes': 65536}))
    mutate('commit_memory', context_id=c2['data']['context_id'], mutations=[
        {'action': 'create', 'kind': 'decision', 'id': 'DEC-ACCEPTED', 'expected_version': 0, 'status': 'accepted',
         'content': {'summary': 'Sync merges by paragraph', 'body': 'The newer paragraph wins.'}}] + list(extra))
    out = core.execute('migrate_project', {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
                                           'project_id': ident['project_id'], 'store_epoch': ident['store_epoch'],
                                           'host_session_key': 'codex:chat-a', 'agent_id': 'root', 'confirmed': True,
                                           'quiesced': True, 'deadline_ms': 30000})
    assert out['ok'], out
    return folder


@pytest.fixture
def running(tmp_path, engine_tree):
    engine = panel.Engine(engine_tree)
    assert engine.handover is not None
    data = tmp_path / 'data'
    data.mkdir(mode=0o700)
    current = seed(engine, tmp_path / 'home' / 'Tide Notes', [
        {'action': 'create', 'kind': 'constraint', 'id': 'RULE-SUPPORT', 'expected_version': 0, 'status': 'accepted',
         'content': {'summary': 'Support answers within one day',
                     'body': 'Write to ' + EMAIL + ' or call +44 1632 960123. Notes in /Users/alex/Projects/Tide Notes/support.md.'}}])
    older = seed(engine, tmp_path / 'home' / 'Old Project')
    (older / 'project_memory' / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': '6.7.5'}))
    state = {'format': 2, 'projects': {str(current): {'hosts': ['codex'], 'name': 'Tide Notes'},
                                       str(older): {'hosts': ['claude-code'], 'name': 'Old Project'},
                                       str(tmp_path / 'home' / 'Gone'): {'hosts': ['codex'], 'name': 'Gone'}}}
    (data / 'installation.json').write_text(json.dumps(state))
    os.chmod(data / 'installation.json', 0o600)
    server = panel.Panel(data, engine, ROOT / 'panel', idle_seconds=3600)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    yield server, engine, current, older
    server.shutdown()
    server.server_close()


def dump(folder):
    out = []
    for name in ('memory.sqlite', 'runtime/continuity.sqlite'):
        with contextlib.closing(sqlite3.connect('file:' + str(folder / 'project_memory' / name) + '?mode=ro', uri=True)) as c:
            out.append(list(c.iterdump()))
    return out


def ids(b):
    return {p['name']: p['id'] for p in b.json('GET', '/api/workspace')[1]['projects']}


def test_a_pack_is_made_from_the_memory_and_nothing_is_written(running):
    server, engine, current, older = running
    b = Browser(server).open()
    pid = ids(b)
    before = dump(current)
    status, out = b.json('POST', '/api/handover', {'project': pid['Tide Notes']})
    assert status == 200 and out['ok'], out
    assert dump(current) == before, 'making a pack writes nothing'
    pack = out['pack']
    assert out['project'] == pid['Tide Notes'] and pack['state'] == 'here' and pack['name'] == 'Tide Notes'
    assert [s['id'] for s in pack['sections']] == ['decisions', 'rules', 'open', 'progress', 'apps']
    assert pack['file_name'] == 'Tide Notes hand-over pack'
    assert '**Sync merges by paragraph**' in pack['markdown'] and pack['html'].startswith('<!doctype html>')
    assert '<script' not in pack['html'].lower()
    for internal in ('DEC-ACCEPTED', 'RULE-SUPPORT', '/Users/', str(current)):
        assert internal not in pack['markdown'] and internal not in pack['html'], internal
    # the privacy check: listed, taken out unless kept
    found = {p['kind']: p for p in pack['privacy']}
    assert sorted(found) == ['email', 'phone'] and found['email']['shown'] == EMAIL
    assert EMAIL not in pack['markdown'] and '[email removed]' in pack['markdown']
    status, kept = b.json('POST', '/api/handover', {'project': pid['Tide Notes'], 'sections': ['rules'], 'keep': [found['email']['id']]})
    assert status == 200 and EMAIL in kept['pack']['markdown'] and '+44 1632 960123' not in kept['pack']['markdown']
    assert [s['id'] for s in kept['pack']['doc']['sections']] == ['rules']
    # a project that can't change here still makes its pack; one whose folder is gone says so
    status, old = b.json('POST', '/api/handover', {'project': pid['Old Project']})
    assert status == 200 and old['pack']['state'] == 'here' and 'Sync merges by paragraph' in old['pack']['markdown']
    status, gone = b.json('POST', '/api/handover', {'project': pid['Gone']})
    assert status == 200 and gone['pack']['state'] == 'missing'


def test_the_route_keeps_every_door(running):
    server = running[0]
    b = Browser(server).open()
    pid = ids(b)['Tide Notes']
    stranger = Browser(server)
    assert stranger.json('POST', '/api/handover', {'project': pid})[0] == 401, 'no session key'
    assert b.json('POST', '/api/handover', {'project': pid}, headers={'Origin': 'http://evil.example'})[0] == 403
    assert b.json('POST', '/api/handover', {'project': pid}, headers={'Sec-Fetch-Site': 'cross-site'})[0] == 403
    assert b.call('POST', '/api/handover', {'project': pid}, host='evil.example:' + str(server.port))[0] == 421
    assert b.json('GET', '/api/handover?project=' + pid)[0] == 404, 'a pack is asked for with POST only'
    assert b.json('POST', '/api/handover', {'project': 'f' * 24})[0] == 404
    for body in ({'project': pid, 'sections': 'rules'}, {'project': pid, 'sections': ['rules', 'secrets']},
                 {'project': pid, 'keep': 'abc'}, {'project': pid, 'keep': ['ABCDEF012345']},
                 {'project': pid, 'keep': ['0' * 12] * (panel.HANDOVER_KEEP_MAX + 1)}):
        status, out = b.json('POST', '/api/handover', body)
        assert status == 400 and out['code'] == 'BAD_REQUEST', (body, out)
    server.engine.handover = None
    status, out = b.json('POST', '/api/handover', {'project': pid})
    assert status == 409 and out['code'] == 'NOT_AVAILABLE'
