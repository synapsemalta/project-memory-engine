# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.5.0: the live rule watcher, Setup's half.

Synthetic outcome rings and facts files only (shapes of real incidents: IDs, codes and times, never text). Each rule
fires at its amber and red marks and stays quiet below; flags clear themselves; the size fixes raise one step at a
time within their caps; notifications are rate-limited; switches turn everything off; nothing in a flag file, the
log or an export is prompt text, a path or a name; a watcher failure never reaches a hook.
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pmsetup import watcher  # noqa: E402
from pmsetup import hook_outcomes  # noqa: E402

NOW = 1793700000000
MIN, HOUR, DAY = 60000, 3600000, 86400000
CHAT = hashlib.sha256(b'claude-code:fixture-chat').hexdigest()[:16]
OTHER = hashlib.sha256(b'claude-code:other-chat').hexdigest()[:16]


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv('PROJECT_MEMORY_WATCH_NOTIFY', 'off')
    folder = tmp_path.resolve() / 'data'
    folder.mkdir()
    return folder


@pytest.fixture
def project(tmp_path):
    root = tmp_path.resolve() / 'Project'
    (root / 'project_memory' / 'runtime').mkdir(parents=True)
    return root


def entry(event, at_ms, status='ok', session=CHAT, **extra):
    return {'id': os.urandom(6).hex(), 'event': event, 'started_at': at_ms / 1000, 'status': status,
            'session_sha256': session, **extra}


def chat(**extra):
    return {'chat': CHAT, 'app': 'code', 'task': 'a' * 16, 'updated_ms': NOW, **extra}


def rules(flags):
    return {(f['rule'], f['level']) for f in flags}


# ---------------------------------------------------------------- the rules, one by one
def test_w1_checkpoint_request_amber_then_red_and_quiet_before():
    def at(age, tools=0):
        rings = {'PostToolUse': [entry('PostToolUse', NOW - age + 1000 * i) for i in range(tools)]}
        fact = {'chats': [chat(checkpoint_requests={'requested': {'count': 1, 'oldest_ms': NOW - age}})]}
        return rules(watcher.evaluate(NOW, 'claude-code', rings, fact))
    assert at(5 * MIN) == set()
    assert ('W1', 'amber') in at(5 * MIN, tools=3)
    assert ('W1', 'amber') in at(11 * MIN)
    assert ('W1', 'amber') in at(31 * MIN), '8.2.0: the clock alone is not red, the person may have taken a break'
    assert ('W1', 'amber') in at(5 * MIN, tools=20), 'fast work, but only for five minutes'
    assert ('W1', 'red') in at(11 * MIN, tools=20)


def test_w2_compaction_without_recovery_after_two_messages_and_w10_after_two_hours():
    fact = {'chats': [chat(recovery_due=True, recovery={'state': 'open', 'created_ms': NOW - 30 * MIN})]}
    one = {'UserPromptSubmit': [entry('UserPromptSubmit', NOW - 20 * MIN)]}
    two = {'UserPromptSubmit': [entry('UserPromptSubmit', NOW - 20 * MIN), entry('UserPromptSubmit', NOW - 10 * MIN)]}
    assert rules(watcher.evaluate(NOW, 'claude-code', one, fact)) == set()
    assert ('W2', 'red') in rules(watcher.evaluate(NOW, 'claude-code', two, fact))
    old = {'chats': [chat(recovery_due=True, recovery={'state': 'open', 'created_ms': NOW - 3 * HOUR})]}
    assert ('W10', 'amber') in rules(watcher.evaluate(NOW, 'claude-code', {}, old))
    done = {'chats': [chat(recovery_due=False, recovery={'state': 'prepared', 'created_ms': NOW - 3 * HOUR})]}
    assert rules(watcher.evaluate(NOW, 'claude-code', two, done)) == set()


