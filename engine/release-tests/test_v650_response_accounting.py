# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Final read accounting and bounded exceptions; disposable stores only."""
import asyncio
import copy
from contextvars import ContextVar
import json
from types import SimpleNamespace
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_recovery_guard as guard_cases
import test_v650_episode_store as episode_cases
from memory_v65_recovery_store import account_control_diagnostic


class ResponseAccountingTests(M1Fixture):
    def test_native_bootstrap_supplies_missing_transport_id_without_mutation(self):
        from test_v650_health_api import HealthAPITests
        f=self.fixture('local-direct');helper=HealthAPITests();self.addCleanup(helper.doCleanups)
        server=helper.server(f);before=self.sqlstate(f);ids=[]
        for operation in ('discover','status'):
            request={'api_version':2}
            out=asyncio.run(server.invoke_native(str(f.root),operation,request,compact_recovery=True))
            self.assertTrue(out['ok'],out)
            ids.append(out['request_id']);uuid.UUID(out['request_id'])
            self.assertEqual(request,{'api_version':2})
            self.assertEqual(before,self.sqlstate(f))
        self.assertNotEqual(ids[0],ids[1])

    def test_native_bootstrap_preserves_supplied_id_and_other_operations_stay_strict(self):
        from test_v650_health_api import HealthAPITests
        f=self.fixture('local-direct');helper=HealthAPITests();self.addCleanup(helper.doCleanups)
        server=helper.server(f);before=self.sqlstate(f);rid=str(uuid.uuid4())
        out=asyncio.run(server.invoke_native(str(f.root),'discover',{'api_version':2,'request_id':rid},compact_recovery=True))
        self.assertTrue(out['ok'],out);self.assertEqual(out['request_id'],rid)
        for operation,request in [('discover',{'api_version':2,'request_id':'bad'}),
                                  ('checkpoint_task',{'api_version':2})]:
            out=asyncio.run(server.invoke_native(str(f.root),operation,request,compact_recovery=True))
            self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'VALIDATION_ERROR')
        self.assertEqual(before,self.sqlstate(f))

    def test_missing_id_diagnostic_is_actionable_bounded_and_does_not_echo_private_text(self):
        from memory_v65_response_accounting import diagnostic
        safe=diagnostic({'error':{'code':'VALIDATION_ERROR','message':'request_id must be a UUID.'}})
        self.assertIn('request_id must be a UUID',safe['error']['message'])
        self.assertEqual(safe['error']['details'],{'field':'request_id'})
        self.assertLessEqual(len(json.dumps(safe).encode()),2048)
        self.assertFalse(safe['data']['mutation_ready'])
        private=diagnostic({'error':{'code':'VALIDATION_ERROR','message':'request_id must be a UUID. private-fixture-text'}})
        self.assertNotIn('private-fixture-text',json.dumps(private))
        self.assertNotIn('field',private['error']['details'])

    def test_legacy_task_keeps_pending_ids_for_first_capture_without_recovery(self):
        from test_v620_m2_capture import CaptureTests
        f=self.fixture('local-direct')
        with (f.memory/'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  v65_recovery_enabled: true\n')
        capture=CaptureTests();capture.observe(f);before=self.sqlstate(f)
        status=capture.status(f)
        self.assertTrue(status['data']['pending_event_ids'],status)
        self.assertEqual(before,self.sqlstate(f))
        result=f.core.execute('request_capture',capture.capture_request(f))
        self.assertTrue(result['ok'],result)

    def fresh(self,**kw):
        helper=guard_cases.RecoveryReadGuardTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh(**kw);f.guard=helper;return f

    def metadata(self,f,operation='discover',**extra):
        return f.core.execute(operation,f.guard.base(f,**extra))

    def ledger(self,f):return f.guard.ledger(f)
    def state(self,f):return json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
    def bytes(self,f,result):return len(f.module.canonical(result).encode())

    def test_discover_and_status_join_the_same_recovery_without_creating_context_or_intent(self):
        f=self.fresh();f.guard.larger_window_fixture(f);before=self.sqlstate(f)['durable']
        replies=[f.package_helper.package(f),self.metadata(f),self.metadata(f,'status')]
        for out in replies:self.assertTrue(out['ok'],out)
        self.assertEqual(before,self.sqlstate(f)['durable'])
        self.assertEqual(len({r['data']['recovery_budget']['recovery_id'] for r in replies}),1)
        self.assertEqual(self.ledger(f)['charged_bytes'],sum(self.bytes(f,r)+600 for r in replies))

    def test_zero_allowance_records_only_small_control_diagnostics_outside_the_content_budget(self):
        f=self.fresh(post_used=200000);before=self.sqlstate(f)['durable'];total=0
        for operation in ('discover','status'):
            out=self.metadata(f,operation);self.assertFalse(out['ok'],out)
            self.assertEqual(out['error']['code'],'RECOVERY_BUDGET_EXCEEDED')
            data=out['data'];self.assertFalse(data['memory_content_returned']);self.assertNotIn('stores',data)
            self.assertFalse(data['recovery_accounting']['combined_traffic_within_allowance'])
            self.assertEqual(data['recovery_accounting']['state'],'outside_allowance_control_diagnostic')
            self.assertLessEqual(self.bytes(f,out),2048);total+=self.bytes(f,out)+600
        self.assertEqual(before,self.sqlstate(f)['durable']);self.assertEqual(self.ledger(f)['charged_bytes'],total)
        self.assertEqual(self.ledger(f)['reserved_bytes'],0)
        deliveries=self.query(f,'SELECT operation,payload_bytes,overhead_bytes FROM pm65_recovery_deliveries',plane='continuity')
        self.assertTrue(all(row['operation'].startswith('diagnostic:') for row in deliveries))
        self.assertEqual(sum(row['payload_bytes']+row['overhead_bytes'] for row in deliveries),total)
        counts=self.state(f)['recovery_diagnostics'];self.assertEqual(counts['responses'],2)
        self.assertEqual(counts['outside_allowance_bytes'],total)
        self.assertEqual(counts['total_payload_and_framing_bytes'],total)

    def test_small_valid_metadata_budget_returns_a_charged_diagnostic_not_a_partial_store_dump(self):
        f=self.fresh();out=self.metadata(f,budget={'max_bytes':2048});self.assertFalse(out['ok'],out)
        self.assertLessEqual(self.bytes(f,out),2048);self.assertNotIn('stores',out['data'])
        self.assertEqual(out['data']['recovery_accounting']['state'],'charged_to_recovery')
        self.assertEqual(self.ledger(f)['charged_bytes'],self.bytes(f,out)+600)
        self.assertFalse(out['data']['mutation_ready'])

    def test_unbound_discovery_is_explicitly_unaccounted_and_never_picks_a_task(self):
        f=self.fresh();before=self.sqlstate(f)
        out=f.core.execute('discover',{'api_version':2,'request_id':str(uuid.uuid4())})
        self.assertTrue(out['ok'],out);self.assertEqual(before,self.sqlstate(f))
        accounting=out['data']['recovery_accounting']
        self.assertEqual(accounting['state'],'exact_identity_unavailable')
        self.assertFalse(accounting['task_charged']);self.assertFalse(accounting['combined_recovery_budget_verified'])
        self.assertFalse(accounting['identity_was_guessed'])

    def test_small_unbound_bootstrap_still_exposes_paired_identity_without_writes(self):
        f=self.fresh();before=self.sqlstate(f)
        out=f.core.execute('discover',{'api_version':2,'request_id':str(uuid.uuid4()),'budget':{'max_bytes':2048}})
        self.assertFalse(out['ok'],out);self.assertLessEqual(self.bytes(f,out),2048)
        self.assertFalse(out['data']['metadata_response_complete'])
        for plane in ('durable','continuity'):
            self.assertEqual(out['data']['bootstrap_stores'][plane]['pm_project_id'],f.identity2['project_id'])
            self.assertEqual(out['data']['bootstrap_stores'][plane]['pm_store_epoch'],f.identity2['store_epoch'])
        self.assertEqual(before,self.sqlstate(f))

    def test_malformed_or_foreign_scope_refuses_without_bookkeeping_or_private_bypass(self):
        f=self.fresh();before=self.sqlstate(f)
        for change in ({'pm65_recovery_internal':True},{'host_session_key':'codex:foreign'},
                       {'store_epoch':str(uuid.uuid4())},{'budget':{'max_bytes':True}}):
            request={**f.guard.base(f),**change};out=f.core.execute('discover',request)
            self.assertFalse(out['ok'],out);self.assertLessEqual(self.bytes(f,out),2048)
            self.assertFalse(out['data']['mutation_ready']);self.assertEqual(before,self.sqlstate(f))

    def test_accounted_child_refusal_is_never_charged_a_second_time(self):
        f=self.fresh();f.core.recovery_input_attestor=None
        out=f.guard.prepare(f);self.assertFalse(out['ok'],out)
        self.assertEqual(out['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')
        self.assertEqual(self.ledger(f)['charged_bytes'],self.bytes(f,out)+600)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_recovery_deliveries',plane='continuity')),1)

    def test_corrupt_ledger_returns_a_small_unavailable_diagnostic_without_fabricating_accounting(self):
        f=self.fresh();self.assertTrue(f.package_helper.package(f)['ok'])
        helper=episode_cases.EpisodeStoreTests();self.addCleanup(helper.doCleanups)
        with helper.tx(f) as conn:conn.execute('UPDATE pm65_recovery_ledger SET charged_bytes=charged_bytes+1')
        before=self.sqlstate(f);out=self.metadata(f);self.assertFalse(out['ok'],out)
        self.assertEqual(out['data']['recovery_accounting']['state'],'accounting_unavailable')
        self.assertLessEqual(self.bytes(f,out),2048);self.assertEqual(before,self.sqlstate(f))

    def test_diagnostic_counter_failure_rolls_back_charge_and_reports_accounting_unavailable(self):
        f=self.fresh();self.assertTrue(f.package_helper.package(f)['ok']);before=self.sqlstate(f)
        fired=[]
        def interrupt(name,core,details):
            if name=='pm65_diagnostic_written':
                fired.append(True);raise ValueError('fixture diagnostic interruption')
        f.core.fault_hook=interrupt
        try:out=self.metadata(f,budget={'max_bytes':2048})
        finally:f.core.fault_hook=None
        self.assertTrue(fired)
        self.assertFalse(out['ok'],out);self.assertEqual(out['data']['recovery_accounting']['state'],'accounting_unavailable')
        self.assertEqual(before,self.sqlstate(f));self.assertFalse(out['data']['mutation_ready'])

    def test_compact_MCP_metadata_accounts_the_final_native_diagnostics_once(self):
        f=self.fresh();f.guard.larger_window_fixture(f);server,registered=f.package_helper.server_tools(f,True)
        native=ContextVar('s5-response-request');token=native.set(SimpleNamespace(
            meta={'x-codex-turn-metadata':{'thread_id':'m1-fixture-chat','turn_id':'fixture-turn'}},session=object()))
        self.addCleanup(native.reset,token)
        with mock.patch('mcp.server.lowlevel.server.request_ctx',native):
            value=asyncio.run(registered['memory_call']('discover',f.guard.base(f),str(f.root)))
        self.assertEqual(len(value.content),1);raw=value.content[0].text;out=json.loads(raw);self.assertTrue(out['ok'],out)
        self.assertEqual(out['data']['native_session_observation']['host_session_key'],f.identity2['host_session_key'])
        self.assertEqual(out['data']['native_session_observation']['main_agent_id'],'root')
        self.assertEqual(self.ledger(f)['charged_bytes'],len(raw.encode())+600)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_recovery_deliveries',plane='continuity')),1)

    def test_unqualified_MCP_metadata_cannot_deliver_unbudgeted_store_content_during_recovery(self):
        f=self.fresh();server,registered=f.package_helper.server_tools(f,False);before=self.sqlstate(f)
        out=asyncio.run(registered['memory_call']('discover',f.guard.base(f),str(f.root)))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CAPABILITY_UNAVAILABLE')
        self.assertNotIn('stores',out['data'])
        self.assertEqual(out['data']['recovery_accounting']['state'],'native_response_framing_unqualified')
        self.assertEqual(before,self.sqlstate(f))

    def test_control_overrun_path_cannot_carry_memory_content_or_grant_authority(self):
        f=self.fresh(post_used=200000);out=self.metadata(f);ledger=self.ledger(f);before=self.sqlstate(f)
        helper=episode_cases.EpisodeStoreTests();self.addCleanup(helper.doCleanups)
        for area,field,value in [('data','required',[{'body':'forbidden recovered content'}]),
                                 ('data','current_input_confirmed',True),('data','current_input_confirmed',0),
                                 ('data','effect_executed',True),('data','completion_state','completed'),
                                 ('data','mutation_ready',True),('error','details',{'body':'forbidden detail'}),
                                 ('error','message','A memory body cannot masquerade as a control diagnostic.')]:
            body=copy.deepcopy(out);body[area][field]=value;did=str(uuid.uuid4())
            body['data']['recovery_accounting']['delivery_id']=did
            with self.assertRaises(ValueError):
                with helper.tx(f) as conn:
                    account_control_diagnostic(conn,ledger['watch_key'],ledger['recovery_id'],f.generation,
                        did,'discover',f.module.canonical(body),now_ms=f.core.now())
            self.assertEqual(before,self.sqlstate(f))

    def test_new_compaction_during_metadata_delivery_cannot_charge_the_wrong_generation(self):
        f=self.fresh();self.assertTrue(f.package_helper.package(f)['ok']);spent=self.ledger(f)['charged_bytes'];fired=[]
        def compact(name,core,details):
            if name=='pm65_response_composed' and not fired:
                fired.append(True)
                f.meter_writer.sample(f,30000);f.lifecycle.ok(f,'PostToolUse')
                f.lifecycle.ok(f,'PreCompact');f.lifecycle.marker(f)
                f.meter_writer.sample(f,1000);f.lifecycle.ok(f,'PostCompact')
        f.core.fault_hook=compact
        try:out=self.metadata(f)
        finally:f.core.fault_hook=None
        self.assertTrue(fired);self.assertFalse(out['ok'],out)
        self.assertEqual(out['data']['recovery_accounting']['state'],'accounting_unavailable')
        self.assertEqual(self.ledger(f)['charged_bytes'],spent)
        self.assertNotIn('stores',out['data']);self.assertFalse(out['data']['mutation_ready'])


if __name__=='__main__':unittest.main()
