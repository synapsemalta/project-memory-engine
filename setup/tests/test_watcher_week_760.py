# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the week on the Watcher tab, and project sizes recorded once a day (kept 90 days).

Sizes come from file sizes only (no memory database is opened); the week from the watcher's own log.
"""
import json

from pmsetup import hook_outcomes, watcher

DAY = 86400000
NOW = 1793700000000


def project(tmp_path, name='Greenery', stores=1000, backups=5000):
    root = tmp_path.resolve() / name
    memory = root / 'project_memory'
    (memory / 'runtime').mkdir(parents=True)
    (memory / 'memory.sqlite').write_bytes(b'x' * stores)
    (memory / 'continuity.sqlite').write_bytes(b'y' * 100)
    (memory / 'upgrade-audits' / '7.5.0-upgrade-1').mkdir(parents=True)
    (memory / 'upgrade-audits' / '7.5.0-upgrade-1' / 'durable.sqlite').write_bytes(b'z' * backups)
    (memory / 'runtime' / 'watch-facts.json').write_text('{}')
    return root


def test_sizes_are_recorded_once_a_day_and_kept_ninety_days(tmp_path):
    data = tmp_path / 'data'
    root = project(tmp_path)
    state = {'projects': {str(root): {'hosts': ['codex']}}}
    assert watcher.record_sizes(data, state, NOW) is True
    assert watcher.record_sizes(data, state, NOW + 60000) is False, 'once a day'
    (root / 'project_memory' / 'memory.sqlite').write_bytes(b'x' * 3000)
    assert watcher.record_sizes(data, state, NOW + DAY) is True
    lines = watcher.read_sizes(data, now_ms=NOW + DAY)
    assert [(l['stores'], l['backups'], l['runtime']) for l in lines] == [(1100, 5000, 2), (3100, 5000, 2)]
    assert lines[0]['project'] == watcher.project_digest(hook_outcomes.project_key(str(root)))
    assert str(root) not in (data / 'watch' / 'sizes.jsonl').read_text(), 'fingerprints only'
    assert watcher.record_sizes(data, state, NOW + 92 * DAY) is True
    assert len(watcher.read_sizes(data, now_ms=NOW + 92 * DAY)) == 1, 'older than 90 days goes'


def test_the_week_counts_flags_fixes_and_growth(tmp_path):
    data = tmp_path / 'data'
    root = project(tmp_path)
    key = hook_outcomes.project_key(str(root))
    state = {'projects': {str(root): {'hosts': ['codex']}}}
    watcher.record_sizes(data, state, NOW - 6 * DAY)
    (root / 'project_memory' / 'memory.sqlite').write_bytes(b'x' * 51000)
    watcher.record_sizes(data, state, NOW)
    flag = {'rule': 'W5', 'level': 'red', 'chat': None, 'evidence': {}}
    watcher.apply(data, 'codex', key, [flag], NOW - 3 * DAY)
    watcher.apply(data, 'codex', key, [], NOW - 2 * DAY)
    watcher.apply(data, 'codex', key, [dict(flag, rule='W7', level='amber')], NOW - DAY)
    watcher.log(data, {'change': 'fix', 'kind': 'run_jobs', 'project': watcher.project_digest(key)}, NOW - DAY)
    watcher.log(data, {'change': 'new', 'rule': 'W9', 'project': watcher.project_digest(key)}, NOW - 9 * DAY)  # last week
    week = watcher.weekly(data, [{'id': 'g', 'name': 'Greenery', 'path': str(root)}], NOW)
    assert (week['raised'], week['cleared'], week['fixes']) == (2, 1, 1)
    assert week['by_rule'] == {'W5': 1, 'W7': 1}
    row = week['projects'][0]
    assert (row['name'], row['stores'], row['stores_grew'], row['backups_grew'], row['days']) == ('Greenery', 51100, 50000, 0, 2)


def test_every_check_records_the_days_sizes(tmp_path):
    data = tmp_path / 'data'
    root = project(tmp_path)
    watcher.check_all(data, {'projects': {str(root): {'hosts': ['codex']}}}, now_ms=NOW)
    assert len(watcher.read_sizes(data, now_ms=NOW)) == 1