def test_w3_a_save_refused_because_the_turn_ran_out():
    fact = {'chats': [chat(lease={'fence': 3, 'expires_ms': NOW - 20 * MIN, 'live': False})]}
    rings = {'PostToolUse': [entry('PostToolUse', NOW - 5 * MIN)]}
    assert rules(watcher.evaluate(NOW, 'claude-code', rings, fact)) == set(), '8.2.0: the clock alone is no trouble, checkpoints need no turn'
    refusals = {'events': {'t': {'chat': CHAT, 'codes': {'FENCE_EXPIRED': {'count': 2, 'last_ms': NOW - MIN,
                                                                          'operations': ['checkpoint_task']}}}}}
    assert ('W3', 'amber') in rules(watcher.evaluate(NOW, 'claude-code', {}, refusals))


def test_w4_only_when_waiting_messages_block_a_save_never_for_read_only_messages():
    pending = {'chats': [chat(pending_input={'count': 4, 'oldest_ms': NOW - 5 * MIN})]}
    # Messages left pending on purpose (read-only questions, 7.4.0) and no save tried: no flag.
    assert rules(watcher.evaluate(NOW, 'claude-code', {}, pending)) == set()
    blocked = dict(pending, events={'t': {'chat': CHAT, 'codes': {'REQUEST_CAPTURE_PENDING': {
        'count': 1, 'last_ms': NOW - MIN, 'operations': ['commit_memory']}}}})
    assert ('W4', 'amber') in rules(watcher.evaluate(NOW, 'claude-code', {}, blocked))
    many = dict(blocked, chats=[chat(pending_input={'count': 12, 'oldest_ms': NOW - 5 * MIN})])
    assert ('W4', 'red') in rules(watcher.evaluate(NOW, 'claude-code', {}, many))


def test_w5_jobs_waiting_an_hour_amber_a_day_red():
    hour = {'jobs': {'queued': {'count': 2, 'oldest_ms': NOW - 2 * HOUR, 'max_attempts': 1}}}
    day = {'jobs': {'retry_wait': {'count': 2, 'oldest_ms': NOW - 2 * DAY, 'max_attempts': 4}}}
    fresh = {'jobs': {'queued': {'count': 2, 'oldest_ms': NOW - 5 * MIN, 'max_attempts': 0}}}
    assert ('W5', 'amber') in rules(watcher.evaluate(NOW, 'codex', {}, hour))
    assert ('W5', 'red') in rules(watcher.evaluate(NOW, 'codex', {}, day))
    assert rules(watcher.evaluate(NOW, 'codex', {}, fresh)) == set()


def test_w6_a_reopen_without_a_message_just_before_it():
    fact = {'events': {'t': {'chat': CHAT, 'lifecycle': [{'kind': 'request_reopened', 'at_ms': NOW - 10 * MIN,
                                                          'reason': 'request_select'}]}}}
    assert ('W6', 'amber') in rules(watcher.evaluate(NOW, 'claude-code', {}, fact))
    asked = {'UserPromptSubmit': [entry('UserPromptSubmit', NOW - 11 * MIN)]}
    assert rules(watcher.evaluate(NOW, 'claude-code', asked, fact)) == set()


def test_w7_timeouts_two_amber_five_or_three_in_a_row_red():
    def ring(statuses):
        return {'Stop': [entry('Stop', NOW - (len(statuses) - i) * MIN, s) for i, s in enumerate(statuses)]}
    assert ('W7', 'amber') in rules(watcher.evaluate(NOW, 'codex', ring(['timeout', 'ok', 'host_stopped', 'ok']), {}))
    assert ('W7', 'red') in rules(watcher.evaluate(NOW, 'codex', ring(['ok', 'timeout', 'timeout', 'host_stopped']), {}))
    assert rules(watcher.evaluate(NOW, 'codex', ring(['ok', 'timeout', 'ok']), {})) == set()


