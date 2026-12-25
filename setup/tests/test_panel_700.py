# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0: the control panel server (panel.py) on a real store saved through the packaged engine.

Only the browser tab that opened the panel's one-time link can use it: the link's code is traded
once for a session key that the page keeps in its own tab and sends with every request (never a
cookie, which a browser would hand to every server on 127.0.0.1); a change also needs this panel's
Origin and JSON, and anything else gets nothing (wrong Host, cross-site fetch, no key, an old
key). A decision or rule is accepted only in the version the panel showed that tab in full. A
review is the person's approval through the engine's person-review route; settings are saved to
settings.json beside Setup's state; a project on an older engine is read-only here; one unreadable
project never stops the others showing; a refused request never leaves bytes for the next one.
"""
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import threading
import time
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import panel  # noqa: E402


@pytest.fixture(scope='module')
def engine_tree(request):
    configured = os.environ.get('PM_PANEL_TEST_ENGINE')
    return Path(configured) if configured else Path(request.getfixturevalue('package'))


def seed(engine, folder):
    """A store with two proposed decisions, a proposed rule and an accepted decision (engine API only)."""
    memory = folder / 'project_memory'
    memory.mkdir(parents=True)
    (memory / 'config.yaml').write_text('embeddings:\n  mode: off\n')
    (memory / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': engine.version}))
    core = engine.V.Core(engine.L, str(memory / 'memory.sqlite'), direct_io=True)
    ident = {'host_session_key': 'codex:chat-a', 'agent_id': 'root'}

    def req(**values):
        return {'api_version': 1, 'request_id': str(uuid.uuid4()), **ident, **values}

    def mutate(op, **values):
        out = core.execute(op, req(operation_id=str(uuid.uuid4()), **values))
        assert out['ok'], out
        return out
    import sqlite3, contextlib
    with contextlib.closing(sqlite3.connect(memory / 'memory.sqlite')) as c:
        c.executescript(engine.L.DEFAULT_SCHEMA)
        c.execute("INSERT INTO meta(key,value) VALUES('schema_version','6')")
        c.commit()
    migrated = mutate('migrate_project', confirmed=True, quiesced=True)
    ident.update(project_id=migrated['project_id'], store_epoch=migrated['store_epoch'])
    opened = mutate('task_open', task_id='TASK-A', worktree_id='WT-main', objective='Seed the panel test',
                    scope={'project_id': ident['project_id'], 'level': 'project'})
    ident.update(task_run_id=opened['data']['task_run_id'], context_generation=opened['data']['context_generation'])
    c1 = core.execute('prepare_context', req(query='Seed', budget={'max_bytes': 65536}))
    assert c1['ok'], c1
    mutate('commit_memory', context_id=c1['data']['context_id'], mutations=[
        {'action': 'create', 'kind': 'decision', 'id': 'DEC-PROPOSED', 'expected_version': 0,
         'content': {'summary': 'Use pure black on OLED phones', 'body': 'Saves battery.'}},
        {'action': 'create', 'kind': 'constraint', 'id': 'RULE-PROPOSED', 'expected_version': 0,
         'content': {'summary': 'Shared links expire after 30 days', 'body': 'Unless renewed.'}}])
    core.approval_attestor = lambda mutation, actor: {'approved': True, 'actor': 'fixture', 'source_ref': 'fixture:seed'}
    c2 = core.execute('prepare_context', req(query='Seed', budget={'max_bytes': 65536}))
    mutate('commit_memory', context_id=c2['data']['context_id'], mutations=[
        {'action': 'create', 'kind': 'decision', 'id': 'DEC-ACCEPTED', 'expected_version': 0, 'status': 'accepted',
         'content': {'summary': 'Sync merges by paragraph', 'body': 'The newer paragraph wins.'}}])
    request = {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
               'project_id': ident['project_id'], 'store_epoch': ident['store_epoch'], 'host_session_key': 'codex:chat-a',
               'agent_id': 'root', 'confirmed': True, 'quiesced': True, 'deadline_ms': 30000}
    out = core.execute('migrate_project', request)
    assert out['ok'], out
    return folder


@pytest.fixture
def running(tmp_path, engine_tree):
    engine = panel.Engine(engine_tree)
    data = tmp_path / 'data'
    data.mkdir(mode=0o700)
    current = seed(engine, tmp_path / 'home' / 'Tide Notes')
    older = seed(engine, tmp_path / 'home' / 'Old Project')
    (older / 'project_memory' / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': '6.7.5'}))
    state = {'format': 2, 'projects': {str(current): {'hosts': ['codex'], 'name': 'Tide Notes'},
                                       str(older): {'hosts': ['claude-code'], 'name': 'Old Project'},
                                       str(tmp_path / 'home' / 'Never'): {'hosts': []}}}
    (data / 'installation.json').write_text(json.dumps(state))
    os.chmod(data / 'installation.json', 0o600)
    server = panel.Panel(data, engine, ROOT / 'panel', idle_seconds=3600)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    yield server, engine, current, older
    server.shutdown()
    server.server_close()




class Browser:
    """One browser tab: Setup's link, then the session key the page keeps and sends (no cookie)."""

    def __init__(self, server):
        self.server, self.key = server, None
        self.host = '127.0.0.1:' + str(server.port)

    def call(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=20)
        sent = {'Host': host or self.host}
        if self.key:
            sent['X-PM-Session'] = self.key
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            sent.update({'Content-Type': 'application/json', 'Origin': 'http://' + self.host})
        sent.update(headers or {})
        conn.request(method, path, body=data, headers=sent)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response.status, dict(response.getheaders()), raw

    def json(self, method, path, body=None, **kw):
        status, headers, raw = self.call(method, path, body, **kw)
        return status, json.loads(raw)

    def open(self):
        token = self.server.launch_url().split('t=', 1)[1]
        status, headers, _ = self.call('GET', '/open?t=' + token)
        assert status == 303 and headers['Location'] == '/#launch=' + token and 'Set-Cookie' not in headers
        status, out = self.json('POST', '/api/session', {}, headers={'X-PM-Launch': token})
        assert status == 200 and out['ok'], out
        self.key = out['session']
        return self


