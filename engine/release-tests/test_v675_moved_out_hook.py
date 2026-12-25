# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.5: in a project moved out of this computer the hook records nothing and says why.

Real disposable store, moved out with the engine module Setup uses; the real continuity_hook front
door run as its own process, exactly as the global dispatcher runs it; synthetic Codex events.
"""
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import test_v668_hook_outcomes as outcome_cases
from test_v675_move import MOVE


class MovedOutHookTests(outcome_cases.HookOutcomeTests):
    for _name in [n for n in dir(outcome_cases.HookOutcomeTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {'MEMORY_DIRECT_IO': '1'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def move_out(self, f):
        # 7.2.1 (Mac checks): the temp folder's real path; Move refuses a linked one (on a Mac /var is a link).
        stick = Path(tempfile.mkdtemp(prefix='pm675-stick-')).resolve()
        self.addCleanup(shutil.rmtree, stick, True)
        return MOVE.move_out(f.db.parent.parent, stick / 'Project')

    def events(self, f):
        return len(self.query(f, 'SELECT * FROM pm_input_events'))

    def test_a_prompt_in_a_moved_out_project_is_not_recorded_and_the_agent_is_told(self):
        f = self.fresh()
        script = self.install(f)
        self.move_out(f)
        before = self.events(f)
        output, outcome = self.run_hook(f, script)
        self.assertEqual(outcome, {'code': 'moved_out', 'output': 'additional_context'})
        text = output['hookSpecificOutput']['additionalContext']
        self.assertTrue(text.startswith('PROJECT MEMORY MOVED OUT.'), text)
        self.assertIn('Undo the move', text)
        self.assertNotIn('CAPTURE REQUIRED', text)
        self.assertNotIn('—', text)
        self.assertEqual(self.events(f), before)

    def test_tool_events_in_a_moved_out_project_stay_quiet(self):
        f = self.fresh()
        script = self.install(f)
        self.move_out(f)
        event = self.event(f, 'chat-a', 'message-one', hook_event_name='PostToolUse', tool_name='shell')
        event.pop('prompt', None)
        outcome_file = f.memory / 'outcome-tool.json'
        import subprocess
        import sys
        clean = {k: v for k, v in os.environ.items() if not k.startswith('PROJECT_MEMORY_')}
        clean.update(MEMORY_DIRECT_IO='1', PROJECT_MEMORY_HOOK_OUTCOME_FILE=str(outcome_file), PROJECT_MEMORY_BACKGROUND='0')
        done = subprocess.run([sys.executable, '-B', str(script), '--host', 'codex'], input=json.dumps(event).encode(),
                              cwd=event['cwd'], env=clean, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), b'')
        self.assertEqual(json.loads(outcome_file.read_text()), {'code': 'moved_out', 'output': 'none'})

    def test_after_undo_the_move_prompts_are_recorded_again(self):
        f = self.fresh()
        script = self.install(f)
        self.move_out(f)
        MOVE.cancel_move_out(f.db.parent.parent)
        output, outcome = self.run_hook(f, script)
        self.assertEqual(outcome.get('code'), 'prompt_recorded', outcome)
        self.assertIn('CAPTURE REQUIRED', output['hookSpecificOutput']['additionalContext'])


    def copy_of(self, f):
        """The whole project folder copied to another folder (as onto a new computer)."""
        base = Path(tempfile.mkdtemp(prefix='pm675-copy-')).resolve()
        self.addCleanup(shutil.rmtree, base, True)
        root = base / 'Website Redesign'
        shutil.copytree(f.db.parent.parent, root)
        return root

    def spooled(self, root):
        return sorted(p.name for p in (root / 'project_memory' / 'runtime').rglob('EVT-*.json'))

    def test_a_copied_project_records_nothing_and_the_agent_is_told_to_move_in(self):
        f = self.fresh()
        self.install(f)
        root = self.copy_of(f)
        before = self.spooled(root)
        output, outcome = self.run_hook(f, root / 'project_memory/scripts/continuity_hook.py', cwd=root)
        self.assertEqual(outcome, {'code': 'copied', 'output': 'additional_context'})
        text = output['hookSpecificOutput']['additionalContext']
        self.assertTrue(text.startswith('PROJECT MEMORY COPY.'), text)
        self.assertIn('Move in', text)
        self.assertNotIn('CAPTURE REQUIRED', text)
        self.assertNotIn('\u2014', text)
        self.assertEqual(self.spooled(root), before, 'nothing is queued in the copy')

    def test_a_copy_of_a_moved_out_project_says_move_in_not_undo(self):
        f = self.fresh()
        self.install(f)
        self.move_out(f)
        root = self.copy_of(f)
        output, outcome = self.run_hook(f, root / 'project_memory/scripts/continuity_hook.py', cwd=root)
        self.assertEqual(outcome, {'code': 'copied', 'output': 'additional_context'})
        text = output['hookSpecificOutput']['additionalContext']
        self.assertNotIn('Undo the move', text)
        self.assertIn('Move in', text)

    def test_a_cloned_disk_says_it_came_from_another_computer(self):
        f = self.fresh()
        script = self.install(f)
        MOVE.record_computer(f.db.parent.parent)
        MOVE.write_json_file(f.memory / 'runtime' / 'computer.json', {'format': 1, 'computer': 'f' * 32})
        before = self.events(f)
        output, outcome = self.run_hook(f, script)
        self.assertEqual(outcome, {'code': 'other_computer', 'output': 'additional_context'})
        text = output['hookSpecificOutput']['additionalContext']
        self.assertTrue(text.startswith('PROJECT MEMORY FROM ANOTHER COMPUTER.'), text)
        self.assertIn('Move in', text)
        self.assertEqual(self.events(f), before)

if __name__ == '__main__':
    unittest.main()
