# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Exhausted-recovery control access; disposable stores, no native pass."""
import asyncio
import copy
from contextvars import ContextVar
import json
import os
import time
from types import SimpleNamespace
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v620_m2_capture as capture_cases
import test_v650_response_accounting as accounting_cases
import test_v650_episode_store as episode_cases
from memory_v65_recovery_store import account_control_diagnostic
from memory_v65_pending_control import CONTROL_MAX_BYTES


class PendingControlTests(M1Fixture):
    def fresh(self,count=1):
        helper=accounting_cases.ResponseAccountingTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh(post_used=200000);f.accounting=helper
        f.sampled=time.monotonic()  # the post-compaction meter sample was just written
        f.capture_helper=capture_cases.CaptureTests()
        for _ in range(count):f.capture_helper.observe(f)
        return f

    def request(self,f,**kw):
        return f.capture_helper.req(f,active_request_id=f.active_request_id,budget={'max_bytes':65536},**kw)

    def capture(self,f,data,**extra):
        return f.core.execute('request_capture',f.capture_helper.req(f,operation_id=str(uuid.uuid4()),
            context_generation=data['context_generation'],mode='no_request_change',**extra,
            expected_input_revision=data['input_revision'],expected_binding_revision=data['binding_revision'],
            pending_event_ids=data['pending_event_ids'],pending_set_sha256=data['pending_set_sha256'],
            capture_provenance={'mode':'agent_interpretation','source_ref':'fixture:known-current-input'},
            reason='Explicit fixture current input leaves this request unchanged.',budget={'max_bytes':65536}))

    def test_zero_allowance_returns_complete_control_only_and_capture_still_checks_it(self):
        f=self.fresh();before=self.sqlstate(f)['durable']
        out=f.core.execute('request_status',self.request(f));raw=f.module.canonical(out)
        self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING',out)
        self.named_capture(out)
        data=out['data']['pending_input'];self.assertEqual(len(data['pending_event_ids']),1)
        self.assertEqual(data['active_request_ref']['id'],f.active_request_id)
        self.assertEqual(data['context_generation'],f.generation)
        self.assertLessEqual(len(raw.encode()),2048)
        for field in ('objective','checkpoint','actions','required','summary'):
            self.assertNotIn('"'+field+'":',raw)
        self.assertFalse(out['data']['mutation_ready']);self.assertFalse(out['data']['memory_content_returned'])
        self.assertEqual(before,self.sqlstate(f)['durable'])
        charged=f.accounting.ledger(f)['charged_bytes']
        self.assertEqual(charged,len(raw.encode())+600)
        self.assertEqual(out['data']['recovery_accounting']['state'],'outside_allowance_control_diagnostic')
        self.assertTrue(self.capture(f,data)['ok'])
        self.assertEqual(f.accounting.ledger(f)['charged_bytes'],charged)
        self.assertEqual(f.accounting.ledger(f)['state'],'open')

    def named_capture(self,out):
        # 6.5.5: the control reply names its one next step (capture) instead of
        # the generic "inspect or stop" text an agent could read as "stop".
        self.assertTrue(out['error']['message'].startswith('Capture the pending input first'),out['error'])
        self.assertEqual(out['error']['retry_action'],'capture_pending_input_then_prepare_context')

    def complete_control(self,f,count):
        before=self.sqlstate(f)['durable']
        # Up to 64 pending inputs: a slow Windows host can need more than 5 s (run 4).
        room={'deadline_ms':30000} if os.name=='nt' else {}
        slow=time.monotonic()-f.sampled>25
        out=f.core.execute('request_status',self.request(f,**room));raw=f.module.canonical(out)
        if slow:
            # The meter sample is trusted for 30 s only (observed_allowance). A host that
            # needed longer to record the inputs gets the plain capture refusal instead of
            # the control view: check that it stays a safe refusal, then skip.
            self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING',out)
            self.assertIs(out['data'].get('mutation_ready',False),False)
            self.assertIs(out['data'].get('memory_content_returned',False),False)
            self.assertEqual(before,self.sqlstate(f)['durable'])
            self.skipTest('Slow host: the 30 s recovery meter window passed while recording the pending inputs')
        self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING',out)
        self.named_capture(out)
        data=out['data']['pending_input'];self.assertEqual(len(data['pending_event_ids']),count)
        self.assertLessEqual(len(raw.encode()),CONTROL_MAX_BYTES)
        self.assertEqual(out['data']['recovery_accounting']['diagnostic_max_bytes'],CONTROL_MAX_BYTES)
        for field in ('objective','checkpoint','actions','required','summary'):
            self.assertNotIn('"'+field+'":',raw)
        self.assertFalse(out['data']['mutation_ready']);self.assertFalse(out['data']['memory_content_returned'])
        self.assertEqual(before,self.sqlstate(f)['durable'])
        self.assertEqual(f.accounting.ledger(f)['charged_bytes'],len(raw.encode())+600)
        return data

    def test_sixteen_pending_inputs_return_the_complete_control_set_and_can_be_captured(self):
        # The 2,048-byte ceiling held at most 7 IDs; 16 previously refused forever.
        f=self.fresh(count=16);data=self.complete_control(f,16)
        # Several inputs with agent interpretation: only an explicit no-change
        # classification may take them together (ordering is not inferred).
        result=self.capture(f,data,classify_subset=True);self.assertTrue(result['ok'],result)
        self.assertEqual(f.accounting.ledger(f)['state'],'open')

    def test_full_sixty_four_pending_set_fits_its_control_ceiling(self):
        f=self.fresh(count=64);self.complete_control(f,64)

    def test_oversize_pending_set_is_not_truncated(self):
        f=self.fresh(count=65);before=self.sqlstate(f)['durable']
        out=f.core.execute('request_status',self.request(f))
        self.assertFalse(out['ok'],out)
        self.assertNotIn('pending_input',out['data'])
        self.assertLessEqual(f.accounting.bytes(f,out),2048)
        self.assertEqual(before,self.sqlstate(f)['durable'])

    def test_new_input_after_control_snapshot_refuses_old_capture(self):
        f=self.fresh();out=f.core.execute('request_status',self.request(f))
        data=out['data']['pending_input'];f.capture_helper.observe(f)
        before=self.sqlstate(f)['durable'];result=self.capture(f,data)
        self.assertEqual(result['error']['code'],'REQUEST_CAPTURE_PENDING',result)
        self.assertEqual(before,self.sqlstate(f)['durable'])

    def test_no_pending_input_or_invalid_scope_never_uses_control_escape(self):
        f=self.fresh(count=0)
        out=f.core.execute('request_status',self.request(f))
        self.assertEqual(out['error']['code'],'RECOVERY_BUDGET_EXCEEDED')
        self.assertNotIn('pending_input',out['data'])
        self.assertNotEqual(out['error']['retry_action'],'capture_pending_input_then_prepare_context')
        f.capture_helper.observe(f);before=self.sqlstate(f)
        for change in ({'host_session_key':'codex:foreign'}, {'store_epoch':str(uuid.uuid4())},
                       {'active_request_id':'REQ-'+str(uuid.uuid4())},
                       # 6.5.5 accepts the current generation; a stale one is an invalid scope.
                       {'context_generation':f.generation+1}):
            out=f.core.execute('request_status',{**self.request(f),**change})
            self.assertFalse(out['ok']);self.assertNotIn('pending_input',out['data'])
        self.assertEqual(before,self.sqlstate(f))

    def test_native_final_response_is_bounded_and_charged_once(self):
        f=self.fresh();server,registered=f.package_helper.server_tools(f,True)
        native=ContextVar('pending-control-native');token=native.set(SimpleNamespace(
            meta={'x-codex-turn-metadata':{'thread_id':'m1-fixture-chat','turn_id':'fixture-turn'}},session=object()))
        self.addCleanup(native.reset,token)
        with mock.patch('mcp.server.lowlevel.server.request_ctx',native):
            result=asyncio.run(registered['memory_call']('request_status',self.request(f),str(f.root)))
        raw=result.content[0].text;out=json.loads(raw)
        self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING',out)
        self.assertTrue(out['data']['pending_input']['pending_event_ids'])
        self.assertLessEqual(len(raw.encode()),2048)
        self.assertEqual(f.accounting.ledger(f)['charged_bytes'],len(raw.encode())+600)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_recovery_deliveries',plane='continuity')),1)

    def test_control_overdraw_rejects_bodies_invalid_fields_and_wrong_operation(self):
        f=self.fresh();out=f.core.execute('request_status',self.request(f));ledger=f.accounting.ledger(f)
        helper=episode_cases.EpisodeStoreTests();self.addCleanup(helper.doCleanups)
        original=out['data']['pending_input'];variants=[]
        for name,value in (('objective','forbidden intent'),('context_generation',True),
                           ('pending_event_ids',['arbitrary content']),('pending_set_sha256','not-a-digest')):
            changed=copy.deepcopy(original);changed[name]=value;variants.append(('request_status',changed))
        variants.append(('discover',original))
        before=self.sqlstate(f)
        for operation,metadata in variants:
            body=copy.deepcopy(out);body['data']['pending_input']=metadata;did=str(uuid.uuid4())
            body['data']['recovery_accounting']['delivery_id']=did
            with self.assertRaises(ValueError):
                with helper.tx(f) as conn:
                    account_control_diagnostic(conn,ledger['watch_key'],ledger['recovery_id'],f.generation,
                        did,operation,f.module.canonical(body),now_ms=f.core.now())
        self.assertEqual(before,self.sqlstate(f))

    def test_compaction_between_snapshot_and_final_route_rejects_stale_control(self):
        from memory_v65_recovery_guard import _route
        f=self.fresh();fired=[];after_compaction={}
        def route(foundation,watch_key):
            # The guard uses a bundle-loaded module; finish imports this route.
            # Inject only after the trusted pending snapshot already exists.
            if getattr(foundation,'pm65_pending_control',None) is not None and not fired:
                fired.append(True)
                f.meter_writer.sample(f,30000);f.lifecycle.ok(f,'PostToolUse')
                f.lifecycle.ok(f,'PreCompact');f.lifecycle.marker(f)
                f.meter_writer.sample(f,1000);f.lifecycle.ok(f,'PostCompact')
                # The legitimate new hook card has its own charge. The stale
                # status must not add any delivery to either generation.
                after_compaction['ledger']=self.query(f,'SELECT * FROM pm65_recovery_ledger',plane='continuity')
                after_compaction['deliveries']=self.query(f,'SELECT * FROM pm65_recovery_deliveries',plane='continuity')
            return _route(foundation,watch_key)
        # The injected compaction runs four hooks inside this call's own deadline. On a
        # slow Windows host that alone can use up 5 s (a hosted test run), so give it room there.
        room={'deadline_ms':30000} if os.name=='nt' else {}
        with mock.patch('memory_v65_recovery_guard._route',route):
            out=f.core.execute('request_status',self.request(f,**room))
        self.assertTrue(fired)
        self.assertEqual(out['error']['code'],'REBASE_REQUIRED',out)
        self.assertNotIn('pending_input',out['data'])
        self.assertFalse(out['data']['mutation_ready'])
        self.assertEqual(self.query(f,'SELECT * FROM pm65_recovery_ledger',plane='continuity'),after_compaction['ledger'])
        self.assertEqual(self.query(f,'SELECT * FROM pm65_recovery_deliveries',plane='continuity'),after_compaction['deliveries'])


if __name__=='__main__':unittest.main()