def store_of(b, pid):
    return b.json('GET', '/api/project?project=' + pid)[1]['page']['store']


def test_only_the_link_opens_a_session(running):
    server = running[0]
    b = Browser(server)
    status, headers, page = b.call('GET', '/')
    assert status == 200 and b'pm-csrf' not in page and b'__PM' not in page, 'the page itself holds nothing'
    assert "script-src 'self'" in headers['Content-Security-Policy'] and headers['X-Frame-Options'] == 'DENY'
    assert headers['Cache-Control'] == 'no-store' and 'Set-Cookie' not in headers
    assert b.json('GET', '/api/workspace')[0] == 401
    token = server.launch_url().split('t=', 1)[1]
    status, headers, _ = b.call('GET', '/open?t=' + token)
    assert status == 303 and headers['Location'] == '/#launch=' + token and 'Set-Cookie' not in headers
    assert b.call('GET', '/open?t=bad!')[0] == 400
    assert b.json('POST', '/api/session', {}, headers={'X-PM-Launch': token, 'Origin': 'http://evil.example'})[0] == 403
    status, out = b.json('POST', '/api/session', {}, headers={'X-PM-Launch': token})
    assert status == 200 and len(out['session']) >= 40
    status, out = b.json('POST', '/api/session', {}, headers={'X-PM-Launch': token})
    assert status == 401 and out['code'] == 'LINK_USED', 'a link works once'
    assert b.json('POST', '/api/session', {}, headers={'X-PM-Launch': 'w' * 43})[0] == 401
    assert b.json('POST', '/api/session', {}, headers={'X-PM-Launch': 'é'})[0] == 401
    b.key = out_key = b.json('POST', '/api/session', {}, headers={'X-PM-Launch': server.launch_url().split('t=', 1)[1]})[1]['session']
    assert b.json('GET', '/api/workspace')[0] == 200
    assert b.json('GET', '/api/workspace', headers={'X-PM-Session': out_key[:-1] + 'x'})[0] == 401
    assert b.call('GET', '/', host='evil.example:' + str(server.port))[0] == 421
    assert b.call('GET', '/api/workspace', headers={'Sec-Fetch-Site': 'cross-site'})[0] == 403
    assert b.call('GET', '/../installation.json')[0] == 404
    assert b.call('GET', '/panel.py')[0] == 404


