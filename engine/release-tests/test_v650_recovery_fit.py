# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Recovery fit through real serializer code with labelled synthetic host input.

All stores, current-turn metadata and compaction events are disposable fixtures.
This does not establish native desktop delivery or a host compatibility pass.
"""
import asyncio
import copy
from contextvars import ContextVar
import hashlib
import json
from types import SimpleNamespace
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_recovery_card as card_cases
import test_v650_recovery_guard as guard_cases
import test_v650_watch_state as watch_cases
import test_routine_save_641 as native_cases
import test_v650_watch as meter_cases
import test_v620_m2_bootstrap as bootstrap_cases


class RecoveryFitTests(M1Fixture):
    def fresh(self,capacity=256000,*,window=256000,policy=None,**extra):
        original=watch_cases.S3WatchTests.setup_scheduler
        original_sample=meter_cases.WatchTests.sample
        original_bootstrap=bootstrap_cases.BootstrapTests.fresh
        def sample(owner,f,used,window=256000):return original_sample(owner,f,used,window=observed_window)
        observed_window=window
        def bootstrap(owner,profile):
            if policy is None:return original_bootstrap(owner,profile)
            # Historical fixture knowledge is seeded through the supported
            # pre-migration API; its approval is explicitly synthetic.
            f=owner.fixture(profile,migrate=False,open_task=False);f.open_task('TASK-FIT-SEED')
            f.core.approval_attestor=lambda mutation,actor:{'approved':True,
                'actor':'synthetic fixture human','source_ref':'fixture:fit-seed'}
            prepared=f.core.execute('prepare_context',f.req(query='Seed required fit policy'))
            owner.assertTrue(prepared['ok'],prepared)
            saved=f.core.execute('commit_memory',f.req(operation_id=str(uuid.uuid4()),
                context_id=prepared['data']['context_id'],mutations=[{'action':'create','kind':'constraint',
                'id':'POLICY-FIT','expected_version':0,'status':'accepted',
                'content':{'summary':'Preserve the full required policy','body':policy}}]))
            owner.assertTrue(saved['ok'],saved)
            owner.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])
            return f
        def setup(owner):
            f,b=original(owner)
            with (f.memory/'config.yaml').open('a') as stream:
                stream.write('  checkpoint_capacity_tokens: '+str(capacity)+'\n')
            if capacity<observed_window:
                # 6.7.1: checkpoint_capacity_tokens only sets how often checkpoints are asked for and
                # no longer limits the recovery room, so a chat with less room than its window says so
                # as a real one does: a total compaction limit in the project's own Codex config.
                codex=f.root/'.codex';codex.mkdir(exist_ok=True)
                (codex/'config.toml').write_text('model_auto_compact_token_limit = '+str(capacity)+'\n')
            native=native_cases.RoutineSaveTests();owner.addCleanup(native.doCleanups)
            native.native(f)
            out=native.prepare_auto(f);owner.assertTrue(out['ok'],out)
            return f,b
        cards=card_cases.RecoveryCardTests();self.addCleanup(cards.doCleanups)
        with mock.patch.object(watch_cases.S3WatchTests,'setup_scheduler',setup), \
                mock.patch.object(meter_cases.WatchTests,'sample',sample), \
                mock.patch.object(bootstrap_cases.BootstrapTests,'fresh',bootstrap):
            f=cards.fresh(**extra)
        f.card=getattr(f,'restart_card',None) or cards.card(f);f.cards=cards
        _,f.registered=f.package_helper.server_tools(f,True)
        return f

    def call(self,f,tool,request,turn='test-current-turn'):
        native=ContextVar('recovery-fit-synthetic-mcp')
        token=native.set(SimpleNamespace(meta={'x-codex-turn-metadata':{
            'thread_id':'m1-fixture-chat','turn_id':turn}},session=object()))
        try:
            with mock.patch('mcp.server.lowlevel.server.request_ctx',native):
                result=asyncio.run(f.registered[tool](request,str(f.root)))
        finally:native.reset(token)
        self.assertEqual(len(result.content),1)
        text=result.content[0].text
        return json.loads(text),len(text.encode('utf-8'))

    def prepare_request(self,f,**extra):
        options={'active_request_ref':f.saved['data']['active_request_ref'],
            'input_mode':'current_request','response_format':'compact','max_records':0,
            'query':'recovery fit','intent':'exact',**extra}
        return guard_cases.RecoveryReadGuardTests().base(f,**options)

    def test_256k_card_package_and_native_compact_prepare_fit_one_allowance(self):
        f=self.fresh()
        package,pbytes=self.call(f,'memory_recovery_package',f.package_helper.request(f))
        self.assertTrue(package['ok'],package)
        prepared,cbytes=self.call(f,'memory_prepare_context',self.prepare_request(f))
        self.assertTrue(prepared['ok'],prepared)
        self.assertTrue(prepared['data']['required_complete'])
        self.assertTrue(prepared['data']['current_request_bound'])
        self.assertFalse(prepared['data']['current_input_confirmed'])
        row=f.cards.ledger(f)
        self.assertEqual(row['state'],'prepared')
        self.assertEqual(json.loads(row['allowance_json'])['max_bytes'],15360)
        self.assertEqual(row['charged_bytes'],len(f.card['message'].encode())+200+pbytes+600+cbytes+600)
        self.assertEqual(row['reserved_bytes'],0)
        self.assertLessEqual(row['charged_bytes'],15360)
        data=prepared['data'];cp=data['checkpoint']
        self.assertEqual(data['response_format'],'compact-recovery-v2')
        self.assertEqual(cp['details_format'],'same_recovery_references_v2')
        self.assertFalse(cp['used_as_current_intent']);self.assertFalse(cp['effects_authorized'])
        self.assertEqual(data['selected_request']['ref_path'],'active_request_ref')
        self.assertEqual(data['request_manifest']['active_request_ref_path'],'active_request_ref')
        self.assertEqual(data['fresh_evidence']['input_confirmation_path'],'request_manifest.input_confirmation')
        def digest(value):
            return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        core=package['data']['package']['core'];fields=[]
        for group in cp['delivered_fields']:
            hashes={name:(core[name]['reference']['sha256'] if isinstance(core[name],dict)
                and 'reference' in core[name] else digest(core[name])) for name in group['fields']}
            self.assertEqual(group['field_refs_sha256'],digest(hashes));fields+=group['fields']
        self.assertEqual(set(fields),set(core));self.assertEqual(len(fields),len(set(fields)))
        self.assertFalse(set(fields)&set(cp['working_details']))
        stored=json.loads(self.query(f,'SELECT continuity_observation_json FROM pm_contexts WHERE context_id=?',
            (data['context_id'],))[0]['continuity_observation_json'])
        self.assertEqual(stored['request_manifest']['request'],data['request_manifest']['request'])
        self.assertEqual(stored['request_manifest']['active_request_ref'],data['active_request_ref'])
        self.assertEqual(stored['evidence_reconciliation']['input_confirmation'],data['request_manifest']['input_confirmation'])

    def test_full_format_keeps_expanded_contract_and_required_policy(self):
        policy='Keep exact dates; never publish. 確認 🔧'
        f=self.fresh(475000,window=475000,policy=policy)
        package,_=self.call(f,'memory_recovery_package',f.package_helper.request(f));self.assertTrue(package['ok'],package)
        result,_=self.call(f,'memory_prepare_context',self.prepare_request(f,response_format='full'))
        self.assertTrue(result['ok'],result);d=result['data']
        self.assertEqual(d['checkpoint']['details_format'],'same_recovery_references_v1')
        self.assertIn('request',d['selected_request']);self.assertIn('condition_manifest',d['request_manifest'])
        self.assertIn('input_confirmation',d['fresh_evidence'])
        self.assertEqual(next(x for x in d['required'] if x['id']=='POLICY-FIT')['content']['body'],policy)

    def test_compact_required_policy_is_not_replaced_with_a_hash_or_trimmed(self):
        policy='Keep this entire policy. معلومات e\u0301 🔧 '*12
        f=self.fresh(475000,window=475000,policy=policy)
        package,_=self.call(f,'memory_recovery_package',f.package_helper.request(f));self.assertTrue(package['ok'],package)
        result,_=self.call(f,'memory_prepare_context',self.prepare_request(f))
        self.assertTrue(result['ok'],result)
        self.assertEqual(next(x for x in result['data']['required'] if x['id']=='POLICY-FIT')['content']['body'],policy)

    def test_truly_small_budget_registers_no_partial_context(self):
        f=self.fresh();self.call(f,'memory_recovery_package',f.package_helper.request(f))
        before=self.query(f,'SELECT context_id FROM pm_contexts')
        result,_=self.call(f,'memory_prepare_context',self.prepare_request(f,budget={'max_bytes':2048}))
        self.assertFalse(result['ok']);self.assertFalse(result['data']['required_complete'])
        self.assertFalse(result['data']['mutation_ready'])
        self.assertEqual(before,self.query(f,'SELECT context_id FROM pm_contexts'))
        self.assertEqual(f.cards.ledger(f)['state'],'open')

    def test_another_turn_cannot_use_the_saved_capture_even_when_bytes_fit(self):
        f=self.fresh(475000,window=475000);self.call(f,'memory_recovery_package',f.package_helper.request(f))
        before=self.query(f,'SELECT context_id FROM pm_contexts')
        result,_=self.call(f,'memory_prepare_context',self.prepare_request(f),turn='different-fixture-turn')
        self.assertFalse(result['ok']);self.assertEqual(result['error']['code'],'CURRENT_REQUEST_CAPTURE_REQUIRED')
        self.assertEqual(before,self.query(f,'SELECT context_id FROM pm_contexts'))

    def test_oversized_required_policy_refuses_without_registering_authority(self):
        f=self.fresh(policy='Never omit this exact mandatory scope. '*1250)
        package,_=self.call(f,'memory_recovery_package',f.package_helper.request(f));self.assertTrue(package['ok'],package)
        before=self.query(f,'SELECT context_id FROM pm_contexts')
        result,_=self.call(f,'memory_prepare_context',self.prepare_request(f))
        self.assertFalse(result['ok']);self.assertEqual(result['error']['code'],'CONTEXT_INCOMPLETE')
        self.assertFalse(result['data']['mutation_ready'])
        self.assertEqual(before,self.query(f,'SELECT context_id FROM pm_contexts'))

    def test_preflight_bound_covers_final_child_with_multilingual_policy_and_checkpoint(self):
        f=self.fresh(475000,window=475000,policy='Retain 日本語 e\u0301 🔧. '*10,
            constraints=['Keep العربية and 日本語 unchanged.'],next_action='確認 🔧 ثم تابع')
        package=f.package_helper.package(f);self.assertTrue(package['ok'],package)
        helper=native_cases.RoutineSaveTests();self.addCleanup(helper.doCleanups);helper.native(f,capture=False)
        observed=[]
        def finalize(result,**_):
            observed.append(copy.deepcopy(result));return result
        f.core.recovery_response_finalize=finalize
        result=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(result['ok'],result)
        self.assertEqual(len(observed),1)
        self.assertLessEqual(len(f.module.canonical(observed[0]).encode()),
            observed[0]['data']['budget_usage']['response_bytes_upper_bound'])

    def test_late_transport_overflow_cannot_expose_a_committed_context_as_ready(self):
        f=self.fresh(475000,window=475000)
        self.assertTrue(f.package_helper.package(f)['ok'])
        helper=native_cases.RoutineSaveTests();self.addCleanup(helper.doCleanups);helper.native(f,capture=False)
        def oversized(result,**_):
            result['data']['synthetic_late_diagnostic']='x'*50000;return result
        f.core.recovery_response_finalize=oversized
        result=f.core.execute('prepare_context',self.prepare_request(f))
        self.assertFalse(result['ok']);self.assertTrue(result['durable_committed'])
        self.assertFalse(result['data']['mutation_ready']);self.assertNotIn('context_id',result['data'])
        self.assertNotIn('synthetic_late_diagnostic',result['data'])
        self.assertTrue(self.query(f,'SELECT context_id FROM pm_contexts WHERE context_id=?',
            (result['data']['historical_context_id'],)))
        self.assertGreater(f.cards.ledger(f)['reserved_bytes'],0)


if __name__=='__main__':unittest.main()
