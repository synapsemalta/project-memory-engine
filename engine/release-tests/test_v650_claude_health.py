# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only Claude fingerprint, host separation and evidence-tier fixtures."""
import contextlib
import json
import os
import shlex
from pathlib import Path
import tempfile
import sqlite3
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_claude_collector as collector_cases
from memory_v65_claude_fingerprint import integration_config,current,reader_digest,READER_FILES
from memory_v65_health_tiers import ALL_CAPABILITIES,ASSISTED,AUTOMATIC,UNATTENDED,capability_tier
from memory_v65_mcp_health import ServerHealth
from memory_v65_adapter_claude import normalise_hook


class ClaudeFingerprintTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/'project';self.home=Path(self.temp.name)/'home'
        (self.root/'.claude').mkdir(parents=True);(self.home/'.claude').mkdir(parents=True)
        self.command='env MEMORY_DIRECT_IO=1 TOKEN=secret-one python3 /fixture/project_memory/continuity_hook.py --host claude-code'
        self.body={'hooks':{name:[{'hooks':[{'type':'command','command':self.command,'timeout':20}]}]
            for name in ('UserPromptSubmit','PostToolBatch')},
            'statusLine':{'type':'command','command':'python3 /fixture/project_memory/pm_statusline.py --project-root /fixture/project'},
            'permissions':{'allow':['mcp__project_memory_621__memory_search_saved'],'deny':[]},
            'env':{'TOKEN':'secret-one','MEMORY_DIRECT_IO':'1'}}
        self.write()

    def write(self):
        (self.root/'.claude/settings.json').write_text(json.dumps(self.body))

    def inspect(self,**kw):return integration_config(self.root,self.home,environment={},**kw)

    def fingerprint(self,meter=None):
        return current(self.root,home=self.home,environment={},meter=meter or {
            'fresh':True,'reported_cli_version':'2.1.300-fixture','sample':{'used_tokens':1000}})

    def test_selected_batch_hooks_and_statusline_are_observed_without_trust_claim(self):
        result=self.inspect()
        self.assertTrue(result['hook_entries_present']);self.assertTrue(result['statusline_entry_present'])
        self.assertTrue(result['integration_observation_complete']);self.assertFalse(result['effective_settings_verified'])
        self.assertFalse(result['core_server_entries_present'])
        self.assertEqual(result['selected_hook_events'],['PostToolBatch','UserPromptSubmit'])

    def test_secret_values_never_affect_fingerprint_but_direct_io_and_memory_rules_do(self):
        first=self.inspect();self.body['env']['TOKEN']='secret-two'
        for groups in self.body['hooks'].values():groups[0]['hooks'][0]['command']=self.command.replace('secret-one','secret-two')
        self.write();self.assertEqual(first['hashes'],self.inspect()['hashes'])
        self.assertNotIn('secret',json.dumps(self.fingerprint()))
        self.body['env']['MEMORY_DIRECT_IO']='0';self.write();changed=self.inspect()
        self.assertNotEqual(first['hashes'],changed['hashes'])
        self.body['permissions']['deny']=['mcp__project_memory_621__memory_checkpoint_task'];self.write()
        self.assertNotEqual(changed['hashes'],self.inspect()['hashes'])

    def test_hook_timeout_removal_and_local_statusline_replacement_change_observation(self):
        first=self.inspect();self.body['hooks']['PostToolBatch'][0]['hooks'][0]['timeout']=21;self.write()
        self.assertNotEqual(first['hashes'],self.inspect()['hashes'])
        del self.body['hooks']['PostToolBatch'];self.write()
        self.assertFalse(self.inspect()['selected_hook_entries_present'])
        self.assertIsNone(self.inspect()['hook_entries_present'])
        (self.root/'.claude/settings.local.json').write_text(json.dumps({'statusLine':{'type':'command','command':'other-program'}}))
        self.assertFalse(self.inspect()['statusline_entry_present'])

    def test_mcp_arguments_and_environments_are_selected_without_reading_credentials_into_output(self):
        path=self.root/'.mcp.json';body={'mcpServers':{'project-memory':{'command':'python3',
            'args':['/fixture/project_memory/server.py','--root','/fixture/project','--compact-tools'],
            'env':{'TOKEN':'secret-one','MEMORY_DIRECT_IO':'1'}}}}
        path.write_text(json.dumps(body));first=self.inspect();self.assertTrue(first['core_server_entries_present'])
        body['mcpServers']['project-memory']['env']['TOKEN']='secret-two';path.write_text(json.dumps(body))
        self.assertEqual(first['hashes'],self.inspect()['hashes'])
        body['mcpServers']['project-memory']['args']+=['--token','secret-two'];path.write_text(json.dumps(body))
        self.assertFalse(self.inspect()['integration_observation_complete'])
        self.assertNotIn('secret-two',json.dumps(self.inspect()))

    def test_embedding_bridge_is_not_core_memory_access(self):
        (self.root/'.mcp.json').write_text(json.dumps({'mcpServers':{'project-memory-embed-bridge':{
            'command':'python3','args':['/fixture/project_memory/bridge.py']}}}))
        self.assertFalse(self.inspect()['core_server_entries_present'])

    def test_invalid_duplicate_or_oversized_config_is_explicit_and_bounded(self):
        path=self.root/'.claude/settings.json'
        for text in ('{"hooks":{},"hooks":{}}','{"hooks":NaN}',' '*1048577,'[]'):
            path.write_text(text);out=self.inspect()
            self.assertFalse(out['integration_observation_complete']);self.assertIsNone(out['hook_entries_present'])
            self.assertLess(len(json.dumps(out)),4000)

    def test_extra_fields_do_not_change_hash_and_shell_substitution_is_never_executed(self):
        before=self.inspect();self.body['new_unrelated_host_option']={'password':'secret'};self.write()
        self.assertEqual(before['hashes'],self.inspect()['hashes'])
        marker=self.root/'must-not-exist'
        self.body['statusLine']['command']='python3 /fixture/project_memory/pm_statusline.py; touch '+str(marker)
        self.write();self.assertFalse(self.inspect()['integration_observation_complete']);self.assertFalse(marker.exists())

    def test_unhashed_environment_controls_and_reported_version_remain_unverified(self):
        a=integration_config(self.root,self.home,environment={'CLAUDE_AUTOCOMPACT_PCT_OVERRIDE':'50'})
        b=integration_config(self.root,self.home,environment={'CLAUDE_AUTOCOMPACT_PCT_OVERRIDE':'70'})
        self.assertEqual(a['hashes'],b['hashes']);self.assertEqual(a['unhashed_environment_controls'],['CLAUDE_AUTOCOMPACT_PCT_OVERRIDE'])
        first=self.fingerprint();self.assertFalse(first['active_versions']['available'])
        second=self.fingerprint({'fresh':True,'reported_cli_version':'2.1.301','sample':{'used_tokens':1000}})
        self.assertNotEqual(first['fingerprint']['sha256'],second['fingerprint']['sha256'])
        stale=self.fingerprint({'fresh':False,'reported_cli_version':'2.1.301'})
        self.assertIsNone(stale['version_observation']['reported_cli_version'])

    def test_usage_growth_is_not_a_version_change_and_codex_config_is_not_read(self):
        first=self.fingerprint();(self.root/'.codex').mkdir()
        (self.root/'.codex/config.toml').write_text('invalid unrelated Codex bytes')
        second=self.fingerprint({'fresh':True,'reported_cli_version':'2.1.300-fixture','sample':{'used_tokens':20000}})
        self.assertEqual(first['fingerprint'],second['fingerprint'])

    def test_config_directory_override_observes_contents_without_hashing_environment_value(self):
        override=Path(self.temp.name)/'separate';override.mkdir()
        (override/'settings.json').write_text(json.dumps({'disableAllHooks':True}))
        changed=integration_config(self.root,self.home,environment={'CLAUDE_CONFIG_DIR':str(override)})
        self.assertNotEqual(self.inspect()['hashes'],changed['hashes']);self.assertNotIn(str(override),json.dumps(changed))

    def test_chained_argv_changes_are_observed_without_executing_or_hashing_secrets(self):
        previous=self.root/'previous.json'
        previous.write_text(json.dumps(['env','TOKEN=secret-one','python3','/fixture/original.py']))
        self.body['statusLine']['command']+=' --previous-argv-file '+shlex.quote(str(previous));self.write()
        first=self.inspect();self.assertTrue(first['integration_observation_complete'])
        previous.write_text(json.dumps(['env','TOKEN=secret-two','python3','/fixture/original.py']))
        self.assertEqual(first['hashes'],self.inspect()['hashes'])
        previous.write_text(json.dumps(['python3','/fixture/replaced.py']))
        self.assertNotEqual(first['hashes'],self.inspect()['hashes'])
        previous.write_text('not json');self.assertFalse(self.inspect()['integration_observation_complete'])

    def test_missing_and_unreadable_settings_never_share_an_evidence_fingerprint(self):
        from memory_v65_health_control import evidence_states
        path=self.home/'.claude/settings.json'
        before=self.fingerprint()
        row={'capability':'meter','fingerprint_sha256':before['fingerprint']['sha256'],
             'state':'verified_in_use','evidence_key':'fixture-only','observed_ms':1}
        for body in ('{"broken":', ' '*1048577):
            path.write_text(body);after=self.fingerprint()
            self.assertFalse(after['integration']['integration_observation_complete'])
            self.assertNotEqual(before['fingerprint']['sha256'],after['fingerprint']['sha256'])
            self.assertEqual(evidence_states([row],after['fingerprint']['sha256'])['meter']['state'],'reverify_required')

    def test_reader_bytes_are_pinned_even_without_a_version_bump(self):
        directory=self.root/'readers';directory.mkdir()
        for name in READER_FILES:(directory/name).write_text('fixture reader')
        before=reader_digest(directory);self.assertIsNotNone(before)
        (directory/READER_FILES[0]).write_text('changed fixture reader')
        self.assertNotEqual(before,reader_digest(directory))
        (directory/READER_FILES[0]).unlink();self.assertIsNone(reader_digest(directory))

    def test_nonregular_configuration_is_refused_without_blocking(self):
        path=self.root/'.claude/settings.json';path.unlink()
        if hasattr(os,'mkfifo'):os.mkfifo(path)
        else:path.mkdir()
        out=self.inspect();self.assertIn(out['config_read_errors']['project'],('not_regular','unavailable_or_invalid'))
        self.assertFalse(out['integration_observation_complete'])


