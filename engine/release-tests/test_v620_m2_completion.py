# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Completion and service integration on disposable request-bound stores."""
import copy
import json
import uuid
from test_v620_m1 import M1Fixture
from test_v620_m2_source_commit import SourceCommitTests
from test_v620_m2_actions import PROFILES
from test_v620_m2_capture import CaptureTests


class CompletionTests(M1Fixture):
    for _name,_fn in vars(SourceCommitTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def drain(self,f,receipt):
        out=f.core.execute('jobs_run',self.request(f,receipt_id=receipt,max_jobs=20,deadline_ms=30000))
        self.assertTrue(out['ok'],out)
        return out

    def complete_request(self,f):
        return self.request(f,context_id=f.source_context)

    def completion_fixture(self,profile='local-direct'):
        f=self.ready(profile);_,saved=self.saved(f)
        self.drain(f,saved['receipt_id'])
        return f,saved

    def test_source_complete_does_not_itself_complete_request(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,saved=self.completion_fixture(profile)
                self.assertEqual(self.current(f)['request']['lifecycle'],'active')
                out=f.core.execute('resume_task',self.resume_request(f))
                self.assertTrue(out['ok'],out);self.assertEqual(out['data']['completion_state'],'unverified')

    def test_completion_waits_for_own_final_inventory_then_readonly_verifies(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,saved=self.completion_fixture(profile);q=self.complete_request(f)
                out=f.core.execute('request_complete',q);self.assertTrue(out['ok'],out)
                self.assertTrue(out['durable_committed']);self.assertEqual(out['data']['completion_state'],'completion_pending')
                before=self.sqlstate(f);read=f.core.execute('resume_task',self.resume_request(f))
                self.assertTrue(read['ok'],read);self.assertEqual(read['data']['completion_state'],'completion_pending')
                self.assertEqual(before,self.sqlstate(f))
                self.drain(f,out['receipt_id']);before=self.sqlstate(f)
                for _ in range(3):
                    read=f.core.execute('resume_task',self.resume_request(f));self.assertTrue(read['ok'],read)
                    self.assertEqual(read['data']['completion_state'],'completed',read)
                    self.assertFalse(read['data']['mutation_ready'])
                self.assertEqual(before,self.sqlstate(f))

    def test_incomplete_source_followup_refuses_completion(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);self.saved(f);before=self.sqlstate(f)
                out=f.core.execute('request_complete',self.complete_request(f))
                self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_completion_identical_retry_preserves_receipt_and_revisions(self):
        f,_=self.completion_fixture();q=self.complete_request(f)
        out=f.core.execute('request_complete',q);self.assertTrue(out['ok'],out)
        before=self.sqlstate(f);retry=f.core.execute('request_complete',dict(q,request_id=str(uuid.uuid4())))
        self.assertTrue(retry['ok'],retry);self.assertEqual(out['receipt_id'],retry['receipt_id'])
        self.assertEqual(before,self.sqlstate(f))

    def test_newer_input_before_acceptance_prevents_completion(self):
        f,_=self.completion_fixture();q=self.complete_request(f)
        CaptureTests().observe(f);before=self.sqlstate(f)
        out=f.core.execute('request_complete',q);self.assertFalse(out['ok'],out)
        self.assertEqual(before,self.sqlstate(f))

    def test_stale_request_cannot_complete_with_old_receipt(self):
        f,_=self.completion_fixture();q=self.complete_request(f)
        self.steer(f,'revise');before=self.sqlstate(f)
        out=f.core.execute('request_complete',q);self.assertFalse(out['ok'],out)
        self.assertEqual(before,self.sqlstate(f))

    def test_completion_observer_failure_preserves_historical_receipt(self):
        f,_=self.completion_fixture();q=self.complete_request(f)
        def fail(name,core,details):
            if name=='m2_completion_after_commit':raise RuntimeError('lost completion acknowledgement')
        f.core.fault_hook=fail;out=f.core.execute('request_complete',q);f.core.fault_hook=None
        self.assertFalse(out['ok'],out);self.assertTrue(out['durable_committed'],out)
        retry=f.core.execute('request_complete',dict(q,request_id=str(uuid.uuid4())))
        self.assertTrue(retry['ok'],retry);self.assertEqual(out['receipt_id'],retry['receipt_id'])

    def test_worker_requires_explicit_inventory_and_cannot_take_foreign_jobs(self):
        f=self.ready();_,saved=self.saved(f)
        before=self.sqlstate(f);out=f.core.execute('jobs_run',self.request(f,max_jobs=20))
        self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))
        out=f.core.execute('jobs_run',self.request(f,receipt_id='RCPT-'+str(uuid.uuid4()),max_jobs=20))
        self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_operation_status_observes_original_source_identity(self):
        f=self.ready();q,saved=self.saved(f);before=self.sqlstate(f)
        out=f.core.execute('operation_status',self.request(f,operation_id=q['operation_id']))
        self.assertTrue(out['ok'],out);self.assertEqual(out['receipt_id'],saved['receipt_id'])
        self.assertTrue(out['durable_committed'],out);self.assertEqual(before,self.sqlstate(f))

    def test_missing_final_job_cannot_report_complete(self):
        f,_=self.completion_fixture();out=f.core.execute('request_complete',self.complete_request(f));self.assertTrue(out['ok'],out)
        self.drain(f,out['receipt_id'])
        CaptureTests().mutate_db(f,"DELETE FROM pm_jobs WHERE receipt_id=? AND kind='projection_refresh'",(out['receipt_id'],))
        read=f.core.execute('resume_task',self.resume_request(f))
        self.assertFalse(read['ok'],read);self.assertNotEqual(read['data'].get('completion_state'),'completed')

    def test_status_checks_completion_without_creating_followup_jobs(self):
        f,_=self.completion_fixture();out=f.core.execute('request_complete',self.complete_request(f));self.assertTrue(out['ok'],out)
        self.drain(f,out['receipt_id']);before=self.sqlstate(f)
        observed=self.status(f)
        self.assertTrue(observed['ok'],observed);self.assertEqual(observed['data']['completion_state'],'completed')
        self.assertEqual(before,self.sqlstate(f))

    def test_closed_task_requires_fresh_completed_request(self):
        f,_=self.completion_fixture()
        q=self.request(f,context_id=f.source_context,expected_status='active')
        bad=f.core.execute('task_close',q);self.assertFalse(bad['ok'],bad)
        out=f.core.execute('request_complete',self.complete_request(f));self.assertTrue(out['ok'],out)
        self.drain(f,out['receipt_id'])
        q=self.request(f,context_id=f.source_context,expected_status='active')
        closed=f.core.execute('task_close',q);self.assertTrue(closed['ok'],closed)
        self.assertTrue(closed['durable_committed'],closed)
        self.assertEqual(self.task(f)['status'],'closed')

    def test_revise_after_completion_is_active_again_and_old_receipt_cannot_finish_it(self):
        f,_=self.completion_fixture();old=self.complete_request(f);out=f.core.execute('request_complete',old)
        self.assertTrue(out['ok'],out);self.drain(f,out['receipt_id'])
        CaptureTests().observe(f)
        body=CaptureTests().body(f,rid=f.active_request_id)
        body['date_scope'].update(start='2026-09-28',end='2026-10-04',source_wording='28 September to 4 October')
        revision=CaptureTests().capture_request(f,mode='revise',rid=f.active_request_id,body=body)
        new=f.core.execute('request_capture',revision);self.assertTrue(new['ok'],new)
        self.assertEqual(self.current(f)['request']['lifecycle'],'active')
        before=self.sqlstate(f);replay=f.core.execute('request_complete',dict(old,request_id=str(uuid.uuid4())))
        self.assertTrue(replay['durable_committed'],replay);self.assertFalse(replay['data']['completion_verified'])
        self.assertEqual(before,self.sqlstate(f))

    def acceptance_fixture(self):
        f=self.fresh_captured();CaptureTests().observe(f)
        body=CaptureTests().body(f,rid=f.active_request_id)
        body['required_outputs']=[]
        body['completion_conditions']=[{'condition_id':'user-reviewed','validator':'user_acceptance','expected':{'decision':'reviewed'}}]
        q=CaptureTests().capture_request(f,mode='revise',rid=f.active_request_id,body=body)
        out=f.core.execute('request_capture',q);self.assertTrue(out['ok'],out)
        self.adapter(f)
        ready=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(ready['ok'],ready)
        f.source_context=ready['data']['context_id'];return f

    def acceptance_adapter(self,f,*,change=False):
        def attest(challenge):
            return {'challenge_sha256':f.module.digest(challenge),'accepted_condition_ids':['user-reviewed'],
                    'acceptance_id':'independent-user-decision-1','evidence_sha256':('a' if change and challenge['phase']=='final' else 'b')*64}
        f.core.request_acceptance_attestor={'adapter_id':'synthetic-user-acceptance','source_sha256':'d'*64,'attest':attest}

    def test_acceptance_only_request_needs_independent_exact_user_decision(self):
        f=self.acceptance_fixture();q=self.complete_request(f)
        before=self.sqlstate(f);bad=f.core.execute('request_complete',q)
        self.assertFalse(bad['ok'],bad);self.assertEqual(before,self.sqlstate(f))
        self.acceptance_adapter(f);out=f.core.execute('request_complete',q);self.assertTrue(out['ok'],out)
        self.assertFalse(out['data']['external_action_authorized'])
        self.drain(f,out['receipt_id']);read=f.core.execute('resume_task',self.resume_request(f))
        self.assertTrue(read['ok'],read);self.assertEqual(read['data']['completion_state'],'completed')
        del f.core.request_acceptance_attestor
        read=f.core.execute('resume_task',self.resume_request(f))
        self.assertNotEqual(read['data']['completion_state'],'completed')

    def test_changed_user_acceptance_between_reads_cannot_complete(self):
        f=self.acceptance_fixture();self.acceptance_adapter(f,change=True)
        before=self.sqlstate(f);out=f.core.execute('request_complete',self.complete_request(f))
        self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_model_supplied_acceptance_is_not_a_trusted_capability(self):
        f=self.acceptance_fixture();q=self.complete_request(f)
        q['request_acceptance_attestor']={'accepted':True}
        before=self.sqlstate(f);out=f.core.execute('request_complete',q)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'VALIDATION_ERROR')
        self.assertEqual(before,self.sqlstate(f))

    def test_artifact_does_not_supply_the_separate_required_user_acceptance(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);cap=CaptureTests();cap.observe(f);body=cap.body(f,rid=f.active_request_id)
                body['required_outputs']=['batch-manifest'];body['completion_conditions']=[
                    {'condition_id':'batch-correct','validator':'manifest_fields_equal','output_id':'batch-manifest','expected':{'week':'21-27 September'}},
                    {'condition_id':'user-reviewed','validator':'user_acceptance','output_id':'batch-manifest','expected':{'decision':'reviewed'}}]
                out=f.core.execute('request_capture',cap.capture_request(f,mode='revise',rid=f.active_request_id,body=body));self.assertTrue(out['ok'],out)
                plan,_=self.reserve(f);_,proof=self.artifact(f,plan)
                out=f.core.execute('request_progress',self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[proof],complete=['batch-manifest']));self.assertTrue(out['ok'],out)
                self.drain(f,out['receipt_id']);self.adapter(f)
                ready=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(ready['ok'],ready);f.source_context=ready['data']['context_id']
                q=self.complete_request(f);before=self.sqlstate(f);bad=f.core.execute('request_complete',q)
                self.assertFalse(bad['ok'],bad);self.assertEqual(before,self.sqlstate(f))
                self.acceptance_adapter(f);done=f.core.execute('request_complete',q);self.assertTrue(done['ok'],done);self.drain(f,done['receipt_id'])
                read=f.core.execute('resume_task',self.resume_request(f));self.assertEqual(read['data']['completion_state'],'completed',read)

    def test_exact_source_version_condition_cannot_be_satisfied_by_other_or_boolean_version(self):
        for profile in PROFILES:
            for version in (1,2,True):
                with self.subTest(profile=profile,version=version,type=type(version).__name__):
                    f=self.fresh_captured(profile);cap=CaptureTests();cap.observe(f);body=cap.body(f,rid=f.active_request_id)
                    body['required_outputs']=['batch-manifest'];body['completion_conditions']=[
                        {'condition_id':'source-version','validator':'record_version','output_id':'batch-manifest','expected':{'kind':'task','id':'WEEK-SOURCE','version':version}},
                        {'condition_id':'source-followup','validator':'receipt_complete','output_id':'batch-manifest','expected':{'embeddings':'disabled_allowed'}}]
                    out=f.core.execute('request_capture',cap.capture_request(f,mode='revise',rid=f.active_request_id,body=body));self.assertTrue(out['ok'],out)
                    f.source_plan,_=self.reserve(f,typ='source_operation');self.adapter(f)
                    ready=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(ready['ok'],ready);f.source_context=ready['data']['context_id']
                    _,saved=self.saved(f);self.drain(f,saved['receipt_id'])
                    q=self.complete_request(f);before=self.sqlstate(f);out=f.core.execute('request_complete',q)
                    if type(version) is int and version==1:
                        self.assertTrue(out['ok'],out);self.drain(f,out['receipt_id']);read=f.core.execute('resume_task',self.resume_request(f))
                        self.assertEqual(read['data']['completion_state'],'completed',read)
                    else:
                        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'COMPLETION_EVIDENCE_INCOMPLETE');self.assertEqual(before,self.sqlstate(f))
