# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2: Project Memory's Claude Code hook acts only for Claude Code.

Cursor, GitHub Copilot, Grok Build and Devin read Claude Code's hook settings and can run its hooks with
their own events. Each app's event, in the shape its documentation gives (1-2 Nov 2026), is ignored quietly;
Claude Code's own events still run, on macOS, Linux and Windows paths and with CLAUDE_CONFIG_DIR.
Disposable folders only.
"""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest import mock

from test_v620_m1 import SCRIPTS

ROOT = SCRIPTS.parents[2]
SESSION = '5f0c8a52-2d7e-4b8e-9a43-1c6f0e9b7d21'
MAC = '/Users/alex/.claude/projects/-Users-alex-shop/' + SESSION + '.jsonl'


def load():
    spec = importlib.util.spec_from_file_location('pm720_hook_' + uuid.uuid4().hex, SCRIPTS / 'continuity_hook.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def claude(name='Stop', **extra):
    event = {'session_id': SESSION, 'prompt_id': str(uuid.uuid4()), 'transcript_path': MAC, 'cwd': '/Users/alex/shop',
             'permission_mode': 'default', 'hook_event_name': name}
    event.update(extra)
    return event


# Other apps' events, as their hook documentation gives them.
OTHERS = {
    'cursor_stop': {'conversation_id': 'c-1', 'generation_id': 'g-1', 'model': 'composer', 'hook_event_name': 'stop',
                    'cursor_version': '3.1.0', 'workspace_roots': ['/Users/alex/shop'], 'user_email': None,
                    'transcript_path': '/Users/alex/.cursor/projects/shop/agent-transcripts/c-1.jsonl', 'status': 'completed',
                    'loop_count': 0},
    'cursor_running_a_claude_code_hook': {'conversation_id': 'c-2', 'generation_id': 'g-2', 'hook_event_name': 'Stop',
                                          'cursor_version': '3.1.0', 'workspace_roots': ['/Users/alex/shop'], 'cwd': '',
                                          'session_id': SESSION, 'transcript_path': MAC},
    'copilot_camel_case': {'sessionId': 's-1', 'timestamp': 1793500000000, 'cwd': '/Users/alex/shop', 'source': 'startup'},
    'copilot_snake_case': {'hook_event_name': 'SessionStart', 'session_id': 's-2', 'timestamp': '2026-11-02T01:00:00.000Z',
                           'cwd': '/Users/alex/shop', 'source': 'startup'},
    'grok_build': {'hookEventName': 'Stop', 'sessionId': 'grok-1', 'cwd': '/Users/alex/shop', 'workspaceRoot': '/Users/alex/shop'},
    'grok_build_snake_case': {'hook_event_name': 'Stop', 'session_id': 'grok-2', 'cwd': '/Users/alex/shop'},
    'devin': {'session_id': 'devin-1', 'prompt_id': 'p-1', 'hook_event_name': 'Stop', 'stop_hook_active': False,
              'cwd': '/Users/alex/shop'},
    'devin_with_its_transcript': {'session_id': 'devin-2', 'prompt_id': 'p-2', 'hook_event_name': 'UserPromptSubmit',
                                  'prompt': 'hello', 'cwd': '/Users/alex/shop',
                                  'transcript_path': '/Users/alex/.devin/sessions/devin-2.jsonl'},
    'codex_shape': {'session_id': 'codex-1', 'turn_id': 't-1', 'hook_event_name': 'Stop', 'cwd': '/Users/alex/shop',
                    'transcript_path': '/Users/alex/.codex/sessions/2026/11/02/rollout-1.jsonl'},
}


class ClaudeCodeIdentityTests(unittest.TestCase):
    def setUp(self):
        self.hook = load()
        env = mock.patch.dict(os.environ)
        env.start(); self.addCleanup(env.stop)
        os.environ.pop('CLAUDE_CONFIG_DIR', None)

    def test_claude_codes_own_events_run_on_every_platform(self):
        for name in ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact', 'PostCompact', 'SubagentStart',
                     'SubagentStop', 'SessionEnd'):
            with self.subTest(event=name):
                self.assertIsNone(self.hook._claude_code_issue(claude(name)))
        for transcript in ('/home/alex/.claude/projects/-home-alex-shop/' + SESSION + '.jsonl',
                           'C:\\Users\\alex\\.claude\\projects\\C--shop\\' + SESSION + '.jsonl',
                           'C:/Users/alex/.claude/projects/C--shop/' + SESSION + '.jsonl',
                           '/root/.claude/projects/-workspace/transcript.jsonl'):
            with self.subTest(transcript=transcript):
                self.assertIsNone(self.hook._claude_code_issue(claude(transcript_path=transcript)))
        # Fields Claude Code adds over time (scratchpad, effort, agents) change nothing.
        self.assertIsNone(self.hook._claude_code_issue(claude(scratchpad_dir='/tmp/x', effort={'level': 'high'},
                                                              agent_id='a-1', agent_type='Explore', model='claude-opus-5')))

    def test_a_moved_claude_settings_folder_is_followed(self):
        with tempfile.TemporaryDirectory() as folder:
            transcript = os.path.join(folder, 'projects', 'shop', SESSION + '.jsonl')
            self.assertEqual(self.hook._claude_code_issue(claude(transcript_path=transcript)), 'not_a_claude_code_transcript')
            os.environ['CLAUDE_CONFIG_DIR'] = folder
            self.assertIsNone(self.hook._claude_code_issue(claude(transcript_path=transcript)))

    def test_other_apps_running_claude_codes_hooks_are_ignored(self):
        for app, event in OTHERS.items():
            with self.subTest(app=app):
                self.assertIsNotNone(self.hook._claude_code_issue(event))

    def test_an_incomplete_or_odd_event_is_ignored(self):
        for change in ({'session_id': ''}, {'session_id': None}, {'hook_event_name': 'stop'}, {'hook_event_name': ''},
                       {'transcript_path': None}, {'transcript_path': 'relative/.claude/projects/a.jsonl'},
                       {'transcript_path': '/Users/alex/.claude/projects/a.json'},
                       {'transcript_path': '/Users/alex/.claude/history/a.jsonl'}):
            with self.subTest(change=change):
                self.assertIsNotNone(self.hook._claude_code_issue(claude(**change)))

    def test_ignored_quietly_before_any_project_is_read(self):
        with tempfile.TemporaryDirectory() as folder:
            before = sorted(os.listdir(folder))
            for app in ('cursor_running_a_claude_code_hook', 'devin', 'grok_build_snake_case'):
                event = dict(OTHERS[app], cwd=folder)
                with self.subTest(app=app), mock.patch.object(self.hook, '_find_project',
                                                              side_effect=AssertionError('a project was looked for')):
                    self.assertIsNone(self.hook._handle(event, 'claude-code'))
                    self.assertEqual(self.hook._OUTCOME.get('code'), 'not_claude_code')
                    self.assertEqual(self.hook._OUTCOME.get('output'), 'none')
            self.assertEqual(sorted(os.listdir(folder)), before)

    def test_other_hosts_are_unchanged(self):
        # Codex's own hook and portable callers keep their rules: this check is for host claude-code only.
        with mock.patch.object(self.hook, '_find_project', return_value=None):
            for host in ('codex', 'portable'):
                with self.subTest(host=host):
                    self.assertIsNone(self.hook._handle(dict(OTHERS['codex_shape']), host))
                    self.assertEqual(self.hook._OUTCOME.get('code'), 'no_project')

    def test_claude_codes_own_event_reaches_the_project_search(self):
        with mock.patch.object(self.hook, '_find_project', return_value=None) as find:
            self.assertIsNone(self.hook._handle(claude('UserPromptSubmit', prompt='hi'), 'claude-code'))
        find.assert_called()
        self.assertEqual(self.hook._OUTCOME.get('code'), 'no_project')

    def test_the_rule_is_the_same_as_setups_dispatcher(self):
        # Project Memory Setup's dispatcher (pmsetup/host_identity.py) applies the same rule before any project is
        # read; its own tests use these events too. Here: the same reasons for the same events.
        fields = self.hook.OTHER_APP_FIELDS
        self.assertEqual(fields, frozenset({'cursor_version', 'conversation_id', 'generation_id', 'workspace_roots',
                                            'hookEventName', 'sessionId', 'workspaceRoot'}))
        reasons = {app: self.hook._claude_code_issue(event) for app, event in OTHERS.items()}
        self.assertEqual(reasons['cursor_stop'], 'other_app_event')
        self.assertEqual(reasons['grok_build'], 'other_app_event')
        self.assertEqual(reasons['copilot_snake_case'], 'not_a_claude_code_transcript')
        self.assertEqual(reasons['devin_with_its_transcript'], 'not_a_claude_code_transcript')


if __name__ == '__main__':
    unittest.main()