def test_w11_a_rule_dropped_near_a_tidy_up_but_never_the_persons_own_retirement():
    pass_at = NOW - HOUR
    by_chat = {'tidy_up': {'passes': [{'state': 'done', 'at_ms': pass_at}]},
               'rules': {'changed_7d': [{'kind': 'decision', 'id': 'DEC-0004', 'status': 'superseded',
                                         'at_ms': pass_at + MIN, 'by_app': 'code', 'by_chat': CHAT}]}}
    assert ('W11', 'red') in rules(watcher.evaluate(NOW, 'claude-code', {}, by_chat))
    by_person = {'tidy_up': by_chat['tidy_up'], 'rules': {'changed_7d': [dict(by_chat['rules']['changed_7d'][0],
                                                                              by_app='panel')]}}
    assert rules(watcher.evaluate(NOW, 'claude-code', {}, by_person)) == set()
    notes = {'tidy_up': {'passes': [], 'constraints_rejected_7d': 2}}
    assert ('W11', 'amber') in rules(watcher.evaluate(NOW, 'claude-code', {}, notes))


def test_w12_empty_checkpoint_fields():
    fact = {'chats': [chat(last_checkpoint={'created': '2026-11-03T17:00:00Z', 'empty': ['exact_next_action']})]}
    flags = watcher.evaluate(NOW, 'claude-code', {}, fact)
    assert ('W12', 'amber') in rules(flags)
    assert flags[0]['evidence']['empty_fields'] == ['exact_next_action']


def test_w13_red_at_a_refusal_amber_near_the_ceiling_and_for_notes_in_a_row():
    def task(**extra):
        return {'events': {'t': {'chat': CHAT, **extra}}}
    over = task(size=[{'kind': 'catch_up_exceeded', 'at_ms': NOW - MIN, 'needed_bytes': 300000}])
    floor = task(size=[{'kind': 'must_have_floor_exceeded', 'at_ms': NOW - MIN, 'needed_bytes': 40000, 'floor_bytes': 32768}])
    near = task(size=[{'kind': 'catch_up_near_ceiling', 'at_ms': NOW - MIN, 'used_bytes': 215000, 'ceiling_bytes': 262144}])
    notes = task(budget_notes={'run': 3, 'last_ms': NOW - MIN})
    refused = task(codes={'RECOVERY_BUDGET_EXCEEDED': {'count': 1, 'last_ms': NOW - MIN, 'operations': ['prepare_context']}})
    assert ('W13', 'red') in rules(watcher.evaluate(NOW, 'claude-code', {}, over))
    assert ('W13', 'red') in rules(watcher.evaluate(NOW, 'claude-code', {}, floor))
    assert ('W13', 'red') in rules(watcher.evaluate(NOW, 'claude-code', {}, refused))
    assert ('W13', 'amber') in rules(watcher.evaluate(NOW, 'claude-code', {}, near))
    assert ('W13', 'amber') in rules(watcher.evaluate(NOW, 'claude-code', {}, notes))
    assert rules(watcher.evaluate(NOW, 'claude-code', {}, task(budget_notes={'run': 2, 'last_ms': NOW}))) == set()


def test_w14_five_calls_that_did_nothing():
    ring = {'UserPromptSubmit': [entry('UserPromptSubmit', NOW - i * MIN, 'deferred', error_code='local_hook') for i in range(5)]}
    assert ('W14', 'red') in rules(watcher.evaluate(NOW, 'codex', ring, {}))
    ring['UserPromptSubmit'].append(entry('UserPromptSubmit', NOW, 'ok', engine_code='prompt_recorded'))
    assert ('W14', 'red') not in rules(watcher.evaluate(NOW, 'codex', ring, {}))


def test_w16_and_w19_from_closed_codes_and_a_readback_left_waiting():
    cannot = {'events': {'t': {'chat': CHAT, 'codes': {'STORAGE_LOCATION_UNVERIFIED': {'count': 1, 'last_ms': NOW - MIN, 'operations': ['commit_memory']}}}}}
    assert ('W16', 'red') in rules(watcher.evaluate(NOW, 'claude-code', {}, cannot))
    moved = {'events': {'t': {'chat': CHAT, 'codes': {'MOVED_OUT': {'count': 1, 'last_ms': NOW - MIN, 'operations': ['commit_memory']}}}}}
    assert ('W16', 'red') in rules(watcher.evaluate(NOW, 'claude-code', {}, moved))
    readback = {'chats': [chat(checkpoint_requests={'saved': {'count': 1, 'oldest_ms': NOW - 20 * MIN}})]}
    assert ('W19', 'red') in rules(watcher.evaluate(NOW, 'claude-code', {}, readback))
    delivery = {'events': {'t': {'chat': CHAT, 'codes': {'RECOVERY_DELIVERY_INCOMPLETE': {'count': 1, 'last_ms': NOW - MIN, 'operations': ['prepare_context']}}}}}
    assert ('W19', 'red') in rules(watcher.evaluate(NOW, 'claude-code', {}, delivery))


