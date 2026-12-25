# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Disposable-store health and server wiring; synthetic SDK identity only."""
import asyncio
from contextvars import ContextVar
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture, SCRIPTS
import test_v650_watch_state as watch_cases
import test_v621_native_binding as binding_cases
from memory_v65_health_control import evidence_states, recovery_control_state
from memory_v65_mcp_health import ServerHealth, attach_report


class HealthAPITests(M1Fixture):
    def setup_watch(self):
        helper=watch_cases.S3WatchTests();self.addCleanup(helper.doCleanups)
        f,watch=helper.setup_scheduler();helper.due(f,watch)
        config=f.root/'.codex';config.mkdir(exist_ok=True)
        command='python3 /fixture/project_memory/scripts/continuity_hook.py --host codex'
        (config/'hooks.json').write_text(json.dumps({'hooks':{name:[{'hooks':[{'type':'command','command':command}]}]
            for name in ('UserPromptSubmit','PostToolUse')}}))
        # Record this config fingerprint before testing idle/silence. This is
        # still a synthetic hook fixture, never native qualification.
        watch.observe(f)
        self.assertTrue(binding_cases.BindingTests().bind(f)[1]['ok'])
        hook=f.module.load_module('health_command_fixture','memory_v61_hook.py')
        event={'session_id':'m1-fixture-chat','hook_event_name':'PostToolUse','agent_id':'root',
            'cwd':str(f.root),'event_id':str(uuid.uuid4()),'tool_use_id':'health-fixture-tool',
            'tool_name':'Bash','tool_response':'fixture','transcript_path':str(f.transcript)}
        with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}):
            handled,out=hook.handle(str(f.root),str(f.db),str(SCRIPTS/'memory_db.py'),event,'codex')
        self.assertTrue(handled,out);self.assertTrue(out['operation_result']['ok'],out)
        return f,watch

    def status(self,f,**fields):
        return self.api(f,'health_status',**fields)

    def test_health_has_no_task_creation_or_notice_capture(self):
        f=self.fixture(open_task=False);before=self.sqlstate(f)
        result=self.status(f)
        self.assertTrue(result['ok'],result);self.assertTrue(result['data']['read_only'])
        self.assertFalse(result['data']['mutation_ready'])
        self.assertEqual(before,self.sqlstate(f))
        self.assertEqual(result['data']['last_hooks'],[])
        self.assertEqual(result['data']['recovery_controls'],[])

    def test_card_diagnostic_excludes_payloads_and_unbounded_metadata(self):
        state={'episode_cursor': {'latest_episode': {'episode_id':'episode',
            'reset_receipt_id':'receipt', 'private_value':'do-not-return'}},
            'recovery_card': {'card_status':'accounted_before_output',
                'error':'CONTEXT_INCOMPLETE', 'context_generation':4,
                'card_payload_bytes':929, 'host_delivery_confirmed':False,
                'card_message':'private checkpoint', 'working_details':{'secret':'value'},
                'notice_delivery_id':'x'*161}}
        result=recovery_control_state('watch',state)
        self.assertEqual(result['card']['error'],'CONTEXT_INCOMPLETE')
        self.assertEqual(result['card']['context_generation'],4)
        self.assertFalse(result['card']['host_delivery_confirmed'])
        for private in ('private checkpoint','working_details','do-not-return','x'*161):
            self.assertNotIn(private,json.dumps(result))

    def test_card_diagnostic_obeys_existing_scope_and_has_no_write_effect(self):
        f,b=self.setup_watch();before=self.sqlstate(f)
        result=self.status(f)
        self.assertTrue(result['ok'],result)
        self.assertTrue(result['data']['recovery_controls'])
        self.assertEqual({x['watch_key'] for x in result['data']['recovery_controls']},
                         {x['watch_key'] for x in result['data']['last_hooks']})
        foreign=self.status(f,host_session_key='codex:another-chat')
        self.assertTrue(foreign['ok'],foreign)
        self.assertEqual(foreign['data']['recovery_controls'],[])
        self.assertEqual(before,self.sqlstate(f))

    def test_exact_task_scope_and_store_epoch_cannot_be_forged(self):
        f,b=self.setup_watch();before=self.sqlstate(f)
        for fields in ({'store_epoch':str(uuid.uuid4())},
                       {'task_run_id':f.identity['task_run_id'],'host_session_key':'codex:another-chat'}):
            result=self.status(f,**fields);self.assertFalse(result['ok'],result)
        self.assertEqual(before,self.sqlstate(f))

    def test_U5_removed_config_detected_without_hook_or_store_write(self):
        # 7.0.2: a home folder of its own. Since 6.5.1 hooks may also be installed for all projects
        # (~/.codex/hooks.json); where Setup did that, removing the project's file rightly stays unverified.
        import shutil, tempfile
        home=tempfile.mkdtemp(prefix='pm702-home-');self.addCleanup(shutil.rmtree,home,True)
        patch=mock.patch.dict(os.environ,{'HOME':home,'USERPROFILE':home});patch.start();self.addCleanup(patch.stop)
        f,b=self.setup_watch();before=self.sqlstate(f)
        first=self.status(f);self.assertTrue(first['ok'],first)
        self.assertTrue(first['data']['last_hooks'])
        (f.root/'.codex/hooks.json').unlink()
        second=self.status(f);self.assertTrue(second['ok'],second)
        self.assertNotEqual(first['data']['fingerprint']['sha256'],second['data']['fingerprint']['sha256'])
        self.assertEqual(second['data']['automatic_checkpointing'],'unavailable')
        self.assertEqual(before,self.sqlstate(f))

    def test_U4_U12_U13_independent_server_monitor_and_reconnect_preserve_pending_request(self):
        f,b=self.setup_watch();before=self.sqlstate(f)
        server=ServerHealth(settle_seconds=0);native={'thread_id':'m1-fixture-chat','turn_id':'fixture'}
        invoke=lambda root,op,req:f.core.execute(op,req)
        key,snapshot,exact=server.snapshot(invoke,str(f.root),f.identity2,native)
        self.assertEqual(server.report(key,snapshot,exact)['reason'],'idle_not_checked')
        for _ in range(2):
            ticket=server.begin(invoke,str(f.root),f.identity2,native)
            report=server.finish(invoke,str(f.root),f.identity2,native,ticket)
        self.assertEqual(report['reason'],'hooks_not_observed')
        self.assertIn('re-approve',report['trust_action'])
        self.assertEqual(report['automatic_checkpointing'],'unavailable')
        restarted=ServerHealth();restarted.startup(invoke,[str(f.root)])
        key,snapshot,exact=restarted.snapshot(invoke,str(f.root),f.identity2,native)
        result=restarted.report(key,snapshot,exact)
        self.assertIn(result['reason'],('idle_not_checked','integration_fingerprint_changed'))
        self.assertIsNotNone(result['last_hook_ms'])
        self.assertFalse(result['continuous_monitoring'])
        self.assertEqual(before,self.sqlstate(f))

    def test_U7_disconnected_observer_is_unknown_and_does_not_replay_save(self):
        f,b=self.setup_watch();before=self.sqlstate(f)
        server=ServerHealth()
        def disconnected(*args):raise ConnectionError('private transport data')
        key,snapshot,exact=server.snapshot(disconnected,str(f.root),f.identity2,None)
        result=server.report(key,snapshot,exact)
        self.assertEqual(result['state'],'unknown');self.assertFalse(result['available'])
        self.assertNotIn('private transport data',json.dumps(result))
        self.assertEqual(before,self.sqlstate(f))

    def test_U11_new_fingerprint_retains_historical_qualification(self):
        rows=[{'fingerprint_sha256':'old','capability':'meter','state':'qualified','evidence_key':'proof','observed_ms':1}]
        current=evidence_states(rows,'new')
        self.assertEqual(current['meter']['state'],'reverify_required')
        self.assertEqual(rows[0]['state'],'qualified')
        rows.insert(0,{'fingerprint_sha256':'old','capability':'meter','state':'unavailable','evidence_key':'failure','observed_ms':2})
        self.assertEqual(evidence_states(rows,'old')['meter']['state'],'unavailable')

    def test_health_budget_refuses_complete_output_instead_of_truncating(self):
        f,b=self.setup_watch();before=self.sqlstate(f)
        result=self.status(f,budget={'max_bytes':2048})
        self.assertFalse(result['ok']);self.assertEqual(result['error']['code'],'CONTEXT_INCOMPLETE')
        self.assertEqual(before,self.sqlstate(f))

    def test_health_enrichment_never_overruns_prepare_response_budget(self):
        result={'ok':True,'data':{'text':'a'*2030},'warnings':[]}
        report={'state':'unavailable','reason':'hooks_not_observed'}
        self.assertEqual(attach_report(result,report,'prepare_context',{'budget':{'max_bytes':2048}}),result)

    def test_completed_ticket_survives_cancellation_without_phantom_inflight(self):
        f,b=self.setup_watch();server=ServerHealth();invoke=lambda root,op,req:f.core.execute(op,req)
        native={'thread_id':'m1-fixture-chat','turn_id':'fixture'}
        ticket=server.begin(invoke,str(f.root),f.identity2,native)
        server.complete(ticket);server.complete(ticket)
        key,snapshot,exact=server.snapshot(invoke,str(f.root),f.identity2,native)
        status=server.report(key,snapshot,exact)
        self.assertEqual(status['inflight_calls'],0)
        self.assertEqual(status['completed_calls_since_hook'],1)

    def test_startup_alone_does_not_claim_an_observed_MCP_connection(self):
        f,b=self.setup_watch();server=ServerHealth();invoke=lambda root,op,req:f.core.execute(op,req)
        server.startup(invoke,[str(f.root)])
        status=server._roots[str(f.root)]
        self.assertEqual(status['capabilities']['mcp_connection']['state'],'unknown')
        self.assertEqual(status['server_completed_calls'],0)

    def test_U15_health_never_recommends_legacy_or_raw_store_workarounds(self):
        f,b=self.setup_watch();result=self.status(f)
        text=json.dumps(result['data']).lower()
        for phrase in ('add_step','raw sqlite','latest task'):
            self.assertNotIn(phrase,text)

    def test_missing_sdk_identity_refuses_current_request_prepare_but_recall_works(self):
        f,b=self.setup_watch();server=self.server(f)
        request_ctx=ContextVar('s3-missing-request')
        token=request_ctx.set(SimpleNamespace(meta={},session=object()));self.addCleanup(request_ctx.reset,token)
        with mock.patch('mcp.server.lowlevel.server.request_ctx',request_ctx):
            req=f.m1_helper.prepare_request(f,input_mode='current_request')
            out=asyncio.run(server.invoke_native(str(f.root),'prepare_context',req))
            self.assertFalse(out['ok'],out);self.assertFalse(out['data']['mutation_ready'])
            discovered=f.core.execute('discover',{'api_version':2,'request_id':str(uuid.uuid4())})
            tree=next(x for x in discovered['data']['registered_worktrees'] if x['worktree_id']=='WT-main')
            recalled=asyncio.run(server.invoke_native(str(f.root),'search_memory',
                {'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,'worktree_id':'WT-main',
                 'expected_worktree_sha256':tree['observation_sha256'],'intent':'exact','query':'fixture'}))
        self.assertTrue(recalled['ok'],recalled)

    def test_invalid_host_hint_reaches_native_core_validation_without_store_mutation(self):
        f=self.fixture();server=self.server(f);before=self.sqlstate(f)
        request_ctx=ContextVar('s7-invalid-host-hint')
        token=request_ctx.set(SimpleNamespace(meta={},session=object()));self.addCleanup(request_ctx.reset,token)
        with mock.patch('mcp.server.lowlevel.server.request_ctx',request_ctx):
            for hint in (None,3,{},[]):
                out=asyncio.run(server.invoke_native(str(f.root),'request_status',{
                    'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
                    'task_run_id':f.identity['task_run_id'],'host_session_key':hint}))
                self.assertFalse(out['ok'],out)
                self.assertIn(out['error']['code'],('VALIDATION_ERROR','UNSAFE_NOTICE_METADATA'))
        self.assertEqual(before,self.sqlstate(f))

    def server(self,f):
        path=SCRIPTS.parents[2]/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'
        spec=importlib.util.spec_from_file_location('s3_test_server',path)
        server=importlib.util.module_from_spec(spec);spec.loader.exec_module(server)
        server.ALLOWED_ROOTS=[str(f.root)];server.DIRECT_IO=True
        self.addCleanup(lambda:sys.path.remove(str(path.parent)) if str(path.parent) in sys.path else None)
        return server

    def test_native_tool_registration_has_readonly_health_and_watch_hints(self):
        f=self.fixture();server=self.server(f);registered={}
        def register(**metadata):
            def decorate(fn):registered[metadata['name']]=metadata;return fn
            return decorate
        server._register_v61_tools(register)
        for name in ('memory_health_status','memory_watch_status'):
            self.assertTrue(registered[name]['annotations'].readOnlyHint)

    def test_U6_native_cross_chat_guard_still_precedes_core_call(self):
        f=self.fixture();server=self.server(f)
        request_ctx=ContextVar('s3-request');token=request_ctx.set(SimpleNamespace(
            meta={'x-codex-turn-metadata':{'thread_id':'actual-chat','turn_id':'actual-turn'}},session=object()))
        self.addCleanup(request_ctx.reset,token)
        with mock.patch('mcp.server.lowlevel.server.request_ctx',request_ctx),mock.patch.object(server,'invoke_v61') as invoke:
            with self.assertRaises(server.AccessDenied):
                asyncio.run(server.invoke_native(str(f.root),'health_status',{'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2}))
            invoke.assert_not_called()

    def test_two_native_calls_report_missing_hooks_without_modifying_stores(self):
        f,b=self.setup_watch();server=self.server(f);before=self.sqlstate(f)
        server.SERVER_HEALTH.monitor.settle_seconds=0
        request_ctx=ContextVar('s3-request');token=request_ctx.set(SimpleNamespace(
            meta={'x-codex-turn-metadata':{'thread_id':'m1-fixture-chat','turn_id':'fixture-turn'}},session=object()))
        self.addCleanup(request_ctx.reset,token)
        with mock.patch('mcp.server.lowlevel.server.request_ctx',request_ctx):
            for _ in range(2):
                out=asyncio.run(server.invoke_native(str(f.root),'health_status',
                    {'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,'budget':{'max_bytes':32768}}))
        self.assertTrue(out['ok'],out)
        self.assertEqual(out['data']['server_health']['reason'],'hooks_not_observed')
        self.assertTrue(out['data']['server_health']['identity_exact'])
        self.assertEqual(before,self.sqlstate(f))


if __name__=='__main__':unittest.main()
