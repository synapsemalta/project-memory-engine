# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Lease-lost pass arbitration in disposable stores; no native identity claim."""
import copy
import json
import time
import unittest
import uuid
from test_v620_m1 import M1Fixture
import test_v650_lease as lease_cases
import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_capture as capture_cases
import test_v650_consolidation_follow_up as follow_cases


class RetireTests(M1Fixture):
    for _name,_fn in vars(lease_cases.LeaseTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn
    corrupt=follow_cases.ConsolidationFollowUpTests.corrupt

    def setup_pass(self,committed=False):
        f=self.fresh(2);self.begin(f);f.planned=self.plan(f)
        if committed:
            request=self.promotion(f,f.planned)
            def crash(name,core,details):
                if name=='pm65_promotion_before_ledger':raise SystemExit('fixture interrupted after source commit')
            f.core.fault_hook=crash
            try:
                with self.assertRaises(SystemExit):f.core.execute('promote_task_checkpoint',request)
            finally:f.core.fault_hook=None
        f.boot_helper=bootstrap_cases.BootstrapTests();self.addCleanup(f.boot_helper.doCleanups)
        g=self.second(f,registration_only=True);self.expire(f)
        claimed=g.core.execute('task_lease',self.lease_request(g,'claim'));self.assertTrue(claimed['ok'],claimed)
        g.fence=claimed['data']['fence'];return f,g

    def retire_request(self,f,g,**changes):
        return {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**g.identity2,
            'task_run_id':g.identity['task_run_id'],'context_generation':g.identity['context_generation'],
            'task_id':'TASK-A','task_fence':g.fence,'pass_id':f.pass_id,'expected_pass_fence':f.fence,**changes}

    def status_request(self,f,**changes):
        return {'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
            'task_run_id':f.identity['task_run_id'],'context_generation':f.identity['context_generation'],**changes}

    def status(self,f,**changes):
        out=f.core.execute('consolidation_status',self.status_request(f,**changes));self.assertTrue(out['ok'],out);return out

    def new_owner_context(self,g):
        h=capture_cases.CaptureTests();self.addCleanup(h.doCleanups)
        request,out=h.capture(g,task_fence=g.fence);g.active_request_id=request['structured_request']['active_request_id']
        g.h.adapter(g);self.prepare(g)

    def preserved(self,f):
        return {'durable':self.sqlstate(f)['durable'],**{table:self.query(f,'SELECT * FROM '+table,plane='continuity')
            for table in ('checkpoints','pm65_consolidation_items','pm65_consolidation_batches','pm65_consolidation_anchor_items')}}

    def test_new_holder_retires_only_slot_and_can_open_its_own_pass_without_foreign_intent(self):
        f,g=self.setup_pass();self.new_owner_context(g)
        before=self.preserved(f);status=self.status(g)
        self.assertIsNone(status['data']['pass']);self.assertEqual(status['data']['batches'],[])
        self.assertEqual(status['data']['blocking_pass']['pass_id'],f.pass_id)
        self.assertTrue(status['data']['blocking_pass']['retirement_available'])
        out=g.core.execute('consolidation_retire',self.retire_request(f,g));self.assertTrue(out['ok'],out)
        self.assertFalse(out['data']['owner_transferred']);self.assertFalse(out['data']['effects_reconciled'])
        self.assertFalse(out['data']['foreign_intent_returned']);self.assertEqual(before,self.preserved(f))
        foreign=g.core.execute('consolidation_status',self.status_request(g,pass_id=f.pass_id))
        self.assertFalse(foreign['ok'],foreign);self.assertEqual(foreign['error']['code'],'OWNER_MISMATCH')
        # The second chat supplies its own checkpoint and original items.
        import test_v620_m2_full_recovery as recovered
        cp=recovered.FullRecoveryTests.checkpoint_request(g.h,g);cp['task_fence']=g.fence
        saved=g.core.execute('checkpoint_task',cp);self.assertTrue(saved['ok'],saved)
        q=self.base(g);q.pop('operation_id');q.pop('task_fence');queued=g.core.execute('consolidation_queue',q)
        self.assertTrue(queued['ok'],queued);g.items=queued['data']['items'];self.assertTrue(g.items)
        self.begin(g)
        rows=self.query(g,"SELECT * FROM pm65_consolidation_passes WHERE state='open'",plane='continuity')
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['task_run_id'],g.identity['task_run_id'])
        self.assertEqual(self.query(f,'SELECT state FROM pm65_consolidation_batches',plane='continuity')[0]['state'],'planned')

    def test_original_owner_finds_retired_pass_and_repairs_committed_receipt_without_replay(self):
        f,g=self.setup_pass(committed=True);before=self.preserved(f)
        out=g.core.execute('consolidation_retire',self.retire_request(f,g));self.assertTrue(out['ok'],out)
        self.assertEqual(before,self.preserved(f))
        status=self.status(f);self.assertIsNone(status['data']['pass'])
        self.assertEqual(status['data']['retired_passes'][0]['pass_id'],f.pass_id)
        self.assertFalse(status['data']['retired_passes'][0]['owner_transferred'])
        durable=self.sqlstate(f)['durable'];repair=self.repair(f,f.planned)
        self.assertEqual(repair['data']['state'],'committed');self.assertEqual(durable,self.sqlstate(f)['durable'])
        explicit=self.status(f,pass_id=f.pass_id);self.assertEqual(explicit['data']['batches'][0]['state'],'committed')
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='promote_task_checkpoint'")),1)

    def test_current_pass_cannot_be_retired_even_by_its_own_holder(self):
        f=self.fresh(1);self.begin(f);before=self.sqlstate(f)
        out=f.core.execute('consolidation_retire',self.retire_request(f,f))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_PASS_CURRENT')
        self.assertEqual(before,self.sqlstate(f))

    def test_registration_only_never_claims_a_live_lease_or_captures_input(self):
        f=self.fresh(1);f.boot_helper=bootstrap_cases.BootstrapTests();self.addCleanup(f.boot_helper.doCleanups)
        lease=self.lease_row(f);versions=self.query(f,'SELECT * FROM pm_versions')
        g=self.second(f,registration_only=True)
        self.assertEqual(lease,self.lease_row(f));self.assertEqual(versions,self.query(f,'SELECT * FROM pm_versions'))
        self.assertEqual(self.query(g,'SELECT * FROM pm_request_bindings WHERE task_run_id=?',(g.identity['task_run_id'],)),[])
        h=capture_cases.CaptureTests();self.addCleanup(h.doCleanups);h.observe(g)
        request=h.capture_request(g,task_fence=f.fence);before=self.sqlstate(f)
        out=g.core.execute('request_capture',request);self.assertFalse(out['ok'],out)
        self.assertEqual(out['error']['code'],'FENCE_EXPIRED');self.assertEqual(before,self.sqlstate(f))

    def test_wrong_generation_fence_scope_or_owner_cannot_retire_a_pass(self):
        f,g=self.setup_pass();before=self.sqlstate(f)
        for changes in ({'task_fence':1},{'expected_pass_fence':99},{'task_id':'TASK-WRONG'},
            {'context_generation':999},{'host_session_key':'portable:another-chat'}):
            with self.subTest(changes=changes):
                out=g.core.execute('consolidation_retire',self.retire_request(f,g,**changes))
                self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_retirement_replay_preserves_receipt_and_never_touches_batches(self):
        f,g=self.setup_pass();request=self.retire_request(f,g)
        first=g.core.execute('consolidation_retire',request);self.assertTrue(first['ok'],first);before=self.sqlstate(f)
        again=g.core.execute('consolidation_retire',{**request,'request_id':str(uuid.uuid4())})
        self.assertTrue(again['ok'],again);self.assertEqual(first['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))
        changed=g.core.execute('consolidation_retire',{**request,'expected_pass_fence':99})
        self.assertFalse(changed['ok'],changed);self.assertEqual(changed['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))

    def test_rollback_and_expiry_before_acceptance_leave_the_open_slot_intact(self):
        for where in ('pm65_retirement_written','expire','deadline'):
            with self.subTest(where=where):
                f,g=self.setup_pass();before=self.sqlstate(f)
                def fail(name,core,details):
                    if name==where:raise ValueError('fixture retirement rollback')
                    if name=='pm65_retirement_before_write' and where=='expire':
                        now=self.lease_row(g)['expires_at_ms'];core.clock=lambda:now
                    if name=='pm65_retirement_written' and where=='deadline':core.deadline=time.monotonic()-1
                g.core.fault_hook=fail
                try:out=g.core.execute('consolidation_retire',self.retire_request(f,g))
                finally:g.core.fault_hook=None
                if where=='expire':
                    # 8.3.0: the clock alone takes no turn away: nobody claimed the task since, so its holder goes on.
                    self.assertTrue(out['ok'],out);continue
                self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_missing_retirement_receipt_refuses_a_false_historical_certificate(self):
        f,g=self.setup_pass();out=g.core.execute('consolidation_retire',self.retire_request(f,g))
        self.assertTrue(out['ok'],out)
        self.corrupt(f.core.cdb,'DELETE FROM pm_continuity_receipts WHERE receipt_id=?',(out['receipt_id'],))
        before=self.sqlstate(f);status=f.core.execute('consolidation_status',self.status_request(f))
        self.assertFalse(status['ok'],status);self.assertEqual(status['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')
        self.assertEqual(before,self.sqlstate(f))

    def test_multiple_retired_passes_are_owner_scoped_and_paginated_after_restart(self):
        f=self.fresh(1);ids=[]
        for _ in range(4):
            self.prepare(f);self.begin(f);ids.append(f.pass_id);old_fence=f.fence;self.expire(f)
            claimed=f.core.execute('task_lease',self.lease_request(f,'claim'));self.assertTrue(claimed['ok'],claimed)
            f.fence=claimed['data']['fence']
            retired=f.core.execute('consolidation_retire',self.retire_request(f,f,expected_pass_fence=old_fence))
            self.assertTrue(retired['ok'],retired)
        # The supplied clock is in the future; the same supported Core in a new
        # instance receives that explicit fixture clock, not a native attestation.
        child=type(f.core)(f.core.L,f.core.db,f.core.explicit_direct,clock=f.core.clock)
        before=self.sqlstate(f);one=child.execute('consolidation_status',self.status_request(f))
        self.assertTrue(one['ok'],one);self.assertEqual(len(one['data']['retired_passes']),3)
        two=child.execute('consolidation_status',self.status_request(f,retired_cursor=one['data']['next_retired_cursor']))
        self.assertTrue(two['ok'],two);self.assertEqual(len(two['data']['retired_passes']),1)
        self.assertIsNone(two['data']['next_retired_cursor'])
        self.assertEqual({x['pass_id'] for out in (one,two) for x in out['data']['retired_passes']},set(ids))
        self.assertEqual(before,self.sqlstate(f))

    def test_planned_source_UUID_is_unspendable_by_lease_or_retirement_even_before_action_reservation(self):
        f,g=self.setup_pass();operation=f.planned['batch']['operation_id'];before=self.sqlstate(f)
        for name,request in [('task_lease',self.lease_request(g,'renew',operation_id=operation)),
            ('consolidation_retire',self.retire_request(f,g,operation_id=operation)),
            ('consolidation_repair',self.base(f,batch_id=f.planned['batch']['batch_id'],operation_id=operation))]:
            with self.subTest(operation=name):
                out=g.core.execute(name,request);self.assertFalse(out['ok'],out)
                self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))

    def test_registration_is_explicit_feature_gated_and_preserves_planned_UUIDs(self):
        f=self.fresh(1);self.begin(f);planned=self.plan(f)
        h=bootstrap_cases.BootstrapTests();self.addCleanup(h.doCleanups)
        g=copy.copy(f);g.identity2={**f.identity2,'host_session_key':'portable:registration-C'}
        request=h.open_request(g,identity_binding={'mode':'portable_explicit','host':'portable','source_ref':'caller:registration-C'})
        before=self.sqlstate(f);default=f.core.execute('task_open',request)
        self.assertFalse(default['ok'],default);self.assertEqual(default['error']['code'],'TASK_OWNED');self.assertEqual(before,self.sqlstate(f))
        used=f.core.execute('task_open',{**request,'lease_registration_only':True,'operation_id':planned['batch']['operation_id']})
        self.assertFalse(used['ok'],used);self.assertEqual(used['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))
        config=f.memory/'config.yaml';config.write_text(config.read_text().replace('v65_consolidation_enabled: true','v65_consolidation_enabled: false'))
        disabled=f.core.execute('task_open',{**request,'lease_registration_only':True})
        self.assertFalse(disabled['ok'],disabled);self.assertEqual(disabled['error']['code'],'CONSOLIDATION_DISABLED');self.assertEqual(before,self.sqlstate(f))

    def test_postcommit_observer_failure_returns_the_retirement_receipt_without_repeating_it(self):
        f,g=self.setup_pass();request=self.retire_request(f,g)
        def fail(name,core,details):
            if name=='pm65_retirement_committed':raise OSError('fixture lost acknowledgement')
        g.core.fault_hook=fail
        try:out=g.core.execute('consolidation_retire',request)
        finally:g.core.fault_hook=None
        self.assertFalse(out['ok'],out);self.assertTrue(out['continuity_committed'],out);self.assertFalse(out['durable_committed'])
        before=self.sqlstate(f);replay=g.core.execute('consolidation_retire',request)
        self.assertTrue(replay['ok'],replay);self.assertEqual(out['receipt_id'],replay['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_foreign_retired_cursor_never_bypasses_owner_checks(self):
        f,g=self.setup_pass();out=g.core.execute('consolidation_retire',self.retire_request(f,g));self.assertTrue(out['ok'],out)
        mark=self.status(f)['data']['retired_passes'][0]['retirement']
        before=self.sqlstate(f);out=g.core.execute('consolidation_status',self.status_request(g,retired_cursor={'pass_id':f.pass_id,'retired_ms':mark['retired_ms']}))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'OWNER_MISMATCH');self.assertEqual(before,self.sqlstate(f))

    def test_missing_cursor_store_is_not_reported_as_an_empty_success(self):
        f=self.boot();before=self.sqlstate(f)
        out=f.core.execute('consolidation_status',self.status_request(f,retired_cursor={'pass_id':'CPASS-'+str(uuid.uuid4()),'retired_ms':0}))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'REQUEST_RECOVERY_INCOMPLETE');self.assertEqual(before,self.sqlstate(f))


if __name__=='__main__':unittest.main()