class TierTests(unittest.TestCase):
    def test_each_tier_needs_its_actual_operations_and_identity(self):
        states={name:{'state':'unknown'} for name in ALL_CAPABILITIES}
        states['mcp_connection']={'state':'verified_in_use'}
        self.assertIsNone(capability_tier(states)['highest_verified_tier'])
        for name in ASSISTED:states[name]={'state':'qualified'}
        self.assertEqual(capability_tier(states)['highest_verified_tier'],1)
        for name in AUTOMATIC:states[name]={'state':'qualified'}
        self.assertEqual(capability_tier(states)['highest_verified_tier'],2)
        for name in UNATTENDED:states[name]={'state':'qualified'}
        self.assertEqual(capability_tier(states,identity_exact=True)['highest_verified_tier'],3)
        self.assertEqual(capability_tier(states,identity_exact=False)['highest_verified_tier'],2)
        states['meter']={'state':'reverify_required'}
        self.assertEqual(capability_tier(states)['highest_verified_tier'],1)

    def test_unavailable_connection_is_distinct_from_missing_proof(self):
        self.assertIsNone(capability_tier({})['highest_verified_tier'])
        self.assertEqual(capability_tier({'mcp_connection':{'state':'unavailable'}})['highest_verified_tier'],0)

    def test_requested_checkpoint_retrieval_does_not_grant_episode_recovery(self):
        states={name:{'state':'qualified'} for name in ASSISTED if name!='recovery_package'}
        self.assertIsNone(capability_tier(states)['highest_verified_tier'])
        states['assisted_checkpoint_retrieval']={'state':'qualified'}
        result=capability_tier(states)
        self.assertEqual(result['highest_verified_tier'],1)
        self.assertEqual(result['assisted_recovery_capability'],'assisted_checkpoint_retrieval')
        self.assertIn('recovery',result['missing_capabilities'])
        self.assertNotIn('recovery_package',states)
        states['assisted_checkpoint_retrieval']={'state':'reverify_required'}
        self.assertIsNone(capability_tier(states)['highest_verified_tier'])


