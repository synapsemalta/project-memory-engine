# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.2.1 actual temporary-store and process tests; no native UI qualification."""
import test_v620_m2_bootstrap as boot
from test_v620_m1 import M1Fixture, SCRIPTS
import copy, json, os, subprocess, sys, uuid
from unittest import mock

class BindingTests(M1Fixture):
    fresh=boot.BootstrapTests.fresh
    open_request=boot.BootstrapTests.open_request
    opened=boot.BootstrapTests.opened
    def make(self):
        f=self.fresh('local-direct');q,r=self.opened(f);return f
    def bind(self,f,revision=0,**kw):
        tree=self.query(f,"SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        q={**f.identity2,'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
           'task_run_id':f.identity['task_run_id'],'context_generation':f.identity['context_generation'],
           'worktree_id':'WT-main','expected_worktree_sha256':f.core._worktree_fingerprint(tree),
           'expected_binding_revision':revision,**kw}
        return q,f.core.execute('task_bind',q)
    def resolved(self,f,owner=None,run=None):
        m=f.module.load_module('test621binding','memory_v621_binding.py')
        f.core._supported_durable_schema=8;f.core._supported_continuity_schema=3;f.core._writer_protocol=2
        with f.core.connection(maintenance=True) as conn:
            meta=f.module.metadata(conn);tree=self.query_root(f)
            return m.resolve(f.core,f.module,conn,meta,owner or f.identity2,str(tree),run)
    def query_root(self,f):return f.db.parent.parent
    def test_fresh_binding_survives_new_process_and_exact_retry(self):
        f=self.make();q,r=self.bind(f);self.assertTrue(r['ok'],r)
        task,binding=self.resolved(f);self.assertEqual(task['task_run_id'],f.identity['task_run_id'])
        again=self.invoke_child(f,'task_bind',q);self.assertTrue(again['ok'],again);self.assertEqual(again['receipt_id'],r['receipt_id'])
        self.assertEqual(self.resolved(f)[1],binding)
    def test_no_binding_never_selects_even_single_task(self):
        f=self.make()
        with self.assertRaises(f.module.PMError):self.resolved(f)
    def test_foreign_owner_and_explicit_hint_never_fall_back(self):
        f=self.make();self.assertTrue(self.bind(f)[1]['ok'])
        for owner in ({**f.identity2,'agent_id':'child'}, {**f.identity2,'host_session_key':'portable:other'}):
            with self.assertRaises(f.module.PMError):self.resolved(f,owner)
        with self.assertRaises(f.module.PMError):self.resolved(f,run='another-run')
    def test_multiple_tasks_need_compare_and_swap_to_switch(self):
        f=self.make();self.assertTrue(self.bind(f)[1]['ok']);old=f.identity['task_run_id']
        q=self.open_request(f);q['task_id']='TASK-B';q['scope']['task_id']='TASK-B'
        new=f.core.execute('task_open',q);self.assertTrue(new['ok'],new);f.identity['task_run_id']=new['data']['task_run_id']
        self.assertEqual(self.resolved(f)[0]['task_run_id'],old)
        self.assertFalse(self.bind(f,0)[1]['ok']);self.assertTrue(self.bind(f,1)[1]['ok'])
        self.assertEqual(self.resolved(f)[0]['task_run_id'],f.identity['task_run_id'])
    def test_bound_subsequent_prompt_is_routed_without_environment_hint(self):
        f=self.make();self.assertTrue(self.bind(f)[1]['ok'])
        hook=f.module.load_module('test621hook','memory_v61_hook.py')
        event={'hook_event_name':'UserPromptSubmit','session_id':'bootstrap-A','cwd':str(self.query_root(f)),
               'agent_id':'root','turn_id':'fresh-host-turn','prompt':'New instruction'}
        with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1'},clear=False):
            with mock.patch.dict(os.environ,{'PROJECT_MEMORY_TASK_RUN_ID':''}):
                handled,r=hook.handle(str(self.query_root(f)),str(f.db),str(SCRIPTS/'memory_db.py'),event,'portable')
        self.assertTrue(handled);self.assertTrue(r['notice_result']['notice_persisted'],r)
        events=self.query(f,'SELECT * FROM pm_input_events');self.assertEqual(events[0]['task_run_id'],f.identity['task_run_id'])
    def test_worktree_drift_and_closed_task_refuse(self):
        f=self.make();self.assertTrue(self.bind(f)[1]['ok'])
        f.core._supported_durable_schema=8;f.core._supported_continuity_schema=3;f.core._writer_protocol=2
        with f.core.connection(write=True,semantic=True,maintenance=True) as conn:
            conn.pm_authorized=True;conn.execute("UPDATE pm_task_runs SET status='closed' WHERE task_run_id=?",(f.identity['task_run_id'],))
        with self.assertRaises(f.module.PMError):self.resolved(f)
    def test_binding_publication_failure_rolls_back_and_identical_retry_recovers(self):
        f=self.make()
        def fail(name,*args):
            if name=='v621_binding_before_commit':raise OSError('injected rollback')
        f.core.fault_hook=fail;q,r=self.bind(f);self.assertFalse(r['ok'],r)
        with self.assertRaises(f.module.PMError):self.resolved(f)
        f.core.fault_hook=None;r=f.core.execute('task_bind',q);self.assertTrue(r['ok'],r)
        self.assertEqual(self.resolved(f)[0]['task_run_id'],f.identity['task_run_id'])
    def test_worktree_observation_change_refuses_route(self):
        f=self.make();self.assertTrue(self.bind(f)[1]['ok']);self.resolved(f)
        with f.core.connection(write=True,semantic=True,maintenance=True) as conn:
            conn.pm_authorized=True;conn.execute("UPDATE pm_worktrees SET observed_commit='changed' WHERE worktree_id='WT-main'")
        with self.assertRaises(f.module.PMError):self.resolved(f)
    def test_other_worktree_root_never_uses_saved_route(self):
        f=self.make();self.assertTrue(self.bind(f)[1]['ok']);self.resolved(f)
        m=f.module.load_module('test621binding','memory_v621_binding.py')
        with f.core.connection(maintenance=True) as conn:
            with self.assertRaises(f.module.PMError):m.resolve(f.core,f.module,conn,f.module.metadata(conn),f.identity2,str(f.root/'other'))
    def test_restarted_process_hook_resolves_persisted_route(self):
        f=self.make();self.assertTrue(self.bind(f)[1]['ok'])
        code="import sys,json;sys.path.insert(0,sys.argv[1]);import memory_v61_hook as h;print(json.dumps(h.handle(sys.argv[2],sys.argv[3],sys.argv[1]+'/memory_db.py',json.loads(sys.argv[4]),'portable')))"
        e={'hook_event_name':'UserPromptSubmit','session_id':'bootstrap-A','cwd':str(f.root),'turn_id':'new-process-turn','prompt':'Next'}
        env={**os.environ,'MEMORY_DIRECT_IO':'1'};env.pop('PROJECT_MEMORY_TASK_RUN_ID',None)
        p=subprocess.run([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.root),str(f.db),json.dumps(e)],env=env,capture_output=True,text=True,timeout=15)
        self.assertEqual(p.returncode,0,p.stderr);result=json.loads(p.stdout)[1];self.assertIsNone(result['binding_error'],result)
        self.assertEqual(self.query(f,'SELECT * FROM pm_input_events')[0]['task_run_id'],f.identity['task_run_id'])
    def test_binding_status_is_read_only_and_reports_cas_revision(self):
        f=self.make();q,r=self.bind(f);self.assertTrue(r['ok'],r)
        status={k:v for k,v in q.items() if k not in ('operation_id','expected_binding_revision')};before=self.sqlstate(f)
        out=f.core.execute('task_binding_status',status);self.assertTrue(out['ok'],out)
        self.assertEqual(out['data']['hook_binding_revision'],1);self.assertEqual(before,self.sqlstate(f))

    def test_two_inputs_in_one_native_turn_are_never_silently_deduplicated(self):
        f=self.make();self.assertTrue(self.bind(f)[1]['ok'])
        hook=f.module.load_module('test621multihook','memory_v61_hook.py')
        event={'hook_event_name':'UserPromptSubmit','session_id':'bootstrap-A','cwd':str(f.root),
               'agent_id':'root','turn_id':'same-turn','prompt':'First message'}
        with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1','PROJECT_MEMORY_TASK_RUN_ID':''}):
            for prompt in ('First message','New steering message'):
                event['prompt']=prompt
                _,result=hook.handle(str(f.root),str(f.db),str(SCRIPTS/'memory_db.py'),event,'portable')
                self.assertTrue(result['notice_result']['notice_persisted'],result)
        rows=self.query(f,'SELECT * FROM pm_input_events')
        self.assertEqual(len(rows),2);self.assertEqual(len({r['event_id'] for r in rows}),2)

    def test_closed_route_can_be_inspected_and_explicitly_rebound(self):
        f=self.make();self.assertTrue(self.bind(f)[1]['ok']);old=f.identity['task_run_id']
        self.resolved(f)
        with f.core.connection(write=True,semantic=True,maintenance=True) as conn:
            conn.pm_authorized=True;conn.execute("UPDATE pm_task_runs SET status='closed' WHERE task_run_id=?",(old,))
        with self.assertRaises(f.module.PMError):self.resolved(f)
        q=self.open_request(f);q['task_id']='TASK-B';q['scope']['task_id']='TASK-B'
        new=f.core.execute('task_open',q);self.assertTrue(new['ok'],new);f.identity['task_run_id']=new['data']['task_run_id']
        tree=self.query(f,"SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        status={**f.identity2,'api_version':2,'request_id':str(uuid.uuid4()),'task_run_id':f.identity['task_run_id'],
            'context_generation':f.identity['context_generation'],'worktree_id':'WT-main','expected_worktree_sha256':f.core._worktree_fingerprint(tree)}
        before=self.sqlstate(f);out=f.core.execute('task_binding_status',status)
        self.assertTrue(out['ok'],out);self.assertFalse(out['data']['route_usable']);self.assertTrue(out['data']['rebind_required'])
        self.assertEqual(out['data']['hook_binding_revision'],1);self.assertEqual(before,self.sqlstate(f))
        self.assertTrue(self.bind(f,out['data']['hook_binding_revision'])[1]['ok'])
        self.assertEqual(self.resolved(f)[0]['task_run_id'],f.identity['task_run_id'])