def test_a_session_key_is_never_a_cookie_and_ends(running):
    """A browser sends cookies to every server on 127.0.0.1, so a test web server an AI starts on another port would get
    one: the panel never sets a cookie, and a session ends after 20 minutes unused or 12 hours at most."""
    server = running[0]
    b = Browser(server).open()
    for path in ('/', '/api/workspace', '/api/ui'):
        assert 'Set-Cookie' not in b.call('GET', path)[1]
    now = [time.monotonic()]
    server.sessions.clock = lambda: now[0]
    now[0] += panel.IDLE_SECONDS - 5
    assert b.json('GET', '/api/ui')[0] == 200, 'used in time: still open'
    now[0] += panel.IDLE_SECONDS + 1
    assert b.json('GET', '/api/ui')[0] == 401, 'unused for 20 minutes: ended'
    b2 = Browser(server).open()
    for _ in range(int(panel.SESSION_MAX_SECONDS / (panel.IDLE_SECONDS - 60)) + 1):
        now[0] += panel.IDLE_SECONDS - 60
        b2.call('GET', '/api/ui')
    assert b2.json('GET', '/api/ui')[0] == 401, 'never longer than 12 hours'
    tabs = [Browser(server).open() for _ in range(panel.MAX_SESSIONS + 1)]
    assert tabs[0].json('GET', '/api/ui')[0] == 401 and tabs[-1].json('GET', '/api/ui')[0] == 200


def test_the_workspace_lists_set_up_projects(running):
    server = running[0]
    b = Browser(server).open()
    status, out = b.json('GET', '/api/workspace')
    assert status == 200 and out['ok']
    assert [p['name'] for p in out['projects']] == ['Old Project', 'Tide Notes']
    tide = out['projects'][1]
    assert tide['writable'] is True and out['projects'][0]['writable'] is False
    assert tide['card']['state'] == 'here'
    assert sorted(w['id'] for w in tide['card']['waiting']) == ['DEC-PROPOSED', 'RULE-PROPOSED']
    status, page = b.json('GET', '/api/project?project=' + tide['id'])
    assert status == 200 and {r['id'] for r in page['page']['records']} >= {'DEC-PROPOSED', 'DEC-ACCEPTED'}
    assert b.json('GET', '/api/project?project=' + 'f' * 24)[0] == 404


def test_one_unreadable_project_never_blanks_the_panel(running):
    server, engine, current, older = running
    b = Browser(server).open()
    config = older / 'project_memory' / 'config.yaml'
    config.write_bytes(config.read_bytes() + b'\n# \xff\n')
    (current / 'project_memory' / 'RELEASE-SCOPE.json').write_text('{"release_version": "7.0.0\\ud800"}')
    server.workspace.cache.clear()
    status, out = b.json('GET', '/api/workspace')
    assert status == 200, out
    cards = {p['name']: p for p in out['projects']}
    assert cards['Old Project']['card']['state'] == 'unreadable' and cards['Old Project']['writable'] is False
    assert cards['Tide Notes']['card']['state'] == 'here'
    status, page = b.json('GET', '/api/project?project=' + cards['Old Project']['id'])
    assert status == 200 and page['page']['state'] == 'unreadable'


def test_a_review_is_the_persons_approval_of_what_the_panel_showed(running):
    server, engine, current, older = running
    b = Browser(server).open()
    projects = b.json('GET', '/api/workspace')[1]['projects']
    tide, old = projects[1], projects[0]
    page = b.json('GET', '/api/project?project=' + tide['id'])[1]['page']
    record = next(r for r in page['records'] if r['id'] == 'DEC-PROPOSED')
    store = page['store']
    click = {'project': tide['id'], 'kind': 'decision', 'record_id': 'DEC-PROPOSED', 'expected_version': record['version'],
             'expected_sha256': record['payload_sha256'], 'action': 'accept', 'operation_id': str(uuid.uuid4()),
             'project_id': store['pm_project_id'], 'store_epoch': store['pm_store_epoch']}
    status, out = b.json('POST', '/api/review', click)
    assert status == 409 and out['code'] == 'NOT_SHOWN', 'nothing is accepted before it was shown in full'
    status, full = b.json('GET', '/api/record?project=' + tide['id'] + '&kind=decision&id=DEC-PROPOSED')
    assert status == 200 and full['record']['found'] and full['record']['item']['content']['body'] == 'Saves battery.'
    assert (full['record']['version'], full['record']['payload_sha256']) == (record['version'], record['payload_sha256'])
    other = Browser(server).open()
    assert other.json('POST', '/api/review', dict(click, operation_id=str(uuid.uuid4())))[1]['code'] == 'NOT_SHOWN', \
        'shown in one tab is not shown in another'
    assert b.json('POST', '/api/review', click, headers={'X-PM-Session': 'x' * 43})[0] == 401
    assert b.json('POST', '/api/review', click, headers={'Origin': 'http://evil.example'})[0] == 403
    assert b.json('POST', '/api/review', click, headers={'Origin': 'http://127.0.0.1:' + str(server.port + 1)})[0] == 403
    assert b.call('POST', '/api/review', click, headers={'Content-Type': 'text/plain'})[0] == 415
    status, out = b.json('POST', '/api/review', dict(click, store_epoch='another-epoch'))
    assert status == 409 and out['code'] == 'EPOCH_CHANGED', 'the store the page showed, not the one read now'
    status, out = b.json('POST', '/api/review', click)
    assert status == 200 and out['result']['record']['status'] == 'accepted', out
    status, again = b.json('POST', '/api/review', click)
    assert status == 200 and again['result']['replayed'] is True
    page = b.json('GET', '/api/project?project=' + tide['id'])[1]['page']
    accepted = next(r for r in page['records'] if r['id'] == 'DEC-PROPOSED')
    assert accepted['status'] == 'accepted' and accepted['approved_by'] == 'control_panel'
    stale = dict(click, operation_id=str(uuid.uuid4()), record_id='RULE-PROPOSED', kind='constraint', action='decline')
    status, out = b.json('POST', '/api/review', stale)
    assert status == 409 and out['code'] == 'STALE_RECORD'
    status, out = b.json('POST', '/api/review', dict(click, project=old['id'], operation_id=str(uuid.uuid4())))
    assert status == 409 and out['code'] == 'READ_ONLY'
    assert b.json('POST', '/api/review', dict(click, kind=['decision']))[0] == 400


