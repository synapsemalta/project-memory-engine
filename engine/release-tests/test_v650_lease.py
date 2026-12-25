# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Fenced task control in disposable stores; no native identity qualification."""
import copy
import json
import subprocess
import sys
import time
import unittest
import uuid
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v650_consolidation_batches as batches
import test_v620_m2_capture as captures
import test_v620_m2_bootstrap as bootstrap


class LeaseTests(M1Fixture):
    for _name,_fn in vars(batches.ConsolidationBatchTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def lease_row(self,f):
        rows=self.query(f,"SELECT * FROM pm_leases WHERE task_id='TASK-A'")
        return rows[0] if rows else {'fence':0,'owner_task_run_id':None,'expires_at_ms':None}

    def boot(self,profile='local-direct'):
        h=bootstrap.BootstrapTests();self.addCleanup(h.doCleanups);f=h.fresh(profile);h.opened(f)
        with (f.memory/'config.yaml').open('a') as stream:stream.write('\ncontinuity:\n  v65_consolidation_enabled: true\n')
        f.boot_helper=h;return f

    def second(self,f,registration_only=False):
        g=copy.copy(f);g.identity2={**f.identity2,'host_session_key':'portable:lease-B'};g.identity=copy.deepcopy(f.identity)
        request=f.boot_helper.open_request(g,identity_binding={'mode':'portable_explicit','host':'portable','source_ref':'caller:lease-B'})
        if registration_only:request['lease_registration_only']=True
        out=f.core.execute('task_open',request);self.assertTrue(out['ok'],out)
        g.identity.update(task_run_id=out['data']['task_run_id'],context_generation=out['data']['context_generation'])
        return g

    def lease_request(self,f,action_name,**changes):
        row=self.lease_row(f)
        return {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
            'task_run_id':f.identity['task_run_id'],'context_generation':f.identity['context_generation'],
            'task_id':'TASK-A','action':action_name,'expected_fence':row['fence'],
            'expected_owner_task_run_id':row['owner_task_run_id'],'lease_seconds':600,**changes}

    def expire(self,f):
        future=self.lease_row(f)['expires_at_ms']+1;f.core.clock=lambda:future
        return future

    def test_expired_lease_recovery_revokes_old_context_and_requires_fresh_source_baseline(self):
        f=self.fresh(1);old_context=f.source_context;versions=self.query(f,'SELECT * FROM pm_versions')
        self.expire(f)                    # 8.3.0: the turn itself goes on (test_v663_task_fence); a new claim still starts afresh
        out=f.core.execute('task_lease',self.lease_request(f,'claim'));self.assertTrue(out['ok'],out)
        self.assertEqual(out['data']['fence'],f.fence+1);f.fence=out['data']['fence']
        self.assertTrue(out['data']['baseline_required']);self.assertFalse(out['data']['source_write_authorized'])
        self.assertFalse(out['data']['current_input_confirmed']);self.assertEqual(versions,self.query(f,'SELECT * FROM pm_versions'))
        ticket=self.query(f,'SELECT * FROM pm_contexts WHERE context_id=?',(old_context,))[0]
        self.assertIsNotNone(ticket['revoked_at_ms'])
        attempted=f.core.execute('commit_memory',f.h.source_request(f,context_id=old_context,task_fence=f.fence))
        self.assertFalse(attempted['ok'],attempted);self.assertFalse(attempted['durable_committed'])
        self.prepare(f)
        saved=f.core.execute('commit_memory',f.h.source_request(f,context_id=f.source_context,task_fence=f.fence))
        self.assertTrue(saved['ok'],saved)

    def test_pending_input_survives_renewal_and_still_blocks_source_writes(self):
        f=self.fresh(1);captures.CaptureTests().observe(f)
        events=self.query(f,'SELECT * FROM pm_input_events');context=f.source_context
        request=self.lease_request(f,'renew');out=f.core.execute('task_lease',request)
        self.assertTrue(out['ok'],out);self.assertEqual(out['data']['fence'],f.fence)
        self.assertFalse(out['data']['input_capture_performed']);self.assertEqual(events,self.query(f,'SELECT * FROM pm_input_events'))
        out=f.core.execute('commit_memory',f.h.source_request(f,context_id=context,task_fence=f.fence))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING')

    def test_recovered_owner_repairs_and_defers_old_pass_then_promotes_under_new_fence(self):
        f=self.fresh(2);self.begin(f);old_plan=self.plan(f);self.expire(f)
        recovered=f.core.execute('task_lease',self.lease_request(f,'claim'));self.assertTrue(recovered['ok'],recovered)
        f.fence=recovered['data']['fence'];out=self.repair(f,old_plan);self.assertEqual(out['data']['state'],'stale')
        self.prepare(f)
        ended=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='deferred',reason='Lease fence changed; receipt proved no source effect.'))
        self.assertTrue(ended['ok'],ended);self.begin(f);anchor=self.anchor(f,f.items)
        planned=self.plan(f,anchor=anchor);saved=f.core.execute('promote_task_checkpoint',self.promotion(f,planned))
        self.assertTrue(saved['ok'],saved)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='promote_task_checkpoint'")),1)

    def test_status_is_read_only_and_supplies_exact_observation_with_pending_input(self):
        f=self.fresh(1);captures.CaptureTests().observe(f)
        request={k:v for k,v in self.lease_request(f,'renew').items() if k not in {'operation_id','action','expected_fence','expected_owner_task_run_id','lease_seconds'}}
        before=self.sqlstate(f);out=self.invoke_child(f,'task_lease_status',request)
        self.assertTrue(out['ok'],out);self.assertEqual(before,self.sqlstate(f));self.assertTrue(out['data']['read_only'])
        self.assertEqual(out['data']['fence'],f.fence);self.assertEqual(out['data']['owner_task_run_id'],f.identity['task_run_id'])
        self.assertFalse(out['data']['source_write_authorized']);self.assertFalse(out['data']['claim_available'])

    def test_bootstrap_lease_without_input_or_context_does_not_create_source_authority(self):
        for profile in ('local-direct','offline-copy'):
            with self.subTest(profile=profile):
                f=self.boot(profile);before=self.query(f,'SELECT * FROM pm_versions')
                out=f.core.execute('task_lease',self.lease_request(f,'claim'));self.assertTrue(out['ok'],out)
                self.assertTrue(out['data']['baseline_required']);self.assertFalse(out['data']['mutation_ready'])
                self.assertEqual(before,self.query(f,'SELECT * FROM pm_versions'))
                self.assertEqual(self.query(f,'SELECT * FROM pm_contexts'),[])
                self.assertEqual(self.query(f,'SELECT * FROM pm_request_bindings'),[])
                self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[])

    def test_live_foreign_lease_is_not_stolen_and_release_allows_the_next_chat(self):
        f=self.boot();g=self.second(f)
        one=f.core.execute('task_lease',self.lease_request(f,'claim'));self.assertTrue(one['ok'],one)
        before=self.sqlstate(f);blocked=g.core.execute('task_lease',self.lease_request(g,'claim'))
        self.assertFalse(blocked['ok'],blocked);self.assertEqual(blocked['error']['code'],'TASK_OWNED');self.assertEqual(before,self.sqlstate(f))
        released=f.core.execute('task_lease',self.lease_request(f,'release'));self.assertTrue(released['ok'],released)
        second=g.core.execute('task_lease',self.lease_request(g,'claim'));self.assertTrue(second['ok'],second)
        self.assertEqual(second['data']['fence'],one['data']['fence']+1)
        self.assertEqual(second['data']['owner_task_run_id'],g.identity['task_run_id'])
        before=self.sqlstate(f);old=f.core.execute('task_lease',self.lease_request(f,'release'))
        self.assertFalse(old['ok'],old);self.assertEqual(old['error']['code'],'OWNER_MISMATCH');self.assertEqual(before,self.sqlstate(f))

    def test_expired_foreign_lease_uses_new_fence_and_old_owner_cannot_renew(self):
        f=self.boot();g=self.second(f)
        one=f.core.execute('task_lease',self.lease_request(f,'claim'));self.assertTrue(one['ok'],one)
        self.expire(f)
        second=g.core.execute('task_lease',self.lease_request(g,'claim'));self.assertTrue(second['ok'],second)
        self.assertEqual(second['data']['fence'],one['data']['fence']+1)
        before=self.sqlstate(f);old=f.core.execute('task_lease',self.lease_request(f,'renew'))
        self.assertFalse(old['ok'],old);self.assertEqual(old['error']['code'],'OWNER_MISMATCH');self.assertEqual(before,self.sqlstate(f))

    def test_replay_never_extends_expiry_and_changed_operation_content_refuses(self):
        f=self.fresh(1);request=self.lease_request(f,'renew');one=f.core.execute('task_lease',request)
        self.assertTrue(one['ok'],one);self.expire(f);before=self.sqlstate(f)
        again=f.core.execute('task_lease',{**request,'request_id':str(uuid.uuid4())})
        self.assertTrue(again['ok'],again);self.assertEqual(one['receipt_id'],again['receipt_id'])
        self.assertFalse(again['data']['current_ownership_verified']);self.assertTrue(again['data']['historical_receipt_replay'])
        self.assertEqual(before,self.sqlstate(f))
        wrong=f.core.execute('task_lease',{**request,'lease_seconds':900})
        self.assertFalse(wrong['ok'],wrong);self.assertEqual(wrong['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))

    def test_wrong_owner_generation_scope_and_fence_refuse_without_changes(self):
        f=self.fresh(1);before=self.sqlstate(f)
        for changes in ({'host_session_key':'portable:foreign'},{'context_generation':999},
            {'task_id':'TASK-WRONG'},{'expected_fence':0},{'expected_owner_task_run_id':None},
            {'expected_fence':True},{'lease_seconds':3601},{'action':{}}):
            with self.subTest(changes=changes):
                out=f.core.execute('task_lease',self.lease_request(f,'renew',**changes))
                self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_reserved_source_and_checkpoint_UUIDs_cannot_be_spent_as_lease_commands(self):
        f=self.fresh(1);before=self.sqlstate(f)
        for operation in (f.source_plan['action']['original_operation_id'],f.saved['operation_id']):
            out=f.core.execute('task_lease',self.lease_request(f,'renew',operation_id=operation))
            self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))

    def test_precommit_fault_or_deadline_rolls_back_lease_contexts_and_receipt(self):
        for where in ('pm65_lease_before_write','pm65_lease_written','deadline'):
            with self.subTest(where=where):
                f=self.fresh(1);self.expire(f);before=self.sqlstate(f)
                def fail(name,core,details):
                    if name==where:raise ValueError('fixture lease rollback')
                    if where=='deadline' and name=='pm65_lease_written':core.deadline=time.monotonic()-1
                f.core.fault_hook=fail
                try:out=f.core.execute('task_lease',self.lease_request(f,'claim'))
                finally:f.core.fault_hook=None
                self.assertFalse(out['ok'],out);self.assertFalse(out['durable_committed']);self.assertEqual(before,self.sqlstate(f))

    def test_postcommit_observer_failure_keeps_the_original_receipt(self):
        f=self.fresh(1);self.expire(f);request=self.lease_request(f,'claim')
        def fail(name,core,details):
            if name=='pm65_lease_committed':raise OSError('fixture lost acknowledgement')
        f.core.fault_hook=fail
        try:out=f.core.execute('task_lease',request)
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok'],out);self.assertTrue(out['durable_committed'],out)
        before=self.sqlstate(f);retry=f.core.execute('task_lease',request)
        self.assertTrue(retry['ok'],retry);self.assertEqual(out['receipt_id'],retry['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_two_processes_claiming_the_same_observation_have_one_winner(self):
        f=self.boot();g=self.second(f);go=f.root/'lease-go';children=[]
        code='''import json,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import memory_db as L
import memory_v61 as V
request=json.loads(sys.argv[5]);Path(sys.argv[4]).write_text('ready')
until=time.monotonic()+10
while not Path(sys.argv[3]).exists():
 if time.monotonic()>until:raise RuntimeError('fixture barrier timeout')
 time.sleep(.01)
print(json.dumps(V.Core(L,sys.argv[2],direct_io=True).execute('task_lease',request)))
'''
        try:
            for index,fixture in enumerate((f,g)):
                ready=f.root/('lease-ready-'+str(index));request=self.lease_request(fixture,'claim',deadline_ms=10000)
                child=subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),str(go),str(ready),json.dumps(request)],
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True);children.append((child,ready))
            until=time.monotonic()+10
            while not all(path.exists() for _,path in children):
                self.assertLess(time.monotonic(),until);time.sleep(.01)
            go.write_text('go');results=[]
            for child,_ in children:
                stdout,stderr=child.communicate(timeout=15);self.assertEqual(child.returncode,0,stderr);results.append(json.loads(stdout))
            self.assertEqual(sum(x['ok'] for x in results),1,results)
            self.assertEqual(next(x for x in results if not x['ok'])['error']['code'],'FENCE_EXPIRED')
            self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='task_lease'")),1)
        finally:
            for child,_ in children:
                if child.poll() is None:child.kill();child.communicate()

    def test_status_joins_the_existing_combined_recovery_allowance(self):
        import test_v650_recovery_guard as guard_cases
        h=guard_cases.RecoveryReadGuardTests();self.addCleanup(h.doCleanups);f=h.fresh();h.larger_window_fixture(f)
        first=f.package_helper.package(f);self.assertTrue(first['ok'],first)
        durable=self.sqlstate(f)['durable'];out=f.core.execute('task_lease_status',h.base(f,task_id='TASK-A'))
        self.assertTrue(out['ok'],out);self.assertEqual(durable,self.sqlstate(f)['durable'])
        self.assertEqual(out['data']['recovery_budget']['recovery_id'],first['data']['recovery_budget']['recovery_id'])
        self.assertEqual(h.ledger(f)['charged_bytes'],sum(len(f.module.canonical(x).encode())+600 for x in (first,out)))

    def test_disabled_control_preserves_lease_but_historical_receipt_stays_readable(self):
        f=self.fresh(1);request=self.lease_request(f,'renew');first=f.core.execute('task_lease',request)
        self.assertTrue(first['ok'],first)
        p=f.memory/'config.yaml';p.write_text(p.read_text().replace('v65_consolidation_enabled: true','v65_consolidation_enabled: false'))
        before=self.sqlstate(f);replay=f.core.execute('task_lease',request)
        self.assertTrue(replay['ok'],replay);self.assertEqual(replay['receipt_id'],first['receipt_id'])
        new=f.core.execute('task_lease',self.lease_request(f,'renew'));self.assertFalse(new['ok'],new)
        self.assertEqual(new['error']['code'],'CONSOLIDATION_DISABLED');self.assertEqual(before,self.sqlstate(f))

    def test_scope_is_rechecked_after_callback_before_any_lease_write(self):
        f=self.fresh(1);self.expire(f);before=self.sqlstate(f);roots=f.core.allowed_roots
        def change(name,core,details):
            if name=='pm65_lease_before_write':core.allowed_roots=[]
        f.core.fault_hook=change
        try:out=f.core.execute('task_lease',self.lease_request(f,'claim'))
        finally:f.core.fault_hook=None;f.core.allowed_roots=roots
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'SCOPE_MISMATCH');self.assertEqual(before,self.sqlstate(f))

    def test_offline_unknown_publication_resolves_only_the_original_control_receipt(self):
        f=self.boot('offline-copy');request=self.lease_request(f,'claim')
        def uncertain(name,core,details):
            if name=='offline_after_replace' and details['original_path']==str(f.db):raise OSError('fixture lost lease publication acknowledgement')
        f.core.fault_hook=uncertain
        try:out=f.core.execute('task_lease',request)
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok'],out);self.assertEqual(out['commit_state'],'unknown')
        replay=f.core.execute('task_lease',request);self.assertTrue(replay['ok'],replay)
        self.assertEqual(replay['data']['fence'],1);self.assertFalse(replay['data']['current_ownership_verified'])
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='task_lease'")),1)


if __name__=='__main__':unittest.main()
