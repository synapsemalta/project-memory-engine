# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.1: earlier chats of a project, brought into its own copy on the person's click (pmsetup/earlier_chats.py, panel.py).

Only the person's words and the last answer of each turn, with their dates, of this project's own chats; never a helper's
chat, a tool's result, an app's own text or another project's chat. Nothing before the click, nothing twice, Stop stops,
and a packed log is counted when nothing can unpack it. Made-up logs in a throwaway home only.
"""
import io
import json
import os
import re
import shutil
import subprocess
import time

import pytest

from pmsetup import earlier_chats
from test_panel_700 import Browser, engine_tree  # noqa: F401
from test_v800_chat_copy_panel import projects, running  # noqa: F401

DAY = 1782000000000                         # 21 June 2026


def at(minute):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(DAY / 1000 + minute * 60))


def claude_log(home, folder, chat, talk, *, extra=()):
    """A Claude Code log: `talk` is [(who, text)]; who 'person', 'ai', 'steer' (sent while the AI worked) or a whole entry."""
    out = [{'type': 'summary', 'summary': 'x'}]
    for n, (who, text) in enumerate(talk):
        base = {'cwd': str(folder), 'sessionId': chat, 'timestamp': at(n), 'uuid': f'{chat}-{n}', 'isSidechain': False}
        if who == 'person':
            out.append({**base, 'type': 'user', 'message': {'role': 'user', 'content': text}})
        elif who == 'steer':
            out.append({**base, 'type': 'attachment', 'attachment': {'type': 'queued_command', 'commandMode': 'prompt', 'prompt': text, 'origin': {'kind': 'human'}}})
        elif who == 'ai':
            out.append({**base, 'type': 'assistant', 'message': {'id': f'msg-{n}', 'role': 'assistant', 'content': [{'type': 'text', 'text': text}]}})
        else:
            out.append({**base, **text})
    place = home / '.claude' / 'projects' / re.sub(r'[^A-Za-z0-9]', '-', str(folder))      # as Claude Code names it, on every system
    place.mkdir(parents=True, exist_ok=True)
    (place / (chat + '.jsonl')).write_text('\n'.join(json.dumps(x) for x in [*out, *extra]) + '\n', encoding='utf-8')
    return place / (chat + '.jsonl')


def codex_log(home, folder, chat, talk, *, meta=None, packed=False):
    out = [{'timestamp': at(0), 'type': 'session_meta', 'payload': {'id': chat, 'cwd': str(folder), 'source': 'vscode', 'thread_source': 'user', **(meta or {})}}]
    for n, (who, text) in enumerate(talk):
        if who == 'person':
            payload = {'type': 'item_completed', 'item': {'type': 'UserMessage', 'id': str(n), 'content': [{'type': 'text', 'text': text}]}}
        elif who == 'old':
            payload = {'type': 'user_message', 'message': text}
        elif who == 'work':
            payload = {'type': 'item_completed', 'item': {'type': 'AgentMessage', 'id': str(n), 'phase': 'commentary', 'content': [{'type': 'text', 'text': text}]}}
        else:
            payload = {'type': 'task_complete', 'last_agent_message': text}
        out.append({'timestamp': at(n), 'type': 'event_msg', 'payload': payload})
    place = home / '.codex' / 'sessions' / '2026' / '06' / '21'
    place.mkdir(parents=True, exist_ok=True)
    file = place / ('rollout-2026-06-21T00-00-00-' + chat + '.jsonl')
    file.write_text('\n'.join(json.dumps(x) for x in out) + '\n', encoding='utf-8')
    if packed:
        subprocess.run([shutil.which('zstd') or '/opt/homebrew/bin/zstd', '-q', '--rm', str(file)], check=True)
        file = file.with_name(file.name + '.zst')
    return file


def said(app, path):
    with open(path, 'rb') as stream:
        return [(who, text) for _, who, text in earlier_chats.messages(app, stream)]


# ---------------------------------------------------------------- what is taken from a log

def test_claude_code_the_persons_words_and_the_last_answer_of_each_turn(tmp_path):
    log = claude_log(tmp_path, tmp_path / 'P', 'chat-1', [
        ('person', 'Paint the door teal'), ('ai', 'Looking at the door first.'),
        (None, {'type': 'assistant', 'message': {'id': 'm', 'content': [{'type': 'tool_use', 'name': 'Bash', 'input': {'command': 'ls'}}]}}),
        (None, {'type': 'user', 'toolUseResult': {'stdout': 'x'}, 'message': {'content': [{'type': 'tool_result', 'content': 'secret listing'}]}}),
        ('steer', 'And the frame too'),
        (None, {'type': 'attachment', 'attachment': {'type': 'queued_command', 'commandMode': 'task-notification', 'prompt': 'A task ended'}}),
        ('ai', 'Door and frame are teal.'),
        (None, {'type': 'user', 'isMeta': True, 'message': {'content': 'not the person'}}),
        (None, {'type': 'user', 'isCompactSummary': True, 'message': {'content': 'a summary the app wrote'}}),
        (None, {'type': 'user', 'isSidechain': True, 'message': {'content': 'a helper was asked'}}),
        (None, {'type': 'user', 'message': {'content': [{'type': 'text', 'text': 'Thanks'}, {'type': 'image', 'source': {}}]}}),
        (None, {'type': 'assistant', 'isApiErrorMessage': True, 'message': {'id': 'e', 'content': [{'type': 'text', 'text': 'API error'}]}})])
    assert said('claude-code', log) == [('person', 'Paint the door teal'), ('ai', 'Looking at the door first.'), ('person', 'And the frame too'),
                                        ('ai', 'Door and frame are teal.'), ('person', 'Thanks')]


def test_codex_the_persons_words_and_each_final_answer_old_and_new_form(tmp_path):
    log = codex_log(tmp_path, tmp_path / 'P', 'chat-2', [('person', 'Count the crates'), ('old', 'Count the crates'), ('work', 'Counting now'),
                                                         ('ai', 'There are nine.'), ('old', 'And the lids?'), ('ai', 'Eight lids.')])
    got = said('codex', log)
    assert [x for x in got if x[0] == 'ai'] == [('ai', 'There are nine.'), ('ai', 'Eight lids.')]
    assert got[-2:] == [('person', 'And the lids?'), ('ai', 'Eight lids.')] and ('person', 'Count the crates') == got[0]


def test_the_chat_setup_itself_started_and_broken_lines_are_passed_over(tmp_path):
    log = claude_log(tmp_path, tmp_path / 'P', 'chat-3', [('person', earlier_chats.CATCH_UP + ' work through the list'), ('ai', 'Saved 3.')])
    assert said('claude-code', log) == []
    assert earlier_chats.messages('codex', io.BytesIO(b'\xff\xfe not json "UserMessage"\n{"payload": 7, "x": "UserMessage"}\n[1]\n')) == []


def test_a_helpers_chat_and_a_log_that_does_not_say_are_nobodys(tmp_path):
    for meta in ({'source': {'subagent': 'review'}}, {'parent_thread_id': 'x'}, {'thread_source': 'guardian_review'}):
        with open(codex_log(tmp_path, tmp_path / 'P', 'helper', [('person', 'x')], meta=meta), 'rb') as stream:
            assert earlier_chats.about('codex', stream) == (None, None)
    assert earlier_chats.about('claude-code', io.BytesIO(b'{"type":"summary"}\n')) == (None, None)
    with open(codex_log(tmp_path, tmp_path / 'P', 'older', [('person', 'x')], meta={'thread_source': None}), 'rb') as stream:
        assert earlier_chats.about('codex', stream) == (str(tmp_path / 'P'), 'older')


def test_a_chat_belongs_to_the_innermost_project_that_holds_its_folder(tmp_path):
    outer, inner = tmp_path / 'Outer', tmp_path / 'Outer' / 'Inner'
    (inner / 'src').mkdir(parents=True)
    roots = [str(outer), str(inner)]
    assert earlier_chats.owner(str(inner / 'src'), roots) == str(inner)
    assert earlier_chats.owner(str(outer), roots) == str(outer) == earlier_chats.owner(str(outer / 'gone since'), roots)
    assert earlier_chats.owner(str(tmp_path / 'Outer two'), roots) is None
    assert earlier_chats.owner(None, roots) is None and earlier_chats.owner('relative/folder', roots) is None


# ---------------------------------------------------------------- from the page

def ends(b, pid, seconds=30):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        view = b.json('GET', '/api/earlier-chats?project=' + pid)[1]['earlier']
        if view and view['state'] in earlier_chats.ENDED:
            return view
        time.sleep(.05)
    raise AssertionError('still running')


@pytest.fixture
def ready(running, tmp_path):  # noqa: F811
    server, engine, folders = running
    home = tmp_path / 'their home'
    server.earlier.home, server.earlier.env = home, {}
    b = Browser(server).open()
    pid = projects(b)['Tide Notes']['id']
    return server, b, pid, home, folders


def turn_on(b, pid):
    assert b.json('POST', '/api/chat-copy-answer', {'choices': {pid: True}})[0] == 200


def test_one_click_brings_in_this_projects_chats_with_their_dates(ready):
    server, b, pid, home, folders = ready
    tide = folders['Tide Notes']
    claude_log(home, tide, 'one', [('person', '<system-reminder>a.py is open</system-reminder>\nPaint the harbour door teal'), ('ai', 'The harbour door is teal.')])
    codex_log(home, tide, 'two', [('person', '# Files mentioned by the user:\n\n## a.png\n\n## My request for Codex:\nWhere is the tide chart?'), ('ai', 'In docs/chart.pdf.')])
    claude_log(home, home / 'Elsewhere', 'three', [('person', 'not this project'), ('ai', 'no')])
    codex_log(home, tide, 'helper', [('person', 'a helper was asked'), ('ai', 'no')], meta={'parent_thread_id': 'two'})
    turn_on(b, pid)
    assert b.json('GET', '/api/earlier-chats?project=' + pid)[1]['earlier'] is None, 'nothing was read before the click'
    status, out = b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})
    assert status == 200 and out['earlier']['state'] in ('running', 'done')
    view = ends(b, pid)
    assert (view['state'], view['chats'], view['read'], view['kept'], view['already'], view['left'], view['logs']) == ('done', 2, 2, 4, 0, 0, 4)
    assert (view['from_ms'], view['to_ms']) == (DAY, DAY + 60000)
    shelf = b.json('GET', '/api/chats?project=' + pid + '&words=')[1]['chats']
    assert {(c['chat_key'], c['title']) for c in shelf} == {('claude-code:one', 'Paint the harbour door teal'), ('codex:two', 'Where is the tide chart?')}
    talk = b.json('GET', '/api/chat?project=' + pid + '&chat=claude-code:one')[1]['chat']['items']
    assert [(x['who'], x['text']) for x in talk] == [('person', 'Paint the harbour door teal'), ('ai', 'The harbour door is teal.')]
    # the same click again: nothing twice
    b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})
    again = ends(b, pid)
    assert (again['kept'], again['already']) == (0, 4)


def test_a_chat_that_saved_here_is_this_projects_though_its_folder_moved(ready):
    server, b, pid, home, folders = ready
    turn_on(b, pid)
    codex_log(home, home / 'the old place' / 'Tide Notes', 'moved', [('person', 'Where was the chart?'), ('ai', 'In the drawer.')])
    codex_log(home, home / 'the old place' / 'Tide Notes', 'unknown', [('person', 'A chat no memory knows'), ('ai', 'no')])
    codex_log(home, folders['Lantern'], 'elsewhere', [('person', 'Saved in both'), ('ai', 'no')])
    server.engine.chat.chats_that_saved_here = lambda memory: {'codex:moved', 'codex:elsewhere'}
    b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})
    view = ends(b, pid)
    assert (view['chats'], view['kept']) == (1, 2), 'the moved one; one opened in another project stays that project\'s'


def test_only_where_a_copy_is_kept_and_only_with_a_yes(ready):
    server, b, pid, home, folders = ready
    assert b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})[1]['code'] == 'COPY_OFF'
    turn_on(b, pid)
    assert b.json('POST', '/api/earlier-chats-start', {'project': pid})[0] == 400
    old = projects(b)['Old Project']['id']
    assert b.json('POST', '/api/earlier-chats-start', {'project': old, 'confirm': True})[1]['code'] == 'READ_ONLY'
    b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})
    view = ends(b, pid)
    assert (view['state'], view['logs'], view['chats']) == ('done', 0, 0), 'no log on this computer: it says so'


def test_stop_and_one_project_at_a_time(ready):
    server, b, pid, home, folders = ready
    turn_on(b, pid)
    for n in range(30):
        claude_log(home, folders['Tide Notes'], f'chat-{n}', [('person', f'Remark {n} on the harbour'), ('ai', f'Noted, {n}.')])
    real = earlier_chats.messages

    def slow(app, stream):
        time.sleep(.1)
        return real(app, stream)
    earlier_chats.messages = slow
    try:
        b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})
        assert b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})[1]['code'] == 'EARLIER_CHATS_RUNNING'
        time.sleep(.5)
        b.json('POST', '/api/earlier-chats-stop', {'project': pid})
        view = ends(b, pid)
    finally:
        earlier_chats.messages = real
    assert view['state'] == 'stopped' and 0 < view['read'] < 30 and view['kept'] == view['read'] * 2


def test_a_chat_forgotten_on_the_page_does_not_come_back(ready):
    server, b, pid, home, folders = ready
    turn_on(b, pid)
    claude_log(home, folders['Tide Notes'], 'one', [('person', 'Paint the harbour door teal'), ('ai', 'The harbour door is teal.')])
    claude_log(home, folders['Tide Notes'], 'two', [('person', 'Where is the tide chart?'), ('ai', 'In the drawer.')])
    b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})
    assert ends(b, pid)['kept'] == 4
    assert b.json('POST', '/api/chat-copy-forget', {'project': pid, 'scope': 'chat', 'chat_key': 'claude-code:one', 'confirm': True})[1]['forgotten'] == 2
    said = b.json('GET', '/api/chat?project=' + pid + '&chat=claude-code:two')[1]['chat']['items']
    assert b.json('POST', '/api/chat-copy-forget', {'project': pid, 'scope': 'exchange', 'exchange': said[0]['exchange'], 'confirm': True})[1]['forgotten'] == 1
    b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})
    view = ends(b, pid)
    assert (view['state'], view['kept'], view['already'], view['forgotten']) == ('done', 0, 1, 3)
    assert [c['chat_key'] for c in b.json('GET', '/api/chats?project=' + pid + '&words=')[1]['chats']] == ['claude-code:two']


def test_forgetting_everything_stops_what_is_being_brought_in(ready):
    server, b, pid, home, folders = ready
    turn_on(b, pid)
    for n in range(30):
        claude_log(home, folders['Tide Notes'], f'chat-{n}', [('person', f'Remark {n} on the harbour'), ('ai', f'Noted, {n}.')])
    real = earlier_chats.messages

    def slow(app, stream):
        time.sleep(.1)
        return real(app, stream)
    earlier_chats.messages = slow
    try:
        b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})
        until = time.monotonic() + 20
        while b.json('GET', '/api/earlier-chats?project=' + pid)[1]['earlier']['kept'] < 4 and time.monotonic() < until:
            time.sleep(.05)
        status, out = b.json('POST', '/api/chat-copy-forget', {'project': pid, 'scope': 'everything', 'confirm': True})
        assert status == 200 and out['forgotten'] >= 4
        view = ends(b, pid)
    finally:
        earlier_chats.messages = real
    assert view['state'] == 'stopped' and view['read'] < 30
    assert b.json('GET', '/api/chats?project=' + pid + '&words=')[1]['total'] == 0, 'nothing came in after it'
    b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})
    assert ends(b, pid)['kept'] == 60, 'asked for again, they come'


def test_a_packed_log_is_unpacked_or_counted(ready):
    server, b, pid, home, folders = ready
    turn_on(b, pid)
    if earlier_chats.unpacker() is None or not (shutil.which('zstd') or os.path.exists('/opt/homebrew/bin/zstd')):
        pytest.skip('no zstd here to make a packed log with')
    codex_log(home, folders['Tide Notes'], 'packed', [('person', 'Count the crates'), ('ai', 'There are nine.')], packed=True)
    server.earlier.unpack = lambda: None
    b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})
    view = ends(b, pid)
    assert (view['packed'], view['chats'], view['kept']) == (1, 0, 0)
    server.earlier.unpack = earlier_chats.unpacker
    b.json('POST', '/api/earlier-chats-start', {'project': pid, 'confirm': True})
    view = ends(b, pid)
    assert (view['packed'], view['chats'], view['kept']) == (0, 1, 2)


def test_the_page_remembers_which_projects_it_was_done_for():
    import panel
    assert panel.clean_ui({'broughtIn': ['p1', 7, 'p1', 'p2']}) == {'broughtIn': ['p1', 'p2']}