def test_settings_are_saved_beside_setups_state(running):
    server, engine, current, older = running
    b = Browser(server).open()
    tide = b.json('GET', '/api/workspace')[1]['projects'][1]
    status, out = b.json('GET', '/api/settings?project=' + tide['id'])
    assert status == 200 and out['settings']['state'] == 'not_adopted'
    revision = out['settings']['revision']
    seen = {name: item['value'] for name, item in out['settings']['settings'].items()}
    change = {'project': tide['id'], 'revision': revision, 'changes': {'continuity.checkpoint_interval_divisor': 4}}
    assert b.json('POST', '/api/settings', change)[0] == 400, 'the values shown go with a save'
    # a chat edits config.yaml after the page showed the settings: the first save keeps what the person saw
    config = current / 'project_memory' / 'config.yaml'
    config.write_text(config.read_text() + 'continuity:\n  enabled: false\n')
    status, out = b.json('POST', '/api/settings', dict(change, seen=seen))
    assert status == 200, out
    item = out['settings']['settings']['continuity.checkpoint_interval_divisor']
    assert (item['value'], item['source']) == (4, 'person')
    saved = json.loads((server.data / 'settings.json').read_text())
    assert saved['projects'][os.path.realpath(current)]['values'] == {'continuity.checkpoint_interval_divisor': 4,
                                                                      'embeddings.mode': 'off'}
    status, out = b.json('POST', '/api/settings', dict(change, seen=seen, changes={'continuity.checkpoint_interval_divisor': 6}))
    assert status == 409 and out['code'] == 'SETTINGS_CHANGED'
    status, out = b.json('POST', '/api/settings', {'project': tide['id'], 'revision': revision + 1, 'seen': seen,
                                                   'changes': {'continuity.checkpoint_interval_divisor': 99}})
    assert status == 400 and out['code'] == 'INVALID_SETTING'
    # The engine itself now reads the person's value for this project.
    memory = str(current / 'project_memory')
    engine.L._PERSON_SETTINGS.clear()
    engine.L.read_config_block(memory, 'continuity')
    module = engine.L._PERSON_SETTINGS[0]
    from unittest import mock
    with mock.patch.object(module, 'settings_file', return_value=server.data / 'settings.json'):
        module._CACHE.clear()
        block = engine.L.read_config_block(memory, 'continuity')
        assert block['checkpoint_interval_divisor'] == '4' and 'enabled' not in block


