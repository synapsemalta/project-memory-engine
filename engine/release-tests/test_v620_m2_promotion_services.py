# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Positive promotion, immutable receipt replay and request-aware service checks."""
import copy,json,uuid,sqlite3,time
from test_v620_m1 import M1Fixture
from test_v620_m2_completion import CompletionTests
from test_v620_m2_source_commit import SourceCommitTests
from test_v620_m2_full_recovery import FullRecoveryTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions import PROFILES

class PromotionServiceTests(M1Fixture):
    for _name,_fn in vars(CompletionTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def fresh_captured(self,*args,**kwargs):
        f=SourceCommitTests.fresh_captured(self,*args,**kwargs)
        # These retained cases cover the pre-consolidation promotion protocol.
        # Pin policy before reserving or preparing source context. The 6.5
        # suites separately enforce dispositions under release defaults.
        with (f.memory/'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  v65_consolidation_enabled: false\n')
        return f

    def promotion(self,f):
        cp=f.core.execute('checkpoint_task',FullRecoveryTests.checkpoint_request(self,f));self.assertTrue(cp['ok'],cp)
        q=self.source_request(f);q['items']=q.pop('mutations');q['checkpoint_id']=cp['data']['checkpoint_id']
        return q,cp

    def test_promotion_binds_checkpoint_source_action_and_all_jobs_atomically(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);q,cp=self.promotion(f)
                out=f.core.execute('promote_task_checkpoint',q);self.assertTrue(out['ok'],out)
                self.assert_receipt(f,out);self.assertEqual(out['data']['persisted_receipt']['operation_type'],'promote_task_checkpoint')
                self.assertEqual(out['data']['persisted_operation_result']['promotion']['checkpoint_id'],cp['data']['checkpoint_id'])
                self.assertEqual(len(self.query(f,'SELECT * FROM checkpoint_promotions WHERE checkpoint_id=?',(q['checkpoint_id'],))),1)
                self.drain(f,out['receipt_id']);read=f.core.execute('resume_task',self.resume_request(f))
                self.assertTrue(read['ok'],read);self.assertTrue(read['data']['fresh_evidence_complete'],read)
                completion=f.core.execute('request_complete',self.complete_request(f));self.assertTrue(completion['ok'],completion)
                self.drain(f,completion['receipt_id']);read=f.core.execute('resume_task',self.resume_request(f))
                self.assertEqual(read['data']['completion_state'],'completed',read)

    def test_promotion_replay_does_not_require_continuity_checkpoint_to_survive(self):
        f=self.ready();q,_=self.promotion(f);out=f.core.execute('promote_task_checkpoint',q);self.assertTrue(out['ok'],out)
        # Explicit corruption/removal negative fixture: authentic durable receipt
        # remains known even if continuity history has subsequently been lost.
        with sqlite3.connect(f.memory/'runtime/continuity.sqlite') as conn:
            conn.create_function('pm_writer_api_version',0,lambda:2)
            conn.create_function('pm_write_authorized',0,lambda:1)
            conn.execute('DELETE FROM checkpoints')
        before=self.sqlstate(f);again=f.core.execute('promote_task_checkpoint',dict(q,request_id=str(uuid.uuid4())))
        self.assertTrue(again['ok'],again);self.assertEqual(again['receipt_id'],out['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_stale_checkpoint_cannot_promote_into_revised_week(self):
        f=self.ready();q,_=self.promotion(f);self.steer(f,'revise')
        before=self.sqlstate(f);out=f.core.execute('promote_task_checkpoint',q)
        self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_foreign_checkpoint_cannot_promote(self):
        f=self.ready();q,_=self.promotion(f);q['checkpoint_id']='CP-'+str(uuid.uuid4())
        before=self.sqlstate(f);out=f.core.execute('promote_task_checkpoint',q)
        self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_promotion_failure_rolls_back_index_and_business_and_action_together(self):
        for point in ('m2_source_action_written','after_jobs','m2_source_before_commit'):
            with self.subTest(point=point):
                f=self.ready();q,_=self.promotion(f);before=self.sqlstate(f)
                def fail(name,core,details):
                    if name==point:raise RuntimeError('injected promotion rollback')
                f.core.fault_hook=fail;out=f.core.execute('promote_task_checkpoint',q);f.core.fault_hook=None
                self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))
                out=f.core.execute('promote_task_checkpoint',q);self.assertTrue(out['ok'],out)

    def test_source_progress_uses_actual_original_manifest_and_fresh_followup(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,saved=self.completion_fixture(profile);a=self.current(f)['actions'][0]
                q=self.observe_req(f,a['action_id'],state='verified',evidence=copy.deepcopy(a['current_evidence']),complete=['batch-manifest'])
                out=f.core.execute('request_progress',q);self.assertTrue(out['ok'],out)
                self.assertEqual(self.current(f)['actions'][0]['observation_revision'],2)
                self.assertEqual(self.current(f)['actions'][0]['state'],'verified')
                self.drain(f,out['receipt_id'])
                read=f.core.execute('resume_task',self.resume_request(f));self.assertTrue(read['ok'],read)
                self.assertTrue(read['data']['fresh_evidence_complete'],read)

    def test_source_progress_cannot_claim_verified_while_followup_pending(self):
        f=self.ready();self.saved(f);a=self.current(f)['actions'][0]
        q=self.observe_req(f,a['action_id'],state='verified',evidence=copy.deepcopy(a['current_evidence']),complete=['batch-manifest'])
        before=self.sqlstate(f);out=f.core.execute('request_progress',q)
        self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_closed_task_exact_replay_preserves_historical_receipt(self):
        f,_=self.completion_fixture();done=f.core.execute('request_complete',self.complete_request(f));self.assertTrue(done['ok'],done)
        self.drain(f,done['receipt_id']);q=self.request(f,context_id=f.source_context,expected_status='active')
        first=f.core.execute('task_close',q);self.assertTrue(first['ok'],first);before=self.sqlstate(f)
        again=f.core.execute('task_close',dict(q,request_id=str(uuid.uuid4())))
        self.assertTrue(again['ok'],again);self.assertTrue(again['durable_committed'],again)
        self.assertEqual(first['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_task_claim_refuses_stale_context_then_replays_known_claim(self):
        f=self.ready();q=self.request(f,context_id=f.source_context,task_id=self.task(f)['task_id'],expected_fence=0,lease_seconds=60)
        first=f.core.execute('task_claim',q);self.assertTrue(first['ok'],first)
        self.assertGreater(first['data']['fence'],0);before=self.sqlstate(f)
        again=f.core.execute('task_claim',dict(q,request_id=str(uuid.uuid4())))
        self.assertTrue(again['ok'],again);self.assertEqual(first['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))
        bad=f.core.execute('task_claim',dict(q,request_id=str(uuid.uuid4()),operation_id=str(uuid.uuid4())))
        self.assertFalse(bad['ok'],bad);self.assertEqual(before,self.sqlstate(f))

    def test_backfill_never_queues_request_body_and_explicit_intent_refuses(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);_,saved=self.saved(f)
                q=self.request(f,context_id=f.source_context,confirmed=True,provider_permission=True)
                out=f.core.execute('request_backfill',q);self.assertTrue(out['ok'],out)
                jobs=self.query(f,'SELECT * FROM pm_jobs WHERE receipt_id=?',(out['receipt_id'],))
                self.assertTrue(jobs)
                for j in jobs:
                    self.assertNotEqual(json.loads(j['target_json'])['id'],f.active_request_id)
                    self.assertNotIn('completion_conditions',j['payload_json'])
                    self.assertNotIn('capture_provenance',j['payload_json'])
                q=self.request(f,context_id=f.source_context,confirmed=True,provider_permission=True,refs=[{'kind':'task','id':f.active_request_id}])
                before=self.sqlstate(f);bad=f.core.execute('request_backfill',q)
                self.assertFalse(bad['ok'],bad);self.assertEqual(bad['error']['code'],'SCOPE_MISMATCH');self.assertEqual(before,self.sqlstate(f))

    def test_claim_renew_release_remain_fenced_and_authenticate_replay(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);claim=self.request(f,context_id=f.source_context,task_id=self.task(f)['task_id'],expected_fence=0,lease_seconds=60)
                out=f.core.execute('task_claim',claim);self.assertTrue(out['ok'],out);fence=out['data']['fence']
                ready=f.core.execute('prepare_context',self.prepare_request(f,task_fence=fence));self.assertTrue(ready['ok'],ready);f.source_context=ready['data']['context_id']
                for operation in ('task_renew','task_release'):
                    q=self.request(f,context_id=f.source_context,task_id=self.task(f)['task_id'],task_fence=fence,fence=fence)
                    if operation=='task_renew':q['lease_seconds']=60
                    first=f.core.execute(operation,q);self.assertTrue(first['ok'],first);before=self.sqlstate(f)
                    replay=f.core.execute(operation,dict(q,request_id=str(uuid.uuid4())))
                    self.assertTrue(replay['ok'],replay);self.assertEqual(first['receipt_id'],replay['receipt_id']);self.assertEqual(before,self.sqlstate(f))
                lease=self.query(f,'SELECT * FROM pm_leases WHERE task_id=?',(self.task(f)['task_id'],))[0]
                self.assertIsNone(lease['owner_task_run_id']);self.assertEqual(lease['fence'],fence)

    def test_original_deadline_applies_at_final_acceptance_for_control_writes(self):
        for profile in PROFILES:
            for operation in ('request_capture','request_plan_action','request_progress','checkpoint_task','maintenance'):
                with self.subTest(profile=profile,operation=operation):
                    f=self.ready(profile)
                    if operation=='request_capture':
                        CaptureTests().observe(f);q=CaptureTests().capture_request(f,mode='revise',rid=f.active_request_id)
                    elif operation=='request_plan_action':q=self.plan_req(f)
                    elif operation=='request_progress':
                        f=self.fresh_captured(profile)
                        plan,_=self.reserve(f);_,proof=self.artifact(f,plan)
                        q=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[proof],complete=['batch-manifest'])
                    elif operation=='checkpoint_task':q=FullRecoveryTests.checkpoint_request(self,f)
                    else:q=self.request(f,context_id=f.source_context,confirmed=True,action='reindex_fts')
                    before=self.sqlstate(f)
                    def expire(name,core,details):
                        if name=='before_commit':core.deadline=time.monotonic()-1
                    f.core.fault_hook=expire;out=f.core.execute(operation,q);f.core.fault_hook=None
                    self.assertFalse(out['ok'],out);self.assertFalse(out['durable_committed'],out);self.assertFalse(out['continuity_committed'],out)
                    self.assertEqual(out['error']['code'],'STORAGE_BUSY',out)
                    self.assertEqual(out['error']['message'],'Request deadline exhausted.',out)
                    self.assertEqual(before,self.sqlstate(f))

    def test_cleanup_retains_historical_source_context_without_restoring_authority(self):
        for profile in PROFILES:
            for operation in ('commit_memory','promote_task_checkpoint'):
                with self.subTest(profile=profile,operation=operation):
                    f=self.ready(profile);original_context=f.source_context
                    q=self.source_request(f) if operation=='commit_memory' else self.promotion(f)[0]
                    saved=f.core.execute(operation,q);self.assertTrue(saved['ok'],saved);self.drain(f,saved['receipt_id'])
                    spare=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(spare['ok'],spare)
                    spare_id=spare['data']['context_id'];self.assertNotEqual(spare_id,original_context)
                    reset=f.core.execute('context_reset',self.reset_request(f));self.assertTrue(reset['ok'],reset)
                    f.identity['context_generation']=reset['data']['context_generation']
                    # Advance the supplied test clock beyond both event and job retention.
                    # Real saved receipt rows and source evidence remain unchanged.
                    future=f.core.now()+40*86400000;f.core.clock=lambda:future
                    original_events=self.query(f,'SELECT * FROM pm_changes WHERE receipt_id=? ORDER BY ordinal',(saved['receipt_id'],))
                    original_jobs=self.query(f,'SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY job_id',(saved['receipt_id'],))
                    fresh=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(fresh['ok'],fresh)
                    f.source_context=fresh['data']['context_id']
                    historical=self.context(f,original_context);self.assertIsNotNone(historical['revoked_at_ms'])
                    cleanup=f.core.execute('maintenance',self.request(f,context_id=f.source_context,confirmed=True,action='cleanup'))
                    self.assertTrue(cleanup['ok'],cleanup)
                    self.assertEqual(self.query(f,'SELECT * FROM pm_contexts WHERE context_id=?',(original_context,)),[historical])
                    self.assertFalse(self.query(f,'SELECT * FROM pm_contexts WHERE context_id=?',(spare_id,)))
                    self.assertEqual(self.query(f,'SELECT * FROM pm_changes WHERE receipt_id=? ORDER BY ordinal',(saved['receipt_id'],)),original_events)
                    self.assertEqual(self.query(f,'SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY job_id',(saved['receipt_id'],)),original_jobs)
                    resumed=f.core.execute('resume_task',self.resume_request(f));self.assertTrue(resumed['ok'],resumed)
                    self.assertTrue(resumed['data']['fresh_evidence_complete'],resumed)
                    bad=f.core.execute('maintenance',self.request(f,context_id=original_context,confirmed=True,action='reindex_fts'))
                    self.assertFalse(bad['ok'],bad)
                    complete=f.core.execute('request_complete',self.complete_request(f));self.assertTrue(complete['ok'],complete)
                    self.drain(f,complete['receipt_id']);resumed=f.core.execute('resume_task',self.resume_request(f))
                    self.assertEqual(resumed['data']['completion_state'],'completed',resumed)
