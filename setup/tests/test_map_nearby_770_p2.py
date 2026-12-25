# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: the control panel's memory map asks for what lies near a memory by meaning (/api/nearby).

A real store saved through the packaged engine; its fingerprints are written straight into the disposable store (real
ones need the search model). The route answers only a session, checks the kind and the ID, reads and never writes,
and says so when the engine has no map module. The map's music choice (on or off, and its volume) is kept with the
person's view of the panel, checked like the rest of it.
"""
import contextlib
import json
import os
from pathlib import Path
import sqlite3
import struct
import sys
import threading
import time
import urllib.parse

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import panel  # noqa: E402
from test_panel_700 import Browser, seed  # noqa: E402


@pytest.fixture(scope='module')
def engine_tree(request):
    configured = os.environ.get('PM_PANEL_TEST_ENGINE')
    return Path(configured) if configured else Path(request.getfixturevalue('package'))


def fingerprints(folder, vectors):
    """Fingerprints written straight into the disposable store, with the store's writer guard registered."""
    with contextlib.closing(sqlite3.connect(str(folder / 'project_memory' / 'memory.sqlite'))) as c:
        c.create_function('pm_writer_api_version', 0, lambda: 2)
        c.create_function('pm_write_authorized', 0, lambda: 1)
        c.create_function('pm_maintenance_authorized', 0, lambda: 1)
        for (kind, rid), values in vectors.items():
            version = c.execute('SELECT current_version FROM pm_records WHERE kind=? AND record_id=?', (kind, rid)).fetchone()[0]
            c.execute('INSERT INTO pm_vectors(kind,record_id,record_version,provider_fingerprint,model_id,model_revision,'
                      'input_sha256,dimension,encoding,vector,job_id,created_at_ms) VALUES (?,?,?,?,?,NULL,?,?,?,?,?,?)',
                      (kind, rid, version, 'provider-a', 'test-model', 'a' * 64, len(values), 'f32le',
                       struct.pack('<%df' % len(values), *values), 'job-' + rid, int(time.time() * 1000)))
        c.commit()


def dump(folder):
    path = folder / 'project_memory' / 'memory.sqlite'
    with contextlib.closing(sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True)) as c:
        return list(c.iterdump())


@pytest.fixture
def served(tmp_path, engine_tree):
    engine = panel.Engine(engine_tree)
    data = tmp_path / 'data'
    data.mkdir(mode=0o700)
    project = seed(engine, tmp_path / 'home' / 'Tide Notes')
    fingerprints(project, {('decision', 'DEC-ACCEPTED'): [1.0, 0.0, 0.0], ('decision', 'DEC-PROPOSED'): [0.9, 0.3, 0.0],
                           ('constraint', 'RULE-PROPOSED'): [0.5, 1.0, 0.0]})
    state = {'format': 2, 'projects': {str(project): {'hosts': ['codex'], 'name': 'Tide Notes'}}}
    (data / 'installation.json').write_text(json.dumps(state))
    os.chmod(data / 'installation.json', 0o600)
    server = panel.Panel(data, engine, ROOT / 'panel', idle_seconds=3600)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    yield server, engine, project
    server.shutdown()
    server.server_close()


def ask(b, pid, kind, rid):
    return b.json('GET', '/api/nearby?' + urllib.parse.urlencode({'project': pid, 'kind': kind, 'id': rid}))


def test_nearby_lists_the_closest_memories_and_writes_nothing(served):
    server, engine, project = served
    if engine.map is None:
        pytest.skip("this build's engine is older than the memory map's module")
    b = Browser(server).open()
    pid = b.json('GET', '/api/workspace')[1]['projects'][0]['id']
    before = dump(project)
    status, out = ask(b, pid, 'decision', 'DEC-ACCEPTED')
    assert dump(project) == before, 'reading never writes'
    assert status == 200 and out['ok'] and out['found'] and out['fingerprint'], out
    assert (out['kind'], out['id'], out['project']) == ('decision', 'DEC-ACCEPTED', pid)
    assert [x['id'] for x in out['nearby']] == ['DEC-PROPOSED', 'RULE-PROPOSED'], out['nearby']
    assert out['nearby'][0]['summary'] == 'Use pure black on OLED phones'
    assert 1 >= out['nearby'][0]['score'] > out['nearby'][1]['score'] > 0
    assert isinstance(out['clashes'], list)
    status, none = ask(b, pid, 'decision', 'DEC-NOT-THERE')
    assert status == 200 and none['found'] is False and none['nearby'] == []


def test_a_bad_question_or_no_session_gets_nothing(served):
    server = served[0]
    b = Browser(server).open()
    pid = b.json('GET', '/api/workspace')[1]['projects'][0]['id']
    assert ask(b, pid, 'pm_records', 'DEC-ACCEPTED')[0] == 400
    assert ask(b, pid, 'decision', '')[0] == 400
    assert ask(b, pid, 'decision', 'D' * 129)[0] == 400
    assert b.json('GET', '/api/nearby?project=' + pid + '&kind=decision')[0] == 400
    assert ask(b, '0' * 24, 'decision', 'DEC-ACCEPTED')[0] == 404
    assert ask(Browser(server), pid, 'decision', 'DEC-ACCEPTED')[0] == 401
    assert b.json('POST', '/api/nearby', {'project': pid, 'kind': 'decision', 'id': 'DEC-ACCEPTED'})[0] in (404, 409)


def test_an_engine_without_the_map_module_lists_nothing(served):
    server, engine, _ = served
    b = Browser(server).open()
    pid = b.json('GET', '/api/workspace')[1]['projects'][0]['id']
    engine.map = None
    status, out = ask(b, pid, 'decision', 'DEC-ACCEPTED')
    assert status == 200 and out['ok'] and out['found'] is False and out['unavailable'] is True and out['nearby'] == []


def test_a_store_that_cannot_be_read_says_so(served):
    server, engine, _ = served
    b = Browser(server).open()
    pid = b.json('GET', '/api/workspace')[1]['projects'][0]['id']

    class Broken:
        @staticmethod
        def nearby(*args, **kwargs):
            raise OSError('/private/path/that/is/not/shown')
    engine.map = Broken()
    status, out = ask(b, pid, 'decision', 'DEC-ACCEPTED')
    assert status == 200 and out['ok'] and out['found'] is False and out['error'] == 'Its memory could not be read (OSError).'
    assert '/private/' not in json.dumps(out)


def test_the_map_music_choice_is_kept_and_checked(served):
    server = served[0]
    b = Browser(server).open()
    assert panel.clean_ui({'mapSound': True, 'mapVolume': 35}) == {'mapSound': True, 'mapVolume': 35}
    assert panel.clean_ui({'mapSound': 'on', 'mapVolume': 150}) == {}
    assert panel.clean_ui({'mapSound': None, 'mapVolume': True}) == {}
    assert panel.clean_ui({'mapVolume': 12.6}) == {'mapVolume': 13}
    status, out = b.json('POST', '/api/ui', {'ui': {'mapSound': False, 'mapVolume': 0, 'layers': {'links': True, 'mesh': False}}})
    assert status == 200 and out == {'ok': True}
    assert Browser(server).open().json('GET', '/api/ui')[1]['ui'] == {'mapSound': False, 'mapVolume': 0,
                                                                       'layers': {'links': True, 'mesh': False}}
