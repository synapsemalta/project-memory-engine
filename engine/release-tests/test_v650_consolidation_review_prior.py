# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Explicit prior-coverage decisions on disposable stores; no native claims."""
import copy
import json
import subprocess
import sys
import time
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v650_consolidation_prior as prior_cases
import test_v620_m2_capture as captures
import test_v650_consolidation_lineage as lineage_cases


class PriorReviewTests(M1Fixture):
    for _name,_fn in vars(prior_cases.PriorPromotionTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def reviewed_source(self,drain=True,count=2):
        f=self.ordinary(count)
        if drain:
            req={k:v for k,v in self.base(f).items() if k not in {'active_request_ref','task_fence'}}
            out=f.core.execute('jobs_run',{**req,'receipt_id':f.promoted['receipt_id'],'max_jobs':10,'once':True})
            self.assertTrue(out['ok'],out)
        f.prior=self.prior(f)['data'];self.prepare(f);return f

    def review_request(self,f,coverage='covered',items=None,**changes):
        records=[{k:r[k] for k in ('kind','id','version','payload_sha256')} for r in f.prior['records']]
        choices=[{'origin_key':x['origin_key'],'expected_revision':x['decision_revision'],'coverage':coverage,
            'record_refs':copy.deepcopy(records) if coverage=='covered' else [],
            'reason':'The fixture AI explicitly reviews this origin against the saved source.'} for x in (f.items if items is None else items)]
        return self.base(f,checkpoint_id=f.saved['data']['checkpoint_id'],payload_sha256=f.saved['data']['payload_sha256'],
            source_receipt_id=f.prior['source_receipt_id'],source_operation_id=f.prior['source_operation_id'],items=choices,
            budget={'max_bytes':65536},**changes)

    def review(self,f,**kw):
        out=f.core.execute('consolidation_review_prior',self.review_request(f,**kw))
        self.assertTrue(out['ok'],out);return out

    def queue(self,f):
        request=self.base(f);request.pop('operation_id');request.pop('task_fence')
        out=f.core.execute('consolidation_queue',request);self.assertTrue(out['ok'],out)
        return out['data']['items']

    def test_covered_origins_adopt_exact_versions_without_source_or_request_change(self):
        f=self.reviewed_source();before=self.sqlstate(f)['durable'];ref=f.h.current(f)['ref']
        out=self.review(f);self.assertEqual(out['data']['covered_origins'],2)
        self.assertFalse(out['durable_committed']);self.assertTrue(out['continuity_committed'])
        self.assertFalse(out['data']['source_effect_repeated']);self.assertFalse(out['data']['request_version_changed'])
        self.assertEqual(ref,f.h.current(f)['ref']);self.assertEqual(before,self.sqlstate(f)['durable'])
        items=self.queue(f);self.assertTrue(all(x['consolidation_state']=='read_back' for x in items))
        self.assertTrue(all(x['record_refs']==f.prior['records'] and x['read_back_is_historical'] for x in items))

    def test_uncovered_remaining_origin_can_use_fresh_anchor_and_one_new_batch(self):
        f=self.reviewed_source();request=self.review_request(f)
        request['items'][1].update(coverage='not_covered',record_refs=[])
        out=f.core.execute('consolidation_review_prior',request);self.assertTrue(out['ok'],out)
        items=self.queue(f);remaining=[x for x in items if x['consolidation_state']=='undecided']
        self.assertEqual(len(remaining),1);f.items=remaining;self.begin(f);anchor=self.anchor(f,remaining)
        planned=self.plan(f,remaining,anchor,prefix='REMAINING')
        promoted=f.core.execute('promote_task_checkpoint',self.promotion(f,planned));self.assertTrue(promoted['ok'],promoted)
        rows=self.query(f,"SELECT operation_id FROM pm_commits WHERE operation_type='promote_task_checkpoint'")
        self.assertEqual(len(rows),2);self.assertIn({'operation_id':f.prior['source_operation_id']},rows)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_versions WHERE record_id='WEEK-SOURCE'")),1)

    def test_unresolved_coverage_stays_pending_and_cannot_be_planned_or_closed_done(self):
        f=self.reviewed_source();self.review(f,coverage='unresolved')
        f.items=self.queue(f);self.begin(f);anchor=self.anchor(f,f.items)
        item=f.items[0];target={'kind':'task','id':'HELD'}
        request=self.base(f,pass_id=f.pass_id,anchor_id=anchor['data']['checkpoint_id'],payload_sha256=anchor['data']['payload_sha256'],
            items=[{'action':'create',**target,'expected_version':0,'content':{'summary':'Weekly batch 21–27 September 2026'}}],
            output_records={'batch-manifest':[target]},origin_records={item['origin_key']:[target]})
        before=self.sqlstate(f);out=f.core.execute('consolidation_plan',request)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'PRIOR_PROMOTION_REVIEW_REQUIRED')
        out=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='done',reason='Not actually resolved.'))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_FOLLOW_UP_PENDING')
        self.assertEqual(before,self.sqlstate(f))

    def test_open_pass_can_finish_after_all_covered_items_have_receipt_readback(self):
        f=self.reviewed_source();self.begin(f);self.review(f)
        out=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='done',reason='Earlier receipt covers both reviewed items.'))
        self.assertTrue(out['ok'],out);self.assertFalse(out['data']['task_lease_released'])

    def test_pending_jobs_refuse_covered_adoption_without_partial_registration(self):
        f=self.reviewed_source(drain=False);before=self.sqlstate(f)
        out=f.core.execute('consolidation_review_prior',self.review_request(f))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_FOLLOW_UP_PENDING')
        self.assertEqual(before,self.sqlstate(f))

    def test_bad_second_record_rolls_back_first_decision_and_receipt(self):
        f=self.reviewed_source();request=self.review_request(f);request['items'][1]['record_refs'][0]['payload_sha256']='a'*64
        before=self.sqlstate(f);out=f.core.execute('consolidation_review_prior',request)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_READBACK_FAILED')
        self.assertEqual(before,self.sqlstate(f))

    def test_replay_survives_new_process_and_changed_content_same_UUID_refuses(self):
        f=self.reviewed_source();request=self.review_request(f);first=f.core.execute('consolidation_review_prior',request)
        self.assertTrue(first['ok'],first);before=self.sqlstate(f)
        again=self.invoke_child(f,'consolidation_review_prior',{**request,'request_id':str(uuid.uuid4())})
        self.assertTrue(again['ok'],again);self.assertEqual(first['receipt_id'],again['receipt_id'])
        self.assertTrue(again['data']['historical_receipt_replay']);self.assertFalse(again['data']['fresh_observation'])
        changed=copy.deepcopy(request);changed['items'][0]['reason']='Changed review content.'
        out=f.core.execute('consolidation_review_prior',changed)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))

    def test_source_UUID_cannot_be_consumed_as_the_review_control_UUID(self):
        f=self.reviewed_source();before=self.sqlstate(f)
        out=f.core.execute('consolidation_review_prior',self.review_request(f,operation_id=f.prior['source_operation_id']))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))

    def test_wrong_owner_generation_ref_fence_or_source_receipt_refuses(self):
        f=self.reviewed_source();request=self.review_request(f)
        for extra in ({'host_session_key':'codex:foreign'},{'context_generation':1},{'task_fence':f.fence+1},
            {'source_receipt_id':'RCPT-'+str(uuid.uuid4())},{'source_operation_id':str(uuid.uuid4())},
            {'active_request_ref':dict(request['active_request_ref'],record_version=request['active_request_ref']['record_version']+1)}):
            before=self.sqlstate(f);out=f.core.execute('consolidation_review_prior',{**request,**extra})
            self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_missing_working_receipt_refuses_queue_and_done_pass(self):
        f=self.reviewed_source();self.begin(f);out=self.review(f)
        self.corrupt(f.memory/'runtime/continuity.sqlite','DELETE FROM pm_continuity_receipts WHERE receipt_id=?',(out['receipt_id'],))
        request=self.base(f);request.pop('operation_id');request.pop('task_fence');before=self.sqlstate(f)
        out=f.core.execute('consolidation_queue',request);self.assertFalse(out['ok'],out)
        out=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='done',reason='Missing review proof.'))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'REQUEST_RECOVERY_INCOMPLETE');self.assertEqual(before,self.sqlstate(f))

    def test_precommit_failure_rolls_back_and_lost_acknowledgement_keeps_receipt(self):
        f=self.reviewed_source();request=self.review_request(f);before=self.sqlstate(f)
        def fail(name,core,details):
            if name=='pm65_consolidation_control_written':raise OSError('fixture before commit')
        f.core.fault_hook=fail
        try:out=f.core.execute('consolidation_review_prior',request)
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))
        def lost(name,core,details):
            if name=='pm65_prior_review_committed':raise OSError('fixture lost acknowledgement')
        f.core.fault_hook=lost
        try:out=f.core.execute('consolidation_review_prior',request)
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok'],out);self.assertTrue(out['continuity_committed'],out)
        before=self.sqlstate(f);again=f.core.execute('consolidation_review_prior',request)
        self.assertTrue(again['ok'],again);self.assertEqual(out['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_new_input_before_acceptance_prevents_any_review(self):
        f=self.reviewed_source()
        def arrive(name,core,details):
            if name=='pm65_prior_review_observed':
                other=copy.copy(f);other.core=type(f.core)(f.core.L,f.core.db,f.core.explicit_direct,clock=f.core.clock)
                captures.CaptureTests().observe(other)
        f.core.fault_hook=arrive
        try:out=f.core.execute('consolidation_review_prior',self.review_request(f))
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING')
        self.assertEqual(self.query(f,"SELECT * FROM pm_continuity_receipts WHERE operation_type='consolidation_review_prior'",plane='continuity'),[])

    def test_old_generation_adoption_preserves_checkpoint_and_earlier_anchor_links(self):
        f=self.reviewed_source();old=self.query(f,'SELECT payload_json,payload_sha256 FROM checkpoints',plane='continuity')
        lineage_cases.ConsolidationLineageTests.reset(self,f);anchor=self.anchor(f,f.items)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_consolidation_lineage',plane='continuity')),2)
        out=self.review(f);self.assertEqual(out['data']['covered_origins'],2)
        self.assertEqual(self.query(f,'SELECT * FROM pm65_consolidation_lineage',plane='continuity'),[])
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_consolidation_anchor_items WHERE anchor_id=?',
            (anchor['data']['checkpoint_id'],),plane='continuity')),2)
        self.assertEqual(self.query(f,'SELECT payload_json,payload_sha256 FROM checkpoints WHERE checkpoint_id=?',
            (f.saved['data']['checkpoint_id'],),plane='continuity'),old)
        origins=[x for x in self.queue(f) if x['checkpoint_id']==f.saved['data']['checkpoint_id']]
        self.assertTrue(all(x['origin_generation']==0 and x['consolidation_state']=='read_back' for x in origins))

    def test_compaction_makes_uncovered_review_provisional_until_fresh_review(self):
        f=self.reviewed_source();self.review(f,coverage='not_covered');f.items=self.queue(f)
        lineage_cases.ConsolidationLineageTests.reset(self,f);self.begin(f);anchor=self.anchor(f,f.items)
        target={'kind':'task','id':'AFTER-COMPACTION'}
        request=self.base(f,pass_id=f.pass_id,anchor_id=anchor['data']['checkpoint_id'],payload_sha256=anchor['data']['payload_sha256'],
            items=[{'action':'create',**target,'expected_version':0,'content':{'summary':'Weekly batch 21–27 September 2026'}}],
            output_records={'batch-manifest':[target]},origin_records={f.items[0]['origin_key']:[target]})
        before=self.sqlstate(f);out=f.core.execute('consolidation_plan',request)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'PRIOR_PROMOTION_REVIEW_REQUIRED');self.assertEqual(before,self.sqlstate(f))
        old_pass=f.pass_id;self.review(f,coverage='not_covered')
        out=f.core.execute('consolidation_end',self.base(f,pass_id=old_pass,disposition='deferred',reason='Fresh review changed the frozen origin revision.'))
        self.assertTrue(out['ok'],out)
        f.items=[x for x in self.queue(f) if x['checkpoint_id']==f.saved['data']['checkpoint_id']]
        self.begin(f);new_anchor=self.anchor(f,f.items);planned=self.plan(f,anchor=new_anchor,prefix='FRESH-REVIEW')
        out=f.core.execute('promote_task_checkpoint',self.promotion(f,planned));self.assertTrue(out['ok'],out)

    def test_deadline_or_lease_expiry_before_acceptance_rolls_back(self):
        for mode in ('deadline','lease'):
            with self.subTest(mode=mode):
                f=self.reviewed_source();before=self.sqlstate(f);clock=f.core.clock
                expiry=self.query(f,"SELECT expires_at_ms FROM pm_leases WHERE task_id='TASK-A'")[0]['expires_at_ms']
                def expire(name,core,details):
                    if name=='pm65_consolidation_control_written':
                        if mode=='deadline':core.deadline=0
                        else:core.clock=lambda:expiry+1
                f.core.fault_hook=expire
                try:out=f.core.execute('consolidation_review_prior',self.review_request(f))
                finally:f.core.fault_hook=None;f.core.clock=clock
                self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_lost_followup_effect_before_acceptance_refuses_covered_adoption(self):
        f=self.reviewed_source()
        def change(name,core,details):
            if name=='pm65_prior_review_before_write':
                p=f.memory/'config.yaml';p.write_text(p.read_text()+'\nembeddings:\n  mode: auto\n')
        f.core.fault_hook=change
        try:out=f.core.execute('consolidation_review_prior',self.review_request(f))
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok'],out)
        self.assertEqual(self.query(f,"SELECT * FROM pm_continuity_receipts WHERE operation_type='consolidation_review_prior'",plane='continuity'),[])

    def test_two_processes_reviewing_one_revision_have_one_winner(self):
        f=self.reviewed_source();go=f.root/'review-go';children=[]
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
print(json.dumps(V.Core(L,sys.argv[2],direct_io=True).execute('consolidation_review_prior',request)))
'''
        try:
            for index in range(2):
                ready=f.root/('review-ready-'+str(index));request=self.review_request(f,coverage='not_covered',deadline_ms=10000)
                child=subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),str(go),str(ready),json.dumps(request)],
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True);children.append((child,ready))
            until=time.monotonic()+10
            while not all(path.exists() for _,path in children):
                self.assertLess(time.monotonic(),until);time.sleep(.01)
            go.write_text('go');results=[]
            for child,_ in children:
                stdout,stderr=child.communicate(timeout=15);self.assertEqual(child.returncode,0,stderr);results.append(json.loads(stdout))
            self.assertEqual(sum(x['ok'] for x in results),1,results)
            self.assertEqual(next(x for x in results if not x['ok'])['error']['code'],'STALE_DISPOSITION')
            self.assertEqual(len(self.query(f,"SELECT * FROM pm_continuity_receipts WHERE operation_type='consolidation_review_prior'",plane='continuity')),1)
        finally:
            for child,_ in children:
                if child.poll() is None:child.kill();child.communicate()

    def test_legacy_receipt_adoption_keeps_weaker_historical_item_proof_explicit(self):
        f=self.reviewed_source();row=self.query(f,'SELECT * FROM pm_commits WHERE receipt_id=?',(f.promoted['receipt_id'],))[0]
        vm=json.loads(row['validation_manifest_json']);result=json.loads(row['result_json'])
        for value in (vm,result):value['promotion'].pop('item_keys_sha256')
        self.corrupt(f.db,'UPDATE pm_commits SET validation_manifest_json=?,result_json=? WHERE receipt_id=?',
            (json.dumps(vm),json.dumps(result),row['receipt_id']))
        f.prior=self.prior(f)['data'];self.assertFalse(f.prior['item_keys_receipted']);before=self.sqlstate(f)['durable']
        self.review(f);self.assertEqual(before,self.sqlstate(f)['durable'])
        self.assertTrue(all(not x['prior_promotion_review']['item_keys_receipted'] for x in self.queue(f)))

    def test_small_receipt_budget_cannot_leave_partially_adopted_origins(self):
        f=self.reviewed_source(count=10);request=self.review_request(f);request['budget']={'max_bytes':2048};before=self.sqlstate(f)
        out=f.core.execute('consolidation_review_prior',request)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONTEXT_INCOMPLETE');self.assertEqual(before,self.sqlstate(f))

    def test_planned_source_UUID_cannot_be_spent_before_action_reservation(self):
        f=self.reviewed_source();self.review(f,coverage='not_covered');f.items=self.queue(f)
        self.begin(f);anchor=self.anchor(f,f.items);planned=self.plan(f,anchor=anchor)
        before=self.sqlstate(f)
        out=f.core.execute('consolidation_review_prior',self.review_request(f,operation_id=planned['batch']['operation_id']))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))

    def test_new_captured_input_invalidates_old_not_covered_review(self):
        f=self.reviewed_source();self.review(f,coverage='not_covered')
        h=captures.CaptureTests();h.observe(f);request=h.capture_request(f,mode='no_request_change',rid=f.active_request_id)
        request['task_fence']=f.fence
        captured=f.core.execute('request_capture',request);self.assertTrue(captured['ok'],captured);self.prepare(f)
        f.items=self.queue(f);self.assertTrue(all(not x['prior_review_current'] for x in f.items))
        self.begin(f);anchor=self.anchor(f,f.items);target={'kind':'task','id':'AFTER-INPUT'}
        request=self.base(f,pass_id=f.pass_id,anchor_id=anchor['data']['checkpoint_id'],payload_sha256=anchor['data']['payload_sha256'],
            items=[{'action':'create',**target,'expected_version':0,'content':{'summary':'Weekly batch 21–27 September 2026'}}],
            output_records={'batch-manifest':[target]},origin_records={f.items[0]['origin_key']:[target]})
        before=self.sqlstate(f);out=f.core.execute('consolidation_plan',request)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'PRIOR_PROMOTION_REVIEW_REQUIRED');self.assertEqual(before,self.sqlstate(f))


if __name__=='__main__':unittest.main()
