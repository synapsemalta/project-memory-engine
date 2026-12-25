# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Prior receipt attribution on disposable stores, not native qualification."""
import copy
import json
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_consolidation_batches as batches
import test_v650_consolidation_follow_up as follow


class PriorPromotionTests(M1Fixture):
    for _name,_fn in vars(batches.ConsolidationBatchTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn
    corrupt=follow.ConsolidationFollowUpTests.corrupt

    def ordinary(self,count=2):
        f=self.fresh(count)
        request=f.h.source_request(f,task_fence=f.fence,checkpoint_id=f.saved['data']['checkpoint_id'])
        request['items']=request.pop('mutations')
        out=f.core.execute('promote_task_checkpoint',request)
        self.assertTrue(out['ok'],out);f.promoted=out;f.promotion_request=request
        return f

    def prior_request(self,f,**extra):
        request=self.base(f);request.pop('operation_id');request.pop('task_fence')
        request.update(checkpoint_id=f.saved['data']['checkpoint_id'],payload_sha256=f.saved['data']['payload_sha256'],budget={'max_bytes':65536})
        request.update(extra);return request

    def prior(self,f,**extra):
        out=f.core.execute('consolidation_prior',self.prior_request(f,**extra))
        self.assertTrue(out['ok'],out);return out

    def test_ordinary_promotion_returns_exact_receipt_and_versions_without_ledger_adoption(self):
        f=self.ordinary();before=self.sqlstate(f);out=self.prior(f);data=out['data']
        self.assertTrue(data['found']);self.assertTrue(data['operation_status_checked'])
        self.assertEqual(data['source_operation_id'],f.promotion_request['operation_id'])
        self.assertEqual(data['source_receipt_id'],f.promoted['receipt_id'])
        source=json.loads(self.query(f,'SELECT result_json FROM pm_commits WHERE receipt_id=?',(f.promoted['receipt_id'],))[0]['result_json'])
        self.assertEqual(data['records'],source['records'])
        self.assertTrue(data['item_keys_receipted']);self.assertIsNone(data['promoted_origin_keys'])
        self.assertFalse(data['ledger_adopted']);self.assertFalse(data['follow_up_complete'])
        self.assertFalse(data['current_request_completion_verified']);self.assertFalse(data['source_effect_repeated'])
        self.assertEqual(before,self.sqlstate(f))

    def test_no_promotion_returns_found_false_without_registering_anything(self):
        f=self.fresh(1);before=self.sqlstate(f);out=self.prior(f)
        self.assertFalse(out['data']['found']);self.assertNotIn('records',out['data'])
        self.assertEqual(before,self.sqlstate(f))

    def test_existing_receipt_jobs_can_finish_then_lookup_freshly_verifies_them(self):
        f=self.ordinary();req={k:v for k,v in self.base(f).items() if k not in {'active_request_ref','task_fence'}}
        req.update(receipt_id=f.promoted['receipt_id'],max_jobs=10,once=True)
        out=f.core.execute('jobs_run',req);self.assertTrue(out['ok'],out)
        before=self.sqlstate(f);out=self.invoke_child(f,'consolidation_prior',self.prior_request(f))
        self.assertTrue(out['ok'],out);self.assertTrue(out['data']['follow_up_complete'],out)
        self.assertEqual(out['data']['pending_jobs'],0);self.assertEqual(before,self.sqlstate(f))

    def test_known_batch_routes_to_original_repair_and_keeps_origin_mapping(self):
        f=self.fresh(2);self.begin(f);planned=self.plan(f)
        out=f.core.execute('promote_task_checkpoint',self.promotion(f,planned));self.assertTrue(out['ok'],out)
        before=self.sqlstate(f);out=self.prior(f)
        self.assertEqual(out['data']['consolidation_batch_id'],planned['batch']['batch_id'])
        self.assertEqual(out['data']['promoted_origin_keys'],sorted(x['origin_key'] for x in f.items))
        self.assertEqual(out['data']['next_action'],'consolidation_repair');self.assertEqual(before,self.sqlstate(f))

    def test_legacy_receipt_shape_does_not_invent_normalized_item_key_proof(self):
        f=self.ordinary();row=self.query(f,'SELECT * FROM pm_commits WHERE receipt_id=?',(f.promoted['receipt_id'],))[0]
        vm=json.loads(row['validation_manifest_json']);result=json.loads(row['result_json'])
        for value in (vm,result):value['promotion'].pop('item_keys_sha256')
        self.corrupt(f.db,'UPDATE pm_commits SET validation_manifest_json=?,result_json=? WHERE receipt_id=?',
            (json.dumps(vm),json.dumps(result),row['receipt_id']))
        before=self.sqlstate(f);out=self.prior(f)
        self.assertTrue(out['data']['found']);self.assertFalse(out['data']['item_keys_receipted'])
        self.assertFalse(out['data']['ledger_adopted']);self.assertEqual(before,self.sqlstate(f))

    def test_new_item_key_proof_refuses_tampered_promotion_row(self):
        f=self.ordinary();self.corrupt(f.db,'UPDATE checkpoint_promotions SET item_key=? WHERE checkpoint_id=?',
            ('f'*64,f.saved['data']['checkpoint_id']))
        before=self.sqlstate(f);out=f.core.execute('consolidation_prior',self.prior_request(f))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')
        self.assertNotIn('records',out['data']);self.assertEqual(before,self.sqlstate(f))

    def test_orphan_promotion_hint_cannot_become_committed_proof(self):
        f=self.fresh(1);self.corrupt(f.db,'INSERT INTO checkpoint_promotions(checkpoint_id,item_key,kind,ref_id,promoted_ts) VALUES(?,?,?,?,?)',
            (f.saved['data']['checkpoint_id'],'a'*64,'task','WEEK-SOURCE',f.core._timestamp()))
        before=self.sqlstate(f);out=f.core.execute('consolidation_prior',self.prior_request(f))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_LOOKUP_UNAVAILABLE')
        self.assertNotIn('source_committed',out['data']);self.assertEqual(before,self.sqlstate(f))

    def test_source_record_corruption_cannot_be_reported_as_verified(self):
        f=self.ordinary();self.corrupt(f.db,"UPDATE pm_versions SET payload_json='{}' WHERE record_id='WEEK-SOURCE'")
        before=self.sqlstate(f);out=f.core.execute('consolidation_prior',self.prior_request(f))
        self.assertFalse(out['ok'],out);self.assertNotIn('records',out['data'])
        self.assertEqual(before,self.sqlstate(f))

    def test_foreign_owner_wrong_generation_or_changed_checkpoint_hash_refuse(self):
        f=self.ordinary()
        for extra in ({'host_session_key':'codex:foreign'},{'context_generation':f.identity['context_generation']+1},
                      {'payload_sha256':'f'*64}):
            before=self.sqlstate(f);out=f.core.execute('consolidation_prior',self.prior_request(f,**extra))
            self.assertFalse(out['ok'],out);self.assertNotIn('records',out['data']);self.assertEqual(before,self.sqlstate(f))

    def test_unavailable_operation_status_keeps_outcome_unresolved(self):
        f=self.ordinary();before=self.sqlstate(f)
        with mock.patch('memory_v65_consolidation_follow_up.service',return_value={'ok':False,'error':{'code':'STORAGE_BUSY'}}):
            out=f.core.execute('consolidation_prior',self.prior_request(f))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_LOOKUP_UNAVAILABLE')
        self.assertNotIn('records',out['data']);self.assertEqual(before,self.sqlstate(f))

    def test_unreviewed_nonbatch_promotion_blocks_new_plan_without_guessing_origin_mapping(self):
        f=self.ordinary();self.prepare(f);self.begin(f);anchor=self.anchor(f,f.items)
        mutations=[{'action':'create','kind':'task','id':'DUPLICATE','expected_version':0,
            'content':{'summary':'Weekly batch 21–27 September 2026'}}]
        target={'kind':'task','id':'DUPLICATE'}
        req=self.base(f,pass_id=f.pass_id,anchor_id=anchor['data']['checkpoint_id'],payload_sha256=anchor['data']['payload_sha256'],
            items=mutations,output_records={'batch-manifest':[target]},origin_records={f.items[0]['origin_key']:[target]})
        before=self.sqlstate(f);out=f.core.execute('consolidation_plan',req)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'PRIOR_PROMOTION_REVIEW_REQUIRED')
        self.assertEqual(before,self.sqlstate(f))

    def test_new_input_before_return_suppresses_prior_details(self):
        f=self.ordinary();pending=[]
        def arrival(name,core,details):
            if name=='pm65_prior_promotion_read':
                import test_v620_m2_capture as capture
                pending.append(capture.CaptureTests().observe(f))
        f.core.fault_hook=arrival
        try:out=f.core.execute('consolidation_prior',self.prior_request(f))
        finally:f.core.fault_hook=None
        self.assertTrue(pending);self.assertFalse(out['ok'],out)
        self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING');self.assertNotIn('records',out['data'])

    def test_lookup_joins_combined_recovery_budget_without_registering_origins(self):
        import test_v650_recovery_guard as guards
        h=guards.RecoveryReadGuardTests();self.addCleanup(h.doCleanups);f=h.fresh();h.larger_window_fixture(f)
        with (f.memory/'config.yaml').open('a') as stream:stream.write('  v65_consolidation_enabled: true\n')
        first=f.package_helper.package(f);self.assertTrue(first['ok'],first)
        request=h.base(f,checkpoint_id=f.saved['data']['checkpoint_id'],payload_sha256=f.saved['data']['payload_sha256'],
            active_request_ref=f.saved['data']['active_request_ref'])
        durable=self.sqlstate(f)['durable'];out=f.core.execute('consolidation_prior',request)
        self.assertTrue(out['ok'],out);self.assertEqual(durable,self.sqlstate(f)['durable'])
        self.assertEqual(out['data']['recovery_budget']['recovery_id'],first['data']['recovery_budget']['recovery_id'])
        self.assertEqual(h.ledger(f)['charged_bytes'],sum(len(f.module.canonical(x).encode())+600 for x in (first,out)))

    def test_response_budget_refuses_without_a_partial_manifest(self):
        f=self.fresh(5);self.begin(f);planned=self.plan(f)
        saved=f.core.execute('promote_task_checkpoint',self.promotion(f,planned));self.assertTrue(saved['ok'],saved)
        before=self.sqlstate(f)
        out=f.core.execute('consolidation_prior',self.prior_request(f,budget={'max_bytes':2048}))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONTEXT_INCOMPLETE')
        self.assertNotIn('records',out['data']);self.assertEqual(before,self.sqlstate(f))

    def test_disabled_feature_keeps_retained_promotion_manifest_shape(self):
        f=self.fresh(1);path=f.memory/'config.yaml'
        path.write_text(path.read_text().replace('v65_consolidation_enabled: true','v65_consolidation_enabled: false'))
        self.prepare(f)
        request=f.h.source_request(f,task_fence=f.fence,checkpoint_id=f.saved['data']['checkpoint_id'])
        request['items']=request.pop('mutations')
        out=f.core.execute('promote_task_checkpoint',request);self.assertTrue(out['ok'],out)
        vm=json.loads(self.query(f,'SELECT validation_manifest_json FROM pm_commits WHERE receipt_id=?',(out['receipt_id'],))[0]['validation_manifest_json'])
        self.assertNotIn('item_keys_sha256',vm['promotion'])
        before=self.sqlstate(f);out=f.core.execute('consolidation_prior',self.prior_request(f))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_DISABLED')
        self.assertEqual(before,self.sqlstate(f))


if __name__=='__main__':unittest.main()