def test_flags_of_another_apps_chat_stay_with_that_app():
    fact = {'chats': [dict(chat(), app='codex', checkpoint_requests={'requested': {'count': 1, 'oldest_ms': NOW - HOUR}})]}
    assert rules(watcher.evaluate(NOW, 'claude-code', {}, fact)) == set()
    assert ('W1', 'amber') in rules(watcher.evaluate(NOW, 'codex', {}, fact))


# ---------------------------------------------------------------- the context only Setup knows
def test_w9_one_chat_two_projects_and_w8_a_transcript_growing_without_hooks(data, project, tmp_path):
    key_a, key_b = 'a' * 64, 'b' * 64
    event = {'session_id': 'fixture-chat'}
    assert watcher._sessions(data, 'claude-code', key_a, CHAT, NOW) == []
    flags = watcher._sessions(data, 'claude-code', key_b, CHAT, NOW + MIN)
    assert [(f['rule'], f['level']) for f in flags] == [('W9', 'red')]
    transcript = tmp_path / 'other-chat.jsonl'
    transcript.write_text('x' * 1000)
    watcher._transcripts(data, key_a, OTHER, {'transcript_path': str(transcript)}, NOW - 30 * MIN)
    with transcript.open('a') as stream:
        stream.write('y' * 60000)
    os.utime(transcript, (NOW / 1000, NOW / 1000))
    flags = watcher._transcripts(data, key_a, CHAT, event, NOW)
    assert [(f['rule'], f['level'], f['chat']) for f in flags] == [('W8', 'red', OTHER)]
    stored = json.dumps(str(transcript))[1:-1]           # as JSON writes it: Windows' backslashes doubled (a hosted test run)
    raw = (data / 'watch' / 'transcripts.json').read_text()
    assert stored in raw                                  # remembered privately, never in a flag or the log
    watcher.apply(data, 'claude-code', key_a, watcher.evaluate(NOW, 'claude-code', {}, {}, {'extra_flags': flags}), NOW)
    log = (data / 'watch' / 'log.jsonl').read_text()
    assert stored not in log and str(transcript) not in log


def test_w23_asks_waiting_and_repeated_fence_refusals_only_watched(data, project, monkeypatch):
    from pmsetup import project_access
    sys.path.insert(0, str(ROOT / 'cowork-server'))
    import project_memory_cowork_dispatch as dispatch
    for i in range(3):
        dispatch.record_read(data, project, 'cursor', 'search:cursor:x', 'search_memory', False,
                             now=(NOW - i * MIN) / 1000, code='NOT_ALLOWED_FOR_APP')
    flags = watcher._fences(data, project, NOW, {})
    assert [(f['rule'], f['level'], f['evidence']['kind']) for f in flags] == [('W23', 'amber', 'fence_refusals')]
    reads = json.loads(project_access.read_log_path(data, project).read_text())['reads']
    assert {r['code'] for r in reads} == {'NOT_ALLOWED_FOR_APP'}
    dispatch.record_read(data, project, 'cursor', 'search:cursor:x', 'search_memory', True, now=NOW / 1000, code='IGNORED')
    assert 'code' not in json.loads(project_access.read_log_path(data, project).read_text())['reads'][-1]


