# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0.2: the engine fixes found by the test-suite audit, and the release contract that found two of them.

E1  the compatibility tools no longer ask for an upgrade memory_upgrade never performs (read-time settings);
E2  status reports only the hook events a shipped manifest registers;
E3  the plugins' hook script is the engine's hook script (it had stayed at 6.5.8);
E4  shell scripts are executable, on disk and in every release zip;
E5  the MCP server's package metadata names the release and every runtime file.
The contract checks (release_contract_702) are shown to fail on a copy of the tree with one thing broken, so a
passing release check is not an empty one. Disposable copies and stores only.
"""
import json
import os
import shutil
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

import release_contract_702 as contract
from test_v620_m1 import SCRIPTS

ROOT = SCRIPTS.parents[2]
SERVER = ROOT / 'codex-plugin-folder/project-memory/mcp-server'


class ReleaseContractBitesTests(unittest.TestCase):
    """Each check, on a copy of this tree with one thing broken."""

    @classmethod
    def setUpClass(cls):
        cls.base = Path(tempfile.mkdtemp(prefix='pm702-contract-'))
        cls.tree = cls.base / 'tree'
        shutil.copytree(ROOT, cls.tree, symlinks=True,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.pytest_cache'))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def broken(self, change):
        """A fresh copy of the tree with one change, removed after the test."""
        tree = Path(tempfile.mkdtemp(prefix='pm702-broken-')) / 'tree'
        self.addCleanup(shutil.rmtree, tree.parent, True)
        shutil.copytree(self.tree, tree, symlinks=True)
        change(tree)
        return tree

    def assertRefused(self, check, tree, *args):
        with self.assertRaises(AssertionError):
            check(self, tree, *args)

    def test_the_unbroken_copy_passes_every_tree_check(self):
        contract.check_hygiene(self, self.tree)
        contract.check_copies(self, self.tree)
        _, scope = contract.release_identity(self, self.tree)
        contract.check_safety(self, self.tree, scope)
        on_disk = sorted(p for p in self.tree.rglob('*') if p.suffix in contract.EXECUTABLE and 'release-tests' not in p.parts)
        self.assertTrue(on_disk)
        if os.name != 'nt':   # Windows files have no executable bit
            self.assertTrue(all(p.stat().st_mode & 0o100 for p in on_disk), 'E4: executable on disk')

    def test_debris_is_refused(self):
        for debris in ('codex-skills-folder/project-memory/scripts/__pycache__/memory_db.cpython-313.pyc',
                       'codex-skills-folder/project-memory/memory.sqlite', '.DS_Store', 'release/x.py.orig'):
            with self.subTest(debris=debris):
                def add(tree):
                    path = tree / debris
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'x')
                self.assertRefused(contract.check_hygiene, self.broken(add))

    def test_a_drifted_copy_is_refused(self):
        for target in ('codex-plugin-folder/project-memory/hooks/continuity_hook.py',            # E3
                       'claude-plugin-folder/project-memory/mcp-server/memory_v62.py',
                       'codex-plugin-folder/project-memory/skills/project-memory/SKILL.md'):
            with self.subTest(target=target):
                def drift(tree):
                    path = tree / target
                    path.write_bytes(path.read_bytes() + b'\n# drift\n')
                self.assertRefused(contract.check_copies, self.broken(drift))

    def test_a_missing_or_extra_engine_file_is_refused(self):
        def remove(tree):
            (tree / 'claude-plugin-folder/project-memory/mcp-server/memory_v62_reads.py').unlink()
        def extra(tree):
            (tree / 'codex-plugin-folder/project-memory/mcp-server/stray_module.py').write_text('x = 1\n')
        for change in (remove, extra):
            with self.subTest(change=change.__name__):
                self.assertRefused(contract.check_copies, self.broken(change))

    def test_a_version_out_of_step_is_refused(self):
        def plugin(tree):
            path = tree / 'claude-plugin-folder/project-memory/.claude-plugin/plugin.json'
            data = json.loads(path.read_text()); data['version'] = '6.2.0'; path.write_text(json.dumps(data))
        def package(tree):                                                                         # E5
            path = tree / 'codex-plugin-folder/project-memory/mcp-server/pyproject.toml'
            path.write_text(path.read_text().replace('version = "', 'version = "6.2.1-', 1))
        for change in (plugin, package):
            with self.subTest(change=change.__name__):
                self.assertRefused(contract.release_identity, self.broken(change))

    def test_handoff_switched_on_is_refused(self):
        def handoff(tree):
            path = tree / 'RELEASE-SCOPE.json'
            data = json.loads(path.read_text()); data['handoff_enabled'] = True; path.write_text(json.dumps(data))
        tree = self.broken(handoff)
        self.assertRefused(contract.check_safety, tree, json.loads((tree / 'RELEASE-SCOPE.json').read_text()))

    def test_a_shell_script_that_cannot_run_is_refused(self):                                    # E4
        if os.name != 'nt':   # Windows files have no executable bit; the archive check below runs everywhere
            def plain(tree):
                (tree / 'codex-skills-folder/project-memory/scripts/checkpoint.sh').chmod(0o644)
            self.assertRefused(contract.check_executables, self.broken(plain))

        def archived(tree):
            for archive in [p for p in tree.iterdir() if p.suffix in {'.zip', '.plugin', '.skill'}]:
                archive.unlink()
            with zipfile.ZipFile(tree / 'fixture.zip', 'w') as z:
                entry = zipfile.ZipInfo('scripts/checkpoint.sh', (2026, 10, 30, 0, 0, 0))
                entry.external_attr = 0o100644 << 16
                z.writestr(entry, b'#!/bin/sh\n')
        self.assertRefused(contract.check_executables, self.broken(archived))


class EngineFixTests(unittest.TestCase):

    def test_E1_read_time_settings_are_not_missing_configuration(self):
        sys.path.insert(0, str(SERVER))
        self.addCleanup(sys.path.remove, str(SERVER))
        import memory_db as mdb
        source = (SERVER / 'project_memory_server.py').read_text(encoding='utf-8')
        self.assertIn("key not in continuity_config and key not in optional", source)
        base = [k for k in mdb.CONTINUITY_DEFAULTS if k not in mdb.CONTINUITY_OPTIONAL_DEFAULTS]
        self.assertTrue(base and mdb.CONTINUITY_OPTIONAL_DEFAULTS)
        optional = getattr(mdb, 'CONTINUITY_OPTIONAL_DEFAULTS', {})
        missing = lambda config: sorted(k for k in mdb.CONTINUITY_DEFAULTS if k not in config and k not in optional)
        self.assertEqual(missing({k: mdb.CONTINUITY_DEFAULTS[k] for k in base}), [], 'base settings are complete')
        self.assertEqual(missing({k: mdb.CONTINUITY_DEFAULTS[k] for k in base[1:]}), [base[0]], 'a base setting still counts')

    def test_E2_reported_hook_events_are_each_manifests(self):
        for folder, host in (('codex-plugin-folder', 'codex'), ('claude-plugin-folder', 'claude-code')):
            plugin = ROOT / folder / 'project-memory'
            manifest = set(json.loads((plugin / 'hooks/hooks.json').read_text(encoding='utf-8'))['hooks'])
            for hook in (plugin / 'hooks/continuity_hook.py', SCRIPTS / 'continuity_hook.py'):
                with self.subTest(folder=folder, hook=hook.parent.name):
                    reported = contract.constants(hook)['HOOK_CAPABILITIES_BY_HOST'][host]
                    self.assertEqual(set(reported), manifest)

    def test_E5_package_metadata_names_every_runtime_file(self):
        for folder in ('codex-plugin-folder', 'claude-plugin-folder'):
            server = ROOT / folder / 'project-memory/mcp-server'
            package = tomllib.loads((server / 'pyproject.toml').read_text(encoding='utf-8'))
            runtime = {p.name for p in server.iterdir() if p.is_file() and p.suffix in {'.py', '.json'}}
            wheel = package['tool']['hatch']['build']['targets']['wheel']['only-include']
            self.assertEqual(set(wheel), runtime)
            self.assertEqual(set(package['tool']['hatch']['build']['targets']['sdist']['include']),
                             runtime | {'pyproject.toml', 'README.md'})
            self.assertEqual(package['project']['version'],
                             contract.constants(SCRIPTS / 'memory_v62.py')['VERSION'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
