# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2: Setup's dispatcher runs the Claude Code hook only for Claude Code itself.

Cursor, GitHub Copilot, Grok Build and Devin read Claude Code's hook settings, where Setup registers its
Claude Code hooks, and can run them with their own events (in the shapes their hook documentation gives,
November 2026). Those are ignored quietly, before any project is read; Claude Code's own events run as
before, on macOS, Linux and Windows paths and with CLAUDE_CONFIG_DIR. The engine's own hook applies the
same rule (release-tests/test_v720_claude_code_identity.py).
"""
import importlib.util
import io
import json
import os
import sys
from pathlib import Path

import pytest

from pmsetup.host_identity import claude_code_issue, claude_transcript, OTHER_APP_FIELDS

ROOT = Path(__file__).resolve().parents[1]
SESSION = '5f0c8a52-2d7e-4b8e-9a43-1c6f0e9b7d21'
MAC = '/Users/alex/.claude/projects/-Users-alex-shop/' + SESSION + '.jsonl'


def claude(name='Stop', **extra):
    event = {'session_id': SESSION, 'prompt_id': 'p-1', 'transcript_path': MAC, 'cwd': '/Users/alex/shop',
             'permission_mode': 'default', 'hook_event_name': name}
    event.update(extra)
    return event


OTHERS = {
    'cursor_stop': {'conversation_id': 'c-1', 'generation_id': 'g-1', 'model': 'composer', 'hook_event_name': 'stop',
                    'cursor_version': '3.1.0', 'workspace_roots': ['/Users/alex/shop'], 'user_email': None,
                    'transcript_path': '/Users/alex/.cursor/projects/shop/agent-transcripts/c-1.jsonl', 'status': 'completed'},
    'cursor_running_a_claude_code_hook': {'conversation_id': 'c-2', 'hook_event_name': 'Stop', 'cursor_version': '3.1.0',
                                          'workspace_roots': ['/Users/alex/shop'], 'cwd': '/Users/alex/shop',
                                          'session_id': SESSION, 'transcript_path': MAC},
    'copilot_camel_case': {'sessionId': 's-1', 'timestamp': 1793500000000, 'cwd': '/Users/alex/shop', 'source': 'startup'},
    'copilot_snake_case': {'hook_event_name': 'SessionStart', 'session_id': 's-2', 'timestamp': '2026-11-02T01:00:00.000Z',
                           'cwd': '/Users/alex/shop', 'source': 'startup'},
    'grok_build': {'hookEventName': 'Stop', 'sessionId': 'grok-1', 'cwd': '/Users/alex/shop', 'workspaceRoot': '/Users/alex/shop'},
    'grok_build_snake_case': {'hook_event_name': 'Stop', 'session_id': 'grok-2', 'cwd': '/Users/alex/shop'},
    'devin': {'session_id': 'devin-1', 'prompt_id': 'p-1', 'hook_event_name': 'Stop', 'stop_hook_active': False,
              'cwd': '/Users/alex/shop'},
    'devin_with_its_transcript': {'session_id': 'devin-2', 'hook_event_name': 'UserPromptSubmit', 'prompt': 'hello',
                                  'cwd': '/Users/alex/shop', 'transcript_path': '/Users/alex/.devin/sessions/devin-2.jsonl'},
}


@pytest.fixture(autouse=True)
def no_config_dir(monkeypatch):
    monkeypatch.delenv('CLAUDE_CONFIG_DIR', raising=False)


def test_claude_codes_own_events_pass_on_every_platform():
    for name in ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact', 'SubagentStop'):
        assert claude_code_issue(claude(name)) is None
    for transcript in ('/home/alex/.claude/projects/p/' + SESSION + '.jsonl', 'C:\\Users\\alex\\.claude\\projects\\C--shop\\x.jsonl',
                       'C:/Users/alex/.claude/projects/C--shop/x.jsonl', '\\\\server\\home\\alex\\.claude\\projects\\p\\x.jsonl'):
        assert claude_code_issue(claude(transcript_path=transcript)) is None, transcript
    assert claude_code_issue(claude(scratchpad_dir='/tmp/x', effort={'level': 'high'}, agent_id='a', agent_type='Explore')) is None


def test_a_moved_claude_settings_folder_is_followed(tmp_path, monkeypatch):
    transcript = str(tmp_path / 'projects' / 'shop' / (SESSION + '.jsonl'))
    assert claude_code_issue(claude(transcript_path=transcript)) == 'not_a_claude_code_transcript'
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path))
    assert claude_code_issue(claude(transcript_path=transcript)) is None
    assert claude_transcript(transcript, environ={'CLAUDE_CONFIG_DIR': str(tmp_path)})


def test_other_apps_and_odd_events_are_ignored():
    for app, event in OTHERS.items():
        assert claude_code_issue(event) is not None, app
    for change in ({'session_id': ''}, {'hook_event_name': 'stop'}, {'transcript_path': None},
                   {'transcript_path': 'rel/.claude/projects/a.jsonl'}, {'transcript_path': '/Users/a/.claude/projects/a.json'}):
        assert claude_code_issue(claude(**change)) is not None, change
    assert claude_code_issue(['not', 'an', 'event']) == 'not_an_event'
    assert OTHER_APP_FIELDS == {'cursor_version', 'conversation_id', 'generation_id', 'workspace_roots',
                                'hookEventName', 'sessionId', 'workspaceRoot'}


def load_dispatcher():
    spec = importlib.util.spec_from_file_location('pm720_dispatcher', ROOT / 'hook.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(monkeypatch, tmp_path, event, host='claude-code'):
    hook = load_dispatcher()
    import pmsetup.system as system
    import pmsetup.engine_trust as trust
    import pmsetup.legacy as legacy
    root = tmp_path.resolve() / 'Shop'
    (root / 'project_memory/scripts').mkdir(parents=True, exist_ok=True)
    (root / 'project_memory/scripts/continuity_hook.py').write_text('# fixture helper\n')
    calls, outcomes = [], []

    class Finished:
        returncode, stdout, stderr = 0, b'', b''
    monkeypatch.setattr(hook.subprocess, 'run', lambda args, **kw: calls.append(args) or Finished())
    monkeypatch.setattr(system, 'read_json', lambda path: {'projects': {str(root): {'hosts': [host], 'engine_scripts': {}}}})
    monkeypatch.setattr(trust, 'verify_helpers', lambda *a, **k: 'recorded')
    monkeypatch.setattr(legacy, 'active_project_plugins', lambda *a: [])
    monkeypatch.setattr(legacy, 'local_hook_present', lambda *a: False)
    monkeypatch.setattr(legacy, 'existing_global_hook_present', lambda *a: False)
    monkeypatch.setattr(system.Locations, 'current', classmethod(lambda cls, data=None: None))
    monkeypatch.setattr(hook, 'note', lambda *a, **k: None)
    monkeypatch.setattr(hook, '_dispatcher_outcome', lambda host, status, code: outcomes.append((host, status, code)))
    monkeypatch.setattr(hook, '__file__', str(tmp_path / 'pmdata/releases/test/app/hook.py'))
    monkeypatch.setattr(sys, 'argv', ['hook.py', '--host', host])
    monkeypatch.delenv('CLAUDE_PROJECT_DIR', raising=False)
    event = dict(event, cwd=str(root))
    monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(json.dumps(event).encode())))
    assert hook.main() == 0
    return calls, outcomes


def test_the_dispatcher_ignores_other_apps_quietly_and_runs_claude_code(monkeypatch, tmp_path, capsys):
    for app, event in OTHERS.items():
        calls, outcomes = run(monkeypatch, tmp_path, event)
        assert calls == [], app
        assert outcomes == [('claude-code', 'skipped', 'not_claude_code')], app
        captured = capsys.readouterr()
        assert captured.out == '' and captured.err == '', app          # no message in the other app
    calls, outcomes = run(monkeypatch, tmp_path, claude('UserPromptSubmit', prompt='hello'))
    assert len(calls) == 1 and outcomes == []


def test_codex_events_are_not_judged_by_the_claude_code_rule(monkeypatch, tmp_path):
    calls, outcomes = run(monkeypatch, tmp_path, {'session_id': 'codex-1', 'turn_id': 't', 'hook_event_name': 'Stop'}, host='codex')
    assert len(calls) == 1 and outcomes == []