# ---------------------------------------------------------------- flags, log, switches
def test_apply_keeps_first_seen_counts_and_clears_flags_that_pass_again(data):
    key = 'c' * 64
    red = [watcher._flag('W1', 'red', CHAT, age_ms=40 * MIN)]
    watcher.apply(data, 'claude-code', key, red, NOW)
    merged = watcher.apply(data, 'claude-code', key, red, NOW + MIN)
    assert merged[0]['first_ms'] == NOW and merged[0]['last_ms'] == NOW + MIN and merged[0]['count'] == 2
    assert watcher.apply(data, 'claude-code', key, [], NOW + 2 * MIN) == []
    changes = [(l['change'], l.get('rule')) for l in watcher.read_log(data, now_ms=NOW + 3 * MIN) if l.get('rule')]
    assert changes == [('new', 'W1'), ('cleared', 'W1')]


def test_nothing_on_disk_is_text_a_path_or_a_name(data, project):
    key = hook_outcomes.project_key(str(project))
    hostile = watcher._flag('W12', 'amber', CHAT, empty_fields=['objective'], note='private words here',
                            path=str(project), name='Secret Project', nested={'text': 'more words', 'n': 3})
    watcher.apply(data, 'claude-code', key, [hostile], NOW)
    for path in (data / 'watch').rglob('*'):
        if path.is_file():
            raw = path.read_text()
            for private in ('private words', str(project), 'Secret Project', 'more words'):
                # also as JSON writes it, or a Windows path (backslashes doubled) would never be found
                assert private not in raw and json.dumps(private)[1:-1] not in raw, (path.name, private)
    exported = json.dumps(watcher.export(data, now_ms=NOW))
    assert CHAT not in exported and key[:16] not in exported


def test_switches_turn_the_watcher_off_whole_per_project_and_per_rule(data, project):
    key = hook_outcomes.project_key(str(project))
    flags = [watcher._flag('W1', 'red', CHAT), watcher._flag('W12', 'amber', CHAT)]
    watcher.save_settings(data, {'rules': {'W12': False}})
    assert [f['rule'] for f in watcher.apply(data, 'claude-code', key, flags, NOW)] == ['W1']
    watcher.save_settings(data, {'projects': {watcher.project_digest(key): False}})
    assert watcher.apply(data, 'claude-code', key, flags, NOW) == []
    watcher.save_settings(data, {'projects': {watcher.project_digest(key): True}, 'enabled': False})
    assert watcher.after_hook(data, 'claude-code', project, str(project), key, 'Stop', {}, {}) is None
    with pytest.raises(ValueError):
        watcher.save_settings(data, {'rules': {'W99': True}})
    assert watcher.settings(data)['share'] is False                     # sharing stays off unless chosen


def test_a_watcher_failure_never_reaches_the_hook(data, project, monkeypatch):
    key = hook_outcomes.project_key(str(project))
    (project / 'project_memory' / 'runtime' / 'watch-facts.json').write_text('{not json')
    monkeypatch.setattr(watcher, 'evaluate', lambda *a, **k: 1 / 0)
    assert watcher.after_hook(data, 'codex', project, str(project), key, 'Stop', {}, {}) is None
    assert [l['change'] for l in watcher.read_log(data)] == ['watcher_error']


# ---------------------------------------------------------------- size fixes
def test_w13_raises_one_step_at_a_time_two_a_day_never_past_the_maximum(data, project):
    key = hook_outcomes.project_key(str(project))
    over = lambda at: [watcher._flag('W13', 'red', CHAT, kind='catch_up_exceeded', needed_bytes=300000, at_ms=at)]
    watcher.apply(data, 'claude-code', key, over(NOW), NOW, project_root=project)
    assert watcher.raised_limits(data, project)['catch_up_max_bytes']['value'] == 327680
    watcher.apply(data, 'claude-code', key, [], NOW + MIN, project_root=project)          # it passes again
    watcher.apply(data, 'claude-code', key, over(NOW + 2 * MIN), NOW + 2 * MIN, project_root=project)
    assert watcher.raised_limits(data, project)['catch_up_max_bytes']['value'] == 393216
    watcher.apply(data, 'claude-code', key, [], NOW + 3 * MIN, project_root=project)
    watcher.apply(data, 'claude-code', key, over(NOW + 4 * MIN), NOW + 4 * MIN, project_root=project)
    assert watcher.raised_limits(data, project)['catch_up_max_bytes']['value'] == 393216    # the maximum
    changes = [l['change'] for l in watcher.read_log(data, now_ms=NOW + 5 * MIN)]
    assert changes.count('raised') == 2 and 'at_maximum' in changes
    assert watcher.undo_limit(data, project, 'catch_up_max_bytes', NOW + 6 * MIN) is True
    assert watcher.raised_limits(data, project) == {}


