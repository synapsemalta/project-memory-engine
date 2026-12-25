# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0: a project's connection reads its family through Project Memory Setup, never by itself.

memory_family, memory_family_search and memory_project_search hand the read to Setup's family search (one call,
in its own process, found from Setup's own state file and current release); the connection's fence (7.2.1, D) is
unchanged. Disposable folders and a stand-in family search only; no store is opened.
"""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SERVERS = [ROOT / folder / 'project-memory/mcp-server/project_memory_server.py'
           for folder in ('codex-plugin-folder', 'claude-plugin-folder')]
STAND_IN = ('import json,sys\n'
            'request=json.loads(sys.stdin.read())\n'
            'sys.stdout.write(json.dumps({"ok":True,"read_only":True,"got":request}))\n')


def load(path):
    spec = importlib.util.spec_from_file_location('pm730_server_' + path.parts[-4].split('-')[0], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FamilyToolTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='pm730-family-')
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.project = self.home / 'Codex' / 'Projects'
        (self.project / 'project_memory').mkdir(parents=True)
        self.data = self.home / 'Project Memory'
        self.data.mkdir()
        self.server = load(SERVERS[0])
        self.addCleanup(lambda: sys.path.remove(str(SERVERS[0].parent)) if str(SERVERS[0].parent) in sys.path else None)
        self.server.ALLOWED_ROOTS[:] = [str(self.project)]

    def state(self, version='7.3.0'):
        (self.data / 'installation.json').write_text(json.dumps({'product_version': version, 'projects': {}}))
        os.chmod(self.data / 'installation.json', 0o600)

    def release(self, version='7.3.0', helper=STAND_IN):
        app = self.data / 'releases' / version / 'app' / 'search-server'
        app.mkdir(parents=True, exist_ok=True)
        (app / 'project_memory_family.py').write_text(helper)
        python = self.data / 'releases' / version / 'python' / ('python.exe' if os.name == 'nt' else 'bin/python3')
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_bytes(b'')
        return python

    def command(self):
        with mock.patch('memory_v651_standing_grant.setup_state_file', return_value=self.data / 'installation.json'):
            return self.server.setup_family_command()

    def test_setups_family_search_is_found_from_its_own_state_and_release(self):
        self.state(); python = self.release()
        command = self.command()
        self.assertEqual(command, [str(python), '-I', '-B',
                                   str(self.data / 'releases/7.3.0/app/search-server/project_memory_family.py')])

    def test_no_family_search_before_setup_730_or_outside_its_folder(self):
        self.assertIsNone(self.command())                       # no Setup state at all
        self.state('7.2.1'); self.release('7.2.1', helper='')
        os.remove(self.data / 'releases/7.2.1/app/search-server/project_memory_family.py')
        self.assertIsNone(self.command())                       # Setup 7.2.1 has none
        self.state('../7.3.0'); self.release()
        self.assertIsNone(self.command())                       # a version that is not a version
        self.state(); outside = self.home / 'elsewhere.py'; outside.write_text(STAND_IN)
        self.release()
        helper = self.data / 'releases/7.3.0/app/search-server/project_memory_family.py'
        helper.unlink(); helper.symlink_to(outside)
        self.assertIsNone(self.command())                       # never a file outside Setup's own folder

    def test_the_call_names_this_project_and_nothing_else(self):
        script = self.home / 'stand_in.py'; script.write_text(STAND_IN)
        with mock.patch.object(self.server, 'setup_family_command', return_value=[sys.executable, '-I', '-B', str(script)]):
            out = asyncio.run(self.server.family_call(None, {'operation': 'family_search', 'query': 'q', 'chat': 'c'}))
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['got'], {'format': 1, 'reader': str(self.project), 'operation': 'family_search',
                                      'query': 'q', 'chat': 'c'})
        with mock.patch.object(self.server, 'setup_family_command', return_value=None):
            out = asyncio.run(self.server.family_call(None, {'operation': 'family'}))
        self.assertEqual(out['error']['code'], 'FAMILY_UNAVAILABLE'); self.assertFalse(out['ok'])
        out = asyncio.run(self.server.family_call(str(self.home), {'operation': 'family'}))
        self.assertEqual(out['error']['code'], 'ROOT_DENIED')      # the connection's own fence still decides

    def test_the_three_tools_are_registered_read_only(self):
        seen = {}

        def register(**metadata):
            def decorate(function):
                seen[metadata['name']] = metadata
                return function
            return decorate
        self.server._register_family_tools(register)
        self.assertEqual(sorted(seen), ['memory_family', 'memory_family_search', 'memory_project_search'])
        self.assertTrue(all(m['annotations'].readOnlyHint for m in seen.values()))


if __name__ == '__main__':
    unittest.main()
