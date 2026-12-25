# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.4: Setup's check prompt is a check, not a request.

After an install or update, Setup lists the projects whose hooks have not run the new version yet
and gives the person a short prompt to send in a new chat there: "[Project Memory check] ...".
The hook front door answers it before any input notice or task binding: nothing is saved, the agent
is told to reply briefly, and the outcome record says prompt_check (Setup counts it as a run seen).
A long message that only starts with the prefix is still an ordinary request.

Real disposable store; the real continuity_hook front door run as its own process, exactly as the
global dispatcher runs it; synthetic Codex events.
"""
import json
import os
import subprocess
import sys
import unittest

import test_v668_hook_outcomes as outcome_cases

CHECK = ('[Project Memory check] Please confirm Project Memory is working in this project. '
         'This is a check from Project Memory Setup, not a new task.')


class CheckPromptTests(outcome_cases.HookOutcomeTests):
    for _name in [n for n in dir(outcome_cases.HookOutcomeTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def send(self, f, script, prompt, message='message-one', chat='chat-a'):
        event = self.event(f, chat, message)
        event['prompt'] = prompt
        outcome = f.memory / ('outcome-' + message + '.json')
        clean = {k: v for k, v in os.environ.items() if not k.startswith('PROJECT_MEMORY_')}
        clean.update(MEMORY_DIRECT_IO='1', PROJECT_MEMORY_HOOK_OUTCOME_FILE=str(outcome), PROJECT_MEMORY_BACKGROUND='0')
        done = subprocess.run([sys.executable, '-B', str(script), '--host', 'codex'], input=json.dumps(event).encode(),
                              cwd=event['cwd'], env=clean, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        output = json.loads(done.stdout) if done.stdout.strip() else None
        recorded = json.loads(outcome.read_text()) if outcome.is_file() else {}
        return output, recorded

    def counts(self, f):
        return {table: len(self.query(f, 'SELECT * FROM ' + table)) for table in ('pm_input_events', 'pm_task_runs')}

    def test_the_check_prompt_is_answered_and_nothing_is_saved(self):
        f = self.fresh()
        script = self.install(f)
        before = self.counts(f)
        output, outcome = self.send(f, script, CHECK)
        self.assertEqual(outcome, {'code': 'prompt_check', 'output': 'additional_context'})
        text = output['hookSpecificOutput']['additionalContext']
        self.assertEqual(output['hookSpecificOutput']['hookEventName'], 'UserPromptSubmit')
        self.assertTrue(text.startswith('PROJECT MEMORY CHECK.'), text)
        self.assertIn('not a task', text)
        self.assertNotIn('CAPTURE REQUIRED', text)
        self.assertNotIn('—', text)
        self.assertEqual(self.counts(f), before, 'no input notice and no task')

    def test_spacing_around_the_prefix_still_counts(self):
        f = self.fresh()
        script = self.install(f)
        output, outcome = self.send(f, script, '\n  ' + CHECK + '\n')
        self.assertEqual(outcome.get('code'), 'prompt_check')

    def test_a_long_message_after_the_prefix_is_an_ordinary_request(self):
        f = self.fresh()
        script = self.install(f)
        output, outcome = self.send(f, script, CHECK + ' Also rename every invoice file. ' + 'Details. ' * 60)
        self.assertEqual(outcome.get('code'), 'prompt_recorded', outcome)
        self.assertIn('CAPTURE REQUIRED', output['hookSpecificOutput']['additionalContext'])
        self.assertEqual(self.counts(f)['pm_input_events'], 1)

    def test_the_prefix_elsewhere_in_a_message_is_an_ordinary_request(self):
        f = self.fresh()
        script = self.install(f)
        output, outcome = self.send(f, script, 'What does ' + CHECK + ' mean?')
        self.assertEqual(outcome.get('code'), 'prompt_recorded', outcome)

    def test_after_a_check_the_next_message_is_recorded_as_usual(self):
        f = self.fresh()
        script = self.install(f)
        self.send(f, script, CHECK)
        output, outcome = self.send(f, script, 'Prepare the weekly batch.', message='message-two')
        self.assertEqual(outcome.get('code'), 'prompt_recorded', outcome)
        self.assertNotIn('probably not recorded', output['hookSpecificOutput']['additionalContext'])


if __name__ == '__main__':
    unittest.main()
