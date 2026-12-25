# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.5.0: check every project at once, then one chat per app ticks them.

Fixture projects with a stand-in hook program; the real one answers the check prompt the same way (outcome
"prompt_check", continuity_hook.py). App command lines are fakes: nothing here starts Codex or Claude Code.
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pmsetup import check_all  # noqa: E402
from pmsetup import hook_outcomes  # noqa: E402

ANSWER = '''import json, os, sys
event = json.load(sys.stdin)
code = os.environ.get('FIXTURE_CODE', 'prompt_check')
if code != 'silent' and event.get('prompt', '').startswith('[Project Memory check]'):
    open(os.environ['PROJECT_MEMORY_HOOK_OUTCOME_FILE'], 'w').write(json.dumps({'code': code}))
'''


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv('PROJECT_MEMORY_CHECK_PYTHON', sys.executable)
    data = tmp_path.resolve() / 'data'
    release = data / 'releases' / '7.5.0'
    release.mkdir(parents=True)
    projects = {}
    for name in ('Alpha', 'Beta'):
        root = tmp_path.resolve() / name
        (root / 'project_memory' / 'scripts').mkdir(parents=True)
        (root / 'project_memory' / 'scripts' / 'continuity_hook.py').write_text(ANSWER)
        projects[str(root)] = {'hosts': ['codex', 'claude-code'], 'engine_scripts': {}, 'name': name}
    return data, release, {'projects': projects}


def ok(*_):
    return 'recorded'


def test_every_project_is_checked_without_a_chat(world):
    data, release, state = world
    rows = check_all.check_all(release, state, verify=ok)
    assert [(r['name'], r['state']) for r in rows] == [('Alpha', 'ready'), ('Beta', 'ready')]
    assert not (data / 'hook-outcomes').exists()             # never through an app's dispatcher: no app "run" recorded


@pytest.mark.parametrize('code, reason', [('silent', 'engine_silent'), ('moved_out', 'moved_out'), ('copied', 'copied')])
def test_an_engine_that_does_not_answer_is_named(world, monkeypatch, code, reason):
    data, release, state = world
    monkeypatch.setenv('FIXTURE_CODE', code)
    rows = check_all.check_all(release, state, verify=ok)
    assert {(r['state'], r['reason']) for r in rows} == {('problem', reason)}


def test_changed_helpers_and_a_missing_engine_are_problems(world):
    data, release, state = world
    rows = check_all.check_all(release, state, verify=lambda *a: None)
    assert {r['reason'] for r in rows} == {'helpers_changed'}
    alpha = next(iter(state['projects']))
    (Path(alpha) / 'project_memory' / 'scripts' / 'continuity_hook.py').unlink()
    assert check_all.check_project(release, alpha, state['projects'][alpha], verify=ok)['reason'] == 'no_engine'
    assert check_all.check_project(release, alpha, {'hosts': []}, verify=ok)['reason'] == 'not_registered'


def test_one_real_chat_per_app_ticks_every_project_whose_check_passed(world):
    data, release, state = world
    since = time.time() - 60
    rows = check_all.check_all(release, state, verify=ok)
    before = check_all.lines(data, state, rows, since=since)
    assert {r['state'] for r in before} == {'ready'}
    alpha, beta = list(state['projects'])
    ring = hook_outcomes.ring_path(data, 'codex', hook_outcomes.project_key(alpha), 'UserPromptSubmit')
    ring.parent.mkdir(parents=True)
    ring.write_text(json.dumps({'format': 1, 'outcomes': [{'id': 'a1', 'event': 'UserPromptSubmit', 'started_at': time.time(),
                                                          'status': 'ok', 'engine_code': 'prompt_check'}]}))
    after = {(r['name'], r['app']): r['state'] for r in check_all.lines(data, state, rows, since=since)}
    assert after == {('Alpha', 'Codex'): 'seen', ('Beta', 'Codex'): 'ticked',
                     ('Alpha', 'Claude Code'): 'ready', ('Beta', 'Claude Code'): 'ready'}
    text = check_all.summary_text(check_all.lines(data, state, rows, since=since))
    assert 'Beta in Codex (checked; another Codex chat ran the new version)' in text
    assert 'One Claude Code chat in any project ticks it.' in text


def test_the_app_check_never_uses_a_bypass_and_reads_the_hook_records(world, tmp_path):
    data, release, state = world
    for host in ('claude-code', 'codex'):
        command = check_all.app_command(host, '/fixture/cli')
        assert not [a for a in command if 'dangerously' in a or 'bypass' in a or a in ('--yolo', '--full-auto')]
    alpha = next(iter(state['projects']))
    refused = check_all.run_app_check(data, state, 'codex', alpha, cli='/fixture/codex', run=lambda *a, **k: None)
    assert refused['ok'] is False and 'allow the Project Memory hooks' in refused['reason']
    missing = check_all.run_app_check(data, state, 'claude-code', alpha, cli=None, run=lambda *a, **k: None)
    if check_all.find_cli('claude-code') is None:
        assert missing['ok'] is False and 'not found' in missing['reason']
    started = time.time()

    def answered(args, **kw):
        ring = hook_outcomes.ring_path(data, 'claude-code', hook_outcomes.project_key(alpha), 'UserPromptSubmit')
        ring.parent.mkdir(parents=True, exist_ok=True)
        ring.write_text(json.dumps({'format': 1, 'outcomes': [{'id': 'b1', 'event': 'UserPromptSubmit',
                                                              'started_at': time.time(), 'status': 'ok', 'engine_code': 'prompt_check'}]}))
    assert check_all.run_app_check(data, state, 'claude-code', alpha, cli='/fixture/claude', run=answered, now=started)['ok']
    quiet = check_all.run_app_check(data, state, 'claude-code', alpha, cli='/fixture/claude', run=lambda *a, **k: None,
                                    now=time.time() + 5)
    assert quiet['ok'] is False and 'did not answer' in quiet['reason']
    trusted = dict(state, integrations={'codex': {'hook_trust': {'status': 'trusted'}}})
    assert check_all.codex_hooks_allowed(trusted)
