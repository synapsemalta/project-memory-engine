# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: what the watcher's first flags in daily use showed.

- W5 said "Search vectors or index updates are waiting" for chat deliveries that waited, by design, for a chat's
  uncaptured message: now it names the kind, leaves out what the chores explain, and counts a week of failures.
- W7 counted two hook stops for weeks: now only the last 7 days count.
- W14 fired red when hook calls only waited for a message to be captured (W4's business).
"""
import json

from pmsetup import watcher

NOW = 1793700000000
MIN, HOUR, DAY = 60000, 3600000, 86400000


def rules(flags):
    return {(f['rule'], f['level']) for f in flags}


def entry(event, at_ms, status='ok', **extra):
    return dict({'event': event, 'status': status, 'started_at': at_ms / 1000, 'session_sha256': 'c' * 16}, **extra)


def kinds(**by_kind):
    return {'jobs': {}, 'jobs_by_kind': by_kind, 'jobs_failed_7d': {}}


def test_deliveries_left_for_their_chats_message_are_not_stuck():
    fact = kinds(continuity_delivery={'queued': {'count': 19, 'oldest_ms': NOW - 30 * DAY, 'max_attempts': 0,
                                                 'claim_expired': 0}})
    chores = {'format': 1, 'deliveries': {'waiting_for_capture': 19, 'done': 0}}
    assert rules(watcher.evaluate(NOW, 'codex', {}, fact, {'background': chores})) == set()
    # Without the chores' report (or with more waiting than it explains) they are stuck, and named.
    flags = watcher.evaluate(NOW, 'codex', {}, fact, {'background': None})
    assert rules(flags) == {('W5', 'red')}
    named = flags[0]['evidence']['kinds']
    assert named == [{'kind': 'continuity_delivery', 'waiting': 19, 'age_ms': 30 * DAY}]
    assert watcher.words('W5', flags[0]['evidence']) == 'Waiting for 30 days: 19 updates for chats.'


def test_an_update_made_after_the_report_is_not_stuck_yet():
    """8.3.0: a chat saves while another chat is open; the report that explains the waiting ones is minutes older."""
    def fact(*made):
        return dict(kinds(continuity_delivery={'queued': {'count': len(made), 'oldest_ms': min(made), 'max_attempts': 0,
                                                          'claim_expired': 0}}), deliveries_since_ms=sorted(made, reverse=True))
    old, report = NOW - 3 * DAY, NOW - 40 * MIN
    chores = {'format': 1, 'finished_at_ms': report, 'deliveries': {'waiting_for_idle_chat': 1}}
    seen = lambda facts, context=chores: rules(watcher.evaluate(NOW, 'codex', {}, facts, {'background': context}))      # noqa: E731
    assert seen(fact(old, NOW - 20 * MIN, NOW - 1 * MIN)) == set()
    assert seen(fact(old, NOW - 60 * MIN)) == {('W5', 'red')}, 'one from before the report, which does not explain it'
    late = dict(chores, finished_at_ms=NOW - 5 * DAY)
    assert seen(fact(old, NOW - 2 * DAY), late) == {('W5', 'red')}, 'no report for days: a day is long enough'
    assert seen(dict(fact(old, NOW - 20 * MIN), deliveries_since_ms='x')) == {('W5', 'red')}


def test_search_fingerprints_kept_blocked_while_search_is_off_are_not_stuck():
    fact = kinds(embedding={'blocked': {'count': 40, 'oldest_ms': NOW - 60 * DAY, 'max_attempts': 0}})
    assert rules(watcher.evaluate(NOW, 'codex', {}, fact)) == set()
    queued = kinds(embedding={'queued': {'count': 3, 'oldest_ms': NOW - 2 * DAY, 'max_attempts': 1}})
    flags = watcher.evaluate(NOW, 'codex', {}, queued)
    assert rules(flags) == {('W5', 'red')} and flags[0]['evidence']['kinds'][0]['kind'] == 'embedding'


def test_one_w5_flag_names_every_kind_and_an_expired_claim_counts():
    fact = kinds(projection_refresh={'queued': {'count': 1, 'oldest_ms': NOW - 2 * HOUR, 'max_attempts': 0}},
                 continuity_delivery={'running': {'count': 1, 'oldest_ms': NOW - 10 * MIN, 'max_attempts': 1,
                                                  'claim_expired': 1}})
    chores = {'format': 1, 'deliveries': {'waiting_for_capture': 5}}
    flags = watcher.evaluate(NOW, 'codex', {}, fact, {'background': chores})
    assert rules(flags) == {('W5', 'amber')} and len(flags) == 1
    names = {k['kind']: k for k in flags[0]['evidence']['kinds']}
    assert set(names) == {'projection_refresh', 'continuity_delivery'}
    assert names['continuity_delivery']['claim_expired'] == 1


def test_failures_count_for_a_week_only():
    old = dict(kinds(), jobs_failed_7d={})
    assert rules(watcher.evaluate(NOW, 'codex', {}, old)) == set()
    recent = dict(kinds(), jobs_failed_7d={'embedding': 2, 'projection_refresh': 1})
    flags = watcher.evaluate(NOW, 'codex', {}, recent)
    assert rules(flags) == {('W5', 'amber')} and flags[0]['evidence']['failed_7d'] == {'embedding': 2,
                                                                                         'projection_refresh': 1}


def test_a_75_engine_without_kinds_keeps_the_75_rule():
    hour = {'jobs': {'queued': {'count': 2, 'oldest_ms': NOW - 2 * HOUR, 'max_attempts': 1}}}
    assert ('W5', 'amber') in rules(watcher.evaluate(NOW, 'codex', {}, hour))


def test_w7_counts_the_last_seven_days_only():
    old = {'Stop': [entry('Stop', NOW - 13 * DAY, 'host_stopped'), entry('Stop', NOW - 13 * DAY + MIN, 'host_stopped'),
                    entry('Stop', NOW - HOUR)]}
    assert rules(watcher.evaluate(NOW, 'codex', old, {})) == set()
    recent = {'Stop': [entry('Stop', NOW - 2 * HOUR, 'timeout'), entry('Stop', NOW - HOUR, 'host_stopped'),
                       entry('Stop', NOW - MIN)]}
    assert ('W7', 'amber') in rules(watcher.evaluate(NOW, 'codex', recent, {}))


def test_w14_leaves_messages_waiting_for_capture_to_w4():
    ring = {'UserPromptSubmit': [entry('UserPromptSubmit', NOW - i * MIN, 'ok', engine_code='deferred_unverified')
                                 for i in range(5)]}
    assert ('W14', 'red') not in rules(watcher.evaluate(NOW, 'claude-code', ring, {}))


def test_the_chores_report_is_read_from_the_project(tmp_path):
    root = tmp_path.resolve() / 'Project'
    folder = root / 'project_memory' / 'runtime' / 'background'
    folder.mkdir(parents=True)
    (folder / 'status.json').write_text(json.dumps({'format': 1, 'deliveries': {'waiting_for_capture': 2}}))
    assert watcher.background(root)['deliveries'] == {'waiting_for_capture': 2}
    assert watcher.background(tmp_path / 'missing') is None
    assert '—' not in watcher.RULES['W5'][1]
