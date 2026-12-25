# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Receipt work/readback in disposable stores; corruption controls are explicit."""
import copy
import contextlib
import json
import sqlite3
import unittest
import uuid
from test_v620_m1 import M1Fixture
import test_v650_consolidation_batches as batches


class ConsolidationFollowUpTests(M1Fixture):
    for _name,_fn in vars(batches.ConsolidationBatchTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def promoted(self,count=5,provider=False,*,max_items_per_pass=None):
        f=self.fresh(count,provider=provider,max_items_per_pass=max_items_per_pass);self.begin(f);f.planned=self.plan(f)
        f.promotion_request=self.promotion(f,f.planned)
        f.promoted=f.core.execute('promote_task_checkpoint',f.promotion_request)
        self.assertTrue(f.promoted['ok'],f.promoted);return f

    def follow_request(self,f,**changes):
        request={k:v for k,v in self.base(f).items() if k not in {'active_request_ref','task_fence'}}
        request.update(batch_id=f.planned['batch']['batch_id'],max_jobs=5,budget={'max_bytes':65536})
        request.update(changes)
        return request

    def follow(self,f,**changes):
        out=f.core.execute('consolidation_follow_up',self.follow_request(f,**changes))
        self.assertTrue(out['ok'],out);return out

    def source_state(self,f):
        return {table:self.query(f,'SELECT * FROM '+table) for table in ('pm_versions','pm_commits','checkpoint_promotions','pm_request_actions')}

    def corrupt(self,path,sql,args=()):
        # Negative controls only, on this test's disposable database.
        with contextlib.closing(sqlite3.connect(path)) as conn:
            conn.create_function('pm_writer_api_version',0,lambda:2)
            conn.create_function('pm_write_authorized',0,lambda:1)
            conn.create_function('pm_maintenance_authorized',0,lambda:1)
            conn.execute(sql,args);conn.commit()

    def test_jobs_and_fresh_versions_finish_origins_and_allow_done_pass(self):
        f=self.promoted();before=self.source_state(f);out=self.follow(f)
        self.assertTrue(out['data']['follow_up_complete'],out)
        self.assertTrue(out['data']['read_back_verified'],out)
        self.assertEqual(out['data']['records_read'],5)
        self.assertFalse(out['data']['current_request_completion_verified'])
        self.assertEqual(before,self.source_state(f))
        rows=self.query(f,"SELECT * FROM pm65_consolidation_items WHERE disposition='read_back'",plane='continuity')
        self.assertEqual(len(rows),5)
        self.prepare(f)
        end=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='done',reason='All five original records verified.'))
        self.assertTrue(end['ok'],end)

    def test_one_job_limit_keeps_origins_pending_until_a_later_bounded_call(self):
        f=self.promoted();out=self.follow(f,max_jobs=1)
        self.assertFalse(out['data']['read_back_verified'],out)
        self.assertLessEqual(len(out['data']['receipt_worker']['data']['processed']),1)
        self.assertTrue(all(r['disposition']=='promoted' for r in self.query(f,
            "SELECT disposition FROM pm65_consolidation_items WHERE category='candidate'",plane='continuity')))
        out=self.follow(f);self.assertTrue(out['data']['read_back_verified'],out)

    def test_retry_is_historical_and_does_not_run_jobs_again(self):
        f=self.promoted();request=self.follow_request(f)
        first=f.core.execute('consolidation_follow_up',request);self.assertTrue(first['ok'],first)
        before=self.sqlstate(f)
        again=self.invoke_child(f,'consolidation_follow_up',{**request,'request_id':str(uuid.uuid4())})
        self.assertTrue(again['ok'],again);self.assertEqual(first['receipt_id'],again['receipt_id'])
        self.assertFalse(again['data']['fresh_observation'])
        self.assertTrue(again['data']['read_back_is_historical'])
        self.assertEqual(before,self.sqlstate(f))

    def test_repair_and_queue_preserve_authenticated_historical_readback(self):
        f=self.promoted();follow=self.follow(f);self.assertTrue(follow['data']['read_back_verified'],follow)
        out=self.repair(f,f.planned);self.assertTrue(out['data']['read_back_verified'],out)
        request=self.base(f);request.pop('operation_id');request.pop('task_fence')
        before=self.sqlstate(f);out=self.invoke_child(f,'consolidation_queue',request)
        self.assertTrue(out['ok'],out);self.assertEqual(before,self.sqlstate(f))
        self.assertTrue(all(x['disposition']=='read_back' and x['read_back_is_historical'] for x in out['data']['items']))

    def test_crash_after_worker_before_ledger_resumes_without_source_replay(self):
        f=self.promoted();before=self.source_state(f);request=self.follow_request(f)
        def crash(name,core,details):
            if name=='pm65_follow_up_readback_observed':raise SystemExit('fixture exit before ledger')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):f.core.execute('consolidation_follow_up',request)
        finally:f.core.fault_hook=None
        self.assertEqual(before,self.source_state(f))
        out=f.core.execute('consolidation_follow_up',request);self.assertTrue(out['ok'],out)
        self.assertTrue(out['data']['read_back_verified'],out);self.assertEqual(before,self.source_state(f))

    def test_missing_version_refuses_before_jobs_or_ledger_changes(self):
        f=self.promoted()
        # Deliberate fixture corruption, never an authority path.
        self.corrupt(f.db,"DELETE FROM pm_versions WHERE record_id='MEM-0'")
        before=self.sqlstate(f);out=f.core.execute('consolidation_follow_up',self.follow_request(f))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_READBACK_FAILED')
        self.assertEqual(before,self.sqlstate(f))

    def test_foreign_owner_and_oversized_worker_refuse_without_changes(self):
        f=self.promoted();before=self.sqlstate(f)
        for change in ({'host_session_key':'codex:other'},{'max_jobs':11},{'operation_id':'bad'}):
            out=f.core.execute('consolidation_follow_up',self.follow_request(f,**change))
            self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_enabled_embeddings_are_bounded_and_verified_against_real_fixture_vectors(self):
        f=self.promoted(12,provider=True,max_items_per_pass=12);calls=[]
        f.core.provider=lambda texts,identity,timeout:(calls.append(len(texts)) or [[1.0,0.0,0.5] for _ in texts])
        out=self.follow(f,max_jobs=3)
        self.assertFalse(out['data']['read_back_verified'],out)
        self.assertLessEqual(sum(calls),3)
        for _ in range(5):
            out=self.follow(f,max_jobs=3)
            if out['data']['read_back_verified']:break
        self.assertTrue(out['data']['read_back_verified'],out)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm_vectors')),12)

    def test_corrupt_job_payload_refuses_before_worker_execution(self):
        f=self.promoted()
        self.corrupt(f.db,"UPDATE pm_jobs SET payload_json='{}' WHERE receipt_id=? AND kind='embedding'",(f.promoted['receipt_id'],))
        before=self.sqlstate(f);out=f.core.execute('consolidation_follow_up',self.follow_request(f))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_READBACK_FAILED')
        self.assertEqual(before,self.sqlstate(f))

    def test_forged_readback_marker_cannot_pass_queue_or_done(self):
        f=self.promoted();out=self.follow(f);self.assertTrue(out['data']['read_back_verified'],out)
        self.corrupt(f.core.cdb,'DELETE FROM pm_continuity_receipts WHERE receipt_id=?',(out['receipt_id'],))
        request=self.base(f);request.pop('operation_id');request.pop('task_fence')
        before=self.sqlstate(f);queued=f.core.execute('consolidation_queue',request)
        self.assertFalse(queued['ok'],queued);self.assertEqual(before,self.sqlstate(f))
        self.prepare(f);before=self.sqlstate(f)
        end=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='done',reason='Corruption control.'))
        self.assertFalse(end['ok'],end);self.assertEqual(before,self.sqlstate(f))

    def test_small_response_budget_rolls_back_markers_but_reports_committed_job_work(self):
        f=self.promoted();before=self.source_state(f)
        out=f.core.execute('consolidation_follow_up',self.follow_request(f,budget={'max_bytes':2048}))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONTEXT_INCOMPLETE')
        self.assertTrue(out['durable_committed'],out);self.assertEqual(before,self.source_state(f))
        self.assertEqual(self.query(f,'SELECT read_back_ms FROM pm65_consolidation_batches',plane='continuity')[0]['read_back_ms'],None)
        out=self.follow(f);self.assertTrue(out['data']['read_back_verified'],out)

    def test_historical_version_is_read_from_its_receipt_after_a_later_source_update(self):
        f=self.promoted(1);self.prepare(f)
        f.source_plan=f.h.plan_req(f,typ='source_operation');f.source_plan['task_fence']=f.fence
        reserved=f.core.execute('request_plan_action',f.source_plan);self.assertTrue(reserved['ok'],reserved);self.prepare(f)
        request=f.h.source_request(f,task_fence=f.fence,context_id=f.source_context,
            mutations=[{'action':'update','kind':'task','id':'MEM-0','expected_version':1,
                'content':{'summary':'Weekly batch 21–27 September 2026'}}],
            output_records={'batch-manifest':[{'kind':'task','id':'MEM-0'}]})
        changed=f.core.execute('commit_memory',request);self.assertTrue(changed['ok'],changed)
        before=self.source_state(f);out=self.follow(f)
        self.assertTrue(out['data']['read_back_verified'],out);self.assertEqual(out['data']['historical_versions'],1)
        self.assertEqual(before,self.source_state(f))

    def test_missing_vector_cannot_be_claimed_by_a_succeeded_job_state(self):
        f=self.promoted(1,provider=True);out=self.follow(f)
        self.assertTrue(out['data']['read_back_verified'],out)
        self.corrupt(f.db,"DELETE FROM pm_vectors WHERE record_id='MEM-0'")
        out=self.follow(f)
        self.assertFalse(out['data']['follow_up_complete'],out)
        self.assertTrue(out['data']['read_back_verified']) # Earlier observation remains historical.
        self.assertEqual(out['data']['pending_jobs'],1)

    def test_uncommitted_batch_requires_receipt_repair_without_worker_attempt(self):
        f=self.fresh();self.begin(f);f.planned=self.plan(f);before=self.sqlstate(f)
        out=f.core.execute('consolidation_follow_up',self.follow_request(f))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_REPAIR_REQUIRED')
        self.assertEqual(before,self.sqlstate(f))

    def test_ledger_and_readback_receipt_rollback_together(self):
        f=self.promoted();before=self.source_state(f);request=self.follow_request(f)
        def fail(name,core,details):
            if name=='pm65_consolidation_control_written' and details.get('mode')=='consolidation_follow_up':
                raise ValueError('fixture rollback before continuity commit')
        f.core.fault_hook=fail
        try:out=f.core.execute('consolidation_follow_up',request)
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok'],out);self.assertTrue(out['durable_committed'],out)
        self.assertEqual(before,self.source_state(f))
        self.assertEqual(self.query(f,"SELECT * FROM pm_continuity_receipts WHERE operation_type='consolidation_follow_up'",plane='continuity'),[])
        self.assertEqual(self.query(f,'SELECT read_back_ms FROM pm65_consolidation_batches',plane='continuity')[0]['read_back_ms'],None)
        out=f.core.execute('consolidation_follow_up',request)
        self.assertTrue(out['ok'],out);self.assertTrue(out['data']['read_back_verified'],out)

    def test_source_operation_id_cannot_be_reused_for_follow_up_bookkeeping(self):
        f=self.promoted();before=self.sqlstate(f)
        out=f.core.execute('consolidation_follow_up',self.follow_request(f,operation_id=f.planned['batch']['operation_id']))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE')
        self.assertEqual(before,self.sqlstate(f))


if __name__=='__main__':unittest.main()
