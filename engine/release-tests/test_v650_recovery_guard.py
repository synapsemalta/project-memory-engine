# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Shared read-budget tests use disposable stores and explicit fixture attestors."""
import asyncio
import builtins
import os
from contextvars import ContextVar
import copy
import json
from types import SimpleNamespace
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_recovery_package as package_cases
import test_v650_episode_store as episode_cases
import test_routine_save_641 as routine_cases
import test_v620_m2_bootstrap as bootstrap_cases


class RecoveryReadGuardTests(M1Fixture):
    def test_stale_generation_is_reported_before_budget_checks_without_charging(self):
        for used in (12000,200000):
            with self.subTest(post_used=used):
                f=self.fresh(post_used=used);before=self.sqlstate(f)
                out=f.core.execute('watch_status',self.base(f,context_generation=f.generation-1))
                self.assertFalse(out['ok'],out)
                self.assertEqual(out['error']['code'],'REBASE_REQUIRED')
                self.assertFalse(out['data']['mutation_ready'])
                self.assertEqual(before,self.sqlstate(f))

    def fresh(self,**kw):
        helper=package_cases.RecoveryPackageTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh(**kw);f.package_helper=helper
        return f

    def base(self,f,**kw):
        return {'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
                'task_run_id':f.identity['task_run_id'],'context_generation':f.generation,
                'deadline_ms':30000,**kw}

    def prepare(self,f,**kw):
        request={'active_request_ref':f.saved['data']['active_request_ref'],
                 'query':'recovery baseline','intent':'exact','max_records':0,**kw}
        return f.core.execute('prepare_context',self.base(f,**request))

    def ledger(self,f):return f.package_helper.ledger(f)

    def larger_window_fixture(self,f):
        # Coherent synthetic 475K meter/policy state for R1's multi-read case.
        # This is not an observation of the real host's configured capacity.
        helper=episode_cases.EpisodeStoreTests();self.addCleanup(helper.doCleanups)
        with helper.tx(f) as conn:
            key,state=conn.execute('SELECT watch_key,state_json FROM pm65_watch').fetchone()
            state=json.loads(state);state['effective_capacity_tokens']=475000
            state['context_capacity_tokens']=475000   # 6.7.1: recovery reads the chat's real room first
            state['recovery_meter']['sample']['window_tokens']=475000
            # The fixture declares a pre-existing 475K host, not an unexplained
            # capacity change. Keep all numeric baselines/cursors coherent.
            if state.get('capacity_baseline'):state['capacity_baseline']['window_tokens']=475000
            if state.get('last_sample'):state['last_sample']['window_tokens']=475000
            for name in ('cursor','episode_meter_cursor'):
                numeric=(state.get(name) or {}).get('numeric_state') or {}
                if numeric.get('capacity_baseline'):numeric['capacity_baseline']['window_tokens']=475000
                if numeric.get('sample'):numeric['sample']['window_tokens']=475000
            conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?',(json.dumps(state),key))

    def test_file_error_and_new_transcript_cannot_inflate_recovery_capacity(self):
        f=self.fresh()
        header=f.transcript.read_text().splitlines()[0]
        # Invalidate the episode cursor, then restore an apparently clean tail.
        f.transcript.write_text('not-json\n');f.lifecycle.ok(f,'PostToolUse','unreadable-fixture')
        f.transcript.write_text(header+'\n');f.meter_writer.sample(f,12000,window=1000000)
        f.lifecycle.ok(f,'PostToolUse','rotated-fixture')
        state=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        self.assertFalse(state['recovery_meter']['available'])
        self.assertFalse(state['recovery_meter']['fresh'])
        self.assertEqual(state['capacity_baseline']['window_tokens'],256000)

    def test_prepare_closes_recovery_and_subsequent_expansions_use_normal_read_budgets(self):
        f=self.fresh();self.larger_window_fixture(f);results=[]
        results.append(f.package_helper.package(f));self.assertTrue(results[-1]['ok'],results[-1])
        results.append(self.prepare(f));self.assertTrue(results[-1]['ok'],results[-1])
        total=sum(len(f.module.canonical(x).encode())+600 for x in results)
        self.assertEqual(self.ledger(f)['state'],'prepared')
        self.assertFalse(results[-1]['data']['recovery_budget']['recovery_open'])
        self.assertEqual(len({x['data']['recovery_budget']['recovery_id'] for x in results}),1)
        for _ in range(2):
            request=self.base(f,active_request_ref=f.saved['data']['active_request_ref'],
                              context_id=results[-1]['data']['context_id'],refs=[],max_records=0)
            results.append(f.core.execute('expand_records',request));self.assertTrue(results[-1]['ok'],results[-1])
            self.assertNotIn('recovery_budget',results[-1]['data'])
        self.assertEqual(self.ledger(f)['charged_bytes'],total);self.assertEqual(self.ledger(f)['reserved_bytes'],0)
        self.assertLessEqual(total,28500)

    def test_package_and_status_use_one_allowance_and_exact_response_bytes(self):
        f=self.fresh();first=f.package_helper.package(f);self.assertTrue(first['ok'],first)
        request={k:v for k,v in self.base(f,active_request_id=f.active_request_id).items() if k!='context_generation'}
        second=f.core.execute('request_status',request);self.assertTrue(second['ok'],second)
        self.assertEqual(first['data']['recovery_budget']['recovery_id'],second['data']['recovery_budget']['recovery_id'])
        self.assertEqual(self.ledger(f)['charged_bytes'],sum(len(f.module.canonical(x).encode())+600 for x in (first,second)))
        self.assertEqual(self.ledger(f)['reserved_bytes'],0)

    def test_disabled_recovery_keeps_task_open_and_read_independent_of_optional_imports(self):
        helper=bootstrap_cases.BootstrapTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh('local-direct');original=builtins.__import__
        with (f.memory/'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  v65_recovery_enabled: false\n')
        def without_recovery_runtime(name,*args,**kwargs):
            # The pure feature policy is now a core dependency. All optional
            # 6.5 engines remain unavailable in this disabled-recovery test.
            if name.startswith('memory_v65_') and name!='memory_v65_features':
                raise ModuleNotFoundError('Synthetic isolated import path: '+name)
            return original(name,*args,**kwargs)
        with mock.patch('builtins.__import__',side_effect=without_recovery_runtime):
            helper.opened(f)
            request={'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
                     'task_run_id':f.identity['task_run_id']}
            result=f.core.execute('request_status',request)
        self.assertTrue(result['ok'],result)
        self.assertEqual(self.query(f,"SELECT name FROM sqlite_master WHERE name='pm65_recovery_ledger'",plane='continuity'),[])

    def test_context_preflight_reserves_before_registration_and_keeps_required_intent_complete(self):
        f=self.fresh();observed=[]
        def inspect_preflight(name,core,details):
            if name=='pm65_read_preflight_reserved':
                observed.append(details['delivery_id'])
                self.assertGreater(self.ledger(f)['reserved_bytes'],0)
                task=self.query(f,'SELECT baseline_required FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]
                self.assertEqual(task['baseline_required'],1)
        f.core.fault_hook=inspect_preflight
        try:result=self.prepare(f)
        finally:f.core.fault_hook=None
        self.assertTrue(result['ok'],result);self.assertTrue(observed)
        self.assertTrue(result['data']['required_complete']);self.assertTrue(result['data']['mutation_ready'])
        self.assertIn('request',result['data']['request_manifest'])
        self.assertEqual(self.ledger(f)['charged_bytes'],len(f.module.canonical(result).encode())+600)
        self.assertEqual(self.ledger(f)['reserved_bytes'],0)

    def test_insufficient_budget_refuses_before_a_new_context_is_registered(self):
        f=self.fresh(post_used=150000)
        before=self.query(f,'SELECT * FROM pm_contexts')
        result=self.prepare(f);self.assertFalse(result['ok'],result)
        self.assertIn(result['error']['code'],{'CONTEXT_INCOMPLETE','RECOVERY_BUDGET_EXCEEDED'})
        self.assertEqual(before,self.query(f,'SELECT * FROM pm_contexts'))
        self.assertEqual(self.query(f,'SELECT baseline_required FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]['baseline_required'],1)

    def test_normal_child_refusal_is_charged_without_granting_authority(self):
        f=self.fresh();f.core.recovery_input_attestor=None
        result=self.prepare(f);self.assertFalse(result['ok'],result)
        self.assertEqual(result['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')
        self.assertFalse(result['data']['mutation_ready'])
        self.assertEqual(self.ledger(f)['charged_bytes'],len(f.module.canonical(result).encode())+600)

    def test_budgeted_saved_search_uses_exact_binding_without_creating_or_capturing_a_task(self):
        f=self.fresh();tree=self.query(f,"SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        request={'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
            'worktree_id':'WT-main','expected_worktree_sha256':f.core._worktree_fingerprint(tree),
            'query':'missing optional record','intent':'exact','max_records':0,'deadline_ms':30000}
        before=self.sqlstate(f)['durable'];result=f.core.execute('search_memory',request)
        self.assertTrue(result['ok'],result);self.assertFalse(result['data']['mutation_ready'])
        self.assertEqual(before,self.sqlstate(f)['durable'])
        self.assertEqual(self.ledger(f)['charged_bytes'],len(f.module.canonical(result).encode())+600)

    def test_accounting_failure_preserves_real_registered_context_as_historical_evidence(self):
        f=self.fresh()
        def fail(name,core,details):
            if name=='pm65_read_response_reserved':raise ValueError('fixture accounting interruption after preparation')
        f.core.fault_hook=fail
        try:result=self.prepare(f)
        finally:f.core.fault_hook=None
        self.assertFalse(result['ok'],result);self.assertEqual(result['error']['code'],'RECOVERY_DELIVERY_INCOMPLETE')
        self.assertTrue(result['durable_committed']);self.assertFalse(result['data']['mutation_ready'])
        cid=result['data']['historical_context_id']
        self.assertTrue(self.query(f,'SELECT * FROM pm_contexts WHERE context_id=?',(cid,)))
        self.assertNotIn('request_manifest',result['data'])

    def test_oversized_finalizer_preserves_actual_context_commit_without_returning_authority(self):
        f=self.fresh()
        def oversized(result,**kwargs):
            result['data']['fixture_transport_error']='x'*50000
            return result
        f.core.recovery_response_finalize=oversized
        result=self.prepare(f)
        self.assertFalse(result['ok'],result);self.assertEqual(result['error']['code'],'RECOVERY_DELIVERY_INCOMPLETE')
        self.assertTrue(result['durable_committed']);self.assertFalse(result['data']['mutation_ready'])
        self.assertTrue(self.query(f,'SELECT * FROM pm_contexts WHERE context_id=?',(result['data']['historical_context_id'],)))
        self.assertGreater(self.ledger(f)['reserved_bytes'],0)
        self.assertNotIn('fixture_transport_error',result['data'])

    def test_R9_checkpoint_and_optional_summary_use_exact_references_but_required_policy_stays_complete(self):
        helper=package_cases.RecoveryPackageTests();self.addCleanup(helper.doCleanups)
        f=helper.seeded_recovery();f.package_helper=helper
        package=helper.package(f,query='Optional exact source used by this workflow');self.assertTrue(package['ok'],package)
        result=self.prepare(f,query='Optional exact source used by this workflow',intent='implementation',max_records=6)
        self.assertTrue(result['ok'],result);data=result['data'];did=package['data']['recovery_budget']['delivery_id']
        for field,value in package['data']['package']['core'].items():
            ref=data['checkpoint']['working_details'][field]
            self.assertEqual(ref['delivered_in'],did);self.assertEqual(ref['reference']['sha256'],f.module.digest(value))
        item=next(item for item in data['relevant'] if item['id']=='KNOWLEDGE-A')
        self.assertEqual(item['delivered_in'],did);self.assertEqual(item['delivered_representation'],'package_summary')
        self.assertFalse(item['full_record_delivered']);self.assertNotIn('content',item)
        policy=next(item for item in data['required'] if item['id']=='POLICY-A')
        self.assertIn('content',policy);self.assertNotIn('delivered_in',policy)
        self.assertIn('completion_conditions',data['request_manifest']['request'])
        self.assertFalse(data['checkpoint']['used_as_current_intent'])
        self.assertEqual(self.ledger(f)['charged_bytes'],sum(len(f.module.canonical(x).encode())+600 for x in (package,result)))

    def test_current_native_capture_survives_child_boundary_but_another_turn_cannot_reuse_it(self):
        f=self.fresh();self.larger_window_fixture(f);f.identity['context_generation']=f.generation
        helper=routine_cases.RoutineSaveTests();self.addCleanup(helper.doCleanups)
        helper.native(f,turn='fixture-current-native-turn')
        ref=helper.current(f)['ref']
        current=self.prepare(f,active_request_ref=ref,input_mode='current_request')
        self.assertTrue(current['ok'],current);self.assertTrue(current['data']['current_request_bound'])
        self.assertFalse(current['data']['current_input_confirmed'])
        helper.native(f,turn='fixture-different-native-turn',capture=False)
        stale=self.prepare(f,active_request_ref=ref,input_mode='current_request')
        self.assertFalse(stale['ok'],stale);self.assertFalse(stale['data']['mutation_ready'])
        self.assertEqual(stale['error']['code'],'CURRENT_REQUEST_CAPTURE_REQUIRED')

    def test_explicit_synthetic_form_wait_extends_bookkeeping_deadline_without_inventing_a_response(self):
        # A labelled fixture reply, never evidence that a human approved a form.
        f=self.fresh();module=f.module.load_module('pm650_wait_fixture','memory_v621_mcp_input.py');calls=[]
        # The wait must outlast the deadline it extends. A slow Windows host needs the
        # ordinary 5 s budget for the read itself (a hosted test run: STORAGE_BUSY at 1.5 s).
        budget_ms=5000 if os.name=='nt' else 1500
        async def form(message,schema,related_request_id):
            calls.append(message);await asyncio.sleep(budget_ms/1000+0.1)
            return SimpleNamespace(action='accept',content={'current':True})
        context=SimpleNamespace(session=SimpleNamespace(client_params=SimpleNamespace(
            capabilities=SimpleNamespace(elicitation={})),elicit_form=form),request_id='synthetic-recovery-wait',
            meta={'x-codex-turn-metadata':{'thread_id':f.identity2['host_session_key'].split(':',1)[1],
                                         'turn_id':'synthetic-recovery-turn'}})
        async def invoke():
            f.core.recovery_input_attestor=module.registration(context,asyncio.get_running_loop())
            return await asyncio.to_thread(self.prepare,f,input_mode='human_confirmation',deadline_ms=budget_ms)
        result=asyncio.run(invoke());self.assertTrue(result['ok'],result)
        self.assertTrue(result['data']['current_input_confirmed']);self.assertEqual(len(calls),1)
        self.assertEqual(self.ledger(f)['charged_bytes'],len(f.module.canonical(result).encode())+600)

    def test_crash_in_context_preflight_leaves_reservation_and_no_registered_baseline(self):
        f=self.fresh();before=self.query(f,'SELECT * FROM pm_contexts')
        def crash(name,core,details):
            if name=='pm65_read_preflight_reserved':raise SystemExit('fixture crash before registration')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):self.prepare(f)
        finally:f.core.fault_hook=None
        self.assertEqual(before,self.query(f,'SELECT * FROM pm_contexts'))
        self.assertGreater(self.ledger(f)['reserved_bytes'],0)
        self.assertEqual(self.ledger(f)['charged_bytes'],0)

    def test_private_bypass_or_finalizer_cannot_be_supplied_in_request_json(self):
        f=self.fresh();before=self.sqlstate(f)
        for extra in ({'recovery_internal':True},{'pm65_recovery_internal':True},{'recovery_response_finalize':'forged'}):
            result=self.prepare(f,**extra);self.assertFalse(result['ok'],result)
            self.assertEqual(result['error']['code'],'VALIDATION_ERROR')
            self.assertEqual(before,self.sqlstate(f))

    def test_compact_MCP_status_includes_final_diagnostics_in_its_single_charge(self):
        f=self.fresh();server,registered=f.package_helper.server_tools(f,True)
        # 6.6.0 caps status reads during recovery at 4 KB by default; raise it here so
        # the full single-charge MCP health read stays covered (test_v660_phase2 covers the cap).
        with (f.memory/'config.yaml').open('a') as stream:stream.write('  status_read_max_bytes_during_recovery: 65536\n')
        native=ContextVar('s5-shared-read');token=native.set(SimpleNamespace(
            meta={'x-codex-turn-metadata':{'thread_id':'m1-fixture-chat','turn_id':'fixture-turn'}},session=object()))
        self.addCleanup(native.reset,token)
        request=self.base(f)
        with mock.patch('mcp.server.lowlevel.server.request_ctx',native):
            result=asyncio.run(registered['memory_health_status'](request,str(f.root)))
        self.assertEqual(len(result.content),1)
        text=result.content[0].text;body=json.loads(text);self.assertTrue(body['ok'],body)
        self.assertIn('server_health',body['data'])
        self.assertEqual(self.ledger(f)['charged_bytes'],len(text.encode())+600)
        rows=self.query(f,'SELECT operation FROM pm65_recovery_deliveries',plane='continuity')
        self.assertEqual(rows,[{'operation':'health_status'}])


if __name__=='__main__':unittest.main()