def test_daily_cap_and_the_persons_own_catch_up_size(data, project):
    for i in range(2):
        assert watcher.raise_limit(data, project, 'must_have_floor_bytes', NOW + i)
    assert watcher.raise_limit(data, project, 'must_have_floor_bytes', NOW + 2) is None        # at the maximum
    assert watcher.raised_limits(data, project)['must_have_floor_bytes']['value'] == 65536
    assert watcher.undo_limit(data, project, 'must_have_floor_bytes', NOW + 3)
    assert watcher.raised_limits(data, project) == {}
    assert watcher.raise_limit(data, project, 'must_have_floor_bytes', NOW + 4) is None        # 2 raises today already
    assert 'daily_cap' in [l['change'] for l in watcher.read_log(data, now_ms=NOW + 5)]
    assert watcher.raise_limit(data, project, 'must_have_floor_bytes', NOW + DAY + 5)['to_bytes'] == 49152
    other = project.parent / 'Other'
    (other / 'project_memory').mkdir(parents=True)
    (other / 'project_memory' / 'config.yaml').write_text('continuity:\n  catch_up_max_bytes: 131072\n')
    key = hook_outcomes.project_key(str(other))
    flag = [watcher._flag('W13', 'red', CHAT, kind='catch_up_exceeded', needed_bytes=300000)]
    watcher.apply(data, 'claude-code', key, flag, NOW, project_root=other)
    assert watcher.raised_limits(data, other) == {}
    assert 'not_raised' in [l['change'] for l in watcher.read_log(data, now_ms=NOW + MIN)]


def test_the_engine_reads_what_the_watcher_raised(data, project):
    watcher.raise_limit(data, project, 'catch_up_max_bytes', NOW)
    engines = sorted(ROOT.parent.glob('engine75*/codex-skills-folder/project-memory/scripts/memory_v75_watch_limits.py'))
    engines += sorted(ROOT.glob('payloads/*/codex-skills-folder/project-memory/scripts/memory_v75_watch_limits.py'))
    if not engines:
        pytest.skip('no 7.5 engine next to this Setup source')
    import importlib.util
    spec = importlib.util.spec_from_file_location('pm750_engine_limits', engines[0])
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    assert engine.LIMITS == watcher.LIMITS
    assert engine.catch_up_ceiling(project, {}, 262144, data / 'watch' / 'limits.json') == 327680


# ---------------------------------------------------------------- notifications and the light
def test_notifications_reds_only_one_per_rule_every_six_hours_three_a_day(data, monkeypatch):
    sent = []
    monkeypatch.setattr(watcher, '_send', lambda title, body: sent.append(body))
    key = 'd' * 64
    for i, rule in enumerate(('W1', 'W2', 'W9', 'W16')):
        watcher.apply(data, 'claude-code', key, [watcher._flag(rule, 'red', CHAT)], NOW + i * MIN)
        watcher.apply(data, 'claude-code', key, [], NOW + i * MIN + 1)
    watcher.apply(data, 'claude-code', key, [watcher._flag('W12', 'amber', CHAT)], NOW + 10 * MIN)
    assert len(sent) == 3
    assert all(body.endswith('See the control panel, Watcher.') for body in sent)
    watcher.save_settings(data, {'notifications': False})
    watcher.apply(data, 'claude-code', 'e' * 64, [watcher._flag('W1', 'red', CHAT)], NOW + DAY)
    assert len(sent) == 3


