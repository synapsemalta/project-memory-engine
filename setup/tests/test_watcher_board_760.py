# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the live board, a tile per project and area with a strip of the last 24 hours.

Built from the watcher's own files only: the current flags, last-passed.json and the log of changes.
"""
from pmsetup import hook_outcomes, watcher

HOUR = 3600 * 1000
NOW = 1793700000000 - (1793700000000 % HOUR) + 30 * 60 * 1000    # half past an hour


def project(tmp_path, name='Greenery'):
    root = tmp_path.resolve() / name
    (root / 'project_memory' / 'runtime').mkdir(parents=True)
    return {'id': name.lower(), 'name': name, 'path': str(root), 'hosts': ['codex', 'claude-code']}


def flag(rule, level='red', chat=None):
    return {'rule': rule, 'level': level, 'chat': chat, 'evidence': {}}


def tiles(rows, name):
    return {a['key']: a for a in next(r for r in rows if r['name'] == name)['areas']}


def test_a_flag_colours_its_area_and_the_hours_it_was_on(tmp_path):
    data = tmp_path / 'data'
    p = project(tmp_path)
    key = hook_outcomes.project_key(p['path'])
    watcher.apply(data, 'codex', key, [flag('W5')], NOW - 5 * HOUR)            # red from 5 hours ago
    watcher.apply(data, 'codex', key, [], NOW - 2 * HOUR)                     # cleared 2 hours ago
    watcher.apply(data, 'claude-code', key, [flag('W7', 'amber')], NOW - HOUR // 2)
    rows = watcher.board(data, [p], now_ms=NOW)
    areas = tiles(rows, 'Greenery')
    assert areas['jobs']['level'] == 'clear' and areas['hooks']['level'] == 'amber'
    assert areas['saves']['level'] == 'clear' and areas['saves']['strip'] == ['clear'] * 24
    strip = areas['jobs']['strip']
    assert len(strip) == 24 and strip[-6:] == ['clear', 'red', 'red', 'red', 'clear', 'clear'], strip[-8:]   # 3 hours
    assert areas['hooks']['strip'][-1] == 'amber' and areas['hooks']['strip'][-2] == 'clear'
    assert [a['key'] for a in rows[0]['areas']] == [k for k, _, rules in watcher.AREAS
                                                    if any(r in watcher.RULES for r in rules)]


def test_a_flag_on_all_day_and_one_switched_off(tmp_path):
    data = tmp_path / 'data'
    p, q = project(tmp_path), project(tmp_path, 'Arcadia')
    key = hook_outcomes.project_key(p['path'])
    watcher.apply(data, 'codex', key, [flag('W13')], NOW - 3 * 24 * HOUR)    # raised three days ago, still on
    watcher.save_settings(data, {'projects': {watcher.project_digest(hook_outcomes.project_key(q['path'])): False}})
    rows = watcher.board(data, [p, q], now_ms=NOW)
    assert tiles(rows, 'Greenery')['room']['strip'] == ['red'] * 24
    assert {a['level'] for a in tiles(rows, 'Arcadia').values()} == {'off'}


def test_checked_comes_from_the_last_check(tmp_path):
    data = tmp_path / 'data'
    p = project(tmp_path)
    assert watcher.board(data, [p], now_ms=NOW)[0]['checked_ms'] is None
    watcher.check_all(data, {'projects': {p['path']: {'hosts': p['hosts']}}}, now_ms=NOW - 60000)
    assert watcher.board(data, [p], now_ms=NOW)[0]['checked_ms'] == NOW - 60000


def test_a_false_alarm_does_not_colour_the_board(tmp_path):
    data = tmp_path / 'data'
    p = project(tmp_path)
    key = hook_outcomes.project_key(p['path'])
    watcher.apply(data, 'codex', key, [flag('W12', 'amber')], NOW - HOUR)
    watcher.mark_false_alarm(data, 'codex', key, 'W12', now_ms=NOW - HOUR + 1)
    assert tiles(watcher.board(data, [p], now_ms=NOW), 'Greenery')['saves']['level'] == 'clear'