def test_an_unreadable_settings_file_is_started_again_only_by_the_person(running):
    server = running[0]
    b = Browser(server).open()
    projects = b.json('GET', '/api/workspace')[1]['projects']
    tide = projects[1]
    status, out = b.json('POST', '/api/settings-reset', {'confirm': True})
    assert status == 409 and out['code'] == 'SETTINGS_READABLE', 'nothing to do when the file is fine (or absent)'
    (server.data / 'settings.json').write_text('{"format": 1, "projects": ')
    os.chmod(server.data / 'settings.json', 0o600)
    status, out = b.json('GET', '/api/settings?project=' + tide['id'])
    assert out['settings']['state'] == 'unreadable'
    seen = {name: item['value'] for name, item in out['settings']['settings'].items()}
    status, out = b.json('POST', '/api/settings', {'project': tide['id'], 'revision': 0, 'seen': seen,
                                                   'changes': {'continuity.checkpoint_interval_divisor': 4}})
    assert status == 400 and out['code'] == 'SETTINGS_UNREADABLE'
    assert b.json('POST', '/api/settings-reset', {'confirm': True}, headers={'X-PM-Session': 'x' * 43})[0] == 401
    assert b.json('POST', '/api/settings-reset', {})[0] == 400
    status, out = b.json('POST', '/api/settings-reset', {'confirm': True})
    assert status == 200 and out['kept_as'].startswith('settings.unreadable-'), out
    assert (server.data / out['kept_as']).read_text() == '{"format": 1, "projects": '
    fresh = json.loads((server.data / 'settings.json').read_text())
    assert len(fresh['projects']) == 2 and all(e['values'] == {} for e in fresh['projects'].values()), \
        'every project starts again with the defaults, never config.yaml'
    status, out = b.json('GET', '/api/settings?project=' + tide['id'])
    assert out['settings']['state'] == 'locked' and out['settings']['settings']['embeddings.mode']['source'] == 'default'


def test_the_persons_view_is_kept_by_the_panel(running):
    """Not now, tracked memories, map layers and the tour: kept in <data>/panel/ui.json (the address changes every start,
    so the browser's own storage would forget them), checked key by key, and handed to the next tab."""
    server = running[0]
    b = Browser(server).open()
    view = {'later': ['DEC-PROPOSED', 'DEC-PROPOSED', 7], 'pins': ['RULE-PROPOSED'], 'tourSeen': True, 'mini': None,
            'layers': {'mesh': False, 'bad key': True, 'links': 'yes'}, 'tried': ['open'], 'memory': 'not kept'}
    assert b.json('POST', '/api/ui', {'ui': view}, headers={'X-PM-Session': 'x' * 43})[0] == 401
    assert not (server.data / 'panel' / 'ui.json').exists()
    status, out = b.json('POST', '/api/ui', {'ui': view})
    assert status == 200 and out == {'ok': True}
    saved = json.loads((server.data / 'panel' / 'ui.json').read_text())
    assert saved == {'later': ['DEC-PROPOSED'], 'pins': ['RULE-PROPOSED'], 'tried': ['open'], 'tourSeen': True,
                     'mini': None, 'layers': {'mesh': False}}
    if os.name != 'nt':      # Windows has no POSIX mode bits; Setup's data folder is the account's own
        assert os.stat(server.data / 'panel' / 'ui.json').st_mode & 0o777 == 0o600
    assert Browser(server).open().json('GET', '/api/ui')[1]['ui'] == saved
    assert Browser(server).json('GET', '/api/ui')[0] == 401
    (server.data / 'panel' / 'ui.json').write_text('{not json')
    assert Browser(server).open().json('GET', '/api/ui')[1]['ui'] == {}


