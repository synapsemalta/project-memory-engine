# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.1: what the new control panel asks of its server (panel.py): a click on one memory or on every ticked one of any kind
(/api/change), a memory in full with its earlier words (/api/record), the kept chats to read and search (/api/chats,
/api/chat), and a button that opens Setup (/api/open-setup). Disposable folders and made-up stores only.
"""
import uuid

import pytest

import panel
from test_panel_700 import Browser, engine_tree, store_of  # noqa: F401
from test_v800_chat_copy_panel import CHAT, keep_some, projects, running  # noqa: F401

NOTE = 'STEP-HARBOUR'


def add_note(engine, folder):
    """A note, a task and a source, saved by a chat with the engine's own API 2."""
    core = engine.review.prepare_core(engine.V, engine.L, folder / 'project_memory' / 'memory.sqlite')
    with core.connection(write=True, semantic=True, maintenance=True) as conn:
        conn.pm_authorized = True
        meta = engine.V.metadata(conn)
        scope = {'project_id': meta['pm_project_id'], 'level': 'project', 'path_prefixes': [], 'topic_keys': []}
        core.request = {'project_id': meta['pm_project_id'], 'task_run_id': None}
        session = conn.execute('SELECT session_id FROM sessions LIMIT 1').fetchone()
        if session is None:
            conn.execute("INSERT INTO sessions(session_id,start_ts) VALUES('SES-1','2026-12-01T00:00:00Z')")
            session = ('SES-1',)
        for kind, ident, status, content in (('step', NOTE, 'recorded', {'summary': 'The ferry leaves at 07:12', 'details': 'Said by the harbour master.',
                                                                         'session_id': session[0]}),
                                             ('task', 'TASK-LANTERN', 'pending', {'summary': 'Buy nine paper lanterns'}),
                                             ('artifact', 'SOURCE-CHART', 'registered', {'path': 'docs/chart.pdf', 'description': 'The tide chart'})):
            core._write_version(conn, {'kind': kind, 'id': ident, 'version': 1, 'status': status, 'authority': 'reference', 'scope': scope,
                                       'content': content, 'provenance': {'origin': 'agent_claim', 'trust': 'caller_claimed', 'acceptance': 'unverified'},
                                       'evidence_refs': [], 'supersedes': [], 'created_at': core._timestamp()},
                                {'host_session_key': 'codex:chat-a', 'agent_id': 'root', 'task_run_id': None}, str(uuid.uuid4()))


@pytest.fixture
def ready(running):  # noqa: F811
    server, engine, folders = running
    add_note(engine, folders['Tide Notes'])
    b = Browser(server).open()
    pid = projects(b)['Tide Notes']['id']
    return b, pid, store_of(b, pid), engine, folders


def records(b, pid):
    return {r['id']: r for r in b.json('GET', '/api/project?project=' + pid)[1]['page']['records']}


def change(b, pid, store, action, rows, expect=200, **more):
    body = {'project': pid, 'project_id': store['pm_project_id'], 'store_epoch': store['pm_store_epoch'], 'action': action,
            'items': [{'kind': r['kind'], 'id': r['id'], 'version': r['version'], 'sha': r['payload_sha256'], 'operation_id': str(uuid.uuid4())} for r in rows], **more}
    status, out = b.json('POST', '/api/change', body)
    assert status == expect, out
    return out


def test_several_of_every_kind_are_deleted_and_put_back_in_one_click(ready):
    b, pid, store, _, _ = ready
    rows = [records(b, pid)[i] for i in (NOTE, 'TASK-LANTERN', 'SOURCE-CHART', 'DEC-ACCEPTED')]
    out = change(b, pid, store, 'delete', rows)
    assert [c['status'] for c in out['changed']] == ['deleted'] * 4 and out['refused'] == []
    now = records(b, pid)
    assert all(now[r['id']]['status'] == 'deleted' and now[r['id']]['deleted_by'] == 'delete' and not now[r['id']]['erased'] for r in rows)
    out = change(b, pid, store, 'restore', [now[r['id']] for r in rows])
    assert [c['status'] for c in out['changed']] == ['recorded', 'pending', 'registered', 'accepted']


def test_what_changed_meanwhile_is_left_alone_and_named(ready):
    b, pid, store, _, _ = ready
    seen = records(b, pid)
    change(b, pid, store, 'edit', [seen[NOTE]], content={'summary': 'The ferry leaves at 07:20'})
    out = change(b, pid, store, 'delete', [seen[NOTE], seen['TASK-LANTERN']])
    assert [c['id'] for c in out['changed']] == ['TASK-LANTERN']
    assert [(r['id'], r['code']) for r in out['refused']] == [(NOTE, 'STALE_RECORD')]
    out = change(b, pid, store, 'delete', [seen[NOTE]], expect=409)      # the only one asked for: the page gets the reason
    assert out['code'] == 'STALE_RECORD'


