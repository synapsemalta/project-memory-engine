# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F57): the hook front door reports what it did as closed codes, and tells the agent
when this chat's previous prompt was probably not recorded (its hook timed out).

Real disposable store; the real continuity_hook front door run as its own process, exactly
as the global dispatcher runs it; synthetic Codex events.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import unittest

import test_v650_auto_binding as binding_cases

SCRIPTS = binding_cases.SCRIPTS


class HookOutcomeTests(binding_cases.AutomaticBindingTests):
    for _name in [n for n in vars(binding_cases.AutomaticBindingTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def install(self, f):
        shutil.copytree(SCRIPTS, f.memory / 'scripts', dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        return f.memory / 'scripts/continuity_hook.py'

    def ring(self, folder, chat, *entries):
        digest = hashlib.sha256(('codex:' + chat).encode()).hexdigest()[:16]
        path = folder / 'UserPromptSubmit.json'
        path.write_text(json.dumps({'format': 1, 'outcomes': [dict(e, session_sha256=digest) for e in entries]}))
        return path

    def run_hook(self, f, script, env=None, chat='chat-a', message='message-one', cwd=None):
        event = self.event(f, chat, message)
        if cwd is not None:
            event['cwd'] = str(cwd)
        outcome = f.memory / ('outcome-' + message + '.json')
        clean = {k: v for k, v in os.environ.items() if not k.startswith('PROJECT_MEMORY_')}
        # 6.6.8 (F61): no background chores from these hooks (the store is deleted after the test).
        clean.update(MEMORY_DIRECT_IO='1', PROJECT_MEMORY_HOOK_OUTCOME_FILE=str(outcome), PROJECT_MEMORY_BACKGROUND='0', **(env or {}))
        done = subprocess.run([sys.executable, '-B', str(script), '--host', 'codex'], input=json.dumps(event).encode(),
                              cwd=event['cwd'], env=clean, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        output = json.loads(done.stdout) if done.stdout.strip() else None
        recorded = json.loads(outcome.read_text()) if outcome.is_file() else {}
        return output, recorded

    def test_a_recorded_prompt_reports_prompt_recorded_and_no_content(self):
        f = self.fresh()
        script = self.install(f)
        output, outcome = self.run_hook(f, script)
        self.assertEqual(outcome.get('code'), 'prompt_recorded', outcome)
        self.assertEqual(outcome.get('output'), 'additional_context')
        self.assertIn('CAPTURE REQUIRED', output['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('Private first prompt', json.dumps(outcome))

    def test_the_agent_is_told_when_the_previous_prompt_timed_out(self):
        f = self.fresh()
        script = self.install(f)
        ring = self.ring(f.memory, 'chat-a',
                         {'id': 'old', 'status': 'timeout', 'started_at': time.time() - 120, 'error_code': 'TimeoutExpired'},
                         {'id': 'now', 'status': 'running', 'started_at': time.time()})
        output, _ = self.run_hook(f, script, {'PROJECT_MEMORY_HOOK_PROMPT_RING': str(ring), 'PROJECT_MEMORY_HOOK_OUTCOME_ID': 'now'})
        self.assertIn('previous message in this chat was probably not recorded',
                      output['hookSpecificOutput']['additionalContext'])

    def test_no_warning_after_a_recorded_prompt_or_for_another_chat(self):
        f = self.fresh()
        script = self.install(f)
        ring = self.ring(f.memory, 'chat-a',
                         {'id': 'old', 'status': 'ok', 'engine_code': 'prompt_recorded', 'started_at': time.time() - 60},
                         {'id': 'now', 'status': 'running', 'started_at': time.time()})
        output, _ = self.run_hook(f, script, {'PROJECT_MEMORY_HOOK_PROMPT_RING': str(ring), 'PROJECT_MEMORY_HOOK_OUTCOME_ID': 'now'})
        self.assertNotIn('probably not recorded', output['hookSpecificOutput']['additionalContext'])
        other = self.ring(f.memory, 'chat-b', {'id': 'old', 'status': 'timeout', 'started_at': time.time() - 60})
        output, _ = self.run_hook(f, script, {'PROJECT_MEMORY_HOOK_PROMPT_RING': str(other), 'PROJECT_MEMORY_HOOK_OUTCOME_ID': 'x'},
                                  message='message-two')
        self.assertNotIn('probably not recorded', output['hookSpecificOutput']['additionalContext'])

    def test_a_long_running_entry_counts_as_stopped_by_the_host(self):
        f = self.fresh()
        script = self.install(f)
        ring = self.ring(f.memory, 'chat-a', {'id': 'old', 'status': 'running', 'started_at': time.time() - 300})
        output, _ = self.run_hook(f, script, {'PROJECT_MEMORY_HOOK_PROMPT_RING': str(ring), 'PROJECT_MEMORY_HOOK_OUTCOME_ID': 'now'})
        self.assertIn('probably not recorded', output['hookSpecificOutput']['additionalContext'])

    def test_codex_clear_and_fork_restarts_are_not_refused(self):
        # 6.6.8: Codex documents SessionStart sources clear and fork; 6.6.7 refused them and
        # injected a false "RECOVERY REQUIRED ... unsupported" alarm into the new session.
        f = self.fresh()
        script = self.install(f)
        self.run_hook(f, script)                         # the chat's first prompt binds its task
        for source in ('clear', 'fork'):
            event = self.event(f, 'chat-a', 'message-one')
            event.update(hook_event_name='SessionStart', source=source)
            event.pop('prompt', None)
            clean = {k: v for k, v in os.environ.items() if not k.startswith('PROJECT_MEMORY_')}
            clean['MEMORY_DIRECT_IO'] = '1'
            clean['PROJECT_MEMORY_BACKGROUND'] = '0'   # 6.6.8 (F61): no background chores from test hooks
            done = subprocess.run([sys.executable, '-B', str(script), '--host', 'codex'], input=json.dumps(event).encode(),
                                  cwd=event['cwd'], env=clean, capture_output=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertNotIn('unsupported', done.stdout.decode(), source)

    def test_a_folder_that_is_no_project_reports_no_project(self):
        f = self.fresh()
        script = self.install(f)
        elsewhere = f.memory.parent.parent / 'elsewhere'
        elsewhere.mkdir(exist_ok=True)
        output, outcome = self.run_hook(f, script, cwd=elsewhere)
        self.assertIsNone(output)
        self.assertEqual(outcome.get('code'), 'no_project')


if __name__ == '__main__':
    unittest.main()
