# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Malformed selected integration structure cannot reuse healthy evidence."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
from memory_v65_fingerprint import integration_config


class CodexConfigShapeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'project';self.home=Path(self.tmp.name)/'home'
        (self.root/'.codex').mkdir(parents=True);(self.home/'.codex').mkdir(parents=True)
        self.hooks=self.root/'.codex/hooks.json';self.config=self.home/'.codex/config.toml'
        self.hooks.write_text('{"hooks":{}}');self.config.write_text('')

    def inspect(self):return integration_config(self.root,self.home)

    def test_malformed_server_container_cannot_match_an_empty_valid_config(self):
        baseline=self.inspect();self.assertTrue(baseline['integration_observation_complete'])
        for text in ('mcp_servers = []','mcp_servers = "secret-marker"','mcp_servers = 42'):
            self.config.write_text(text);value=self.inspect()
            self.assertFalse(value['integration_observation_complete'])
            self.assertNotEqual(baseline['hashes'],value['hashes'])
            self.assertNotIn('secret-marker',json.dumps(value))

    def test_invalid_memory_server_is_not_silently_omitted(self):
        baseline=self.inspect()
        self.config.write_text('mcp_servers.project-memory-621 = 42')
        value=self.inspect()
        self.assertFalse(value['integration_observation_complete'])
        self.assertNotEqual(baseline['hashes'],value['hashes'])

    def test_invalid_memory_environment_is_not_equivalent_to_absence(self):
        body='[mcp_servers.project-memory]\ncommand="python3"\nargs=["/project_memory/server.py"]\n'
        self.config.write_text(body);before=self.inspect()
        self.assertTrue(before['integration_observation_complete'])
        for extra in ('env="secret-marker"','env=[]','env=42'):
            self.config.write_text(body+extra);value=self.inspect()
            self.assertFalse(value['integration_observation_complete'])
            self.assertNotEqual(before['hashes'],value['hashes'])
            self.assertNotIn('secret-marker',json.dumps(value))

    def test_invalid_hook_entry_is_not_equivalent_to_an_empty_group(self):
        body={'hooks':{'PostToolUse':[{'hooks':[]}]}}
        self.hooks.write_text(json.dumps(body));before=self.inspect()
        body['hooks']['PostToolUse'][0]['hooks']=[42]
        self.hooks.write_text(json.dumps(body));value=self.inspect()
        self.assertFalse(value['integration_observation_complete'])
        self.assertNotEqual(before['hashes'],value['hashes'])

    def test_unrelated_server_values_are_outside_memory_observation_scope(self):
        before=self.inspect()
        self.config.write_text('mcp_servers.unrelated = "secret-marker"')
        self.assertEqual(before,self.inspect())


if __name__=='__main__':unittest.main()