def test_a_refused_request_never_leaves_bytes_for_the_next(running):
    server = running[0]
    host = '127.0.0.1:' + str(server.port)
    body = b'{"ui":{"tourSeen":false}}'
    out = b''

    def receive(enough):
        nonlocal out
        try:
            while not enough(out):
                chunk = s.recv(65536)
                if not chunk:
                    return
                out += chunk
        except (socket.timeout, OSError):
            pass

    def whole(data):              # one complete answer: its headers and the body they announce
        head, gap, rest = data.partition(b'\r\n\r\n')
        lengths = [line.split(b':', 1)[1] for line in head.split(b'\r\n')[1:] if line.lower().startswith(b'content-length:')]
        return bool(gap) and len(lengths) == 1 and len(rest) >= int(lengths[0])
    s = socket.create_connection(('127.0.0.1', server.port), timeout=3)
    s.sendall(b'POST /api/ui HTTP/1.1\r\nHost: ' + host.encode() + b'\r\nOrigin: http://' + host.encode() +
              b'\r\nX-PM-Session: ' + b'x' * 43 + b'\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
    # The refusal is read as it arrives, as a browser reads it. The panel then closes the connection, and the reset
    # that follows (an unread body, or the next request reaching a closed connection) makes Windows drop whatever the
    # client has not read yet (a hosted test run: no reply bytes on Windows); Mac and Linux keep it.
    receive(whole)
    time.sleep(0.3)
    try:
        s.sendall(b'GET /api/ping HTTP/1.1\r\nHost: ' + host.encode() + b'\r\n\r\n')
    except OSError:
        pass
    receive(lambda data: False)   # anything more, until the connection ends
    s.close()
    assert out.count(b'HTTP/1.1 ') == 1 and out.startswith(b'HTTP/1.1 401') and b'Connection: close' in out


def test_a_second_start_asks_the_running_panel_for_a_link(running, tmp_path, monkeypatch):
    server = running[0]
    panel.write_state(server.data, server)
    url, port = panel.running_panel(server.data)
    assert port == server.port and panel.valid_link(url, port)
    b = Browser(server)
    assert b.call('GET', '/open?t=' + url.split('t=', 1)[1])[0] == 303
    nonce = 'n' * 32
    assert b.call('POST', '/control/launch', {'nonce': nonce, 'proof': 'wrong'})[0] == 403
    status, out = b.json('POST', '/control/launch', {'nonce': nonce, 'proof': panel.proof(server.control, 'setup', nonce)})
    assert status == 200 and out['proof'] == panel.proof(server.control, 'panel', nonce, out['url'])
    # never through a proxy, and the secret itself never travels
    seen = []
    trap = socket.socket()
    trap.bind(('127.0.0.1', 0))
    trap.listen(4)
    trap.settimeout(0.2)

    def catch():
        try:
            conn, _ = trap.accept()
            seen.append(conn.recv(65536))
            conn.close()
        except OSError:
            pass
    threading.Thread(target=catch, daemon=True).start()
    for name in ('http_proxy', 'HTTP_PROXY', 'all_proxy', 'ALL_PROXY'):
        monkeypatch.setenv(name, 'http://127.0.0.1:%d' % trap.getsockname()[1])
    monkeypatch.delenv('no_proxy', raising=False)
    monkeypatch.delenv('NO_PROXY', raising=False)
    found = panel.running_panel(server.data)
    assert found is not None and found[1] == server.port, 'straight to the panel'
    time.sleep(0.3)
    assert seen == []
    trap.close()
    state = json.loads((server.data / 'panel' / 'panel.json').read_text())
    assert state['control'] not in json.dumps(out)


def test_a_stale_address_or_an_imposter_never_gets_a_link_opened(running, tmp_path):
    """A panel.json whose port is now someone else's: Setup gets nothing it would open, and the secret stays here."""
    data = tmp_path / 'stale'
    (data / 'panel').mkdir(parents=True)
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(4)
    port = listener.getsockname()[1]
    (data / 'panel' / 'panel.json').write_text(json.dumps({'port': port, 'control': 'c' * 43}))
    got = []

    def imposter():
        conn, _ = listener.accept()
        got.append(conn.recv(65536))
        answer = json.dumps({'ok': True, 'url': 'http://127.0.0.1:%d@phish.example/open?t=%s' % (port, 'x' * 43), 'port': port,
                             'proof': 'f' * 64}).encode()
        conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n' % len(answer) + answer)
        conn.close()
    threading.Thread(target=imposter, daemon=True).start()
    assert panel.running_panel(data) is None
    listener.close()
    assert got and b'c' * 43 not in got[0], 'the control secret never left'
    assert not panel.valid_link('http://127.0.0.1:%d@phish.example/open?t=%s' % (port, 'x' * 43), port)
    assert not panel.valid_link('http://127.0.0.1:%d/open?t=%s' % (port + 1, 'x' * 43), port)
    assert panel.valid_link('http://127.0.0.1:%d/open?t=%s' % (port, 'x' * 43), port)


def test_the_panel_stops_by_itself_when_unused(tmp_path, engine_tree):
    data = tmp_path / 'data'
    data.mkdir(mode=0o700)
    server = panel.Panel(data, panel.Engine(engine_tree), ROOT / 'panel', idle_seconds=2)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    threading.Thread(target=server.watch_idle, daemon=True).start()
    # requests without a session (any program or web page) don't keep it running
    deadline = time.monotonic() + 8
    while thread.is_alive() and time.monotonic() < deadline:
        try:
            conn = http.client.HTTPConnection('127.0.0.1', server.port, timeout=1)
            conn.request('GET', '/x', headers={'Host': '127.0.0.1:' + str(server.port)})
            conn.getresponse().read()
            conn.close()
        except OSError:
            break
        time.sleep(0.2)
    thread.join(timeout=10)
    assert not thread.is_alive()
    server.server_close()
