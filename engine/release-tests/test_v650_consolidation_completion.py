# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""C5 completion prerequisites in disposable stores; no native qualification."""
import copy
import json
import unittest
import uuid
from test_v620_m1 import M1Fixture
import test_v650_consolidation_batches as batches
import test_v620_m2_full_recovery as recovery
import test_v620_m2_completion as completion
import test_v620_m2_capture as captures
import test_v650_consolidation_follow_up as follow
import test_v650_consolidation_lineage as lineage


class ConsolidationCompletionTests(M1Fixture):
    for _name,_fn in vars(batches.ConsolidationBatchTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn
    corrupt=follow.ConsolidationFollowUpTests.corrupt

    def disabled_completion_fixture(self):
        h=completion.CompletionTests();self.addCleanup(h.doCleanups)
        original=h.fresh_captured
        def disabled(*args,**kwargs):
            f=original(*args,**kwargs)
            with (f.memory/'config.yaml').open('a') as stream:
                stream.write('\ncontinuity:\n  v65_consolidation_enabled: false\n')
            return f
        h.fresh_captured=disabled
        # Set policy before source preparation/commit; preserve the original
        # receipt's source context rather than inventing a replacement afterwards.
        f,_=h.completion_fixture()
        return f,h

    def source_done(self,count=1):
        f=self.fresh(count);saved=f.core.execute('commit_memory',f.h.source_request(f,task_fence=f.fence))
        self.assertTrue(saved['ok'],saved);f.source_receipt=saved['receipt_id']
        self.drain(f,saved['receipt_id']);self.prepare(f);return f

    def drain(self,f,receipt):
        r={k:v for k,v in self.base(f).items() if k not in {'active_request_ref','task_fence'}}
        out=f.core.execute('jobs_run',{**r,'receipt_id':receipt,'max_jobs':10,'once':True})
        self.assertTrue(out['ok'],out);return out

    def complete(self,f,**extra):return self.base(f,context_id=f.source_context,**({'budget':{'max_bytes':65536}}|extra))

    def disposition(self,f,items=None,kind='kept_provisional'):
        choices=[{**{k:x[k] for k in ('checkpoint_id','payload_sha256','origin_key')},'expected_revision':x.get('decision_revision',0),
            'disposition':kind,'reason':'The fixture AI explicitly keeps this fact provisional.'} for x in (f.items if items is None else items)]
        out=f.core.execute('consolidation_disposition',self.base(f,items=choices));self.assertTrue(out['ok'],out);return out

    def test_C5_pending_origins_require_explicit_choice_and_done_needs_real_dispositions(self):
        f=self.source_done();before=self.sqlstate(f)
        for extra,code in [({},'CONSOLIDATION_DECISION_REQUIRED'),({'consolidation':'done'},'CONSOLIDATION_INCOMPLETE')]:
            out=f.core.execute('request_complete',self.complete(f,**extra))
            self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],code)
            self.assertEqual(out['data']['consolidation_observation']['pending_items'],1);self.assertEqual(before,self.sqlstate(f))

    def test_deferred_completion_keeps_working_history_and_requires_existing_final_jobs(self):
        f=self.source_done();working=self.sqlstate(f)['continuity']
        out=f.core.execute('request_complete',self.complete(f,consolidation='deferred'))
        self.assertTrue(out['ok'],out);self.assertEqual(working,self.sqlstate(f)['continuity'])
        row=self.query(f,'SELECT result_json FROM pm_commits WHERE receipt_id=?',(out['receipt_id'],))[0]
        decision=json.loads(row['result_json'])['consolidation']
        self.assertEqual(decision['choice'],'deferred');self.assertFalse(decision['review_complete']);self.assertIsNone(decision['pending_items'])
        self.assertEqual(out['data']['completion_state'],'completion_pending')
        self.drain(f,out['receipt_id'])
        request={k:v for k,v in self.base(f).items() if k not in {'operation_id','active_request_ref','task_fence'}}
        request['budget']={'max_bytes':65536}
        read=f.core.execute('resume_task',request);self.assertTrue(read['ok'],read)
        self.assertEqual(read['data']['completion_state'],'completed',read)
        self.assertEqual(read['data']['consolidation']['choice'],'deferred')
        self.assertTrue(read['data']['consolidation']['historical_completion_decision'])

    def test_done_accepts_authenticated_nonpromotion_dispositions_without_a_new_promotion(self):
        f=self.source_done(2);self.disposition(f);before=self.query(f,'SELECT * FROM checkpoint_promotions')
        out=f.core.execute('request_complete',self.complete(f,consolidation='done'));self.assertTrue(out['ok'],out)
        row=self.query(f,'SELECT result_json FROM pm_commits WHERE receipt_id=?',(out['receipt_id'],))[0]
        decision=json.loads(row['result_json'])['consolidation']
        self.assertEqual(decision['candidate_items'],2);self.assertEqual(decision['pending_items'],0)
        self.assertEqual(decision['dispositions'],{'kept_provisional':2});self.assertEqual(before,self.query(f,'SELECT * FROM checkpoint_promotions'))

    def test_done_rejects_carried_superseded_origins_that_are_still_undecided(self):
        f=self.source_done();lineage.ConsolidationLineageTests.reset(self,f);self.anchor(f,f.items)
        rows=self.query(f,'SELECT disposition FROM pm65_consolidation_items WHERE checkpoint_id=?',
            (f.saved['data']['checkpoint_id'],),plane='continuity')
        self.assertIn({'disposition':'superseded'},rows);before=self.sqlstate(f)
        out=f.core.execute('request_complete',self.complete(f,consolidation='done'))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_INCOMPLETE')
        self.assertEqual(before,self.sqlstate(f))

    def test_completion_closes_semantic_consolidation_but_steering_can_reopen_it(self):
        f=self.source_done();old=self.query(f,'SELECT payload_json,payload_sha256 FROM checkpoints',plane='continuity')
        out=f.core.execute('request_complete',self.complete(f,consolidation='deferred'));self.assertTrue(out['ok'],out)
        choices=[{**{k:x[k] for k in ('checkpoint_id','payload_sha256','origin_key')},'expected_revision':0,
            'disposition':'kept_provisional','reason':'Too late until a new active request.'} for x in f.items]
        before=self.sqlstate(f);failed=f.core.execute('consolidation_disposition',self.base(f,items=choices))
        self.assertFalse(failed['ok'],failed);self.assertEqual(failed['error']['code'],'STALE_REQUEST');self.assertEqual(before,self.sqlstate(f))
        h=captures.CaptureTests();h.observe(f);req=h.capture_request(f,mode='revise',rid=f.active_request_id)
        req['task_fence']=f.fence;captured=f.core.execute('request_capture',req);self.assertTrue(captured['ok'],captured)
        self.prepare(f);anchor=self.anchor(f,f.items);self.assertTrue(anchor['ok'],anchor)
        self.assertEqual(self.query(f,'SELECT payload_json,payload_sha256 FROM checkpoints WHERE checkpoint_id=?',
            (f.saved['data']['checkpoint_id'],),plane='continuity'),old)

    def test_exact_completion_retry_preserves_choice_and_changed_UUID_content_refuses(self):
        f=self.source_done();request=self.complete(f,consolidation='deferred')
        first=f.core.execute('request_complete',request);self.assertTrue(first['ok'],first);before=self.sqlstate(f)
        replay=f.core.execute('request_complete',{**request,'request_id':str(uuid.uuid4())})
        self.assertTrue(replay['ok'],replay);self.assertEqual(first['receipt_id'],replay['receipt_id'])
        changed=f.core.execute('request_complete',{**request,'consolidation':'done'})
        self.assertFalse(changed['ok'],changed);self.assertEqual(changed['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))

    def test_done_detects_working_evidence_change_before_and_after_durable_write(self):
        for event in ('pm65_completion_consolidation_observed','m2_completion_before_commit'):
            with self.subTest(event=event):
                f=self.source_done();self.disposition(f);durable=self.sqlstate(f)['durable']
                def change(name,core,details):
                    if name==event:self.corrupt(f.core.cdb,"UPDATE pm65_consolidation_items SET disposition='undecided' WHERE category='candidate'")
                f.core.fault_hook=change
                try:out=f.core.execute('request_complete',self.complete(f,consolidation='done'))
                finally:f.core.fault_hook=None
                self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STALE_EVIDENCE');self.assertEqual(durable,self.sqlstate(f)['durable'])

    def test_consolidation_cannot_replace_missing_source_output_evidence(self):
        f=self.fresh(1);before=self.sqlstate(f)
        out=f.core.execute('request_complete',self.complete(f,consolidation='deferred'))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'COMPLETION_EVIDENCE_INCOMPLETE');self.assertEqual(before,self.sqlstate(f))

    def test_malformed_choice_refuses_before_any_effect(self):
        f=self.source_done();before=self.sqlstate(f)
        for value in (None,True,{},[],1,'complete'):
            out=f.core.execute('request_complete',self.complete(f,consolidation=value))
            self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'VALIDATION_ERROR');self.assertEqual(before,self.sqlstate(f))

    def test_no_checkpoints_need_no_explicit_choice_and_disabled_mode_stays_unchanged(self):
        h=completion.CompletionTests();self.addCleanup(h.doCleanups);f=h.ready()
        with (f.memory/'config.yaml').open('a') as stream:stream.write('\ncontinuity:\n  v65_consolidation_enabled: true\n')
        prepared=f.core.execute('prepare_context',h.prepare_request(f));self.assertTrue(prepared['ok'],prepared);f.source_context=prepared['data']['context_id']
        _,saved=h.saved(f);h.drain(f,saved['receipt_id'])
        out=f.core.execute('request_complete',h.complete_request(f));self.assertTrue(out['ok'],out)
        stored=json.loads(self.query(f,'SELECT result_json FROM pm_commits WHERE receipt_id=?',(out['receipt_id'],))[0]['result_json'])
        self.assertEqual(stored['consolidation']['choice'],'not_required');self.assertEqual(stored['consolidation']['candidate_items'],0)
        g,disabled=self.disabled_completion_fixture();before=self.sqlstate(g)
        bad=g.core.execute('request_complete',{**disabled.complete_request(g),'consolidation':'deferred'})
        self.assertFalse(bad['ok'],bad);self.assertEqual(bad['error']['code'],'CONSOLIDATION_DISABLED');self.assertEqual(before,self.sqlstate(g))
        ok=g.core.execute('request_complete',disabled.complete_request(g));self.assertTrue(ok['ok'],ok)
        stored=json.loads(self.query(g,'SELECT result_json FROM pm_commits WHERE receipt_id=?',(ok['receipt_id'],))[0]['result_json'])
        self.assertNotIn('consolidation',stored)

    def test_full_history_includes_an_old_pending_checkpoint_beyond_one_page(self):
        from memory_v65_consolidation_items import catalog
        f=self.source_done();original=f.saved['data']['checkpoint_id']
        for _ in range(33):
            req=recovery.FullRecoveryTests.checkpoint_request(f.h,f);req['task_fence']=f.fence
            saved=f.core.execute('checkpoint_task',req);self.assertTrue(saved['ok'],saved)
            row=self.query(f,'SELECT payload_json,payload_sha256 FROM checkpoints WHERE checkpoint_id=?',
                (saved['data']['checkpoint_id'],),plane='continuity')[0]
            items=catalog(saved['data']['checkpoint_id'],row['payload_sha256'],json.loads(row['payload_json']),
                project_id=f.identity2['project_id'],task_run_id=f.identity['task_run_id'])['items']
            self.disposition(f,items)
        before=self.sqlstate(f);out=f.core.execute('request_complete',self.complete(f,consolidation='done',deadline_ms=30000))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONSOLIDATION_INCOMPLETE')
        observed=out['data']['consolidation_observation']
        self.assertEqual(observed['verified_checkpoints'],34);self.assertEqual(observed['pending_items'],1)
        self.assertEqual(before,self.sqlstate(f));self.assertEqual(original,f.saved['data']['checkpoint_id'])

    def test_promoted_batch_needs_recorded_readback_even_when_its_jobs_finished(self):
        f=self.source_done();self.begin(f);anchor=self.anchor(f,f.items);planned=self.plan(f,anchor=anchor)
        promoted=f.core.execute('promote_task_checkpoint',self.promotion(f,planned));self.assertTrue(promoted['ok'],promoted)
        self.drain(f,promoted['receipt_id']);self.prepare(f);before=self.sqlstate(f)
        failed=f.core.execute('request_complete',self.complete(f,consolidation='done'))
        self.assertFalse(failed['ok'],failed);self.assertEqual(failed['error']['code'],'CONSOLIDATION_INCOMPLETE');self.assertEqual(before,self.sqlstate(f))
        request={k:v for k,v in self.base(f).items() if k not in {'active_request_ref','task_fence'}}
        followed=f.core.execute('consolidation_follow_up',{**request,'batch_id':planned['batch']['batch_id']})
        self.assertTrue(followed['ok'],followed);self.assertTrue(followed['data']['read_back_verified'])
        completed=f.core.execute('request_complete',self.complete(f,consolidation='done'));self.assertTrue(completed['ok'],completed)

    def test_late_policy_enable_or_disable_cannot_bypass_completion_prerequisite(self):
        for enabled_first in (False,True):
            with self.subTest(enabled_first=enabled_first):
                if enabled_first:f=self.source_done();self.disposition(f);request=self.complete(f,consolidation='done')
                else:
                    f,h=self.disabled_completion_fixture();request=h.complete_request(f)
                before=self.sqlstate(f)['durable']
                def flip(name,core,details):
                    if name=='m2_completion_before_commit':
                        p=f.memory/'config.yaml';s=p.read_text()
                        if enabled_first:s=s.replace('v65_consolidation_enabled: true','v65_consolidation_enabled: false')
                        else:s=s.replace('v65_consolidation_enabled: false','v65_consolidation_enabled: true')
                        p.write_text(s)
                f.core.fault_hook=flip
                try:out=f.core.execute('request_complete',request)
                finally:f.core.fault_hook=None
                self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STALE_EVIDENCE');self.assertEqual(before,self.sqlstate(f)['durable'])


if __name__=='__main__':unittest.main()
