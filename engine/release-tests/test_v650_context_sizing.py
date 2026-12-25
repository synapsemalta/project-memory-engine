# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Capacity targets and baseline headroom in disposable stores, not host proof."""
import copy
import json
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_capture as capture_cases
import test_v620_m2_context_05c as context_cases
import test_v650_episode_store as episode_cases
import test_v650_recovery_package as package_cases
import test_v650_recovery_guard as guard_cases
from memory_v65_context_sizing import capacity_observation


class ContextSizingTests(M1Fixture):
    def state(self,capacity=475000,now=1000,generation=0):
        return {'context_generation':generation,'meter_available':True,'meter_fresh':True,
            'effective_capacity_tokens':capacity,'last_sample':{
                'window_tokens':capacity,'used_tokens':10000,'timestamp_ms':now}}

    def seeded(self,capacity=475000):
        f=self.fixture('local-direct',migrate=False,open_task=False);f.open_task('TASK-SIZING-SEED')
        f.core.approval_attestor=lambda mutation,actor:{'approved':True,
            'actor':'synthetic fixture human','source_ref':'fixture:explicit-seed'}
        prepared=f.core.execute('prepare_context',f.req(query='Seed sizing fixtures'))
        self.assertTrue(prepared['ok'],prepared)
        mutations=[{'action':'create','kind':'constraint','id':'POLICY-SIZE','expected_version':0,
            'status':'accepted','content':{'summary':'Keep every mandatory instruction',
                'body':'Exact constraints remain complete. '*30}}]
        mutations += [{'action':'create','kind':'task','id':'OPTIONAL-'+str(i),'expected_version':0,
            'content':{'summary':'sizingoptional record '+str(i),'next_action':'日本語 optional detail. '*300}}
            for i in range(6)]
        saved=f.core.execute('commit_memory',f.req(operation_id=str(uuid.uuid4()),
            context_id=prepared['data']['context_id'],mutations=mutations))
        self.assertTrue(saved['ok'],saved)
        self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])
        f.identity2['host_session_key']='portable:sizing-fixture'
        bootstrap_cases.BootstrapTests().opened(f)
        capture=capture_cases.CaptureTests();capture.observe(f)
        request=capture.capture_request(f);out=f.core.execute('request_capture',request)
        self.assertTrue(out['ok'],out);f.active_request_id=request['structured_request']['active_request_id']
        helper=context_cases.Context05CTests();self.addCleanup(helper.doCleanups);helper.adapter(f);f.context_helper=helper
        with (f.memory/'config.yaml').open('a') as stream:stream.write('\ncontinuity:\n  v65_recovery_enabled: true\n')
        self.watch(f,self.state(capacity,f.core.now()))
        return f

    def watch(self,f,state,*,other=False):
        helper=episode_cases.EpisodeStoreTests();self.addCleanup(helper.doCleanups)
        route={**f.identity2,'task_run_id':f.identity['task_run_id']}
        values=[route[k] for k in ('project_id','store_epoch','host_session_key','agent_id','task_run_id')]
        key=f.module.digest(values)
        with helper.tx(f) as conn:
            conn.execute('DELETE FROM pm65_watch WHERE watch_key=?',(key,))
            if other:values[2]='portable:other-fixture';key=f.module.digest(values)
            conn.execute('INSERT INTO pm65_watch(watch_key,project_id,store_epoch,host_session_key,agent_id,task_run_id,state_json,updated_ms) VALUES(?,?,?,?,?,?,?,?)',
                (key,*values,json.dumps(state),f.core.now()))

    def prepare(self,f,**extra):
        request=f.context_helper.prepare_request(f,query='sizingoptional',intent='implementation',max_records=6,**extra)
        return f.core.execute('prepare_context',request)

    def test_capacity_scales_and_malformed_stale_or_other_generation_is_unknown(self):
        for capacity,target in ((256000,12800),(475000,23750),(1000000,50000),(10000000,262144)):
            with self.subTest(capacity=capacity):
                self.assertEqual(capacity_observation(self.state(capacity),0,1001)['optional_target_bytes'],target)
        s=self.state();s['effective_capacity_tokens']=128000
        self.assertEqual(capacity_observation(s,0,1001)['capacity_tokens'],128000)
        for change in ({'context_generation':1},{'meter_fresh':False},{'meter_available':False},
                       {'effective_capacity_tokens':True},{'effective_capacity_tokens':-1}):
            with self.subTest(change=change):self.assertIsNone(capacity_observation({**self.state(),**change},0,1001))
        self.assertIsNone(capacity_observation(self.state(),0,700000))
        self.assertIsNone(capacity_observation(self.state(now=8000),0,1000))
        s=self.state();s['last_sample']['used_tokens']=True
        self.assertIsNone(capacity_observation(s,0,1001))
        self.assertIsNone(capacity_observation({**self.state(),'last_sample':'changed format'},0,1001))

    def test_fresh_small_capacity_trims_optional_but_preserves_full_required_baseline(self):
        f=self.seeded(100000);out=self.prepare(f);self.assertTrue(out['ok'],out)
        self.assertEqual(out['data']['optional_context_sizing']['optional_target_bytes'],5000)
        self.assertEqual(out['data']['relevant'],[])
        policy=next(x for x in out['data']['required'] if x['id']=='POLICY-SIZE')
        self.assertEqual(policy['content']['body'],'Exact constraints remain complete. '*30)
        self.assertGreater(out['data']['budget_usage']['response_bytes_upper_bound'],5000)
        self.assertTrue(out['data']['required_complete']);self.assertTrue(out['data']['mutation_ready'])

    def test_larger_capacity_allows_more_optional_detail_and_hard_limit_still_wins(self):
        f=self.seeded(1000000);large=self.prepare(f);self.assertTrue(large['ok'],large)
        self.assertGreater(len(large['data']['relevant']),0)
        limited=self.prepare(f,budget={'max_bytes':16000});self.assertTrue(limited['ok'],limited)
        self.assertLess(len(limited['data']['relevant']),len(large['data']['relevant']))
        self.assertLessEqual(limited['data']['budget_usage']['response_bytes_upper_bound'],16000)
        before=self.query(f,'SELECT context_id FROM pm_contexts')
        # 6.7.4: a guarded recovery read keeps the hard refusal; an ordinary one gets its
        # must-haves past a too-small budget (with a note) and no optional detail.
        f.core.pm65_recovery_internal=True
        try:refused=self.prepare(f,budget={'max_bytes':2048})
        finally:del f.core.pm65_recovery_internal
        self.assertFalse(refused['ok'],refused)
        self.assertEqual(refused['error']['code'],'CONTEXT_INCOMPLETE')
        self.assertEqual(before,self.query(f,'SELECT context_id FROM pm_contexts'))
        small=self.prepare(f,budget={'max_bytes':2048});self.assertTrue(small['ok'],small)
        self.assertEqual(small['data']['relevant'],[])
        self.assertTrue(small['data']['budget_note']['past_requested_budget'])

    def test_other_task_meter_and_stale_sample_do_not_supply_capacity(self):
        f=self.seeded(100000)
        for state,other in ((self.state(100000,f.core.now()),True),
                            (self.state(100000,f.core.now()-700000),False)):
            self.watch(f,state,other=other);out=self.prepare(f);self.assertTrue(out['ok'],out)
            self.assertNotIn('optional_context_sizing',out['data'])
            self.assertEqual(len(out['data']['relevant']),6)

    def test_disabled_installation_does_not_load_sizing_module(self):
        f=self.seeded(100000)
        path=f.memory/'config.yaml';path.write_text(path.read_text().replace('v65_recovery_enabled: true','v65_recovery_enabled: false'))
        original=f.module.load_module
        def guarded(name,path):
            if path=='memory_v65_context_sizing.py':raise AssertionError('disabled sizing imported')
            return original(name,path)
        with mock.patch.object(f.module,'load_module',side_effect=guarded):out=self.prepare(f)
        self.assertTrue(out['ok'],out);self.assertNotIn('optional_context_sizing',out['data'])
        self.assertEqual(len(out['data']['relevant']),6)

    def test_package_holds_baseline_space_before_summaries_without_requesting_attestation(self):
        helper=package_cases.RecoveryPackageTests();self.addCleanup(helper.doCleanups);f=helper.seeded_recovery()
        before=self.sqlstate(f)['durable']
        with mock.patch.object(f.core,'recovery_input_attestor',{'attest':mock.Mock(side_effect=AssertionError('package must not attest'))}):
            out=helper.package(f,query='Optional exact source used by this workflow',budget={'max_bytes':4096})
        self.assertTrue(out['ok'],out);self.assertEqual(before,self.sqlstate(f)['durable'])
        self.assertEqual(out['data']['package']['permanent'],[])
        self.assertEqual([x['id'] for x in out['data']['package']['omitted_records']],['KNOWLEDGE-A'])
        self.assertGreater(out['data']['recovery_budget']['baseline_headroom']['bytes'],4096)
        self.assertFalse(out['data']['recovery_budget']['baseline_headroom']['future_fit_guaranteed'])
        self.assertFalse(out['data']['mutation_ready'])

    def test_held_baseline_allows_next_real_full_preparation_with_one_shared_allowance(self):
        helper=package_cases.RecoveryPackageTests();self.addCleanup(helper.doCleanups);f=helper.seeded_recovery();f.package_helper=helper
        package=helper.package(f,query='Optional exact source used by this workflow');self.assertTrue(package['ok'],package)
        out=guard_cases.RecoveryReadGuardTests().prepare(f,response_format='full');self.assertTrue(out['ok'],out)
        held=package['data']['recovery_budget']['baseline_headroom']['bytes']
        self.assertGreaterEqual(held,len(f.module.canonical(out).encode())+600)
        row=helper.ledger(f);self.assertEqual(row['state'],'prepared')
        self.assertEqual(row['charged_bytes'],sum(len(f.module.canonical(x).encode())+600 for x in (package,out)))
        self.assertLessEqual(row['charged_bytes'],28500)

    def test_next_normal_prepare_after_recovery_uses_fresh_capacity_without_reopening_ledger(self):
        helper=guard_cases.RecoveryReadGuardTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh();helper.larger_window_fixture(f)
        first=helper.prepare(f);self.assertTrue(first['ok'],first)
        spent=helper.ledger(f)['charged_bytes']
        f.meter_writer.sample(f,12000,window=475000)
        observation={'available':True,'limits':{},'source':'synthetic fixture config'}
        with mock.patch('memory_v65_watch_scheduler.read_codex_config',return_value=observation):
            f.lifecycle.ok(f,'PostToolUse',tool_name='memory_prepare_context')
        second=helper.prepare(f);self.assertTrue(second['ok'],second)
        self.assertNotIn('recovery_budget',second['data'])
        self.assertEqual(second['data']['optional_context_sizing']['optional_target_bytes'],23750)
        self.assertEqual(helper.ledger(f)['charged_bytes'],spent)
        observation['limits']={'model_auto_compact_token_limit':450000}
        f.meter_writer.sample(f,13000,window=475000)
        with mock.patch('memory_v65_watch_scheduler.read_codex_config',return_value=observation):
            f.lifecycle.ok(f,'PostToolUse',tool_name='memory_prepare_context')
        third=helper.prepare(f);self.assertTrue(third['ok'],third)
        self.assertEqual(third['data']['optional_context_sizing']['optional_target_bytes'],22500)
        self.assertEqual(helper.ledger(f)['charged_bytes'],spent)


if __name__=='__main__':unittest.main()
