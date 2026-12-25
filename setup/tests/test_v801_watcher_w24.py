# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.1: watcher rule W24, tidy-ups save nothing.

Tidy-up passes that sort notes for a week and save none look busy and teach the project nothing. The background
chores count it in their report (passes_week); the watcher turns that into one amber flag for the whole project,
with numbers only. Reports written by hand in disposable folders: shapes of the real file, never note text.
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pmsetup import hook_outcomes  # noqa: E402
from pmsetup import watcher  # noqa: E402

NOW = 1793700000000
MIN, HOUR, DAY = 60000, 3600000, 86400000


def report(**week):
    """The chores' report as the engine writes it, with the week's numbers of the tidy-up passes."""
    numbers = {'days': 7, 'passes': 4, 'notes_decided': 42, 'promoted': 0, 'proposed': 0, 'nothing_learned': True}
    numbers.update(week)
    return {'format': 1, 'result': 'done', 'finished_at_ms': NOW - 10 * MIN,
            'tidy_up': {'ran': True, 'closed_runs': 0, 'retired_jobs': 0},      # the chores' own sweep: another thing
            'passes_week': numbers,
            'earlier_notes': {'state': 'ready', 'notes_waiting': 12, 'groups': 30, 'dealt_with': 18,
                              'waiting_by_field': {'user_constraints': 5, 'evidence': 6, 'open_questions': 1}}}


def rules(flags):
    return {(f['rule'], f['level']) for f in flags}


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv('PROJECT_MEMORY_WATCH_NOTIFY', 'off')
    folder = tmp_path.resolve() / 'data'
    folder.mkdir()
    return folder


@pytest.fixture
def project(tmp_path):
    root = tmp_path.resolve() / 'Project'
    (root / 'project_memory' / 'runtime' / 'background').mkdir(parents=True)
    return root


def test_a_week_of_passes_that_saved_nothing_is_one_amber_flag_with_numbers_only():
    flags = watcher.evaluate(NOW, 'claude-code', {}, {}, {'background': report()})
    assert rules(flags) == {('W24', 'amber')} and len(flags) == 1
    assert flags[0]['chat'] is None, 'about the whole project, not one chat'
    assert flags[0]['evidence'] == {'passes': 4, 'notes_decided': 42, 'days': 7}


def test_quiet_when_something_was_learned_or_the_report_says_nothing():
    quiet = lambda chores: rules(watcher.evaluate(NOW, 'codex', {}, {}, {'background': chores})) == set()  # noqa: E731
    assert quiet(report(nothing_learned=False, promoted=3))
    assert quiet(report(nothing_learned=False, notes_decided=12)), 'under 30 notes the engine does not say it'
    assert quiet(None), 'no report yet'
    assert quiet({'format': 1}), 'a report from an engine before 8.0.1'
    assert quiet({'format': 1, 'passes_week': 'nothing_learned'})
    assert quiet(report(nothing_learned='true')), 'only a plain yes counts'
    assert quiet(report(passes=None)), 'numbers that are not numbers raise nothing'
    # the chores' own sweep keeps its name in the report and is never read as the week's numbers
    assert quiet({'format': 1, 'tidy_up': {'days': 7, 'passes': 4, 'notes_decided': 42, 'nothing_learned': True}})
    assert rules(watcher.evaluate(NOW, 'codex', {}, {})) == set(), 'no context at all'


def test_an_old_report_says_nothing_about_this_week():
    old = dict(report(), finished_at_ms=NOW - 8 * DAY)
    assert rules(watcher.evaluate(NOW, 'codex', {}, {}, {'background': old})) == set()
    fresh = dict(report(), finished_at_ms=NOW - 6 * DAY)
    assert rules(watcher.evaluate(NOW, 'codex', {}, {}, {'background': fresh})) == {('W24', 'amber')}


