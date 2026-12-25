# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.2.0: a calmer Watcher in plain words. Disposable folders; facts written by hand.

- "Memory cannot save" was red for a day after one call that named its task's scope wrongly, in projects that saved well.
  It counts now only with the engine's own reason (a copied memory), and a save that went through takes it back.
- What a chat puts right by itself within moments is told only when it is still so two minutes later.
- A break of the person is no quiet time and no trouble: red needs a chat that went on working.
- Every title, every text and the one line on what was seen are plain words, for the person who reads them.
"""
import json
import re
import time

import pytest

from pmsetup import hook_outcomes, watcher

NOW = 1797960000000
MIN, HOUR, DAY = 60000, 3600000, 86400000
CHAT, OTHER = 'c' * 16, 'd' * 16


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setenv('PROJECT_MEMORY_WATCH_NOTIFY', 'off')


@pytest.fixture
def project(tmp_path):
    root = tmp_path.resolve() / 'Tide Notes'
    (root / 'project_memory' / 'runtime').mkdir(parents=True)
    return root


def rules(flags):
    return {(f['rule'], f['level']) for f in flags}


def moment(ms):
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(ms / 1000)) + '.000Z'


def calls(*times, chat=CHAT):
    return {'PostToolUse': [{'event': 'PostToolUse', 'status': 'ok', 'started_at': at / 1000, 'session_sha256': chat} for at in sorted(times)]}


def refused(code, count=1, at=NOW - HOUR, chat=CHAT, app='code', **more):
    return dict({'chat': chat, 'app': app, 'codes': {code: {'count': count, 'last_ms': at, 'operations': ['commit_memory'],
                                                            **({'reasons': more.pop('reasons')} if 'reasons' in more else {})}}}, **more)


def look(tasks=(), chats=(), ring=None, host='claude-code', now=NOW, **fact):
    return rules(watcher.evaluate(now, host, ring or {}, dict(fact, events={str(i): t for i, t in enumerate(tasks)}, chats=list(chats))))


# ---------------------------------------------------------------- W16
def test_a_call_that_named_its_scope_wrongly_is_no_cannot_save():
    assert look([refused('SCOPE_MISMATCH')]) == set(), 'facts of an engine that gives no reason say nothing'
    assert look([refused('SCOPE_MISMATCH', reasons={})]) == set()
    for reason in ('memory_copied', 'memory_from_another_computer'):
        assert look([refused('SCOPE_MISMATCH', reasons={reason: NOW - HOUR})]) == {('W16', 'red')}
        assert look([refused('SCOPE_MISMATCH', reasons={reason: NOW - 2 * DAY})]) == set(), 'the copy was two days ago, only a wrong scope since'


def test_a_save_that_went_through_takes_it_back_whichever_chat_made_it():
    for code, more in (('SCOPE_MISMATCH', {'reasons': {'memory_copied': NOW - HOUR}}), ('MOVED_OUT', {}), ('MIGRATION_REQUIRED', {}),
                       ('RECOVERY_REQUIRED', {}), ('STORAGE_LOCATION_UNVERIFIED', {})):
        task = refused(code, **more)
        assert look([task]) == {('W16', 'red')}, code
        assert look([dict(task, saved_ms={'checkpoint': NOW - 2 * HOUR})]) == {('W16', 'red')}, 'a save from before says nothing'
        assert look([dict(task, saved_ms={'checkpoint': NOW - MIN})]) == set(), code
        other = {'chat': OTHER, 'app': 'codex', 'codes': {}, 'saved_ms': {'record': NOW - MIN}}
        assert look([task, other]) == set(), 'another chat of the project saved since'


def test_an_app_that_may_not_save_by_itself_still_saves_checkpoints():
    task = refused('CURRENT_REQUEST_CAPTURE_REQUIRED')
    assert look([task]) == {('W16', 'red')}
    assert look([dict(task, saved_ms={'checkpoint': NOW - MIN})]) == {('W16', 'red')}, 'a checkpoint says nothing about records'
    assert look([dict(task, saved_ms={'record': NOW - MIN})]) == set()
    codex = {'chat': OTHER, 'app': 'codex', 'codes': {}, 'saved_ms': {'record': NOW - MIN}}
    assert look([task, codex]) == {('W16', 'red')}, 'another app may, this one may not'


def test_files_busy_for_a_moment_are_no_trouble():
    assert look([refused('STORAGE_BUSY', count=2)]) == set()
    assert look([refused('STORAGE_BUSY', count=3)]) == {('W16', 'red')}


# ---------------------------------------------------------------- W1, W3, W17, W18
def test_a_checkpoint_that_waits_over_a_break_is_not_red():
    waiting = {'chat': CHAT, 'app': 'code', 'checkpoint_requests': {'delivered': {'count': 1, 'oldest_ms': NOW - 9 * HOUR}}}
    assert look(chats=[waiting]) == {('W1', 'amber')}, 'nobody worked since'
    working = calls(*(NOW - 40 * MIN + i * 4 * MIN for i in range(10)))
    since = dict(waiting, checkpoint_requests={'delivered': {'count': 1, 'oldest_ms': NOW - 41 * MIN}})
    assert ('W1', 'red') in look(chats=[since], ring=working)


def test_a_turn_that_ran_out_is_told_only_when_a_save_was_refused():
    ran_out = {'chat': CHAT, 'app': 'code', 'lease': {'fence': 3, 'expires_ms': NOW - 20 * MIN, 'live': False}}
    assert look(chats=[ran_out], ring=calls(NOW - 5 * MIN, NOW - MIN)) == set(), 'checkpoints need no turn'
    task = refused('FENCE_EXPIRED', at=NOW - 10 * MIN)
    assert look([task]) == {('W3', 'amber')}
    assert look([dict(task, saved_ms={'record': NOW - MIN})]) == set(), 'it took a new turn and saved'


def test_a_save_ends_a_row_of_refusals():
    task = {'chat': CHAT, 'app': 'code', 'codes': {}, 'recent': [{'code': 'VALIDATION_ERROR', 'operation': 'commit_memory', 'at_ms': NOW - i * MIN}
                                                                for i in (2, 3, 4)]}
    fact = {'events': {'t': task}}
    counted = {'refusals': {'t': 12}}
    assert rules(watcher.evaluate(NOW, 'claude-code', {}, fact, counted)) == {('W17', 'red')}
    task['saved_ms'] = {'record': NOW - MIN}
    assert rules(watcher.evaluate(NOW, 'claude-code', {}, fact, counted)) == set()
    task['saved_ms'] = {'record': NOW - DAY}
    assert rules(watcher.evaluate(NOW, 'claude-code', {}, fact, counted)) == {('W17', 'red')}


def test_a_break_is_no_quiet_time():
    chat = {'chat': CHAT, 'app': 'code', 'last_request_ms': NOW - 5 * HOUR}
    before_and_after = calls(*(NOW - 5 * HOUR + (i + 1) * MIN for i in range(10)), *(NOW - 10 * MIN + i * MIN for i in range(10)))
    assert look(chats=[chat], ring=before_and_after) == set(), 'twenty minutes of work around a break of four hours'
    steady = calls(*(NOW - 42 * MIN + i * 2 * MIN for i in range(20)))
    assert look(chats=[chat], ring=steady) == {('W18', 'amber')}
    saved = dict(chat, last_checkpoint={'created': moment(NOW - 10 * MIN), 'empty': []})
    assert look(chats=[saved], ring=steady) == set(), 'the chat saved by itself ten minutes ago'


def test_what_the_engine_measured_decides_when_it_is_known():
    chat = {'chat': CHAT, 'app': 'code', 'last_request_ms': NOW - 50 * MIN}
    slow, fast = calls(*(NOW - 42 * MIN + i * 2 * MIN for i in range(20))), calls(*(NOW - 5 * MIN + i * 10000 for i in range(20)))
    assert look(chats=[dict(chat, work={'tools': 20, 'grown': 9000, 'step': 40000})], ring=slow) == set(), 'little was added: nothing is due'
    assert look(chats=[dict(chat, work={'tools': 20, 'grown': 80000, 'step': 40000})], ring=fast) == {('W18', 'amber')}, 'twice what it asks after'
    assert look(chats=[dict(chat, work={'tools': 60})], ring=fast) == {('W18', 'amber')}, 'sixty steps and never asked'
    assert look(chats=[dict(chat, work={'tools': 25})], ring=fast) == set()
    asked = dict(chat, work={'tools': 60}, checkpoint_requests={'delivered': {'count': 1, 'oldest_ms': NOW - 50 * MIN}})
    assert ('W18', 'amber') not in look(chats=[asked], ring=slow), 'it was asked: that is told by W1'


# ---------------------------------------------------------------- two minutes
def test_what_settles_by_itself_leaves_nothing_behind(tmp_path, project):
    data, key = tmp_path / 'data', hook_outcomes.project_key(str(project))
    waiting, stuck = watcher._flag('W1', 'red', CHAT, age_ms=HOUR), watcher._flag('W16', 'red', CHAT, code='MOVED_OUT')
    tell = lambda flags, at: [(f['rule'], f['first_ms']) for f in watcher.apply(data, 'claude-code', key, flags, at, settle_ms=watcher.SETTLE_MS)]  # noqa: E731
    assert tell([waiting, stuck], NOW) == [('W16', NOW)], 'what does not settle is told at once'
    assert tell([waiting, stuck], NOW + MIN) == [('W16', NOW)]
    assert tell([stuck], NOW + 90000) == [('W16', NOW)], 'answered: gone'
    assert tell([waiting, stuck], NOW + 100000) == [('W16', NOW)], 'a new one starts anew'
    assert [e['rule'] for e in watcher.read_log(data, now_ms=NOW + 2 * MIN) if e.get('rule')] == ['W16'], 'and the history never heard of it'
    assert tell([waiting, stuck], NOW + 100000 + 2 * MIN) == [('W1', NOW + 100000), ('W16', NOW)]
    assert tell([waiting, stuck], NOW + 100000 + 3 * MIN) == [('W1', NOW + 100000), ('W16', NOW)]
    assert tell([], NOW + 10 * MIN) == []
    assert not [path for path in (data / 'watch' / 'flags').rglob('*') if path.is_file() and 'waiting' in path.read_text()]
    assert watcher.SETTLES < set(watcher.RULES) and 'W16' not in watcher.SETTLES


def test_the_minute_check_waits_too(tmp_path, project):
    data, state = tmp_path / 'data', {'projects': {str(project): {'hosts': ['claude-code']}}}
    facts = {'format': 1, 'chats': [{'chat': CHAT, 'app': 'code', 'checkpoint_requests': {'delivered': {'count': 1, 'oldest_ms': NOW - HOUR}}}]}
    (project / 'project_memory' / 'runtime' / 'watch-facts.json').write_text(json.dumps(facts))
    seen = lambda at: [f['rule'] for f in watcher.check_all(data, state, now_ms=at)[str(project)]['claude-code']]  # noqa: E731
    assert seen(NOW) == [] and seen(NOW + MIN) == [] and seen(NOW + 2 * MIN) == ['W1']


# ---------------------------------------------------------------- words
ENGINE_WORDS = re.compile(r'\b(lease|fence|captur\w*|hooks? events?|index|promot\w*|disposition|compact\w*|readback|payload|context|token\w*|'
                          r'episode|scope|revision|generation|vector\w*|fingerprint\w*|provisional\w*|tidy-up\w*|ledger|mutation)\b', re.I)
SEEN = {
    'W1': [{'age_ms': 40 * MIN, 'tool_calls': 12}, {'age_ms': 9 * HOUR, 'tool_calls': 0}], 'W2': [{'messages_since': 1}, {'messages_since': 3}],
    'W3': [{'code': 'FENCE_EXPIRED', 'count': 2}], 'W4': [{'waiting_messages': 1}, {'waiting_messages': 14}],
    'W5': [{'kinds': [{'kind': 'embedding', 'waiting': 3, 'age_ms': 2 * HOUR}]}, {'waiting': 4, 'age_ms': 3 * DAY}, {'failed': 5},
           {'kinds': [{'kind': k, 'waiting': 1, 'age_ms': HOUR} for k in watcher.JOB_KINDS], 'failed_7d': {'embedding': 4}}],
    'W6': [{'reason': 'request_select'}], 'W7': [{'event': 'Stop', 'stopped': 1}, {'event': 'Stop', 'stopped': 5, 'in_a_row': 3}],
    'W8': [{'grown_bytes': 60000, 'quiet_ms': 25 * MIN}], 'W9': [{'other_project': 'a' * 16}], 'W10': [{'age_ms': 3 * HOUR}],
    'W11': [{'record': 'DEC-0004', 'status': 'superseded'}, {'kind': 'constraint_notes_rejected', 'count': 2}],
    'W12': [{'empty_fields': ['objective']}, {'empty_fields': ['objective', 'exact_next_action']}],
    'W13': [{'kind': 'catch_up_exceeded', 'needed_bytes': 300000}, {'kind': 'must_have_floor_exceeded', 'needed_bytes': 40000, 'floor_bytes': 32768},
            {'kind': 'near_ceiling', 'used_bytes': 215000, 'ceiling_bytes': 262144}, {'kind': 'recovery_refused', 'code': 'RECOVERY_BUDGET_EXCEEDED'},
            {'kind': 'budget_notes_in_a_row', 'run': 3}],
    'W14': [{'last': ['local_hook'] * 5}], 'W15': [{'age_ms': 2 * DAY}],
    'W16': [{'code': code} for code in watcher.CANNOT_SAVE + ('STORAGE_BUSY', 'STORAGE_REMOTE_UNSUPPORTED')] + [{'kind': 'claude_code_saving_off', 'open_requests': 2}],
    'W17': [{'count': 3, 'code': 'VALIDATION_ERROR'}], 'W18': [{'tool_calls': 20, 'worked_ms': 42 * MIN}, {'tool_calls': 60, 'worked_ms': 4 * MIN}],
    'W19': [{'kind': 'readback_pending', 'age_ms': 20 * MIN}, {'code': 'RECOVERY_DELIVERY_INCOMPLETE'}],
    'W20': [{'kind': k, 'age_ms': HOUR} for k in ('update', 'setup_install', 'setup_move', 'setup_uninstall', 'go_back', 'project_go_back', 'setup_run')],
    'W21': [{'ignored_values': 1, 'edited_outside': 0}, {'ignored_values': 2, 'edited_outside': 1}], 'W22': [{'age_ms': 45 * MIN}],
    'W23': [{'kind': 'asks_waiting', 'count': 1}, {'kind': 'fence_refusals', 'count': 4, 'code': 'ROOT_PRIVATE'}],
    'W24': [{'passes': 4, 'notes_decided': 42, 'days': 7}],
    'W25': [{'age_ms': 9 * DAY, 'kind': 'folder_missing'}, {'kind': 'failed'}],
}
NOTHING_MORE_TO_SAY = {'W3', 'W6', 'W9', 'W14'}


def test_every_warning_is_said_in_plain_words():
    assert set(SEEN) == set(watcher.RULES)
    for rule, (title, text) in watcher.RULES.items():
        assert title[0].isupper() and not title.endswith('.') and len(title) <= 48, title
        assert text.endswith('.') and len(text) <= 260, (rule, len(text))
        for said in (title, text):
            assert '—' not in said and not ENGINE_WORDS.search(said), (rule, said)
    assert len({title for title, _ in watcher.RULES.values()}) == len(watcher.RULES)
    for _, name, _ in watcher.AREAS:
        assert not ENGINE_WORDS.search(name) and 'ook' not in name, name


def test_what_exactly_was_seen_is_one_plain_line():
    for rule, all_seen in SEEN.items():
        for seen in all_seen:
            said = watcher.words(rule, seen)
            if rule in NOTHING_MORE_TO_SAY or seen.get('code') == 'RECOVERY_DELIVERY_INCOMPLETE':
                assert said is None, (rule, said)
                continue
            assert said and said.endswith('.') and said[0].isalnum() and len(said) <= 170, (rule, seen, said)
            assert not ENGINE_WORDS.search(said) and not re.search(r'[A-Z]{3,}_|_|—|\bNone\b', said), (rule, said)
        assert watcher.words(rule, {}) is None or rule == 'W5', rule
        assert watcher.words(rule, None) is None
    assert watcher.words('W5', SEEN['W5'][3]) == ('Waiting for an hour: one memory to get ready for search, the summary of the project, one update for a '
                                                  'chat and a backup. 4 jobs failed this week.')
    assert watcher.words('W18', SEEN['W18'][0]) == 'No checkpoint in 42 minutes of work.'
    assert watcher.words('W18', SEEN['W18'][1]) == 'No checkpoint in 60 steps.'
    assert watcher.words('W16', {'code': 'MOVED_OUT'}) == 'It was moved to another computer. To use it here again, open Move in Setup.'
    assert watcher.words('W1', SEEN['W1'][0]) == 'It was asked 40 minutes ago and went on working.'


def test_a_line_never_repeats_what_somebody_wrote():
    hostile = {'record': '<b>private</b> words', 'code': 'private words', 'kind': 'private words', 'count': 'private', 'age_ms': 'private',
               'kinds': [{'kind': 'private words', 'waiting': 3, 'age_ms': 5}], 'empty_fields': ['private words'], 'failed_7d': {'private words': 'x'}}
    for rule in watcher.RULES:
        assert 'private' not in str(watcher.words(rule, hostile)), rule


def test_a_notice_names_the_project_first(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(watcher, '_send', lambda title, body: sent.append(body))
    watcher.notify(tmp_path / 'data', 'codex', 'e' * 64, [{'rule': 'W9'}], [], NOW, name='Tide Notes')
    watcher.notify(tmp_path / 'data', 'codex', 'f' * 64, [{'rule': 'W16'}, {'rule': 'W5'}], [], NOW)
    assert sent == ['Tide Notes: One chat reaches two projects. See the control panel, Watcher.',
                    'Memory cannot save (and 1 more). See the control panel, Watcher.']
