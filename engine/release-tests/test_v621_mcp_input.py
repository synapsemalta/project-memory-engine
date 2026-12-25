# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Native MCP request/coverage integration, with clearly synthetic UI responses."""
import asyncio
import copy
from pathlib import Path
from types import SimpleNamespace as NS
from test_v620_m1 import M1Fixture
from test_v620_m2_context_05c import Context05CTests
from test_v620_m2_bootstrap import BootstrapTests
from test_v620_m2_capture import CaptureTests
import uuid


class MCPInputTests(M1Fixture):
    for _name, _fn in vars(Context05CTests).items():
        if callable(_fn) and not _name.startswith('test_'): locals()[_name] = _fn

    def fresh_captured(self, profile='local-direct'):
        b=BootstrapTests();self.addCleanup(b.doCleanups);f=b.fresh(profile)
        f.identity['host_session_key']='codex:native-test-chat'
        f.identity2['host_session_key']='codex:native-test-chat'
        nr=f.core.execute('request_notice',self.notice(f));self.assertTrue(nr['ok'],nr)
        b.opened(f, identity_binding={"mode":"host_explicit","host":"codex","source_ref":"test:host-metadata"})
        bound=f.core.execute('notice_bind',{'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
            'event_id':nr['data']['event_id'],'expected_envelope_sha256':nr['data']['envelope_sha256'],'task_run_id':f.identity['task_run_id'],'confirmed':True})
        self.assertTrue(bound['ok'],bound)
        capture=CaptureTests().capture_request(f);out=f.core.execute('request_capture',capture);self.assertTrue(out['ok'],out)
        f.active_request_id=capture['structured_request']['active_request_id'];return f

    def observe(self,f):return CaptureTests().observe(f)
    def capture_request(self,f,**kw):return CaptureTests().capture_request(f,**kw)

    def run_native(self, action='accept', content=None, meta=None, caps=None, mutate=None):
        f = self.fresh_captured('local-direct')
        module = f.module.load_module('test_mcp621', 'memory_v621_mcp_input.py')
        thread = f.identity2['host_session_key'].split(':', 1)[1]
        calls = []
        async def form(message, schema, related_request_id):
            calls.append((message, schema, related_request_id))
            if mutate: mutate(f)
            return NS(action=action, content={'current': True} if content is None else content)
        session = NS(client_params=NS(capabilities=NS(elicitation={} if caps is None else caps)), elicit_form=form)
        context = NS(session=session, request_id='native-mcp-request', meta=meta or
                     {'x-codex-turn-metadata': {'thread_id': thread, 'turn_id': 'actual-host-turn'}})
        async def invoke():
            f.core.recovery_input_attestor = module.registration(context, asyncio.get_running_loop())
            return await asyncio.to_thread(f.core.execute, 'prepare_context', self.prepare_request(f))
        return f, asyncio.run(invoke()), calls, module

    def test_real_session_method_used_once_for_prepare_and_final_validation(self):
        f, result, calls, _ = self.run_native()
        self.assertTrue(result['ok'], result)
        self.assertEqual(len(calls), 1)
        self.assertIn(self.current(f)['request']['objective'], calls[0][0])
        self.assertEqual(calls[0][2], 'native-mcp-request')
        self.assertNotIn('default', calls[0][1]['properties']['current'])
        self.assertEqual(result['data']['fresh_evidence']['capture_coverage'], 'mcp_form_explicit')

    def test_decline_cancel_false_and_incomplete_never_confirm(self):
        for action, content in [('decline', {'current': True}), ('cancel', {'current': True}),
                                ('accept', {'current': False}), ('accept', {}), ('accept', {'current': 1})]:
            with self.subTest(action=action, content=content):
                _, result, calls, module = self.run_native(action, content)
                self.assertFalse(result['ok'], result)
                self.assertFalse(result['data']['mutation_ready'])
                self.assertEqual(module.deferred(result)['data']['memory_state'], 'deferred_unverified')

    def test_foreign_native_chat_cannot_prompt_or_confirm(self):
        _, result, calls, _ = self.run_native(meta={'x-codex-turn-metadata': {'thread_id': 'foreign', 'turn_id': 'turn'}})
        self.assertFalse(result['ok']); self.assertEqual(calls, [])

    def test_new_input_during_native_form_invalidates_context(self):
        _, result, _, _ = self.run_native(mutate=lambda f: self.observe(f))
        self.assertFalse(result['ok'], result)
        self.assertFalse(result['data']['mutation_ready'])

    def test_missing_metadata_or_form_capability_does_not_open_terminal(self):
        f=self.fresh_captured('local-direct');m=f.module.load_module('test_missing621','memory_v621_mcp_input.py')
        for meta in [None, {}, {'x-codex-turn-metadata': {'thread_id': 'a'}}]:
            with self.assertRaises(ValueError):m.host_identity(meta)
        with self.assertRaises(ValueError):self.run_native(caps={'url': {}})

    def test_core_rejects_coverage_scope_and_invocation_tampering(self):
        f=self.fresh_captured('local-direct');m=f.module.load_module('test_coverage621','memory_v621_mcp_input.py')
        challenge={k:'x' for k in ('project_id','store_epoch','agent_id','task_run_id','worktree_id','snapshot_sha256','invocation_nonce')}
        challenge.update(host_session_key='codex:chat',context_generation=0,input_revision=1,binding_revision=1,
                         selected_request_ref={'id':'req'},saved_request={'objective':'test'})
        coverage=m.coverage_basis(challenge,{'thread_id':'chat','turn_id':'turn'})
        m.validate_coverage(coverage,challenge)
        for key in coverage['basis']:
            changed=copy.deepcopy(coverage);changed['basis'][key]='tampered'
            with self.assertRaises(ValueError):m.validate_coverage(changed,challenge)

    def test_subset_classification_keeps_other_inputs_pending(self):
        f=self.fresh_captured('local-direct');self.observe(f);self.observe(f)
        request=self.capture_request(f,mode='no_request_change',classify_subset=True)
        remaining=request['pending_event_ids'][1:];request['pending_event_ids']=request['pending_event_ids'][:1]
        result=f.core.execute('request_capture',request)
        self.assertTrue(result['ok'],result)
        self.assertEqual(self.status(f)['data']['pending_event_ids'],remaining)
        self.adapter(f)
        self.assertFalse(f.core.execute('prepare_context',self.prepare_request(f))['ok'])

    def test_subset_cannot_revise_intent_or_ignore_pending_cas(self):
        f=self.fresh_captured('local-direct');self.observe(f)
        request=self.capture_request(f,mode='revise',rid=f.active_request_id,classify_subset=True)
        self.assertFalse(f.core.execute('request_capture',request)['ok'])
        request=self.capture_request(f,mode='no_request_change',classify_subset=True)
        self.observe(f)
        self.assertFalse(f.core.execute('request_capture',request)['ok'])