def test_no_note_text_can_ride_along_in_the_flag():
    hostile = report(passes=3, notes_decided=31)
    hostile['passes_week']['note'] = 'Never deploy on a Friday'
    hostile['passes_week']['days'] = 7
    flags = watcher.evaluate(NOW, 'codex', {}, {}, {'background': hostile})
    assert flags[0]['evidence'] == {'passes': 3, 'notes_decided': 31, 'days': 7}
    assert 'Friday' not in json.dumps(flags)


def test_it_is_read_from_the_projects_report_shown_once_and_clears_itself(data, project):
    path = project / 'project_memory' / 'runtime' / 'background' / 'status.json'
    path.write_text(json.dumps(report()))
    assert watcher.background(project)['passes_week']['nothing_learned'] is True
    state = {'projects': {str(project): {'hosts': ['codex', 'claude-code'], 'name': 'Project',
                                         'set_up_ms': {'codex': NOW - HOUR, 'claude-code': NOW - HOUR}}}}
    out = watcher.check_all(data, state, now_ms=NOW)[str(project)]
    assert [(f['rule'], f['level'], f['chat']) for f in out['codex']] == [('W24', 'amber', None)]
    assert [(f['rule'], f['level']) for f in out['claude-code']] == [('W24', 'amber')]
    key = hook_outcomes.project_key(str(project))
    assert watcher.current_flags(data, 'codex', key)[0]['evidence'] == {'passes': 4, 'notes_decided': 42, 'days': 7}
    # the live board: the Your rules tile turns amber
    rows = watcher.board(data, [{'id': 'p1', 'name': 'Project', 'path': str(project), 'hosts': ['codex']}], now_ms=NOW)
    tile = next(a for a in rows[0]['areas'] if a['key'] == 'rules')
    assert tile['level'] == 'amber' and 'W24' in tile['rules'] and tile['flags'] == 1
    # the next week a pass saved something: the flag clears by itself, and the log has both lines
    path.write_text(json.dumps(report(nothing_learned=False, promoted=2, proposed=1)))
    later = watcher.check_all(data, state, now_ms=NOW + HOUR)[str(project)]
    assert later['codex'] == [] and later['claude-code'] == []
    changes = [(e['change'], e.get('rule')) for e in watcher.read_log(data, now_ms=NOW + HOUR) if e.get('rule') == 'W24']
    assert ('new', 'W24') in changes and ('cleared', 'W24') in changes
    text = (data / 'watch' / 'log.jsonl').read_text()
    assert str(project) not in text and 'Project' not in text


def test_the_rule_can_be_switched_off_like_every_other(data, project):
    key = hook_outcomes.project_key(str(project))
    flags = watcher.evaluate(NOW, 'codex', {}, {}, {'background': report()})
    assert [f['rule'] for f in watcher.apply(data, 'codex', key, flags, NOW)] == ['W24']
    assert watcher.save_settings(data, {'rules': {'W24': False}})['rules'] == {'W24': False}
    assert watcher.apply(data, 'codex', key, flags, NOW + MIN) == []
    assert watcher.mark_false_alarm(data, 'codex', key, 'W24', now_ms=NOW + 2 * MIN) is False, 'nothing left to mark'


def test_the_rule_is_listed_named_and_has_its_tile_in_plain_words():
    assert 'W24' in watcher.RULES and len(watcher.RULES) == 25          # 8.3.0: W25, no backup for a week
    title, fix = watcher.RULES['W24']
    assert title == 'Notes are sorted but none is kept'
    assert 'permanent memory' in fix and 'promote' not in fix, 'the words the panel uses, not the calls\' own'
    assert '\u2014' not in title + fix
    assert [key for key, _, listed in watcher.AREAS if 'W24' in listed] == ['rules']
    assert {rule for _, _, listed in watcher.AREAS for rule in listed} >= set(watcher.RULES), 'every rule has a tile'
    assert watcher.settings(Path('nowhere'))['rules'] == {}, 'on unless the person switched it off'
