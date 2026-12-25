# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Host bridge contract against synthetic host callbacks, not native UI proof."""
import copy, hashlib, uuid
from pathlib import Path
from test_v620_m1 import M1Fixture
import test_v620_m2_context_05c as context

class HostInputTests(M1Fixture):
    for _name,_fn in vars(context.Context05CTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn
    def host(self,f,mutate=None,approve=True):
        bridge=f.module.load_module('test621host','memory_v621_host_input.py');current=self.current(f)
        # Independent host state is built before invocation, never from its challenge.
        binding={**f.identity2,'task_run_id':f.identity['task_run_id'],'worktree_id':'WT-main',
                 'context_generation':f.identity['context_generation']}
        ids=current['request']['origin']['capture_event_ids']
        state={'format':1,'binding':binding,'host_instance_id':'host-process-one','host_build':'fixture-build',
               'revision':'input-revision-one','event_ids':ids,'complete':True,'pending_delivery_count':0,'coverage_start_event_id':ids[0]}
        calls=[];views=[]
        def read(scope,remaining):
            self.assertEqual(scope,binding);self.assertGreater(remaining,0)
            calls.append(len(calls));s=copy.deepcopy(state)
            if mutate:mutate(s,len(calls))
            return s
        def confirm(view,remaining):
            views.append(copy.deepcopy(view));return {'approved':approve,'view_sha256':bridge.digest(view),'user_action_id':'human-click-fixture'}
        f.core.recovery_input_attestor=bridge.registration(adapter_id='synthetic-host-for-tests',source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),read_current_input=read,confirm_current_input=confirm)
        return state,calls,views
    def test_host_backed_context_rechecks_reader_and_human_view(self):
        f=self.fresh_captured('local-direct');state,calls,views=self.host(f)
        r=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(r['ok'],r)
        self.assertTrue(r['data']['current_input_confirmed']);self.assertGreaterEqual(len(calls),3);self.assertEqual(len(views),1)
        self.assertEqual(r['data']['fresh_evidence']['capture_coverage'],'host_current_input')
    def test_missing_adapter_never_prompts_or_grants_context(self):
        f=self.fresh_captured('local-direct');r=f.core.execute('prepare_context',self.prepare_request(f))
        self.assertFalse(r['ok']);self.assertFalse(r['data']['mutation_ready'])
    def test_partial_coverage_and_missing_lifecycle_identity_refuse(self):
        for key,val in [('complete',False),('pending_delivery_count',1),('host_instance_id',''),('host_build',''),('event_ids',[]),('coverage_start_event_id','wrong')]:
            with self.subTest(key=key):
                f=self.fresh_captured('local-direct');self.host(f,lambda s,n:s.update({key:val}))
                r=f.core.execute('prepare_context',self.prepare_request(f));self.assertFalse(r['ok'],r)
                self.assertFalse(r['data']['mutation_ready'])
    def test_new_input_during_confirmation_or_final_recheck_refuses(self):
        for stage in (2,3):
            with self.subTest(stage=stage):
                f=self.fresh_captured('local-direct')
                def mutate(s,n):
                    if n>=stage:s['event_ids'].append('EVT-'+str(uuid.uuid4()))
                self.host(f,mutate);r=f.core.execute('prepare_context',self.prepare_request(f));self.assertFalse(r['ok'],r)
    def test_restart_or_compaction_during_confirmation_refuses(self):
        for key in ('host_instance_id','revision','binding'):
            with self.subTest(key=key):
                f=self.fresh_captured('local-direct')
                def mutate(s,n):
                    if n>=2:
                        if key=='binding':s[key]['context_generation']+=1
                        else:s[key]='new-host-state'
                self.host(f,mutate);r=f.core.execute('prepare_context',self.prepare_request(f));self.assertFalse(r['ok'],r)
    def test_wrong_chat_agent_project_epoch_task_or_worktree_refuses(self):
        for key in ('project_id','store_epoch','host_session_key','agent_id','task_run_id','worktree_id'):
            with self.subTest(key=key):
                f=self.fresh_captured('local-direct');self.host(f,lambda s,n:s['binding'].update({key:'foreign'}))
                self.assertFalse(f.core.execute('prepare_context',self.prepare_request(f))['ok'])
    def test_decline_and_model_json_confirmation_refuse(self):
        f=self.fresh_captured('local-direct');self.host(f,approve=False)
        self.assertFalse(f.core.execute('prepare_context',self.prepare_request(f))['ok'])
        r=f.core.execute('prepare_context',self.prepare_request(f,current_input_confirmed=True))
        self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'VALIDATION_ERROR')
    def test_new_invocation_requires_new_host_confirmation(self):
        f=self.fresh_captured('local-direct');state,calls,views=self.host(f)
        for _ in range(2):self.assertTrue(f.core.execute('prepare_context',self.prepare_request(f))['ok'])
        self.assertEqual(len(views),2);self.assertNotEqual(views[0]['invocation_nonce'],views[1]['invocation_nonce'])
    def test_core_rejects_forged_host_coverage_even_with_true_callback(self):
        f=self.fresh_captured('local-direct');self.host(f)
        provider=f.core.recovery_input_attestor;original=provider['attest']
        def bad(challenge):
            r=original(challenge);r['host_coverage']['pending_delivery_count']=1;return r
        provider['attest']=bad;r=f.core.execute('prepare_context',self.prepare_request(f));self.assertFalse(r['ok'],r)
    def test_lifecycle_hook_after_restart_and_compaction_keeps_binding(self):
        import test_v621_native_binding as routing
        import os
        from unittest import mock
        f=self.fresh_captured('local-direct');q,r=routing.BindingTests.bind(self,f);self.assertTrue(r['ok'],r)
        hook=f.module.load_module('lifecycle621hook','memory_v61_hook.py')
        host,session=f.identity2['host_session_key'].split(':',1)
        generations=[]
        for name in ('SessionStart','PreCompact','PostCompact'):
            event={'hook_event_name':name,'session_id':session,'agent_id':f.identity2['agent_id'],
                   'cwd':str(f.root),'event_id':str(uuid.uuid4()),'trigger':'auto'}
            with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}):
                handled,result=hook.handle(str(f.root),str(f.db),str(Path(hook.__file__).with_name('memory_db.py')),event,host)
            self.assertTrue(result['operation_result']['ok'],result)
            self.assertEqual(result['task_run_id'],f.identity['task_run_id'])
            generations.append(result['operation_result']['data']['context_generation'])
        self.assertEqual(generations,sorted(set(generations)))
    def test_missing_and_duplicate_input_inventory_refuse(self):
        for change in ('missing','duplicate'):
            f=self.fresh_captured('local-direct')
            def mutate(s,n):
                if change=='missing':s['event_ids']=['EVT-'+str(uuid.uuid4())]
                else:s['event_ids']*=2
            self.host(f,mutate);self.assertFalse(f.core.execute('prepare_context',self.prepare_request(f))['ok'])
    def test_host_generation_boolean_cannot_alias_integer(self):
        f=self.fresh_captured('local-direct');bridge=f.module.load_module('bool621host','memory_v621_host_input.py')
        state,_,_=self.host(f);state['binding']['context_generation']=True
        challenge={**state['binding'],'context_generation':1,'saved_request':self.current(f)['request']}
        with self.assertRaises(ValueError):bridge.validate_coverage(state,challenge)
    def test_discovery_reports_registration_without_qualifying_it(self):
        f=self.fresh_captured('local-direct')
        d=f.core.execute('discover',{'api_version':2,'request_id':str(uuid.uuid4())})
        self.assertFalse(d['data']['host_input_provider_registered'])
        self.host(f);d=f.core.execute('discover',{'api_version':2,'request_id':str(uuid.uuid4())})
        self.assertTrue(d['data']['host_input_provider_registered']);self.assertFalse(d['data']['native_host_qualified'])
