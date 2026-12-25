# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2.1: a project's connection opens its own memory only.

The per-project server (Claude Code's .mcp.json, Codex's .codex/config.toml: --root <project>) used to admit any
folder inside its root, so a project stored inside another project's folder, or a backup copy of a memory kept
there, was inside the parent's fence. Disposable folders only; no store is opened.
"""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SERVERS = [ROOT / folder / 'project-memory/mcp-server/project_memory_server.py'
           for folder in ('codex-plugin-folder', 'claude-plugin-folder')]


def load(path):
    spec = importlib.util.spec_from_file_location('pm721_server_' + path.parts[-4].split('-')[0], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NestedMemoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='pm721-access-')
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()          # the real path (on a Mac /var is a link)
        self.portfolio = self.home / 'Projects'
        for folder in ('project_memory', 'src/deep', 'Child/project_memory', 'Child/src',
                       'Backups/Child/project_memory', '.project-memory-backups/old/project_memory', 'Plain/notes'):
            (self.portfolio / folder).mkdir(parents=True)
        self.server = load(SERVERS[0])
        self.addCleanup(lambda: sys.path.remove(str(SERVERS[0].parent)) if str(SERVERS[0].parent) in sys.path else None)
        self.server.ALLOWED_ROOTS[:] = [str(self.portfolio)]

    def resolve(self, *parts):
        return self.server.resolve_project(str(self.portfolio.joinpath(*parts)))

    def test_the_project_itself_and_its_own_subfolders_still_resolve(self):
        self.assertEqual(self.server.resolve_project(None), str(self.portfolio))
        self.assertEqual(self.resolve(), str(self.portfolio))
        for parts in (('src',), ('src', 'deep'), ('Plain', 'notes'), ('project_memory',)):
            self.assertEqual(self.resolve(*parts), str(self.portfolio.joinpath(*parts)))

    def test_a_project_stored_inside_is_refused(self):
        for parts in (('Child',), ('Child', 'src'), ('Child', 'project_memory')):
            with self.subTest(parts=parts), self.assertRaises(self.server.AccessDenied) as caught:
                self.resolve(*parts)
            self.assertIn('holds its own Project Memory', str(caught.exception))
            # 7.3.0 Windows build: the refusal quotes the folder (repr), doubling Windows' backslashes (a hosted test run)
            self.assertIn(repr(str(self.portfolio / 'Child')), str(caught.exception))

    def test_backup_copies_of_a_memory_inside_are_refused(self):
        for parts in (('Backups', 'Child'), ('.project-memory-backups', 'old')):
            with self.subTest(parts=parts), self.assertRaises(self.server.AccessDenied):
                self.resolve(*parts)

    def test_the_most_specific_allowed_root_decides(self):
        child = self.portfolio / 'Child'
        self.server.ALLOWED_ROOTS[:] = [str(self.portfolio), str(child)]
        self.assertEqual(self.server.resolve_project(str(child)), str(child))
        self.assertEqual(self.server.resolve_project(str(child / 'src')), str(child / 'src'))
        with self.assertRaises(self.server.AccessDenied):
            self.resolve('Backups', 'Child')

    def test_dot_dot_and_links_cannot_reach_a_nested_memory(self):
        with self.assertRaises(self.server.AccessDenied):
            self.server.resolve_project(str(self.portfolio / 'src' / '..' / 'Child'))
        link = self.portfolio / 'shortcut'
        link.symlink_to(self.portfolio / 'Child', target_is_directory=True)
        with self.assertRaises(self.server.AccessDenied):
            self.server.resolve_project(str(link))

    def test_a_root_that_is_not_a_project_still_serves_the_projects_inside_it(self):
        """A folder registered to serve several projects (no project_memory/ of its own) works as before 7.2.1;
        the fence is for a project's own connection (Setup registers each project as its own root)."""
        container = self.home / 'Workspace'
        for name in ('One', 'Two'):
            (container / name / 'project_memory').mkdir(parents=True)
        self.server.ALLOWED_ROOTS[:] = [str(container)]
        self.assertEqual(self.server.resolve_project(str(container / 'One')), str(container / 'One'))
        self.assertEqual(self.server.resolve_project(str(container / 'Two')), str(container / 'Two'))

    def test_outside_every_root_is_still_refused(self):
        with self.assertRaises(self.server.AccessDenied) as caught:
            self.server.resolve_project(str(self.home))
        self.assertIn('outside every allowed root', str(caught.exception))

    def test_both_plugin_copies_carry_the_same_server(self):
        self.assertEqual(SERVERS[0].read_bytes(), SERVERS[1].read_bytes())


if __name__ == '__main__':
    unittest.main()
