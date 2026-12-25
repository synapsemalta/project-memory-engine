# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""S3 config observations: bounded, non-executing, and credential free."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
from memory_v65_fingerprint import command_shape, integration_config, current
from memory_v65_health_control import evidence_states


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)/'project'; self.home = Path(self.tmp.name)/'home'
        (self.root/'.codex').mkdir(parents=True); (self.home/'.codex').mkdir(parents=True)
        self.command = "env MEMORY_DIRECT_IO=1 TOKEN=secret-one '/usr/bin/python3' '/a/Project Memory/continuity_hook.py' --host codex"
        self.hooks = {'hooks':{name:[{'hooks':[{'type':'command','command':self.command,'timeout':20}]}]
                              for name in ('PostToolUse','UserPromptSubmit')}}
        self.write_hooks()

    def write_hooks(self):
        (self.root/'.codex/hooks.json').write_text(json.dumps(self.hooks))

    def inspect(self):
        return integration_config(self.root,self.home)

    def test_environment_values_other_than_direct_io_never_enter_hash(self):
        first=self.inspect()
        for groups in self.hooks['hooks'].values():
            groups[0]['hooks'][0]['command']=self.command.replace('secret-one','secret-two')
        self.write_hooks()
        self.assertEqual(first['hashes'],self.inspect()['hashes'])
        shape=command_shape(self.command)
        self.assertNotIn('secret-one',json.dumps(shape)); self.assertTrue(shape['available'])

    def test_direct_io_command_timeout_and_hook_removal_change_fingerprint(self):
        first=self.inspect()
        hook=self.hooks['hooks']['PostToolUse'][0]['hooks'][0]
        for key,value in [('command',self.command.replace('MEMORY_DIRECT_IO=1','MEMORY_DIRECT_IO=0')),('timeout',21)]:
            hook[key]=value; self.write_hooks(); second=self.inspect()
            self.assertNotEqual(first['hashes'],second['hashes']); first=second
        del self.hooks['hooks']['PostToolUse']; self.write_hooks()
        self.assertFalse(self.inspect()['hook_entries_present'])

    def test_mcp_environment_and_credential_arguments_are_not_hashed(self):
        file=self.root/'.codex/config.toml'
        body='[mcp_servers.project-memory]\ncommand="python3"\nargs=["/a/project_memory/server.py","--token","secret-one"]\n[mcp_servers.project-memory.env]\nAPI_KEY="secret-one"\nMEMORY_DIRECT_IO="1"\n'
        file.write_text(body); first=self.inspect()
        file.write_text(body.replace('secret-one','secret-two')); second=self.inspect()
        self.assertEqual(first['hashes'],second['hashes'])
        self.assertFalse(first['integration_observation_complete'])
        file.write_text(body.replace('MEMORY_DIRECT_IO="1"','MEMORY_DIRECT_IO="0"'))
        self.assertNotEqual(first['hashes'],self.inspect()['hashes'])

    def test_literal_mcp_launcher_paths_and_enabled_state_are_observed(self):
        file=self.root/'.codex/config.toml'
        body='[mcp_servers.project-memory]\ncommand="python3"\nargs=["/a/project_memory/server.py","--root","/some/project","--compact-tools"]\nenabled=true\n'
        file.write_text(body); first=self.inspect()
        self.assertTrue(first['integration_observation_complete'])
        file.write_text(body.replace('/some/project','/different/project'))
        self.assertNotEqual(first['hashes'],self.inspect()['hashes'])
        file.write_text(body.replace('enabled=true','enabled=false'))
        self.assertNotEqual(first['hashes'],self.inspect()['hashes'])

    def test_shell_substitution_is_opaque_and_not_executed(self):
        for raw in ('python3 /a/project_memory/hook.py; secret-one',
                    'env TOKEN=$(secret-one) python3 /a/project_memory/hook.py'):
            shape=command_shape(raw)
            self.assertFalse(shape['available']); self.assertNotIn('secret-one',json.dumps(shape))

    def test_malformed_nested_hooks_are_reported_without_exception(self):
        for value in (None,5,{'bad':'data'}):
            self.hooks['hooks']['PostToolUse'][0]['hooks']=value;self.write_hooks()
            result=self.inspect()
            self.assertFalse(result['integration_observation_complete'])
            self.assertFalse(result['hook_entries_present'])

    def test_missing_invalid_oversized_config_is_not_a_trust_claim(self):
        file=self.root/'.codex/hooks.json'
        for content,reason in ((None,'missing'),('not json','unavailable_or_invalid'),(' '*1048577,'oversized')):
            if content is None:file.unlink()
            else:file.write_text(content)
            result=self.inspect(); self.assertEqual(result['hook_config_reason'],reason)
            self.assertFalse(result['integration_observation_complete'])

    def test_unknown_fields_do_not_break_supported_launchers(self):
        first=self.inspect()
        self.hooks['future_field']={'anything':'secret-one'};self.write_hooks()
        self.assertEqual(first,self.inspect())

    def test_lost_config_observation_invalidates_prior_evidence(self):
        observer=lambda:{'available':True,'app_version':'fixture-app','cli_version':'fixture-cli','reason':None}
        for scope,path in [('global',self.home/'.codex/config.toml'),('project',self.root/'.codex/config.toml')]:
            with self.subTest(scope=scope):
                before=current(self.root,'fixture',home=self.home,active_observer=observer)
                self.assertTrue(before['integration']['integration_observation_complete'])
                row={'capability':'meter','fingerprint_sha256':before['fingerprint']['sha256'],
                     'state':'verified_in_use','evidence_key':'fixture-only','observed_ms':1}
                for raw in ('[broken', ' '*1048577):
                    path.write_text(raw)
                    after=current(self.root,'fixture',home=self.home,active_observer=observer)
                    self.assertFalse(after['integration']['integration_observation_complete'])
                    self.assertNotEqual(before['fingerprint']['sha256'],after['fingerprint']['sha256'])
                    self.assertEqual(evidence_states([row],after['fingerprint']['sha256'])['meter']['state'],'reverify_required')
                path.unlink()

    def test_nonregular_config_is_unavailable_without_opening_a_stream(self):
        path=self.root/'.codex/hooks.json';path.unlink()
        if hasattr(os,'mkfifo'):os.mkfifo(path)
        else:path.mkdir()
        result=self.inspect()
        self.assertFalse(result['integration_observation_complete'])
        self.assertIn(result['hook_config_reason'],('not_regular','unavailable_or_invalid'))

    def test_active_version_is_observed_not_inferred_from_rollout_header(self):
        result=current(self.root,'test-adapter',home=self.home,recorded_cli_version='older-version',
                       active_observer=lambda:{'available':False,'reason':'ancestry_missing'})
        values=result['fingerprint']['components']
        self.assertIsNone(values['active_versions']['cli_version'])
        self.assertIsNone(values['recorded_transcript_cli_version'])
        self.assertEqual(result['recorded_transcript_cli_version'],'older-version')
        self.assertNotIn('secret-one',json.dumps(result))


if __name__=='__main__':unittest.main()
