# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The global hook dispatcher keeps a Claude Code session with its project (6.6.3).

Live test 12 (6.6.2): Claude Code's model ran `cd project_memory/scripts` and every later
hook did nothing, because the dispatcher only looked for the project helper in the exact
folder the host reported. Claude Code's hook `cwd` follows every `cd`, into a subfolder
or another project; CLAUDE_PROJECT_DIR stays at the folder the session started in. From
6.6.3 a session whose start folder holds a project helper sends every hook there. Other
hosts, and sessions without such a start folder, keep the exact top-folder rule.
Registration, helper verification and the legacy checks still decide whether the
project's hook may run; they are stubbed here so only the folder choice is under test.
"""
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_dispatcher():
    spec = importlib.util.spec_from_file_location('pm663_dispatcher', ROOT / 'hook.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_project(root):
    (root / 'project_memory/scripts').mkdir(parents=True)
    (root / 'project_memory/scripts/continuity_hook.py').write_text('# fixture helper\n')
    (root / 'src/deep').mkdir(parents=True)
    return root


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path.resolve() / 'Project')


@pytest.fixture
def other(tmp_path):
    return make_project(tmp_path.resolve() / 'Other')


@pytest.fixture
def outside(tmp_path):
    folder = tmp_path.resolve() / 'elsewhere'
    folder.mkdir()
    return folder


def dispatch(monkeypatch, registered, host, cwd, started=None):
    hook = load_dispatcher()
    import pmsetup.system as system
    import pmsetup.engine_trust as trust
    import pmsetup.legacy as legacy
    calls = []

    class Finished:
        returncode = 0
        stdout = b''
        stderr = b''

    monkeypatch.setattr(hook.subprocess, 'run', lambda args, **kw: calls.append((args, kw)) or Finished())
    projects = {str(root): {'hosts': [host], 'engine_scripts': {}} for root in registered}
    monkeypatch.setattr(system, 'read_json', lambda path: {'projects': projects})
    monkeypatch.setattr(trust, 'verify_helpers', lambda *a, **k: 'recorded')
    monkeypatch.setattr(legacy, 'active_project_plugins', lambda *a: [])
    monkeypatch.setattr(legacy, 'local_hook_present', lambda *a: False)
    monkeypatch.setattr(legacy, 'existing_global_hook_present', lambda *a: False)
    monkeypatch.setattr(system.Locations, 'current', classmethod(lambda cls, data=None: None))
    monkeypatch.setattr(hook, 'note', lambda *a, **k: None)
    # 6.6.8: the dispatcher now writes outcome records under its data folder; keep them in tmp.
    base = (registered[0] if registered else Path(cwd)).parent
    monkeypatch.setattr(hook, '__file__', str(base / 'pmdata/releases/test/app/hook.py'))
    monkeypatch.setattr(sys, 'argv', ['hook.py', '--host', host])
    event = {'cwd': str(cwd), 'hook_event_name': 'UserPromptSubmit'}
    if host == 'claude-code':
        # 7.2: Claude Code's own event names its session and its transcript in Claude Code's folder.
        event.update(session_id='s-663', transcript_path='/home/user/.claude/projects/fixture/s-663.jsonl')
    event = json.dumps(event).encode()
    monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(event)))
    if started is None:
        monkeypatch.delenv('CLAUDE_PROJECT_DIR', raising=False)
    else:
        monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(started))
    assert hook.main() == 0
    if not calls:
        return None
    assert len(calls) == 1, calls
    args, kw = calls[0]
    assert Path(args[1]) == Path(kw['cwd']) / 'project_memory/scripts/continuity_hook.py'
    return Path(kw['cwd'])


def test_claude_code_hooks_from_a_subfolder_go_to_the_session_project(monkeypatch, project):
    for cwd in (project / 'project_memory/scripts', project / 'src/deep', project):
        assert dispatch(monkeypatch, [project], 'claude-code', cwd, started=project) == project


def test_claude_code_shell_outside_or_in_another_project_stays_with_the_session(monkeypatch, project, other, outside):
    both = [project, other]
    assert dispatch(monkeypatch, both, 'claude-code', outside, started=project) == project
    assert dispatch(monkeypatch, both, 'claude-code', other, started=project) == project
    assert dispatch(monkeypatch, both, 'claude-code', project / 'src', started=other) == other


def test_without_a_project_start_folder_the_exact_top_folder_rule_is_unchanged(monkeypatch, project, outside):
    for started in (None, outside, project / 'src'):
        assert dispatch(monkeypatch, [project], 'claude-code', project, started=started) == project
        assert dispatch(monkeypatch, [project], 'claude-code', project / 'src/deep', started=started) is None


def test_other_hosts_never_use_the_claude_code_variable(monkeypatch, project, other, outside):
    assert dispatch(monkeypatch, [project], 'codex', project, started=other) == project
    for cwd in (project / 'src/deep', outside):
        assert dispatch(monkeypatch, [project], 'codex', cwd, started=project) is None


def test_an_unregistered_session_project_does_nothing(monkeypatch, project, other):
    # The session belongs to its start folder; Setup must have activated it for this host.
    assert dispatch(monkeypatch, [other], 'claude-code', other, started=project) is None
    assert dispatch(monkeypatch, [], 'claude-code', project / 'src', started=project) is None
