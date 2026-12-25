# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""M2 source binding on disposable stores through supported API-2 operations.

Approval/input witnesses are synthetic embedding-application callbacks. Database
edits, when present, are labelled corruption controls, never positive authority.
"""
from test_v620_m1 import M1Fixture
from test_v620_m2_context_05c import Context05CTests
from test_v620_m2_capture import CaptureTests
import test_v620_m2_full_recovery as full_recovery
from test_v620_m2_actions import PROFILES
import copy
import json
import time
import uuid
from unittest import mock


class SourceCommitTests(M1Fixture):
    for _name,_fn in vars(Context05CTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name]=_fn

    def ready(self,profile='local-direct',*,provider=False,expected=None):
        f=self.fresh_captured(profile)
        cap=CaptureTests();cap.observe(f)
        body=cap.body(f,rid=f.active_request_id)
        body['required_outputs']=['batch-manifest']
        body['completion_conditions']=[{'condition_id':'saved-output','validator':'manifest_fields_equal','output_id':'batch-manifest',
            'expected':expected or {'summary':'Weekly batch 21–27 September 2026'}},
            {'condition_id':'source-jobs','validator':'receipt_complete','output_id':'batch-manifest',
             'expected':{'embeddings':'required' if provider else 'disabled_allowed'}}]
        revised=cap.capture_request(f,mode='revise',rid=f.active_request_id,body=body)
        r=f.core.execute('request_capture',revised);self.assertTrue(r['ok'],r)
        if provider:
            (f.memory/'config.yaml').write_text('embeddings:\n  mode: auto\n')
            f.core.provider=lambda texts,identity,timeout:[[1.0,0.0,0.5] for _ in texts]
        plan,out=self.reserve(f,typ='source_operation');f.source_plan=plan
        self.adapter(f)
        context=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(context['ok'],context)
        self.assertIs(context['data'].get('mutation_ready'),True,context)
        f.source_context=context['data']['context_id'];return f

    def source_request(self,f,**changes):
        a=f.source_plan['action']
        req=self.request(f,operation_id=a['original_operation_id'],context_id=f.source_context,
            action_id=a['action_id'],expected_observation_revision=0,
            mutations=[{'action':'create','kind':'task','id':'WEEK-SOURCE','expected_version':0,
                'content':{'summary':'Weekly batch 21–27 September 2026'}}],
            output_records={'batch-manifest':[{'kind':'task','id':'WEEK-SOURCE'}]},wait_for='saved')
        req.update(changes);return req

    def saved(self,f,request=None):
        req=request or self.source_request(f)
        out=f.core.execute('commit_memory',req);self.assertTrue(out['ok'],out);self.assert_receipt(f,out)
        self.assertIs(out['durable_committed'],True,out)
        self.assertIs(out['data']['applies_to_active_request'],True,out)
        self.assertEqual(out['data']['completion_state'],'unverified')
        return req,out

    def refused_source(self,f,req,code=None):
        before=self.sqlstate(f);out=f.core.execute('commit_memory',req)
        self.assertFalse(out['ok'],out)
        if code:self.assertEqual(out['error']['code'],code,out)
        self.assertIsNot(out['durable_committed'],True,out)
        self.assertEqual(before,self.sqlstate(f));return out

    def test_atomic_source_action_request_receipt_jobs_and_expected_manifest(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);before=self.current(f)['ref'];req,out=self.saved(f)
                receipt=out['data']['persisted_receipt'];vm=json.loads(receipt['validation_manifest_json']);result=json.loads(receipt['result_json'])
                self.assertEqual(vm['active_request_ref'],req['active_request_ref'])
                self.assertEqual(vm['action_id'],req['action_id']);self.assertEqual(receipt['operation_id'],req['operation_id'])
                self.assertEqual(vm['source_manifest'],result['records']);self.assertEqual(len(result['records']),1)
                jobs=self.query(f,'SELECT * FROM pm_jobs WHERE receipt_id=?',(receipt['receipt_id'],))
                self.assertEqual(sorted(x['kind'] for x in jobs),['continuity_delivery','embedding','projection_refresh'])
                self.assertEqual(set(result['follow_up']['job_ids']),{j['job_id'] for j in jobs})
                self.assertEqual({j['job_id'] for j in vm['expected_jobs']},{j['job_id'] for j in jobs})
                self.assertTrue(vm['provider_contract']['blocked_allowed']);self.assertFalse(vm['provider_contract']['embeddings_enabled'])
                current=self.current(f);self.assertEqual(current['ref']['record_version'],before['record_version']+1)
                self.assertEqual(current['ref']['intent_revision'],before['intent_revision'])
                self.assertEqual(current['request']['lifecycle'],'active');self.assertEqual(current['request']['progress']['completed_stages'],[])
                action=current['actions'][0];self.assertEqual(action['state'],'committed');self.assertEqual(action['observation_revision'],1)
                self.assertEqual(action['current_evidence'][0]['receipt_id'],receipt['receipt_id'])
                self.assertEqual(self.query(f,'SELECT count(*) n FROM pm_versions WHERE operation_id=?',(req['operation_id'],))[0]['n'],2)

    def test_identical_retry_preserves_receipt_and_all_source_bytes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req,first=self.saved(f);before=self.sqlstate(f)
                again=f.core.execute('commit_memory',dict(req,request_id=str(uuid.uuid4())))
                self.assertTrue(again['ok'],again);self.assertTrue(again['replayed']);self.assertEqual(again['receipt_id'],first['receipt_id'])
                self.assertEqual(again['data']['persisted_operation_result'],first['data']['persisted_operation_result'])
                self.assertEqual(before,self.sqlstate(f));self.assertTrue(again['data']['historical_operation_only'])

    def test_conflicting_reuse_refuses_without_second_source_save(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req,_=self.saved(f);bad=copy.deepcopy(req);bad['mutations'][0]['content']['summary']='Different request'
                self.refused_source(f,bad,'IDEMPOTENCY_KEY_REUSE')

    def test_unreserved_fresh_operation_cannot_replay_reserved_effect(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.source_request(f,operation_id=str(uuid.uuid4()))
                self.refused_source(f,req,'IDEMPOTENCY_KEY_REUSE')

    def test_request_record_cannot_be_overwritten_by_generic_source_mutation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.source_request(f)
                req['mutations'][0].update(id=f.active_request_id,action='update',expected_version=self.current(f)['ref']['record_version'])
                req['output_records']['batch-manifest'][0]['id']=f.active_request_id
                self.refused_source(f,req,'REQUEST_BINDING_REQUIRED')

    def test_missing_or_foreign_output_mapping_refuses_complete_source_contract(self):
        for variant in ('missing','foreign','uncovered','duplicate'):
            with self.subTest(variant=variant):
                f=self.ready();req=self.source_request(f)
                if variant=='missing':req.pop('output_records')
                elif variant=='foreign':req['output_records']={'foreign-output':req['output_records']['batch-manifest']}
                elif variant=='uncovered':req['mutations'].append({'action':'create','kind':'task','id':'EXTRA','expected_version':0,'content':{'summary':'Extra'}})
                else:req['output_records']['batch-manifest']*=2
                self.refused_source(f,req)

    def test_source_content_must_satisfy_original_output_predicates(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.source_request(f);req['mutations'][0]['content']['summary']='Old week 14–20 September'
                self.refused_source(f,req,'COMPLETION_EVIDENCE_INCOMPLETE')

    def test_pending_notice_blocks_new_commit_but_not_known_historical_receipt(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.source_request(f);CaptureTests().observe(f)
                self.refused_source(f,req,'REQUEST_CAPTURE_PENDING')
                g=self.ready(profile);original,first=self.saved(g);CaptureTests().observe(g);before=self.sqlstate(g)
                out=g.core.execute('commit_memory',dict(original,request_id=str(uuid.uuid4())))
                self.assertTrue(out['durable_committed'],out);self.assertEqual(out['receipt_id'],first['receipt_id'])
                self.assertFalse(out['data']['applies_to_active_request']);self.assertEqual(before,self.sqlstate(g))

    def test_cancelled_request_refuses_source_but_retains_historical_commit(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.source_request(f);self.steer(f,'cancel');self.refused_source(f,req)
                g=self.ready(profile);old,first=self.saved(g);self.steer(g,'cancel');before=self.sqlstate(g)
                out=g.core.execute('commit_memory',dict(old,request_id=str(uuid.uuid4())))
                self.assertTrue(out['durable_committed'],out);self.assertFalse(out['data']['applies_to_active_request']);self.assertEqual(out['receipt_id'],first['receipt_id']);self.assertEqual(before,self.sqlstate(g))

    def test_reset_revokes_mutation_context_without_erasing_known_receipt(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.source_request(f);r=f.core.execute('context_reset',self.reset_request(f));self.assertTrue(r['ok'],r)
                self.refused_source(f,req,'REBASE_REQUIRED')
                g=self.ready(profile);old,first=self.saved(g);r=g.core.execute('context_reset',self.reset_request(g));self.assertTrue(r['ok'],r)
                out=g.core.execute('commit_memory',dict(old,request_id=str(uuid.uuid4())))
                self.assertTrue(out['durable_committed'],out);self.assertEqual(out['receipt_id'],first['receipt_id'])

    def test_injected_failure_rolls_back_source_action_progress_receipt_and_jobs(self):
        for profile in PROFILES:
            for point in ('source_write','after_source_write','after_events','m2_source_action_written','after_jobs','m2_source_before_commit'):
                with self.subTest(profile=profile,point=point):
                    f=self.ready(profile);req=self.source_request(f)
                    def fail(name,core,details):
                        if name==point:raise RuntimeError('simulated bounded source failure')
                    f.core.fault_hook=fail;self.refused_source(f,req);f.core.fault_hook=None
                    self.saved(f,req)

    def test_postcommit_observer_failure_preserves_exact_receipt(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.source_request(f)
                def fail(name,core,details):
                    if name=='m2_source_after_commit':raise RuntimeError('simulated acknowledgement loss')
                f.core.fault_hook=fail;out=f.core.execute('commit_memory',req);f.core.fault_hook=None
                self.assertFalse(out['ok'],out);self.assertTrue(out['durable_committed'],out);self.assert_receipt(f,out)
                before=self.sqlstate(f);again=f.core.execute('commit_memory',dict(req,request_id=str(uuid.uuid4())))
                self.assertTrue(again['ok'],again);self.assertEqual(out['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_source_predicates_keep_boolean_distinct_from_integer(self):
        for value in (True,1):
            with self.subTest(value=value):
                f=self.ready();req=self.source_request(f)
                # Negative malformed content cannot weaken the string predicate by
                # Python truth/equality coercion.
                req['mutations'][0]['content']['summary']=value
                self.refused_source(f,req,'VALIDATION_ERROR')

    def test_source_configuration_change_after_prepare_refuses_ticket(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.source_request(f)
                (f.memory/'config.yaml').write_text('embeddings:\n  mode: auto\n  model: changed-fixture-model\n')
                self.refused_source(f,req,'REBASE_REQUIRED')

    def test_source_context_and_action_identity_fields_reject_bool_aliases(self):
        for key in ('context_generation','expected_observation_revision'):
            with self.subTest(key=key):
                f=self.ready();req=self.source_request(f);req[key]=False
                self.refused_source(f,req,'VALIDATION_ERROR')
        for key in ('intent_revision','record_version','binding_revision','input_revision'):
            with self.subTest(key=key):
                f=self.ready();req=self.source_request(f);req['active_request_ref'][key]=True
                self.refused_source(f,req,'VALIDATION_ERROR')

    def test_current_context_cannot_be_borrowed_from_another_task(self):
        f=self.ready();g=self.ready();req=self.source_request(f,context_id=g.source_context)
        self.refused_source(f,req,'REBASE_REQUIRED')

    def test_source_version_compare_and_swap_remains_enforced(self):
        f=self.ready();req=self.source_request(f);req['mutations'][0].update(action='update',expected_version=1)
        self.refused_source(f,req,'STALE_RECORD')

    def test_source_provider_calls_never_happen_inside_source_transaction(self):
        f=self.ready(provider=True)
        with mock.patch.object(f.core,'_provider_embed',side_effect=AssertionError('provider called while saving')):
            _,out=self.saved(f)
        jobs=self.query(f,'SELECT * FROM pm_jobs WHERE receipt_id=?',(out['receipt_id'],))
        self.assertEqual(next(x['state'] for x in jobs if x['kind']=='embedding'),'queued')
        vm=json.loads(out['data']['persisted_receipt']['validation_manifest_json'])
        self.assertTrue(vm['provider_contract']['embeddings_enabled']);self.assertFalse(vm['provider_contract']['blocked_allowed'])

    def test_replay_can_change_response_budget_and_wait_mode_without_rewriting_source(self):
        f=self.ready();req,first=self.saved(f);before=self.sqlstate(f)
        out=f.core.execute('commit_memory',dict(req,request_id=str(uuid.uuid4()),wait_for='follow_up',budget={'max_bytes':65536}))
        self.assertTrue(out['ok'],out);self.assertTrue(out['replayed']);self.assertEqual(first['receipt_id'],out['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_same_context_survives_unrelated_request_progress_record_increment(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);first_plan=f.source_plan
                second_plan,_=self.reserve(f,typ='source_operation')
                # Both actions are reserved through supported controls before either effect.
                context=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(context['ok'],context)
                f.source_context=context['data']['context_id'];first_req,first=self.saved(f)
                f.source_plan=second_plan;second=self.source_request(f)
                second['mutations'][0]['id']='OTHER-SOURCE';second['output_records']['batch-manifest'][0]['id']='OTHER-SOURCE'
                _,out=self.saved(f,second)
                self.assertEqual(first_req['context_id'],second['context_id'])
                self.assertNotEqual(first['receipt_id'],out['receipt_id'])
                self.assertEqual(self.current(f)['ref']['record_version'],first_req['active_request_ref']['record_version']+2)

    def test_two_source_records_are_bound_to_one_output_without_extra_save(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.source_request(f)
                req['mutations'].append(dict(req['mutations'][0],id='WEEK-SOURCE-2'))
                req['output_records']['batch-manifest'].append({'kind':'task','id':'WEEK-SOURCE-2'})
                _,out=self.saved(f,req);result=out['data']['persisted_operation_result']
                self.assertEqual(len(result['records']),2);self.assertEqual(len(result['follow_up']['job_ids']),4)
                self.assertEqual(len(self.current(f)['actions'][0]['current_evidence'][0]['records']),2)

    def test_typed_nested_reserved_source_predicate_rejects_boolean_number_swap(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile,expected={'summary':'Weekly batch 21–27 September 2026','tags':[{'ready':True}]})
                req=self.source_request(f);req['mutations'][0]['content']['tags']=[{'ready':1}]
                self.refused_source(f,req,'COMPLETION_EVIDENCE_INCOMPLETE')
                req['mutations'][0]['content']['tags']=[{'ready':True}];self.saved(f,req)

    def test_current_action_corruption_refuses_authority_but_preserves_historical_commit(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req,first=self.saved(f)
                # Explicit negative corruption: no synthetic receipt or authority is created.
                CaptureTests().mutate_db(f,'UPDATE pm_request_actions SET payload_sha256=? WHERE action_id=?',('0'*64,req['action_id']))
                before=self.sqlstate(f);out=f.core.execute('commit_memory',dict(req,request_id=str(uuid.uuid4())))
                self.assertFalse(out['ok'],out);self.assertTrue(out['durable_committed'],out)
                self.assertEqual(out['receipt_id'],first['receipt_id']);self.assertEqual(out['data']['persisted_operation_result'],first['data']['persisted_operation_result'])
                self.assertFalse(out['data']['applies_to_active_request']);self.assertFalse(out['data']['current_action_authorized']);self.assertEqual(before,self.sqlstate(f))

    def test_offline_unknown_publication_resolves_only_original_operation(self):
        f=self.ready('offline-copy');req=self.source_request(f);reached=[]
        # The native stage publishes through atomic replacement, not the old
        # streamed-copy helper. Inject at that same physical publication cut.
        def uncertain(name,core,details):
            if name=='offline_after_replace' and details['original_path']==str(f.db):
                reached.append(name);raise OSError('simulated lost publication acknowledgement')
        f.core.fault_hook=uncertain
        try:out=f.core.execute('commit_memory',req)
        finally:f.core.fault_hook=None
        self.assertEqual(reached,['offline_after_replace'])
        self.assertFalse(out['ok'],out);self.assertEqual(out['commit_state'],'unknown');self.assertIsNone(out['durable_committed'])
        before=self.sqlstate(f);again=f.core.execute('commit_memory',dict(req,request_id=str(uuid.uuid4())))
        self.assertTrue(again['ok'],again);self.assertTrue(again['durable_committed']);self.assertTrue(again['replayed']);self.assertEqual(before,self.sqlstate(f))

    def test_deadline_expired_before_atomic_commit_rolls_back_every_plane(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.source_request(f)
                def expiry(name,core,details):
                    if name=='m2_source_before_commit':core.deadline=time.monotonic()-1
                f.core.fault_hook=expiry;self.refused_source(f,req,'STORAGE_BUSY');f.core.fault_hook=None
                self.saved(f,req)

    def test_trusted_approval_callback_cannot_extend_original_source_deadline(self):
        f=self.ready();req=self.source_request(f,deadline_ms=1)
        # A slow, trusted callback is not a source of extra deadline budget.
        def approved(item,actor):
            time.sleep(.015);f.core.deadline=time.monotonic()+100
            return None
        f.core.approval_attestor=approved
        self.refused_source(f,req,'STORAGE_BUSY')

    def test_configuration_changes_during_source_acceptance_roll_back(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.source_request(f)
                def change(name,core,details):
                    if name=='after_source_write':(f.memory/'config.yaml').write_text('embeddings:\n  mode: off\n  model: another-model\n')
                f.core.fault_hook=change;self.refused_source(f,req,'STALE_DURING_PREPARE')

    def test_fresh_process_replays_original_source_without_input_attestor(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req,first=self.saved(f);before=self.sqlstate(f)
                out=self.invoke_child(f,'commit_memory',dict(req,request_id=str(uuid.uuid4())))
                self.assertTrue(out['ok'],out);self.assertTrue(out['replayed']);self.assertEqual(out['receipt_id'],first['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_inline_workers_finish_committed_work_without_second_source_operation(self):
        for profile in PROFILES:
            for provider in (False,True):
                with self.subTest(profile=profile,provider=provider):
                    f=self.ready(profile,provider=provider);req=self.source_request(f,wait_for='follow_up',deadline_ms=30000)
                    _,out=self.saved(f,req)
                    rows=self.query(f,'SELECT * FROM pm_jobs WHERE receipt_id=?',(out['receipt_id'],))
                    for row in rows:
                        self.assertEqual(row['state'],'blocked' if row['kind']=='embedding' and not provider else 'succeeded',out)
                    self.assertEqual(self.query(f,'SELECT count(*) n FROM pm_commits WHERE operation_id=?',(req['operation_id'],))[0]['n'],1)
                    self.assertEqual(len(self.query(f,'SELECT * FROM pm_versions WHERE operation_id=?',(req['operation_id'],))),2)
                    self.assertEqual(self.current(f)['request']['lifecycle'],'active')

    def test_source_follow_up_publishes_exact_payload_three_checkpoint(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile)
                payload=full_recovery.FullRecoveryTests().checkpoint_request(f)['payload']
                req=self.source_request(f,continuity_update={'checkpoint':payload},wait_for='follow_up',deadline_ms=30000)
                _,out=self.saved(f,req)
                job=self.query(f,"SELECT * FROM pm_jobs WHERE receipt_id=? AND kind='continuity_delivery'",(out['receipt_id'],))[0]
                self.assertEqual(job['state'],'succeeded',json.loads(job['result_json']))
                state=self.query(f,'SELECT * FROM pm_task_state WHERE task_run_id=?',(f.identity['task_run_id'],),plane='continuity')[0]
                cp=self.query(f,'SELECT * FROM checkpoints WHERE checkpoint_id=?',(state['last_checkpoint_id'],),plane='continuity')[0]
                stored=json.loads(cp['payload_json']);self.assertEqual(stored['payload_version'],3)
                self.assertEqual(stored['active_request_ref'],payload['active_request_ref'])
                self.assertEqual(stored['objective'],payload['objective'])
                self.assertEqual(self.current(f)['ref']['record_version'],payload['active_request_ref']['record_version']+1)
                self.assertEqual(self.current(f)['request']['lifecycle'],'active')