def test_light_and_status_line(data, project, monkeypatch):
    from pmsetup import statusline_dispatch
    key = hook_outcomes.project_key(str(project))
    (data / 'installation.json').write_text(json.dumps({'projects': {str(project): {'hosts': ['claude-code']}}}))
    raw = json.dumps({'workspace': {'project_dir': str(project)}}).encode()
    assert statusline_dispatch.memory_light(data, raw) is None                 # all is well: nothing printed
    watcher.apply(data, 'claude-code', key, [watcher._flag('W1', 'red', CHAT), watcher._flag('W12', 'amber', CHAT)], NOW)
    assert statusline_dispatch.memory_light(data, raw) == 'Memory: 1 red, 1 amber'
    watcher.mark_false_alarm(data, 'claude-code', key, 'W1', CHAT, NOW)
    assert statusline_dispatch.memory_light(data, raw) == 'Memory: 1 amber'
    watcher.save_settings(data, {'enabled': False})
    assert statusline_dispatch.memory_light(data, raw) is None


def test_a_notice_keeps_letters_of_every_language_and_nothing_that_runs(monkeypatch):
    """8.1.0: a project named with an accent was shown without that letter."""
    seen = []
    monkeypatch.delenv('PROJECT_MEMORY_WATCH_NOTIFY', raising=False)
    monkeypatch.setattr(watcher.sys, 'platform', 'darwin')
    monkeypatch.setattr(watcher.subprocess, 'Popen', lambda command, **kw: seen.append(command))
    watcher._send('Café Überfahrt', 'Ключ: 1 waits" & (do shell script "x") \\ $HOME `id`')
    script = seen[0][2]
    assert 'with title "Café Überfahrt"' in script and 'Ключ: 1 waits' in script
    assert script.count('"') == 4 and not set('\\$`&') & set(script)


# ---------------------------------------------------------------- the three moments
def test_after_hook_reads_rings_and_facts_and_writes_flags(data, project):
    key = hook_outcomes.project_key(str(project))
    ring = hook_outcomes.ring_path(data, 'claude-code', key, 'PostToolUse')
    ring.parent.mkdir(parents=True)
    ring.write_text(json.dumps({'format': 1, 'outcomes': [entry('PostToolUse', NOW - i * MIN) for i in range(4)]}))
    facts = {'format': 1, 'chats': [chat(checkpoint_requests={'requested': {'count': 1, 'oldest_ms': NOW - 40 * MIN}})]}
    (project / 'project_memory' / 'runtime' / 'watch-facts.json').write_text(json.dumps(facts))
    look = lambda at: watcher.after_hook(data, 'claude-code', project, str(project), key, 'PostToolUse',      # noqa: E731
                                         {'session_id': 'fixture-chat'}, {}, now_ms=at)
    assert look(NOW) == [] and look(NOW + MIN) == [], '8.2.0: what a chat puts right within two minutes is not told'
    assert ('W1', 'amber') in {(f['rule'], f['level']) for f in look(NOW + 2 * MIN)}
    kept = watcher.current_flags(data, 'claude-code', key)
    assert kept[0]['first_ms'] == NOW, 'since when it is so, not since when it was told'


def test_check_all_hears_nothing_for_a_day_amber_three_days_red(data, project):
    state = {'projects': {str(project): {'hosts': ['codex']}}}
    first = watcher.check_all(data, state, NOW)
    assert first[str(project)]['codex'] == []
    later = watcher.check_all(data, state, NOW + DAY + MIN)
    assert [(f['rule'], f['level']) for f in later[str(project)]['codex']] == [('W15', 'amber')]
    much = watcher.check_all(data, state, NOW + 3 * DAY + MIN)
    assert [(f['rule'], f['level']) for f in much[str(project)]['codex']] == [('W15', 'red')]
    key = hook_outcomes.project_key(str(project))
    ring = hook_outcomes.ring_path(data, 'codex', key, 'Stop')
    ring.parent.mkdir(parents=True)
    ring.write_text(json.dumps({'format': 1, 'outcomes': [entry('Stop', NOW + 3 * DAY)]}))
    heard = watcher.check_all(data, state, NOW + 3 * DAY + 2 * MIN)
    assert heard[str(project)]['codex'] == []
