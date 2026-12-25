# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""A Claude Code session's hooks stay with the folder it started in (6.6.3).

Live test 12 (6.6.2, Claude Code): the model ran `cd project_memory/scripts` and every
later hook did nothing. Claude Code's hook `cwd` follows every `cd` the shell makes, into
a subfolder or into another project, while CLAUDE_PROJECT_DIR stays at the folder the
session started in. Routing required `cwd` to equal a registered worktree root, so the
next prompt, /compact and the recovery card were all missed. From 6.6.3 a Claude Code
session whose start folder is a registered worktree root routes every hook by that
folder, wherever its shell is, so one chat never splits across folders or projects.
Without such a start folder, and for every other host (whose `cwd` does not move), the
exact-root rule of 6.6.2 is unchanged. Disposable stores only.
"""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_v620_m2_capture as capture_cases
import test_v650_auto_binding as auto_cases
from test_v620_m1 import SCRIPTS

CHAT = '6c1f0e9b-7d21-4b8e-9a43-5f0c8a522d7e'
PROMPTS = ('5f0c8a52-2d7e-4b8e-9a43-1c6f0e9b7d21', '0b7d2161-4b8e-4a43-9c6f-0e9b7d215f0c',
           '9a435f0c-8a52-4d7e-8b8e-6c1f0e9b7d21')


class WorkingFolderTests(auto_cases.AutomaticBindingTests):
    for _name in [n for n in vars(auto_cases.AutomaticBindingTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def run_hook(self, f, event, host='codex', started=None):
        env = {'MEMORY_DIRECT_IO': '1', 'PROJECT_MEMORY_TASK_RUN_ID': '', 'CLAUDE_PROJECT_DIR': started or ''}
        with mock.patch.dict(os.environ, env):
            if not started:
                os.environ.pop('CLAUDE_PROJECT_DIR')
            handled, out = f.hook.handle(str(f.db.parent.parent), str(f.db), str(SCRIPTS / 'memory_db.py'), event, host)
        self.assertTrue(handled, out)
        return out

    def claude(self, f, n, cwd=None, started=None):
        """Claude Code prompt n of one chat; the session started in the project's top folder."""
        root = str(f.db.parent.parent)
        event = self.event(f, chat=CHAT, message='m%d' % n, prompt_id=PROMPTS[n], cwd=cwd or root)
        return self.run_hook(f, event, host='claude-code', started=root if started is None else started)

    def subfolder(self, f):
        folder = f.db.parent.parent / 'project_memory' / 'scripts' / 'deep'
        folder.mkdir(parents=True, exist_ok=True)
        return str(folder)

    def outside(self):
        folder = os.path.realpath(tempfile.mkdtemp(prefix='pm663-outside-'))
        self.addCleanup(shutil.rmtree, folder, True)
        return folder

    def runs(self, f):
        return self.query(f, 'SELECT task_run_id, worktree_id FROM pm_task_runs')

    def register_other_worktree(self, f):
        """A second registered worktree root in this store (another folder the shell can reach)."""
        other = self.outside()
        row = self.query(f, "SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        row.update(worktree_id='WT-other', canonical_root=other)
        capture_cases.CaptureTests().mutate_db(
            f, 'INSERT INTO pm_worktrees(' + ','.join(row) + ') VALUES(' + ','.join('?' for _ in row) + ')',
            tuple(row.values()))
        return other

    def test_claude_code_prompt_from_a_subfolder_stays_with_the_same_chat_task(self):
        f = self.fresh()
        run = self.claude(f, 0)['task_run_id']
        later = self.claude(f, 1, cwd=self.subfolder(f))
        self.assertIsNone(later.get('binding_error'), later)
        self.assertEqual(later['task_run_id'], run)
        self.assertTrue(later['notice_result']['notice_persisted'], later)
        self.assertEqual(len(self.runs(f)), 1, 'a subfolder never opens another task')
        events = self.query(f, 'SELECT task_run_id FROM pm_input_events ORDER BY rowid')
        self.assertEqual({e['task_run_id'] for e in events}, {run})

    def test_claude_code_first_prompt_from_a_subfolder_opens_the_task_in_the_session_worktree(self):
        f = self.fresh()
        out = self.claude(f, 0, cwd=self.subfolder(f))
        self.assertTrue(out['automatic_binding']['created'], out)
        self.assertEqual([r['worktree_id'] for r in self.runs(f)], ['WT-main'])

    def test_claude_code_shell_outside_the_project_uses_the_session_project(self):
        f = self.fresh()
        run = self.claude(f, 0)['task_run_id']
        later = self.claude(f, 1, cwd=self.outside())
        self.assertIsNone(later.get('binding_error'), later)
        self.assertEqual(later['task_run_id'], run)
        self.assertEqual(len(self.runs(f)), 1)

    def test_claude_code_shell_in_another_registered_root_never_splits_the_chat(self):
        f = self.fresh()
        other = self.register_other_worktree(f)
        run = self.claude(f, 0)['task_run_id']
        later = self.claude(f, 1, cwd=other)
        self.assertIsNone(later.get('binding_error'), later)
        self.assertEqual(later['task_run_id'], run)
        self.assertEqual(self.runs(f), [{'task_run_id': run, 'worktree_id': 'WT-main'}],
                         'the chat stays in the worktree it started in')

    def test_claude_code_without_a_registered_start_folder_keeps_the_exact_root_rule(self):
        f = self.fresh()
        elsewhere = self.outside()
        run = self.claude(f, 0, started=elsewhere)['task_run_id']
        self.assertEqual(len(self.runs(f)), 1, 'a prompt from the top folder still binds, as in 6.6.2')
        later = self.claude(f, 1, cwd=self.subfolder(f), started=elsewhere)
        self.assertIn('registered worktree root', str(later.get('binding_error')), later)
        self.assertIsNone(later.get('task_run_id'), later)
        again = self.claude(f, 2, started='')
        self.assertEqual(again['task_run_id'], run, 'without the variable the top folder routes as before')

    def test_other_hosts_never_use_claude_codes_project_variable(self):
        f = self.fresh()
        root = str(f.db.parent.parent)
        self.run_hook(f, self.event(f))
        for n, cwd in enumerate((self.subfolder(f), self.outside())):
            out = self.run_hook(f, self.event(f, message='message-%d' % n, cwd=cwd), started=root)
            self.assertIn('registered worktree root', str(out.get('binding_error')), out)
            self.assertIsNone(out.get('task_run_id'), out)
        self.assertEqual(len(self.runs(f)), 1)


class ContinuityHookProjectTests(unittest.TestCase):
    """The project helper picks the session's project for Claude Code, `cwd` otherwise."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('pm663_continuity_hook', SCRIPTS / 'continuity_hook.py')
        self.hook = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.hook)
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='pm663-hookroot-')))
        self.addCleanup(shutil.rmtree, self.base, True)
        # Nested projects, like a folder of projects that is itself activated.
        self.outer = self.project(self.base / 'Outer')
        self.inner = self.project(self.base / 'Outer' / 'Inner')
        self.plain = self.base / 'plain'; self.plain.mkdir()

    def project(self, root):
        scripts = root / 'project_memory' / 'scripts'; scripts.mkdir(parents=True)
        shutil.copy2(SCRIPTS / 'memory_db.py', scripts / 'memory_db.py')
        (root / 'project_memory' / 'memory.sqlite').write_bytes(b'')
        # A stand-in adapter that names the project it was loaded from.
        (scripts / 'memory_v61_hook.py').write_text(
            'def handle(root, db, helper, event, host):\n'
            '    return True, {"message": "handled by " + root}\n', encoding='utf-8')
        (root / 'src').mkdir()
        return root

    def handled_by(self, host, cwd, started=None):
        env = {'CLAUDE_PROJECT_DIR': str(started) if started else ''}
        event = {'session_id': CHAT, 'hook_event_name': 'UserPromptSubmit', 'cwd': str(cwd),
                 'transcript_path': '/home/user/.claude/projects/fixture/' + CHAT + '.jsonl'}   # 7.2: Claude Code's own folder
        with mock.patch.dict(os.environ, env):
            if not started:
                os.environ.pop('CLAUDE_PROJECT_DIR')
            out = self.hook._handle(event, host)
        return Path(out['hookSpecificOutput']['additionalContext'].removeprefix('handled by '))

    def test_find_project_walks_up_from_a_subfolder(self):
        self.assertEqual(self.hook._find_project(str(self.inner / 'src'))[0], str(self.inner))
        self.assertEqual(self.hook._find_project(str(self.outer / 'src'))[0], str(self.outer))
        self.assertIsNone(self.hook._find_project(str(self.plain)))

    def test_claude_code_session_stays_with_the_project_it_started_in(self):
        self.assertEqual(self.handled_by('claude-code', self.outer / 'src', started=self.inner), self.inner)
        self.assertEqual(self.handled_by('claude-code', self.inner / 'src', started=self.outer), self.outer)
        self.assertEqual(self.handled_by('claude-code', self.plain, started=self.outer), self.outer)

    def test_claude_code_without_a_project_start_folder_uses_cwd_as_before(self):
        self.assertEqual(self.handled_by('claude-code', self.inner, started=self.plain), self.inner)
        self.assertEqual(self.handled_by('claude-code', self.inner, started=self.outer / 'src'), self.inner,
                         'a start folder inside a project is not itself a project')
        self.assertEqual(self.handled_by('claude-code', self.outer / 'src'), self.outer)

    def test_other_hosts_never_use_claude_codes_project_variable(self):
        self.assertEqual(self.handled_by('codex', self.inner, started=self.outer), self.inner)
        self.assertEqual(self.handled_by('codex', self.outer / 'src', started=self.inner), self.outer)


if __name__ == '__main__':
    unittest.main()