class ClaudeHealthWiring(M1Fixture):
    def fresh(self):
        helper=collector_cases.ClaudeWiringTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh();f.claude_helper=helper;helper.sample(f,10000)
        f.root=f.db.parent.parent
        (f.root/'.claude').mkdir(exist_ok=True)
        command='python3 /fixture/project_memory/continuity_hook.py --host claude-code'
        (f.root/'.claude/settings.json').write_text(json.dumps({'hooks':{name:[{'hooks':[{
            'type':'command','command':command}]}] for name in ('UserPromptSubmit','PostToolBatch')}}))
        return f

    def status(self,f,**kw):
        return f.core.execute('health_status',{'api_version':2,'request_id':str(uuid.uuid4()),
            **f.identity2,'task_run_id':f.identity['task_run_id'],'budget':{'max_bytes':32768},**kw})

    def batch(self,f,identity):
        return f.claude_helper.command(f,'PostToolBatch',tool_calls=[{
            'tool_use_id':identity,'tool_name':'Read','tool_response':'fixture'}])

    def test_hook_and_health_share_claude_fingerprint_and_batch_liveness_without_writes(self):
        f=self.fresh();out=self.batch(f,'health-one');before=self.sqlstate(f)
        with mock.patch('memory_v65_health_control.current',side_effect=AssertionError('Codex observer used for Claude')):
            status=self.status(f)
        self.assertTrue(status['ok'],status);d=status['data']
        self.assertEqual(d['fingerprint']['components']['host'],'claude-code')
        self.assertEqual(d['fingerprint']['sha256'],out['operation_result']['data']['scheduler_fingerprint'])
        self.assertIsNotNone(d['hook_marker']);self.assertEqual(before,self.sqlstate(f))
        self.batch(f,'health-two');second=self.status(f);self.assertNotEqual(d['hook_marker'],second['data']['hook_marker'])
        self.assertIsNone(second['data']['capability_tier']['highest_verified_tier'])

    def test_portable_batch_cannot_fake_new_command_hook_activity(self):
        f=self.fresh();self.batch(f,'real-command-fixture');before=self.status(f)['data']['hook_marker']
        event=normalise_hook({'session_id':'claude-fixture','hook_event_name':'PostToolBatch',
            'tool_calls':[{'tool_use_id':'portable-fixture','tool_name':'Read','tool_response':'fixture'}]})
        out=f.core.execute('hook_event',{'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
            **f.identity2,'task_run_id':f.identity['task_run_id'],'context_generation':0,
            'event_name':'PostToolBatch','event_id':str(uuid.uuid4()),'v65_event':event})
        self.assertTrue(out['ok'],out);after=self.status(f)
        self.assertEqual(before,after['data']['hook_marker'])

    def test_unrelated_codex_evidence_cannot_qualify_or_reverify_claude(self):
        f=self.fresh();self.batch(f,'claude-observation')
        # Foreign proof is synthetic fixture data, not a production admission
        # route or a change to the API-1 writer boundary.
        with contextlib.closing(sqlite3.connect(f.memory/'runtime/continuity.sqlite')) as conn:
            conn.execute('INSERT INTO pm65_compat_evidence VALUES(?,?,?,?,?,?)',
                ('0'*64,'native_identity','fixture:foreign-codex','qualified','{}',f.core.now()))
            conn.commit()
        result=self.status(f);self.assertTrue(result['ok'],result)
        self.assertEqual(result['data']['capabilities']['native_identity']['state'],'unknown')

    def test_declared_claude_host_routes_only_readonly_aggregate_health_not_native_identity(self):
        seen=[]
        def invoke(root,operation,request):
            seen.append((operation,request));return {'ok':True,'data':{}}
        server=ServerHealth();key,snapshot,exact=server.snapshot(invoke,'/fixture',{
            'project_id':'project','store_epoch':'epoch','host_session_key':'claude-code:caller-declared'},None)
        self.assertFalse(exact);self.assertEqual(key[1],'claude-code:unconfirmed')
        self.assertEqual(seen[0][1]['observation_scope'],'project')
        self.assertEqual(seen[0][1]['host_session_key'],'claude-code:unconfirmed')

    def test_missing_or_invalid_host_hint_does_not_break_health_diagnostics(self):
        for hint in (None,3,{},[]):
            seen=[]
            def invoke(root,operation,request):
                seen.append(request);return {'ok':True,'data':{}}
            key,snapshot,exact=ServerHealth().snapshot(invoke,'/fixture',{
                'project_id':'project','store_epoch':'epoch','host_session_key':hint},None)
            self.assertFalse(exact);self.assertEqual(key[1],'health:unconfirmed')
            self.assertEqual(seen[0]['observation_scope'],'project')


if __name__=='__main__':unittest.main()
