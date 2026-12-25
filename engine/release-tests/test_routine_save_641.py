# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Disposable stores and labelled synthetic host metadata; not desktop proof."""
import copy
import json
import sys
import uuid
from types import SimpleNamespace as NS
from unittest import mock

from test_v620_m1 import M1Fixture
from test_v620_m2_bootstrap import BootstrapTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_source_commit import SourceCommitTests
from test_v621_mcp_input import MCPInputTests
from test_v620_m2_full_recovery import FullRecoveryTests


class RoutineSaveTests(M1Fixture):
    for cls in (SourceCommitTests, MCPInputTests):
        for name, fn in vars(cls).items():
            if callable(fn) and not name.startswith('test_'):
                locals()[name] = fn

    def native(self, f, turn='test-current-turn', *, capture=True):
        identity={'thread_id':f.identity2['host_session_key'].split(':',1)[1], 'turn_id':turn}
        f.core.native_request_identity=identity
        if capture:
            self.observe(f)
            request=self.capture_request(f, mode='no_request_change')
            result=f.core.execute('request_capture',request)
            self.assertTrue(result['ok'],result)
        module=f.module.load_module('pm641_synthetic_current_input','memory_v641_current_input.py')
        # No form method exists on this synthetic host session.
        context=NS(meta={'x-codex-turn-metadata':identity},session=object())
        with mock.patch.dict(sys.modules, {'memory_v621_mcp_input':
                f.module.load_module('pm641_identity','memory_v621_mcp_input.py')}):
            f.core.current_request_observer=module.registration(context)
        return identity

    def prepare_auto(self,f,**changes):
        self.native(f,capture=False)
        return f.core.execute('prepare_context',self.prepare_request(f,input_mode='current_request',**changes))

    def test_current_turn_save_without_form_and_without_human_attestation(self):
        f=self.ready();self.native(f)
        prepared=self.prepare_auto(f)
        self.assertTrue(prepared['ok'],prepared)
        data=prepared['data']
        self.assertFalse(data['current_input_confirmed'])
        self.assertTrue(data['current_request_bound'])
        self.assertFalse(data['unseen_host_queue_verified'])
        self.assertEqual(data['input_basis'],'captured_current_request')
        f.source_context=data['context_id']
        request=self.source_request(f)
        saved=f.core.execute('commit_memory',request)
        self.assertTrue(saved['ok'],saved)
        self.assertTrue(saved['durable_committed'])
        repeat=f.core.execute('commit_memory',{**request,'request_id':str(uuid.uuid4())})
        self.assertEqual(repeat['receipt_id'],saved['receipt_id'])
        self.assertTrue(repeat['replayed'])

    def test_old_capture_does_not_become_a_new_turn_confirmation(self):
        f=self.fresh_captured();self.native(f,turn='old')
        out=self.prepare_auto(f)
        self.assertFalse(out['ok'])
        self.assertFalse(out['data']['mutation_ready'])

    def test_new_input_still_blocks_prepare(self):
        f=self.fresh_captured();self.native(f);self.observe(f)
        out=self.prepare_auto(f)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING')

    def test_new_turn_cannot_use_prior_automatic_context_for_commit(self):
        f=self.ready();self.native(f)
        prepared=self.prepare_auto(f);self.assertTrue(prepared['ok'],prepared)
        f.source_context=prepared['data']['context_id']
        self.native(f,turn='different-turn',capture=False)
        out=f.core.execute('commit_memory',self.source_request(f))
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'],'REBASE_REQUIRED')
        self.assertFalse(out['durable_committed'])

    def test_model_json_cannot_supply_native_identity(self):
        f=self.fresh_captured()
        request=self.prepare_request(f,input_mode='current_request',native_request_identity={'thread_id':'x','turn_id':'y'})
        out=f.core.execute('prepare_context',request)
        self.assertFalse(out['ok'])
        self.assertFalse(out['data']['mutation_ready'])

    def test_explicit_current_request_mode_without_native_provider_never_prompts(self):
        f=self.fresh_captured();calls=[]
        self.adapter(f)
        old=f.core.recovery_input_attestor['attest']
        f.core.recovery_input_attestor['attest']=lambda q:(calls.append(q),old(q))[1]
        out=f.core.execute('prepare_context',self.prepare_request(f,input_mode='current_request'))
        self.assertFalse(out['ok']);self.assertEqual(calls,[])

    def test_one_mib_is_accepted_and_one_byte_more_is_rejected(self):
        f=self.fresh_captured();self.adapter(f)
        good=f.core.execute('prepare_context',self.prepare_request(f,budget={'max_bytes':1048576}))
        self.assertTrue(good['ok'],good)
        bad=f.core.execute('prepare_context',self.prepare_request(f,budget={'max_bytes':1048577}))
        self.assertFalse(bad['ok']);self.assertEqual(bad['error']['code'],'VALIDATION_ERROR')

    def test_reset_recovery_promotion_and_fresh_read_without_form(self):
        f=self.ready();self.native(f)
        prepared=self.prepare_auto(f);self.assertTrue(prepared['ok'],prepared)
        value='Labelled synthetic working detail for routine-save recovery'
        checkpoint=FullRecoveryTests.checkpoint_request(self,f)
        checkpoint['payload']['notes']=[value]
        saved=f.core.execute('checkpoint_task',checkpoint);self.assertTrue(saved['ok'],saved)
        reset=f.core.execute('context_reset',self.reset_request(f));self.assertTrue(reset['ok'],reset)
        f.identity['context_generation']=reset['data']['context_generation']
        recovered=self.prepare_auto(f);self.assertTrue(recovered['ok'],recovered)
        self.assertIn(value,json.dumps(recovered['data']['checkpoint']))
        self.assertFalse(recovered['data']['checkpoint']['used_as_current_intent'])
        self.assertFalse(recovered['data']['current_input_confirmed'])
        f.source_context=recovered['data']['context_id']
        # Revalidate and checkpoint in this generation before promotion.
        current=FullRecoveryTests.checkpoint_request(self,f)
        current['payload']['notes']=[value]
        saved=f.core.execute('checkpoint_task',current);self.assertTrue(saved['ok'],saved)
        promote=self.source_request(f)
        promote['checkpoint_id']=saved['data']['checkpoint_id']
        promote['items']=promote.pop('mutations')
        promoted=f.core.execute('promote_task_checkpoint',promote)
        self.assertTrue(promoted['ok'],promoted)
        self.assertTrue(promoted['durable_committed'])
        fresh=f.module.Core(f.core.L,f.db,direct_io=True)
        discovered=fresh.execute('discover',{'api_version':2,'request_id':str(uuid.uuid4())})
        tree=next(t for t in discovered['data']['registered_worktrees'] if t['worktree_id']=='WT-main')
        result=fresh.execute('search_memory',{'api_version':2,'request_id':str(uuid.uuid4()),
            **f.identity2,'worktree_id':'WT-main','expected_worktree_sha256':tree['observation_sha256'],
            'query':'WEEK-SOURCE','intent':'exact'})
        self.assertTrue(result['ok'],result)
        self.assertIn('WEEK-SOURCE',{item['id'] for item in result['data']['relevant']})

    def test_byte_and_token_preflight_fail_before_confirmation(self):
        # 6.7.4: an ordinary preparation now gets its must-haves past a too-small budget (with a
        # budget note); a guarded recovery read keeps the refusal, still before any confirmation.
        for budget in ({'max_bytes':2048},{'max_bytes':1048576,'max_tokens':2048}):
            with self.subTest(budget=budget):
                f=self.fresh_captured();self.adapter(f);calls=[]
                old=f.core.recovery_input_attestor['attest']
                f.core.recovery_input_attestor['attest']=lambda q:(calls.append(q),old(q))[1]
                f.core.pm65_recovery_internal=True
                try:out=f.core.execute('prepare_context',self.prepare_request(f,budget=budget))
                finally:del f.core.pm65_recovery_internal
                self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'CONTEXT_INCOMPLETE')
                self.assertEqual(calls,[])
                out=f.core.execute('prepare_context',self.prepare_request(f,budget=budget))
                self.assertTrue(out['ok'],out);self.assertTrue(out['data']['budget_note']['past_requested_budget'])

    def large_required_fixture(self):
        # Seed historical records through supported API 1 before schema-8 migration.
        f=self.fixture('local-direct',migrate=False,open_task=False)
        f.open_task('TASK-SEED')
        f.core.approval_attestor=lambda mutation,actor:{'approved':True,
            'actor':'labelled synthetic seed','source_ref':'fixture:seed'}
        context=f.core.execute('prepare_context',f.req(query='Seed required constraints'))
        self.assertTrue(context['ok'],context)
        records=[{'action':'create','kind':'constraint','id':'RULE-'+str(i),
            'expected_version':0,'status':'accepted','content':{'summary':'Required rule '+str(i),
            'body':('Keep every required rule and its evidence. '*230)+str(i)}} for i in range(8)]
        saved=f.core.execute('commit_memory',f.req(operation_id=str(uuid.uuid4()),
            context_id=context['data']['context_id'],mutations=records))
        self.assertTrue(saved['ok'],saved)
        self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])
        f.identity2['host_session_key']='codex:large-context-test'
        BootstrapTests().opened(f,identity_binding={'mode':'host_explicit','host':'codex','source_ref':'test:host-metadata'})
        self.observe(f)
        request=self.capture_request(f);result=f.core.execute('request_capture',request)
        self.assertTrue(result['ok'],result)
        f.active_request_id=request['structured_request']['active_request_id']
        self.adapter(f)
        return f

    def test_large_required_records_survive_complete_preparation(self):
        f=self.large_required_fixture()
        out=f.core.execute('prepare_context',self.prepare_request(f,max_records=0,budget={'max_bytes':1048576}))
        self.assertTrue(out['ok'],out)
        self.assertGreater(len(json.dumps(out).encode()),65536)
        self.assertLess(len(json.dumps(out).encode()),1048576)
        returned={item['id'] for item in out['data']['required']}
        self.assertTrue({'RULE-'+str(i) for i in range(8)} <= returned)
        self.assertEqual(out['data']['budget_usage']['required_records_omitted'],0)
