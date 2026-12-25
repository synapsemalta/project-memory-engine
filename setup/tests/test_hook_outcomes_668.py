# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F57): the global dispatcher records what each hook call really did.

Before 6.6.8 only the latest run per host was kept and a host timeout left the previous
"ran" note in place, so Setup could not tell a recorded prompt from a timed-out one. The
dispatcher now keeps a content-free ring per project and event, writes a 'running' entry
before the engine starts, ends a slow engine itself inside the host's limit, and records
the engine's own closed codes. Registration, helper and legacy checks are stubbed here.
"""
import importlib.util
import io
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pmsetup import hook_outcomes as outcomes  # noqa: E402


def load_dispatcher(release):
    """The dispatcher as installed: <data>/releases/<version>/app/hook.py."""
    app = release / 'app'
    app.mkdir(parents=True, exist_ok=True)
    target = app / 'hook.py'
    target.write_text((ROOT / 'hook.py').read_text())
    spec = importlib.util.spec_from_file_location('pm668_dispatcher', target)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def layout(tmp_path):
    data = tmp_path.resolve() / 'data'
    release = data / 'releases' / '6.6.8'
    project = tmp_path.resolve() / 'Project'
    (project / 'project_memory/scripts').mkdir(parents=True)
    (project / 'project_memory/scripts/continuity_hook.py').write_text('# fixture helper\n')
    return data, release, project


def dispatch(monkeypatch, layout, event_name='UserPromptSubmit', run=None, raw=None, deferral=None):
    data, release, project = layout
    hook = load_dispatcher(release)
    import pmsetup.system as system
    import pmsetup.engine_trust as trust
    import pmsetup.legacy as legacy
    calls = []

    class Finished:
        returncode = 0
        stdout = b'{"hookSpecificOutput": {}}'
        stderr = b''

    def fake_run(args, **kw):
        calls.append((args, kw))
        if run is not None:
            return run(args, **kw)
        return Finished()

    monkeypatch.setattr(hook.subprocess, 'run', fake_run)
    projects = {str(project): {'hosts': ['codex'], 'engine_scripts': {}}}
    monkeypatch.setattr(system, 'read_json', lambda path: {'projects': projects})
    monkeypatch.setattr(trust, 'verify_helpers', lambda *a, **k: 'recorded')
    monkeypatch.setattr(legacy, 'active_project_plugins', lambda *a: [])
    monkeypatch.setattr(legacy, 'local_hook_present', lambda *a: deferral == 'local_hook')
    monkeypatch.setattr(legacy, 'existing_global_hook_present', lambda *a: False)
    monkeypatch.setattr(system.Locations, 'current', classmethod(lambda cls, data=None: None))
    monkeypatch.setattr(hook, 'note', lambda *a, **k: None)
    monkeypatch.setattr(sys, 'argv', ['hook.py', '--host', 'codex'])
    body = raw if raw is not None else json.dumps({'cwd': str(project), 'hook_event_name': event_name,
                                                   'session_id': 'chat-1', 'prompt': 'private words'}).encode()
    monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(body)))
    assert hook.main() == 0
    key = outcomes.project_key(str(project))
    return calls, outcomes.read(outcomes.ring_path(data, 'codex', key, event_name)), key


def test_child_limit_stays_inside_the_hosts_own_limit():
    from pmsetup.integrations import integration_plan  # noqa: F401  (the plan uses HOST_TIMEOUT_S)
    source = (ROOT / 'pmsetup/integrations.py').read_text()
    assert '"timeout": HOST_TIMEOUT_S' in source
    assert outcomes.CHILD_LIMIT_S <= outcomes.HOST_TIMEOUT_S - 3
    assert 'timeout=CHILD_LIMIT_S' in (ROOT / 'hook.py').read_text()


def test_a_run_is_recorded_with_the_engines_own_codes_and_no_content(monkeypatch, layout):
    def run(args, **kw):
        Path(kw['env']['PROJECT_MEMORY_HOOK_OUTCOME_FILE']).write_text(json.dumps(
            {'code': 'prompt_recorded', 'output': 'additional_context', 'error_code': None}))
        assert kw['env']['PROJECT_MEMORY_HOOK_OUTCOME_ID']
        assert kw['env']['PROJECT_MEMORY_HOOK_PROMPT_RING'].endswith('UserPromptSubmit.json')
        assert kw['timeout'] == outcomes.CHILD_LIMIT_S
        running = outcomes.read(Path(kw['env']['PROJECT_MEMORY_HOOK_PROMPT_RING']))
        assert [e['status'] for e in running] == ['running']      # written before the engine ran

        class Finished:
            returncode = 0
            stdout = b'{}'
            stderr = b''
        return Finished()

    calls, ring, key = dispatch(monkeypatch, layout, run=run)
    assert len(calls) == 1
    assert [(e['status'], e.get('engine_code'), e.get('output')) for e in ring] == [('ok', 'prompt_recorded', 'additional_context')]
    assert ring[0]['session_sha256'] and 'elapsed_ms' in ring[0]
    data = layout[0]
    text = json.dumps([json.loads(p.read_text()) for p in (data / 'hook-outcomes').rglob('*.json')])
    assert 'private words' not in text and 'chat-1' not in text and str(layout[2]) not in text
    assert not list((data / 'hook-runtime/outcomes').glob('*.json'))   # the engine's file is consumed


def test_the_engine_is_told_which_events_setup_registered_710(monkeypatch, layout):
    # 7.1: status lists the events Setup's own hooks register, not a plugin manifest's
    from pmsetup.integrations import EVENTS
    seen = []

    def run(args, **kw):
        seen.append(kw['env'].get('PROJECT_MEMORY_REGISTERED_EVENTS'))

        class Finished:
            returncode = 0
            stdout = b'{}'
            stderr = b''
        return Finished()

    dispatch(monkeypatch, layout, run=run)
    assert seen == [','.join(EVENTS['codex'])]
    assert 'SubagentStart' not in seen[0] and 'UserPromptSubmit' in seen[0]


def test_a_slow_engine_is_stopped_and_recorded_as_a_timeout(monkeypatch, layout):
    def run(args, **kw):
        raise subprocess.TimeoutExpired(args, kw['timeout'])

    _, ring, _ = dispatch(monkeypatch, layout, run=run)
    assert [(e['status'], e.get('error_code'), e.get('timeout')) for e in ring] == [('timeout', 'TimeoutExpired', True)]


def test_a_host_stop_shows_as_host_stopped_from_the_write_ahead_entry(tmp_path):
    path = tmp_path / 'UserPromptSubmit.json'
    ring = outcomes.Ring(tmp_path, 'codex', 'k', 'UserPromptSubmit', 'chat-1')
    ring.path = path
    ring.record()
    assert outcomes.read(path)[0]['status'] == 'running'
    later = time.time() + outcomes.STALE_AFTER_S + 1
    stopped = outcomes.read(path, now=later)[0]
    assert (stopped['status'], stopped['inferred']) == ('host_stopped', True)


def test_deferrals_and_huge_input_are_no_longer_silent(monkeypatch, layout):
    calls, ring, _ = dispatch(monkeypatch, layout, deferral='local_hook')
    assert calls == []
    assert [(e['status'], e.get('error_code')) for e in ring] == [('deferred', 'local_hook')]
    calls, _, _ = dispatch(monkeypatch, layout, raw=b'x' * (1024 * 1024 + 5))
    assert calls == []
    host_ring = outcomes.read(outcomes.ring_path(layout[0], 'codex', '_dispatcher', 'unknown'))
    assert [(e['status'], e.get('error_code')) for e in host_ring] == [('skipped', 'InputTooLarge')]


def test_the_ring_keeps_twenty_and_fails_closed_on_bad_files(tmp_path):
    path = tmp_path / 'Stop.json'
    for _ in range(25):
        ring = outcomes.Ring(tmp_path, 'codex', 'k', 'Stop')
        ring.path = path
        ring.record(status='ok')
    assert len(outcomes.read(path)) == outcomes.KEEP
    path.write_text('{not json')
    assert outcomes.read(path) == []
    path.write_text(json.dumps({'format': 1, 'outcomes': [{'status': 'weird', 'started_at': 1}]}))
    assert outcomes.read(path) == []
    big = tmp_path / 'big.json'
    big.write_text(' ' * (outcomes.MAX_BYTES + 1))
    assert outcomes.read(big) == []


def test_engine_codes_are_a_closed_set(tmp_path):
    good = tmp_path / 'good.json'
    good.write_text(json.dumps({'code': 'checkpoint_requested', 'trigger': 'priority_cue', 'output': 'decision_block'}))
    assert outcomes.engine_result(good) == {'engine_code': 'checkpoint_requested', 'trigger': 'priority_cue',
                                            'output': 'decision_block'}
    assert not good.exists()
    bad = tmp_path / 'bad.json'
    bad.write_text(json.dumps({'code': 'my prompt was: hello', 'error_code': 'two words', 'output': 'stdout dump'}))
    assert outcomes.engine_result(bad) == {}


def test_prompt_summary_for_setup_diagnostics(tmp_path):
    key = 'k'
    path = outcomes.ring_path(tmp_path, 'codex', key, 'UserPromptSubmit')
    for status, code in (('ok', 'prompt_recorded'), ('timeout', None), ('ok', 'prompt_skipped_helper_chat'),
                         ('ok', 'prompt_recorded')):
        ring = outcomes.Ring(tmp_path, 'codex', key, 'UserPromptSubmit')
        ring.record(status=status, engine_code=code)
    summary = outcomes.prompt_summary(tmp_path, 'codex', key)
    assert (summary['recent'], summary['recorded'], summary['failed'], summary['helper_chats']) == (4, 2, 1, 1)
    assert summary['last_failure']['status'] == 'timeout'
    assert path.is_file()