def test_new_words_and_the_words_before(ready):
    b, pid, store, _, _ = ready
    change(b, pid, store, 'edit', [records(b, pid)[NOTE]], content={'summary': 'The ferry leaves at 07:20', 'text': 'New timetable.'})
    row = records(b, pid)[NOTE]
    assert (row['summary'], row['body'], row['status']) == ('The ferry leaves at 07:20', 'New timetable.', 'recorded')
    full = b.json('GET', f'/api/record?project={pid}&kind=step&id={NOTE}')[1]['record']
    assert [(v['summary'], v['text'], v['click']) for v in full['versions']] == [
        ('The ferry leaves at 07:20', 'New timetable.', 'edit'), ('The ferry leaves at 07:12', 'Said by the harbour master.', None)]


def test_done_and_erased(ready):
    b, pid, store, engine, folders = ready
    change(b, pid, store, 'done', [records(b, pid)['TASK-LANTERN']])
    assert records(b, pid)['TASK-LANTERN']['status'] == 'done'
    out = change(b, pid, store, 'erase', [records(b, pid)[NOTE]], expect=409)
    assert out['code'] == 'NOT_DELETED'
    change(b, pid, store, 'delete', [records(b, pid)[NOTE]])
    out = change(b, pid, store, 'erase', [records(b, pid)[NOTE]])
    assert out['changed'] == [{'kind': 'step', 'id': NOTE, 'erased': True}]
    row = records(b, pid)[NOTE]
    assert (row['erased'], row['summary']) == (True, '(erased)')
    assert b'harbour master' not in (folders['Tide Notes'] / 'project_memory' / 'memory.sqlite').read_bytes()


def test_an_accept_still_needs_the_words_to_have_been_shown(ready):
    b, pid, store, _, _ = ready
    rows = [records(b, pid)[i] for i in ('DEC-PROPOSED', 'RULE-PROPOSED')]
    b.json('GET', f'/api/record?project={pid}&kind=decision&id=DEC-PROPOSED')
    out = change(b, pid, store, 'accept', rows)
    assert [c['id'] for c in out['changed']] == ['DEC-PROPOSED'] and [r['code'] for r in out['refused']] == ['NOT_SHOWN']


def test_bad_requests_change_nothing(ready):
    b, pid, store, _, _ = ready
    row = records(b, pid)[NOTE]
    for action, rows, more in (('nonsense', [row], {}), ('delete', [], {}), ('edit', [row, row], {'content': {'summary': 'x'}}), ('delete', [row] * 501, {})):
        assert change(b, pid, store, action, rows, expect=400, **more)['code'] == 'BAD_REQUEST'
    assert change(b, pid, dict(store, pm_store_epoch='another'), 'delete', [row], expect=409)['code'] == 'EPOCH_CHANGED'
    old = projects(b)['Old Project']['id']
    assert change(b, old, store, 'delete', [row], expect=409)['code'] == 'READ_ONLY'
    assert records(b, pid)[NOTE]['version'] == 1


def test_the_kept_chats_can_be_read_and_searched(ready):
    b, pid, _, engine, folders = ready
    assert b.json('GET', '/api/chats?project=' + pid)[1]['chats'] == []
    keep_some(engine, folders['Tide Notes'])
    out = b.json('GET', '/api/chats?project=' + pid)[1]
    assert (out['total'], [c['title'] for c in out['chats']]) == (2, ['Paint the lighthouse door teal', 'Please reconcile the harbour ledger before Friday'])
    out = b.json('GET', '/api/chats?project=' + pid + '&words=ledger%20manifest')[1]
    assert [c['chat_key'] for c in out['chats']] == [CHAT] and 'manifest' in out['chats'][0]['line']
    out = b.json('GET', '/api/chat?project=' + pid + '&chat=' + CHAT)[1]['chat']
    assert [i['who'] for i in out['items']] == ['person', 'ai'] and out['items'][1]['text'].startswith('Done:')
    assert b.json('GET', '/api/chat?project=' + pid + '&chat=codex:nobody')[0] == 404
    assert b.json('GET', '/api/chat?project=' + pid + '&chat=' + CHAT + '&before=x')[0] == 400
    log = (b.server.data / 'panel-log.txt')
    assert not log.exists() or 'ledger' not in log.read_text(encoding='utf-8'), 'nothing of a chat is logged'


def test_setup_opens_from_the_page(ready, monkeypatch):
    b = ready[0]
    asked = []
    monkeypatch.setattr(panel, 'open_setup', lambda data, ws, page: asked.append(page))
    assert b.json('POST', '/api/open-setup', {'page': 'families'})[0] == 200 and asked == ['families']
    monkeypatch.undo()
    assert b.json('POST', '/api/open-setup', {'page': 'elsewhere'})[1]['code'] == 'BAD_REQUEST'
