# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Synthetic Cowork plugin/app files; no native host or identity qualification."""
import copy
import json
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest import mock
from test_v620_m1 import M1Fixture
import memory_v65_adapter_cowork as adapter


class CoworkFingerprintTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name);self.plugin=self.root/'plugin';self.app=self.root/'Claude.app'
        self.manifest={'name':'project-memory-test','version':'6.5.0'}
        self.server={'command':'uvx','args':['--from','${CLAUDE_PLUGIN_ROOT}/mcp-server','project-memory-cowork-host'],
                     'env':{'MEMORY_DIRECT_IO':'1','SECRET':'not-a-fingerprint-input'}}
        self.write('.claude-plugin/plugin.json',self.manifest)
        self.write('.mcp.json',{'mcpServers':{'project-memory-cowork-host':self.server}})
        self.bundle('2.31226.1')

    def write(self,name,value):
        p=self.plugin/name;p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(json.dumps(value));return p

    def bundle(self,version,identity='com.anthropic.claudefordesktop'):
        p=self.app/'Contents/Info.plist';p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(plistlib.dumps({'CFBundleIdentifier':identity,'CFBundleShortVersionString':version}))

    def current(self,**kw):
        return adapter.current(self.root,plugin_root=self.plugin,app_bundle=self.app,environment={},**kw)

    def hooks(self):
        return {'hooks':{event:[{'hooks':[{'type':'command','command':'python3 "${CLAUDE_PLUGIN_ROOT}/project_memory/scripts/continuity_hook.py"',
            'timeout':20}]}] for event in ('UserPromptSubmit','PostToolUse')}}

    def test_known_layout_is_read_only_and_does_not_claim_active_runtime_or_identity(self):
        before={str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        value=self.current();components=value['fingerprint']['components']
        self.assertEqual(components['host'],'cowork');self.assertEqual(components['installed_app_version'],'2.31226.1')
        self.assertIsNone(components['active_app_version']);self.assertIsNone(components['agent_runtime_version'])
        self.assertIsNone(components['agent_platform']);self.assertFalse(value['active_versions']['available'])
        self.assertTrue(value['integration']['core_server_entries_present'])
        self.assertTrue(value['integration']['integration_observation_complete'])
        self.assertFalse(value['integration']['effective_settings_verified'])
        self.assertIsNone(value['integration']['hook_entries_present'])
        self.assertEqual(before,{str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_unbound_transport_profile_does_not_import_an_engine_or_select_a_project(self):
        import builtins
        original=builtins.__import__
        def guarded(name,*args,**kwargs):
            if name in ('memory_db','memory_v61','memory_v62'):
                raise AssertionError('An unbound connection must not import a project engine.')
            return original(name,*args,**kwargs)
        before={str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        with mock.patch('builtins.__import__',side_effect=guarded):
            value=adapter.transport_profile(plugin_root=self.plugin,app_bundle=self.app,environment={})
        self.assertIsNone(value['fingerprint']['components']['engine_version'])
        self.assertFalse(value['project_selected']);self.assertFalse(value['store_accessed'])
        self.assertFalse(value['native_host_qualified'])
        self.assertEqual(value['fingerprint']['components']['installed_app_version'],'2.31226.1')
        self.assertEqual(before,{str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_secrets_and_unrelated_manifest_fields_never_change_or_enter_fingerprint(self):
        first=self.current();self.server['env']['SECRET']='a-completely-different-secret'
        self.server.update(headers={'Authorization':'PRIVATE-HEADER'},url='https://private.example/token')
        self.write('.mcp.json',{'mcpServers':{'project-memory-cowork-host':self.server}})
        self.manifest.update(description='Changed display text',userConfig={'password':{'default':'PRIVATE-VALUE'}})
        self.write('.claude-plugin/plugin.json',self.manifest)
        second=self.current();self.assertEqual(first['fingerprint'],second['fingerprint'])
        self.assertNotIn('PRIVATE',json.dumps(second));self.assertNotIn('different-secret',json.dumps(second))

    def test_only_exact_installer_bootstrap_is_a_supported_inline_launcher(self):
        args=['-I','-B','-c',adapter.COWORK_HOST_BOOTSTRAP,'${CLAUDE_PLUGIN_ROOT}/mcp-host',
              '--registry-file','/native/installation.json','--plugin-root','${CLAUDE_PLUGIN_ROOT}']
        known=adapter.launcher('/native/python/bin/python3',args)
        self.assertTrue(known['available']);self.assertIn({'builtin':'cowork_host_bootstrap_v1'},known['tokens'])
        self.assertNotIn(adapter.COWORK_HOST_BOOTSTRAP,json.dumps(known))
        args[3]+=';print("PRIVATE-INLINE-CONTENT")'
        unknown=adapter.launcher('/native/python/bin/python3',args)
        self.assertFalse(unknown['available']);self.assertNotIn('PRIVATE-INLINE-CONTENT',json.dumps(unknown))

    def test_app_plugin_direct_io_and_hook_changes_invalidate_fingerprint(self):
        first=self.current()['fingerprint']['sha256'];self.bundle('2.40000.1')
        second=self.current()['fingerprint']['sha256'];self.assertNotEqual(first,second)
        self.manifest['version']='8.3.1';self.write('.claude-plugin/plugin.json',self.manifest)
        third=self.current()['fingerprint']['sha256'];self.assertNotEqual(second,third)
        self.server['env']['MEMORY_DIRECT_IO']='0';self.write('.mcp.json',{'mcpServers':{'project-memory-cowork-host':self.server}})
        fourth=self.current()['fingerprint']['sha256'];self.assertNotEqual(third,fourth)
        self.write('hooks/hooks.json',self.hooks());fifth=self.current()
        self.assertNotEqual(fourth,fifth['fingerprint']['sha256']);self.assertTrue(fifth['integration']['hook_entries_present'])

    def test_supported_extra_paths_and_inline_servers_are_observed(self):
        self.manifest.update(hooks=['./config/hooks.json'],mcpServers={'project-memory-cowork-host':{**self.server,'enabled':False}})
        self.write('.claude-plugin/plugin.json',self.manifest);self.write('config/hooks.json',self.hooks())
        value=self.current()['integration'];self.assertTrue(value['hook_entries_present'])
        self.assertFalse(value['core_server_entries_present']);self.assertTrue(value['integration_observation_complete'])

    def test_missing_malformed_duplicate_and_oversized_files_report_incomplete(self):
        p=self.plugin/'.mcp.json'
        for raw in ('{"mcpServers":{},"mcpServers":{}}','[]','{','x'*(adapter.MAX_BYTES+1)):
            with self.subTest(size=len(raw)):
                p.write_text(raw);result=self.current()['integration']
                self.assertFalse(result['integration_observation_complete'])
        p.unlink();self.assertFalse(self.current()['integration']['core_server_entries_present'])
        (self.plugin/'.claude-plugin/plugin.json').unlink()
        self.assertFalse(self.current()['integration']['integration_observation_complete'])

    def test_outside_component_and_symlink_escape_are_not_read(self):
        outside=self.root/'outside.json';outside.write_text(json.dumps(self.hooks()))
        self.manifest['hooks']='./../outside.json';self.write('.claude-plugin/plugin.json',self.manifest)
        result=self.current()['integration'];self.assertFalse(result['integration_observation_complete'])
        self.assertFalse(result['selected_hook_entries_present'])
        if os.name!='nt':
            self.manifest.pop('hooks');self.write('.claude-plugin/plugin.json',self.manifest)
            (self.plugin/'hooks').mkdir();(self.plugin/'hooks/hooks.json').symlink_to(outside)
            result=self.current()['integration'];self.assertFalse(result['integration_observation_complete'])
            self.assertEqual(result['config_read_states']['hooks']['default'],'outside_plugin')

    def test_unknown_shell_and_secret_flags_stay_opaque(self):
        for args in (['--token','PRIVATE-ONE'],['--token','PRIVATE-TWO'],['$(PRIVATE-THREE)']):
            value=adapter.launcher('python3',args);self.assertFalse(value['available'])
            self.assertNotIn('PRIVATE',json.dumps(value))
        self.assertEqual(adapter.launcher('python3',['--token','PRIVATE-ONE']),adapter.launcher('python3',['--token','PRIVATE-TWO']))

    def test_embedding_bridge_presence_does_not_count_as_a_memory_server(self):
        self.write('.mcp.json',{'mcpServers':{'project-memory-embed-bridge':{
            'command':'uvx','args':['--from','${CLAUDE_PLUGIN_ROOT}/mcp-bridge','project-memory-bridge']}}})
        self.assertFalse(self.current()['integration']['core_server_entries_present'])

    def test_component_limits_and_remote_server_are_explicitly_incomplete(self):
        self.manifest['hooks']=[{}]*(adapter.MAX_SOURCES+1);self.write('.claude-plugin/plugin.json',self.manifest)
        self.assertFalse(self.current()['integration']['integration_observation_complete'])
        self.manifest.pop('hooks');self.write('.claude-plugin/plugin.json',self.manifest)
        self.write('.mcp.json',{'mcpServers':{'project-memory-cowork-host':{'type':'http','url':'https://private.example/secret'}}})
        value=self.current()['integration'];self.assertFalse(value['integration_observation_complete'])
        self.assertNotIn('private.example',json.dumps(value))

    def test_build_change_and_loss_of_config_observation_invalidate_old_fingerprint(self):
        path=self.app/'Contents/Info.plist';body=plistlib.loads(path.read_bytes());body['CFBundleVersion']='100'
        path.write_bytes(plistlib.dumps(body));first=self.current()['fingerprint']['sha256']
        body['CFBundleVersion']='101';path.write_bytes(plistlib.dumps(body))
        self.assertNotEqual(first,self.current()['fingerprint']['sha256'])
        path=self.plugin/'.mcp.json';path.unlink();absent=self.current()['fingerprint']['sha256']
        path.write_text('invalid');self.assertNotEqual(absent,self.current()['fingerprint']['sha256'])

    def test_unreported_plugin_and_wrong_or_invalid_app_metadata_stay_unknown(self):
        value=adapter.current(self.root,app_bundle=self.app,environment={})
        self.assertEqual(value['integration']['reason'],'plugin_root_unknown')
        self.bundle('9.9.9',identity='other.application');self.assertIsNone(self.current()['fingerprint']['components']['installed_app_version'])
        (self.app/'Contents/Info.plist').write_bytes(plistlib.dumps(['invalid']))
        self.assertEqual(self.current()['version_observation']['app_metadata_state'],'invalid_metadata')

    def test_invalid_plugin_roots_are_not_resolved_against_the_current_directory(self):
        for root in ('relative',True,{},'/invalid\x00root'):
            result=adapter.integration_config(root)
            self.assertEqual(result['reason'],'plugin_root_invalid')
            self.assertFalse(result['integration_observation_complete'])

    def test_private_transport_code_changes_are_fingerprinted_without_path_or_env_values(self):
        transport=self.root/'transport';transport.mkdir()
        for name in adapter.CODE_FILES:(transport/name).write_text('fixture code')
        env={'PROJECT_MEMORY_COWORK_PLUGIN_ROOT':str(self.plugin),'PROJECT_MEMORY_COWORK_TRANSPORT_DIR':str(transport),
             'SECRET':'PRIVATE-ENV','MEMORY_DIRECT_IO':'1'}
        first=adapter.current(self.root,app_bundle=self.app,environment=env)
        (transport/adapter.CODE_FILES[0]).write_text('changed fixture code')
        second=adapter.current(self.root,app_bundle=self.app,environment=env)
        self.assertNotEqual(first['fingerprint']['sha256'],second['fingerprint']['sha256'])
        self.assertNotIn(str(transport),json.dumps(second));self.assertNotIn('PRIVATE-ENV',json.dumps(second))


class CoworkHealthTests(M1Fixture):
    def test_core_cowork_health_is_specific_and_does_not_mutate_the_stores(self):
        f=self.fixture(open_task=False);before=self.sqlstate(f)
        with mock.patch.dict(os.environ,{'PROJECT_MEMORY_COWORK_PLUGIN_ROOT':str(f.root/'no-plugin')}):
            result=self.api(f,'health_status',host_session_key='cowork:fixture',observation_scope='project')
        self.assertTrue(result['ok'],result)
        self.assertEqual(result['data']['fingerprint']['components']['host'],'cowork')
        self.assertEqual(result['data']['fingerprint']['components']['adapter_version'],adapter.ADAPTER_VERSION)
        self.assertFalse(result['data']['native_host_qualified']);self.assertFalse(result['data']['mutation_ready'])
        self.assertEqual(before,self.sqlstate(f))


if __name__=='__main__':unittest.main()
