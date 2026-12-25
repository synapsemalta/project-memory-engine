# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: Claude Code's own notices are not counted as the person's messages.

Claude Code hands some of its own notices to the prompt hook as if the person had typed them (a background task
finished, a monitor event): the whole prompt is one or more <task-notification> blocks. The dispatcher keeps their
outcomes in a ring of their own ("HostNotice"), so Setup's message counts and the watcher's message rules never count
them; the project's engine records no input notice for them. A prompt with anything else in it is the person's.
Registration, helper and legacy checks are stubbed as in test_hook_outcomes_668; every text here is made up.
"""
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pmsetup import hook_outcomes as outcomes  # noqa: E402

BACKGROUND = ('<task-notification>\n<task-id>b1x9</task-id>\n<tool-use-id>toolu_fixture</tool-use-id>\n'
              '<output-file>/tmp/fixture/b1x9.output</output-file>\n<status>completed</status>\n'
              '<summary>Background command "fixture build" completed (exit code 0)</summary>\n</task-notification>')
MONITOR = ('<task-notification>\n<task-id>m7q2</task-id>\n<summary>Monitor event: "fixture watch"</summary>\n'
           '<event>a fixture line appeared</event>\n</task-notification>')
# The shape of another agent's message (made-up text; Claude Code's own closing paragraph shortened).
HANDBACK = ('Another Claude session sent a message:\n<agent-message from="a0fixture12345">\n[Subagent hand-back] The text '
            'below is the final report of a subagent.\nMade-up report: the fixture build passed.\n</agent-message>\n\n'
            'That "other Claude session" is an agent working inside this same session (made-up closing paragraph).')
PEER = ('Another Claude session sent a message:\n<agent-message from="a0fixture67890">\nMade-up note from one agent to '
        'another.\n</agent-message>')


def load_dispatcher(release):
    app = release / 'app'
    app.mkdir(parents=True, exist_ok=True)
    target = app / 'hook.py'
    target.write_text((ROOT / 'hook.py').read_text())
    spec = importlib.util.spec_from_file_location('pm770_dispatcher', target)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def layout(tmp_path):
    data = tmp_path.resolve() / 'data'
    release = data / 'releases' / '7.7.0'
    project = tmp_path.resolve() / 'Project'
    (project / 'project_memory/scripts').mkdir(parents=True)
    (project / 'project_memory/scripts/continuity_hook.py').write_text('# fixture helper\n')
    return data, release, project


def dispatch(monkeypatch, layout, prompt):
    data, release, project = layout
    hook = load_dispatcher(release)
    import pmsetup.system as system
    import pmsetup.engine_trust as trust
    import pmsetup.legacy as legacy

    class Finished:
        returncode = 0
        stdout = b'{}'
        stderr = b''

    monkeypatch.setattr(hook.subprocess, 'run', lambda args, **kw: Finished())
    projects = {str(project): {'hosts': ['claude-code'], 'engine_scripts': {}}}
    monkeypatch.setattr(system, 'read_json', lambda path: {'projects': projects})
    monkeypatch.setattr(trust, 'verify_helpers', lambda *a, **k: 'recorded')
    monkeypatch.setattr(legacy, 'active_project_plugins', lambda *a: [])
    monkeypatch.setattr(legacy, 'local_hook_present', lambda *a: False)
    monkeypatch.setattr(legacy, 'existing_global_hook_present', lambda *a: False)
    monkeypatch.setattr(system.Locations, 'current', classmethod(lambda cls, data=None: None))
    monkeypatch.setattr(hook, 'note', lambda *a, **k: None)
    monkeypatch.setattr(hook, '_watch', lambda *a, **k: None)
    monkeypatch.setattr(sys, 'argv', ['hook.py', '--host', 'claude-code'])
    monkeypatch.delenv('CLAUDE_PROJECT_DIR', raising=False)
    monkeypatch.delenv('CLAUDE_CONFIG_DIR', raising=False)
    body = json.dumps({'cwd': str(project), 'hook_event_name': 'UserPromptSubmit', 'session_id': 'chat-1',
                       'transcript_path': '/Users/fixture/.claude/projects/fixture/chat-1.jsonl',
                       'prompt': prompt}).encode()
    monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(body)))
    assert hook.main() == 0
    key = outcomes.project_key(str(project))
    return ({name: outcomes.read(outcomes.ring_path(data, 'claude-code', key, name))
             for name in ('UserPromptSubmit', 'HostNotice')}, hook)


def test_a_notice_goes_to_its_own_ring_and_a_message_to_the_prompt_ring(monkeypatch, layout):
    rings, _ = dispatch(monkeypatch, layout, BACKGROUND)
    assert len(rings['HostNotice']) == 1 and rings['UserPromptSubmit'] == []
    rings, _ = dispatch(monkeypatch, layout, HANDBACK)
    assert len(rings['HostNotice']) == 2 and rings['UserPromptSubmit'] == []
    rings, _ = dispatch(monkeypatch, layout, 'Please check the fixture build output.')
    assert len(rings['UserPromptSubmit']) == 1 and len(rings['HostNotice']) == 2
    # Setup's message count sees the person's message only
    summary = outcomes.prompt_summary(layout[0], 'claude-code', outcomes.project_key(str(layout[2])))
    assert summary['recent'] == 1


@pytest.mark.parametrize('prompt', [BACKGROUND, MONITOR, BACKGROUND + '\n' + MONITOR, '  ' + MONITOR + '\n\n',
                                    HANDBACK, PEER, HANDBACK + '\n' + PEER, PEER + '\n' + BACKGROUND])
def test_claude_codes_own_notices_are_recognised(monkeypatch, layout, prompt):
    hook = load_dispatcher(layout[1])
    assert hook.host_notice(prompt) is True


@pytest.mark.parametrize('prompt', [
    'Thanks, now ' + BACKGROUND,                                       # the person's own words around it
    BACKGROUND + ' and please run it again',
    BACKGROUND.replace('<task-id>b1x9</task-id>\n', ''),               # no task id: not Claude Code's shape
    BACKGROUND.replace('<summary>', '<note>').replace('</summary>', '</note>'),
    '<task-notification></task-notification>',
    '<task-notification><task-id>x</task-id><summary>a</summary><task-notification>',
    'Please look at <task-notification> in the docs',
    'Can you check this? ' + HANDBACK,                                   # the person forwarding a message
    HANDBACK + '\nThanks, and now please carry on.',
    PEER.replace('<agent-message from="a0fixture67890">', '<agent-message>'),
    'Another Claude session sent a message: hello',
    '', None, 42])
def test_anything_else_is_the_persons(monkeypatch, layout, prompt):
    hook = load_dispatcher(layout[1])
    assert hook.host_notice(prompt) is False
