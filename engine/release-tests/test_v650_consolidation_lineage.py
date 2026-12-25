# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""C8 and derived-anchor policy on disposable stores, never native evidence."""
import copy
import json
import unittest
import uuid
from test_v620_m1 import M1Fixture
import test_v650_consolidation_follow_up as follow_cases
import test_v620_m2_full_recovery as recovery_cases


class ConsolidationLineageTests(M1Fixture):
    for _name,_fn in vars(follow_cases.ConsolidationFollowUpTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def reset(self,f):
        request={k:v for k,v in self.base(f).items() if k!='active_request_ref'}
        request.update(previous_context_generation=f.identity['context_generation'],reason='compaction')
        out=f.core.execute('context_reset',request);self.assertTrue(out['ok'],out)
        f.identity['context_generation']=out['data']['context_generation'];self.prepare(f)
        return out

    def make_anchor(self,f,**changes):
        request=recovery_cases.FullRecoveryTests.checkpoint_request(f.h,f)
        request.update(task_fence=f.fence,trigger='consolidation_anchor',consolidates=self.refs(f.items))
        request.update(changes)
        out=f.core.execute('checkpoint_task',request);self.assertTrue(out['ok'],out)
        return request,out

    def anchor_items(self,f,anchor):
        # 8.0.1: the queue leaves out the copies a derived-only anchor carries; read them from the checkpoint itself.
        from memory_v65_consolidation_items import catalog
        row=self.query(f,'SELECT payload_json,payload_sha256 FROM checkpoints WHERE checkpoint_id=?',
            (anchor['data']['checkpoint_id'],),plane='continuity')[0]
        return catalog(anchor['data']['checkpoint_id'],row['payload_sha256'],json.loads(row['payload_json']),
            project_id=f.identity2['project_id'],task_run_id=f.identity['task_run_id'])['items']

    def queue_items(self,f):
        request=self.base(f);request.pop('operation_id');request.pop('task_fence');request['budget']={'max_bytes':65536}
        out=f.core.execute('consolidation_queue',request);self.assertTrue(out['ok'],out);return out['data']['items']

    def original_rows(self,f):
        return self.query(f,'SELECT * FROM pm65_consolidation_items WHERE checkpoint_id=? AND category=?',
            (f.saved['data']['checkpoint_id'],'candidate'),plane='continuity')

    def test_C8_old_origins_remain_superseded_through_real_batch_promotion_and_readback(self):
        f=self.fresh(3);old=self.query(f,'SELECT payload_json,payload_sha256 FROM checkpoints',plane='continuity')
        self.reset(f);self.begin(f);_,anchor=self.make_anchor(f)
        self.assertTrue(all(r['disposition']=='superseded' for r in self.original_rows(f)))
        queued=self.queue_items(f);origins=[x for x in queued if x['checkpoint_id']==f.saved['data']['checkpoint_id']]
        self.assertEqual(len(origins),3);self.assertTrue(all(x['consolidation_state']=='undecided' for x in origins))
        self.assertTrue(all(x['lineage']['origin_generation']==0 and x['lineage']['anchor_generation']==1 for x in origins))
        refused=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='done',reason='Premature closure control.'))
        self.assertFalse(refused['ok']);self.assertEqual(refused['error']['code'],'CONSOLIDATION_FOLLOW_UP_PENDING')
        f.planned=self.plan(f,anchor=anchor);out=f.core.execute('promote_task_checkpoint',self.promotion(f,f.planned))
        self.assertTrue(out['ok'],out);out=self.follow(f);self.assertTrue(out['data']['read_back_verified'],out)
        self.assertTrue(all(r['disposition']=='superseded' for r in self.original_rows(f)))
        origins=[x for x in self.queue_items(f) if x['checkpoint_id']==f.saved['data']['checkpoint_id']]
        self.assertTrue(all(x['consolidation_state']=='read_back' and x['read_back_is_historical'] for x in origins))
        self.prepare(f)
        end=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='done',reason='Exact carried records verified.'))
        self.assertTrue(end['ok'],end)
        current=self.query(f,'SELECT payload_json,payload_sha256 FROM checkpoints WHERE checkpoint_id=?',(f.saved['data']['checkpoint_id'],),plane='continuity')
        self.assertEqual(old,current)

    def test_derived_only_anchor_does_not_create_independent_undecided_candidates(self):
        f=self.fresh();_,anchor=self.make_anchor(f)
        # 8.0.1: its copies are no longer listed among the notes to sort, and still cannot enter a pass.
        self.assertFalse([x for x in self.queue_items(f) if x['checkpoint_id']==anchor['data']['checkpoint_id']])
        current=self.anchor_items(f,anchor);self.assertTrue(current)
        request=self.base(f,origins=self.refs(current));before=self.sqlstate(f)
        refused=f.core.execute('consolidation_begin',request)
        self.assertFalse(refused['ok']);self.assertEqual(refused['error']['code'],'CONSOLIDATION_ITEM_LOCKED')
        self.assertEqual(before,self.sqlstate(f))

    def test_post_recovery_anchor_keeps_new_content_reviewable_unless_explicitly_derived(self):
        for mode in (None,'derived_only'):
            with self.subTest(mode=mode):
                f=self.fresh(1);self.reset(f)
                request,anchor=self.make_anchor(f,trigger='post_recovery_anchor',**({'anchor_content':mode} if mode else {}))
                current=[x for x in self.queue_items(f) if x['checkpoint_id']==anchor['data']['checkpoint_id']]
                # 8.0.1: content the anchor adds stays reviewable; an anchor marked derived-only holds copies, unlisted.
                self.assertEqual(bool(current),not mode)
                self.assertTrue(all(x['disposition']=='undecided' for x in current))
                body=json.loads(self.query(f,'SELECT payload_json FROM checkpoints WHERE checkpoint_id=?',(anchor['data']['checkpoint_id'],),plane='continuity')[0]['payload_json'])
                self.assertNotIn('anchor_content',body);self.assertEqual(body['payload_version'],3)

    def test_stale_old_generation_batch_keeps_lineage_pending_then_reanchors(self):
        f=self.fresh(2);self.reset(f);self.begin(f);_,one=self.make_anchor(f)
        f.planned=self.plan(f,anchor=one);repaired=self.repair(f,f.planned)
        self.assertEqual(repaired['data']['state'],'stale')
        self.assertTrue(all(r['disposition']=='superseded' and r['batch_operation_id'] is None for r in self.original_rows(f)))
        _,two=self.make_anchor(f);next_plan=self.plan(f,anchor=two,prefix='NEXT')
        self.assertEqual(next_plan['batch']['batch_no'],2)
        out=f.core.execute('promote_task_checkpoint',self.promotion(f,next_plan));self.assertTrue(out['ok'],out)
        f.planned=next_plan;out=self.follow(f);self.assertTrue(out['data']['read_back_verified'],out)
        links=self.query(f,'SELECT * FROM pm65_consolidation_anchor_items',plane='continuity')
        self.assertEqual({r['anchor_id'] for r in links},{one['data']['checkpoint_id'],two['data']['checkpoint_id']})

    def test_anchor_policy_and_supersession_rollback_with_checkpoint_and_receipt(self):
        f=self.fresh();self.reset(f);request=recovery_cases.FullRecoveryTests.checkpoint_request(f.h,f)
        request.update(task_fence=f.fence,trigger='consolidation_anchor',consolidates=self.refs(f.items))
        before=self.sqlstate(f)
        def fail(name,core,details):
            if name=='pm65_anchor_written':raise ValueError('fixture lineage rollback')
        f.core.fault_hook=fail
        try:out=f.core.execute('checkpoint_task',request)
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_unreceipted_lineage_cannot_appear_as_completed_or_available(self):
        f=self.fresh(1);self.reset(f);request,anchor=self.make_anchor(f)
        self.corrupt(f.core.cdb,'DELETE FROM pm_continuity_receipts WHERE receipt_id=?',(anchor['receipt_id'],))
        before=self.sqlstate(f);req=self.base(f);req.pop('operation_id');req.pop('task_fence')
        out=f.core.execute('consolidation_queue',req);self.assertFalse(out['ok'],out)
        self.assertEqual(before,self.sqlstate(f))

    def test_second_compaction_and_deferred_pass_keep_the_original_provenance(self):
        f=self.fresh(1);self.reset(f);self.begin(f);_,first=self.make_anchor(f)
        end=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='deferred',reason='Wait for later active work.'))
        self.assertTrue(end['ok'],end);self.reset(f);self.begin(f);_,second=self.make_anchor(f)
        f.planned=self.plan(f,anchor=second);out=f.core.execute('promote_task_checkpoint',self.promotion(f,f.planned))
        self.assertTrue(out['ok'],out);out=self.follow(f);self.assertTrue(out['data']['read_back_verified'],out)
        row=self.query(f,'SELECT * FROM pm65_consolidation_lineage',plane='continuity')[0]
        self.assertEqual(row['origin_key'],f.items[0]['origin_key']);self.assertEqual(row['origin_generation'],0)
        self.assertEqual(row['anchor_generation'],2);self.assertEqual(row['anchor_id'],second['data']['checkpoint_id'])
        anchors=self.query(f,'SELECT * FROM pm65_consolidation_anchor_items',plane='continuity')
        self.assertEqual({x['origin_key'] for x in anchors},{f.items[0]['origin_key']})
        self.assertEqual({x['anchor_id'] for x in anchors},{first['data']['checkpoint_id'],second['data']['checkpoint_id']})

    def test_current_review_can_reject_a_carried_item_without_erasing_anchor_history(self):
        f=self.fresh(1);self.reset(f);self.begin(f);_,anchor=self.make_anchor(f);item=f.items[0]
        decision={k:item[k] for k in ('checkpoint_id','payload_sha256','origin_key')}
        decision.update(expected_revision=0,disposition='rejected',reason='Current review invalidated this provisional fact.')
        out=f.core.execute('consolidation_disposition',self.base(f,items=[decision]));self.assertTrue(out['ok'],out)
        self.assertEqual(self.original_rows(f)[0]['disposition'],'rejected')
        self.assertEqual(self.query(f,'SELECT * FROM pm65_consolidation_lineage',plane='continuity'),[])
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_consolidation_anchor_items',plane='continuity')),1)
        items=self.queue_items(f);original=next(x for x in items if x['origin_key']==item['origin_key'])
        self.assertEqual(original['disposition'],'rejected');self.assertEqual(original['decision_revision'],1)
        end=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='done',reason='All selected origins rejected by current review.'))
        self.assertTrue(end['ok'],end)

    def test_explicit_review_policy_and_invalid_policy_never_silently_hide_new_content(self):
        f=self.fresh(1);_,anchor=self.make_anchor(f,anchor_content='review_required')
        current=[x for x in self.queue_items(f) if x['checkpoint_id']==anchor['data']['checkpoint_id']]
        self.assertTrue(current);self.assertTrue(all(x['disposition']=='undecided' for x in current))
        request=recovery_cases.FullRecoveryTests.checkpoint_request(f.h,f)
        request.update(task_fence=f.fence,trigger='consolidation_anchor',consolidates=self.refs(f.items),anchor_content='guess')
        before=self.sqlstate(f)
        for invalid in ('guess',{},True):
            request['anchor_content']=invalid
            out=f.core.execute('checkpoint_task',request)
            self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'VALIDATION_ERROR');self.assertEqual(before,self.sqlstate(f))
        request.pop('consolidates');request['anchor_content']='derived_only'
        out=f.core.execute('checkpoint_task',request);self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_derived_anchor_cannot_be_reopened_as_an_independent_promotion_origin(self):
        f=self.fresh(1);_,anchor=self.make_anchor(f)
        item=self.anchor_items(f,anchor)[0]
        decision={k:item[k] for k in ('checkpoint_id','payload_sha256','origin_key')}
        decision.update(expected_revision=0,disposition='undecided',reason='Invalid attempt to create a recursive derived queue.')
        before=self.sqlstate(f);out=f.core.execute('consolidation_disposition',self.base(f,items=[decision]))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_DERIVED_ANCHOR')
        self.assertEqual(before,self.sqlstate(f))

    def test_same_generation_reanchoring_does_not_claim_generation_supersession(self):
        f=self.fresh(1);_,anchor=self.make_anchor(f)
        self.assertEqual(self.query(f,'SELECT * FROM pm65_consolidation_lineage',plane='continuity'),[])
        self.assertEqual(self.original_rows(f)[0]['disposition'],'undecided')
        self.assertEqual(anchor['data']['consolidation']['superseded_origin_keys'],[])


if __name__=='__main__':unittest.main()
