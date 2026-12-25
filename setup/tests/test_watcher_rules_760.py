# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: five more rules, W8 for every app, W15 from the set-up time.

W17 the AI keeps getting refused; W18 automatic checkpoints went quiet; W20 long work looks stuck; W21 settings
changed outside the panel; W22 memory tools not reachable. Disposable folders; facts written by hand.
"""
import json
import os
import time

from pmsetup import hook_outcomes, watcher

NOW = 1793700000000
MIN, HOUR, DAY = 60000, 3600000, 86400000
CHAT = 'c' * 16


def rules(flags):
    return {(f['rule'], f['level']) for f in flags}


def hook(event, at_ms, session=CHAT, status='ok'):
    return {'event': event, 'status': status, 'started_at': at_ms / 1000, 'session_sha256': session}


def refusal(code, at_ms):
    return {'code': code, 'operation': 'commit_memory', 'at_ms': at_ms}


def test_w17_three_refusals_in_ten_minutes_amber_ten_red():
    task = {'chat': CHAT, 'app': 'codex', 'codes': {'VALIDATION_ERROR': {'count': 3}},
            'recent': [refusal('VALIDATION_ERROR', NOW - i * MIN) for i in range(3)]}
    fact = {'events': {'t1': task}}
    flags = watcher.evaluate(NOW, 'codex', {}, fact)
    assert rules(flags) == {('W17', 'amber')} and flags[0]['evidence'] == {'count': 3, 'code': 'VALIDATION_ERROR'}
    assert rules(watcher.evaluate(NOW, 'codex', {}, fact, {'refusals': {'t1': 12}})) == {('W17', 'red')}
    old = dict(task, recent=[refusal('VALIDATION_ERROR', NOW - 30 * MIN - i * MIN) for i in range(3)])
    assert rules(watcher.evaluate(NOW, 'codex', {}, {'events': {'t1': old}})) == set(), 'older than 10 minutes'


def test_w17_leaves_refusals_other_rules_speak_for():
    task = {'chat': CHAT, 'app': 'codex', 'codes': {},
            'recent': [refusal(code, NOW - MIN) for code in ('REQUEST_CAPTURE_PENDING', 'MOVED_OUT', 'CONTEXT_INCOMPLETE')]}
    assert ('W17', 'amber') not in rules(watcher.evaluate(NOW, 'codex', {}, {'events': {'t1': task}}))


def test_w17_red_is_counted_over_time(tmp_path):
    data = tmp_path / 'data'
    key = 'a1' * 32

    def fact(total):
        return {'events': {'t1': {'chat': CHAT, 'codes': {'VALIDATION_ERROR': {'count': total},
                                                          'FENCE_EXPIRED': {'count': 50}}}}}

    assert watcher._refusal_counts(data, key, fact(2), NOW - 12 * MIN) == {'t1': 0}
    assert watcher._refusal_counts(data, key, fact(5), NOW - 6 * MIN) == {'t1': 3}
    assert watcher._refusal_counts(data, key, fact(15), NOW) == {'t1': 13}, 'since 12 minutes ago, the closest kept point'
    assert watcher._refusal_counts(data, key, fact(15), NOW + 30 * MIN) == {'t1': 0}, 'a quiet half hour'


def test_w18_twenty_tool_calls_and_half_an_hour_with_no_request():
    ring = {'PostToolUse': [hook('PostToolUse', NOW - 40 * MIN + i * 2 * MIN) for i in range(20)]}
    chat = {'chat': CHAT, 'app': 'codex', 'last_request_ms': NOW - 45 * MIN}
    flags = watcher.evaluate(NOW, 'codex', ring, {'chats': [chat]})
    assert rules(flags) == {('W18', 'amber')} and flags[0]['evidence']['tool_calls'] == 20
    assert rules(watcher.evaluate(NOW, 'codex', ring, {'chats': [chat], 'settings': {'checkpoints_on': False}})) == set()
    asked = dict(chat, last_request_ms=NOW - 10 * MIN)
    assert rules(watcher.evaluate(NOW, 'codex', ring, {'chats': [asked]})) == set(), 'asked 10 minutes ago'
    idle = {'PostToolUse': [hook('PostToolUse', NOW - 5 * HOUR + i * MIN) for i in range(20)]}
    assert rules(watcher.evaluate(NOW, 'codex', idle, {'chats': [chat]})) == set(), 'the chat stopped hours ago'


def test_w22_a_waiting_checkpoint_and_no_memory_call_at_all():
    ring = {'UserPromptSubmit': [hook('UserPromptSubmit', NOW - 5 * MIN)]}
    chat = {'chat': CHAT, 'app': 'codex', 'checkpoint_requests': {'delivered': {'count': 1, 'oldest_ms': NOW - 40 * MIN}}}
    flags = watcher.evaluate(NOW, 'codex', ring, {'chats': [chat], 'events': {}})
    assert ('W22', 'red') in rules(flags) and ('W1', 'amber') in rules(flags)
    called = {'t1': {'chat': CHAT, 'app': 'codex', 'last_call_ms': NOW - 20 * MIN, 'codes': {}}}
    assert ('W22', 'red') not in rules(watcher.evaluate(NOW, 'codex', ring, {'chats': [chat], 'events': called}))
    assert ('W22', 'red') not in rules(watcher.evaluate(NOW, 'codex', {}, {'chats': [chat]})), 'nobody is working'


def test_w21_settings_changed_outside_the_panel():
    fact = {'settings': {'invalid': ['continuity.enabled'], 'outside_edits': ['continuity.checkpoint_target_bytes'],
                         'checkpoints_on': True}}
    flags = watcher.evaluate(NOW, 'codex', {}, fact)
    assert rules(flags) == {('W21', 'amber')} and flags[0]['evidence'] == {'ignored_values': 1, 'edited_outside': 1}
    assert rules(watcher.evaluate(NOW, 'codex', {}, {'settings': {'invalid': [], 'outside_edits': []}})) == set()


def project(tmp_path, name='Greenery'):
    root = tmp_path.resolve() / name
    (root / 'project_memory' / 'runtime').mkdir(parents=True)
    (root / 'project_memory' / 'scripts').mkdir()
    (root / 'project_memory' / 'scripts' / 'memory_v62.py').write_text("VERSION = '7.5.0'\n")
    return root


def test_w20_long_work_left_part_way(tmp_path):
    root = project(tmp_path)
    now = int(time.time() * 1000)
    running = {'operation': {'mode': 'install', 'state': 'running', 'started': (now - 40 * MIN) / 1000}}
    assert [(f['level'], f['evidence']['kind']) for f in watcher._long_work(running, root, now)] == [('amber', 'setup_install')]
    stuck = {'operation': {'mode': 'install', 'state': 'running', 'started': (now - 2 * DAY) / 1000}}
    assert watcher._long_work(stuck, root, now)[0]['level'] == 'red'
    assert watcher._long_work({'operation': {'state': 'ready_for_host_activation', 'started': 0}}, root, now) == []
    journal = root / 'project_memory' / 'runtime' / 'upgrade-7.6.0.json'
    journal.write_text(json.dumps({'state': 'backing_up'}))
    os.utime(journal, ((now - 20 * MIN) / 1000, (now - 20 * MIN) / 1000))
    (root / 'project_memory' / 'runtime' / 'upgrade-7.0.0.json').write_text(json.dumps({'state': 'backing_up'}))
    found = watcher._long_work({}, root, now)
    assert [(f['level'], f['evidence']['kind']) for f in found] == [('amber', 'update')], 'the older journal is moot'
    journal.write_text(json.dumps({'state': 'complete'}))
    assert watcher._long_work({}, root, now) == []


def test_w8_for_codex_between_hooks(tmp_path):
    data = tmp_path / 'data'
    key = 'b2' * 32
    transcript = tmp_path / 'rollout.jsonl'
    transcript.write_text('x' * 100)
    now = int(time.time() * 1000)
    event = {'session_id': 'thread-1', 'transcript_path': str(transcript)}
    session = hook_outcomes.session_digest('codex', 'thread-1')
    watcher._transcripts(data, key, session, event, now - 20 * MIN, 'codex')
    transcript.write_text('x' * 80000)
    os.utime(transcript, (now / 1000, now / 1000))
    flags = watcher._silent_now(data, key, 'codex', now)
    assert [(f['rule'], f['chat']) for f in flags] == [('W8', session)]
    assert watcher._silent_now(data, key, 'claude-code', now) == [], 'only the app the chat belongs to'


def test_w15_counts_from_when_setup_set_the_project_up(tmp_path):
    data = tmp_path / 'data'
    root = project(tmp_path)
    state = {'projects': {str(root): {'hosts': ['codex'], 'set_up_ms': {'codex': NOW - 4 * DAY}}}}
    flags = watcher.check_all(data, state, now_ms=NOW)[str(root)]['codex']
    assert ('W15', 'red') in {(f['rule'], f['level']) for f in flags}, 'set up 4 days ago, never heard from'


def test_setup_records_when_it_set_a_project_up(tmp_path, monkeypatch):
    from pmsetup import project_links
    root = project(tmp_path)
    state = {}
    monkeypatch.setattr(project_links, 'current_entry', lambda project: (None, None), raising=False)
    try:
        project_links.remember_project(state, root, 'codex')
    except Exception:  # noqa: BLE001 - the rest of remember_project needs a real project; the time comes first
        pass
    first = state['projects'][str(root)]['set_up_ms']['codex']
    assert abs(first - time.time() * 1000) < 60000
    try:
        project_links.remember_project(state, root, 'codex')
    except Exception:  # noqa: BLE001
        pass
    assert state['projects'][str(root)]['set_up_ms']['codex'] == first, 'set up again keeps the first time'


def test_every_new_rule_has_a_tile_and_plain_words():
    for rule in ('W17', 'W18', 'W20', 'W21', 'W22'):
        title, fix = watcher.RULES[rule]
        assert title and fix and '—' not in title + fix
        assert any(rule in rules for _, _, rules in watcher.AREAS)


def test_cowork_projects_are_checked_from_their_own_chats(tmp_path):
    """7.6.0: Setup's checks never included Cowork, so a Cowork-only project could never show a flag."""
    data = tmp_path / 'data'
    root = project(tmp_path)
    cowork_chat, codex_chat = 'a' * 16, 'b' * 16
    facts = {'format': 1, 'chats': [
        {'chat': cowork_chat, 'app': 'cowork', 'last_checkpoint': {'empty': ['objective']}},
        {'chat': codex_chat, 'app': 'codex', 'last_checkpoint': {'empty': ['exact_next_action']}}]}
    (root / 'project_memory' / 'runtime' / 'watch-facts.json').write_text(json.dumps(facts))
    state = {'projects': {str(root): {'hosts': ['codex', 'cowork'],
                                      'set_up_ms': {'codex': NOW - 4 * DAY, 'cowork': NOW - 4 * DAY}}}}
    out = watcher.check_all(data, state, now_ms=NOW)[str(root)]
    assert [(f['rule'], f['chat']) for f in out['cowork']] == [('W12', cowork_chat)], 'no W15: Cowork has no hooks'
    assert ('W12', codex_chat) in [(f['rule'], f['chat']) for f in out['codex']]
    assert ('W12', cowork_chat) not in [(f['rule'], f['chat']) for f in out['codex']]
