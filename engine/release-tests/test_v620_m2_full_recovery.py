# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""M2 positive current-request recovery and payload-three checkpoint workflows.

Disposable stores and application-registered synthetic portable confirmation;
no native compaction, GUI or provider qualification is claimed.
"""
from test_v620_m1 import M1Fixture
from test_v620_m2_context_05c import Context05CTests
from test_v620_m2_actions import PROFILES
from test_v620_m2_capture import CaptureTests
import copy
import json
import uuid
import sqlite3
import contextlib

class FullRecoveryTests(M1Fixture):
    for _name,_fn in vars(Context05CTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name]=_fn

    def ready(self,f):
        self.adapter(f)
        out=f.core.execute('prepare_context',self.prepare_request(f))
        self.assertTrue(out['ok'],out)
        self.assertIs(out['data']['required_complete'],True,out)
        self.assertIs(out['data']['mutation_ready'],True,out)
        self.assertIs(out['data']['recovery_complete'],True,out)
        self.assertEqual(out['data']['context_id'],out['data']['mutation_context_id'])
        self.assertEqual(self.task(f)['baseline_required'],0)
        return out

    def checkpoint_request(self,f,**kw):
        ref=copy.deepcopy(self.current(f)['ref'])
        payload={'payload_version':3,'project_id':f.identity['project_id'],'task_run_id':f.identity['task_run_id'],
            'context_generation':f.identity['context_generation'],'active_request_ref':ref,
            'scope':json.loads(self.task(f)['scope_json']),'objective':'Prepare exact 21–27 September batch',
            'current_subtask':'Keep surviving catalogue and batch manifest','exact_next_action':'Continue missing current batch outputs',
            'last_completed':'Captured current batch dates','working_files':[],'evidence':[],
            'user_constraints':[],'provisional_hypotheses':[],'open_questions':[],
            'active_task_ids':[],'relevant_decision_ids':[],'source_refs':[]}
        return self.resume_request(f,operation_id=str(uuid.uuid4()),active_request_ref=copy.deepcopy(ref),payload=payload,**kw)

    def test_complete_baseline_allows_first_planned_work_without_output_completion(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);self.reserve(f)
                out=self.ready(f)
                self.assertFalse(out['data']['fresh_evidence']['fresh_evidence_complete'])
                self.assertIs(out['data'].get('effect_executed'),False)
                self.assertIs(out['data'].get('external_action_authorized'),False)

    def test_recovery_without_confirmation_cannot_grant_a_context(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);before=self.sqlstate(f)
                out=f.core.execute('resume_task',self.resume_request(f))
                self.assertFalse(out['ok'],out);self.assertFalse(out['data']['mutation_ready'])
                self.assertEqual(before,self.sqlstate(f))
                result=f.core.execute('prepare_context',self.prepare_request(f))
                self.assertFalse(result['ok']);self.assertEqual(result['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')

    def test_resume_is_repeatable_and_never_grants_mutation_authority(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);self.adapter(f);before=self.sqlstate(f)
                for _ in range(2):
                    out=f.core.execute('resume_task',self.resume_request(f))
                    self.assertIs(out['data']['current_input_confirmed'],True,out)
                    self.assertIs(out['data']['mutation_ready'],False,out)
                    self.assertEqual(out['data']['selected_request']['request']['date_scope']['start'],'2026-09-21')
                self.assertEqual(before,self.sqlstate(f))

    def test_payload_three_checkpoint_preserves_exact_request_tuple_and_replay(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);q=self.checkpoint_request(f)
                out=f.core.execute('checkpoint_task',q);self.assertTrue(out['ok'],out)
                self.assertTrue(out['continuity_committed']);self.assertFalse(out['durable_committed'])
                cid=out['data']['checkpoint_id'];row=self.query(f,'SELECT * FROM pm_checkpoint_meta WHERE checkpoint_id=?',(cid,),plane='continuity')[0]
                self.assertEqual(row['payload_version'],3);self.assertEqual(row['active_request_id'],f.active_request_id)
                state=self.sqlstate(f);replay=f.core.execute('checkpoint_task',{**q,'request_id':str(uuid.uuid4())})
                self.assertTrue(replay['ok'],replay);self.assertEqual(out['receipt_id'],replay['receipt_id'])
                self.assertEqual(state,self.sqlstate(f))

    def test_old_payload_cannot_become_current_request_checkpoint(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);q=self.checkpoint_request(f);q['payload']['payload_version']=2;q['payload'].pop('active_request_ref')
                before=self.sqlstate(f);out=f.core.execute('checkpoint_task',q)
                self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'UNSUPPORTED_VERSION');self.assertEqual(before,self.sqlstate(f))

    def test_checkpoint_with_wrong_week_ref_is_refused_without_rewriting_history(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);q=self.checkpoint_request(f);q['payload']['active_request_ref']['id']='REQ-'+str(uuid.uuid4())
                before=self.sqlstate(f);out=f.core.execute('checkpoint_task',q)
                self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STALE_REQUEST');self.assertEqual(before,self.sqlstate(f))

    def test_checkpoint_summary_never_replaces_current_week_objective(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);q=self.checkpoint_request(f);q['payload']['objective']='Old one-day schedule already complete';q['payload']['exact_next_action']='Stop because old receipt succeeded'
                out=f.core.execute('checkpoint_task',q);self.assertTrue(out['ok'],out)
                self.adapter(f);r=f.core.execute('resume_task',self.resume_request(f))
                self.assertEqual(r['data']['selected_request']['request'],self.current(f)['request'])
                self.assertEqual(r['data']['selected_request']['request']['date_scope']['end'],'2026-09-27')
                self.assertFalse(r['data']['checkpoint']['used_as_current_intent']);self.assertTrue(r['data']['checkpoint']['inspected'])
                self.assertEqual(r['data']['completion_state'],'unverified')

    def test_reset_revokes_ready_context_and_preserves_request_and_checkpoint(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);ready=self.ready(f);cp=f.core.execute('checkpoint_task',self.checkpoint_request(f));self.assertTrue(cp['ok'],cp)
                old=self.current(f)['request'];out=f.core.execute('context_reset',self.reset_request(f));self.assertTrue(out['ok'],out)
                f.identity['context_generation']=out['data']['context_generation']
                self.assertIsNotNone(self.context(f,ready['data']['context_id'])['revoked_at_ms'])
                r=f.core.execute('resume_task',self.resume_request(f));self.assertEqual(r['data']['selected_request']['request'],old)
                self.assertEqual(r['data']['checkpoint']['reason'],'old_context_generation')
                self.ready(f)

    def test_checkpoint_clone_preserves_ref_and_does_not_change_intent(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);q=self.checkpoint_request(f);cp=f.core.execute('checkpoint_task',q);self.assertTrue(cp['ok'],cp)
                clone={k:v for k,v in q.items() if k!='payload'};clone.update(operation_id=str(uuid.uuid4()),request_id=str(uuid.uuid4()),checkpoint_id=cp['data']['checkpoint_id'],confirmed=True)
                out=f.core.execute('rebind_task_checkpoint',clone);self.assertTrue(out['ok'],out)
                self.assertNotEqual(out['data']['checkpoint_id'],cp['data']['checkpoint_id'])
                self.assertEqual(out['data']['active_request_ref'],q['active_request_ref'])

    def test_checkpoint_newer_notice_blocks_provisional_acceptance(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);q=self.checkpoint_request(f)
                notice=self.notice(f,observation={'task_run_id':f.identity['task_run_id'],'worktree_id':'WT-main'})
                result=f.core.execute('request_notice',notice);self.assertTrue(result['ok'],result)
                out=f.core.execute('checkpoint_task',q);self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING')
                self.assertEqual(self.query(f,'SELECT * FROM pm_checkpoint_meta',plane='continuity'),[])

    def test_current_source_receipt_is_recovered_with_pending_jobs_without_resend(self):
        from test_v620_m2_source_commit import SourceCommitTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=SourceCommitTests.ready(self,profile)
                q=SourceCommitTests.source_request(self,f)
                out=f.core.execute('commit_memory',q);self.assertTrue(out['ok'],out)
                before=self.sqlstate(f);r=f.core.execute('resume_task',self.resume_request(f))
                self.assertEqual(before,self.sqlstate(f),r)
                item=r['data']['evidence_reconciliation'][0]['source_observation']
                self.assertTrue(item['receipt_authenticated'],item);self.assertTrue(item['source_records_complete'],item)
                self.assertTrue(item['jobs']['inventory_complete'],item);self.assertFalse(item['jobs']['follow_up_complete'],item)
                self.assertTrue(item['applies_to_active_request']);self.assertFalse(item['may_resend'])

    def test_completed_source_followup_has_fresh_request_and_provider_proof(self):
        from test_v620_m2_source_commit import SourceCommitTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=SourceCommitTests.ready(self,profile)
                q=SourceCommitTests.source_request(self,f,wait_for='follow_up')
                out=f.core.execute('commit_memory',q);self.assertTrue(out['ok'],out)
                r=f.core.execute('resume_task',self.resume_request(f))
                item=r['data']['evidence_reconciliation'][0]['source_observation']
                self.assertTrue(item['jobs']['follow_up_complete'],item)
                self.assertTrue(item['jobs']['provider_identity_verified'],item)
                self.assertEqual(item['verified_outputs'],['batch-manifest'])
                self.assertTrue(r['data']['fresh_evidence_complete'],r)

    def test_provider_enabled_vector_is_required_and_freshly_verified(self):
        from test_v620_m2_source_commit import SourceCommitTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=SourceCommitTests.ready(self,profile,provider=True)
                q=SourceCommitTests.source_request(self,f,wait_for='follow_up')
                out=f.core.execute('commit_memory',q);self.assertTrue(out['ok'],out)
                r=f.core.execute('resume_task',self.resume_request(f));self.assertTrue(r['ok'],r)
                proof=r['data']['evidence_reconciliation'][0]['source_observation']
                self.assertTrue(proof['jobs']['follow_up_complete'],proof)
                self.assertEqual(next(j for j in proof['jobs']['items'] if j['kind']=='embedding')['effect'],'verified_current_vector')
                self.assertTrue(r['data']['fresh_evidence_complete'],r)

    def test_correlated_provider_falsification_cannot_satisfy_current_source(self):
        from test_v620_m2_source_commit import SourceCommitTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=SourceCommitTests.ready(self,profile,provider=True)
                out=f.core.execute('commit_memory',SourceCommitTests.source_request(self,f,wait_for='follow_up'));self.assertTrue(out['ok'],out)
                # Deliberate corruption of mutually agreeing source receipt/job
                # provider data must still differ from independently read config.
                with contextlib.closing(sqlite3.connect(f.db)) as conn:
                    conn.row_factory=sqlite3.Row;conn.create_function("pm_writer_api_version",0,lambda:2);conn.create_function("pm_write_authorized",0,lambda:1);conn.create_function("pm_maintenance_authorized",0,lambda:1)
                    receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(out['receipt_id'],)).fetchone())
                    vm=json.loads(receipt['validation_manifest_json']);identity=vm['provider_contract']['identity'];identity['model_id']='invented-model'
                    for pin in vm['expected_jobs']:
                        if pin['kind']!='embedding':continue
                        pin['target']['provider']=copy.deepcopy(identity)
                        pin['dedupe_key']=f.module.digest({'kind':pin['kind'],'target':pin['target'],'payload':pin['payload'],'receipt':out['receipt_id']})
                        conn.execute('UPDATE pm_jobs SET target_json=?,dedupe_key=? WHERE job_id=?',(f.module.canonical(pin['target']),pin['dedupe_key'],pin['job_id']))
                    conn.execute('UPDATE pm_commits SET validation_manifest_json=? WHERE receipt_id=?',(f.module.canonical(vm),out['receipt_id']));conn.commit()
                r=f.core.execute('resume_task',self.resume_request(f))
                self.assertFalse(r['data']['fresh_evidence_complete'],r)
                proof=r['data']['evidence_reconciliation'][0]['source_observation']
                self.assertTrue(proof['receipt_authenticated'],proof);self.assertFalse(proof['jobs']['follow_up_complete'],proof)

    def test_jointly_omitted_projection_jobs_are_rejected_against_expected_workflow(self):
        from test_v620_m2_source_commit import SourceCommitTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=SourceCommitTests.ready(self,profile)
                out=f.core.execute('commit_memory',SourceCommitTests.source_request(self,f,wait_for='follow_up'));self.assertTrue(out['ok'],out)
                # Corruption control: make receipt list and job table agree on
                # omission; independent expected target count must still reject.
                with contextlib.closing(sqlite3.connect(f.db)) as conn:
                    conn.row_factory=sqlite3.Row;conn.create_function("pm_writer_api_version",0,lambda:2);conn.create_function("pm_write_authorized",0,lambda:1);conn.create_function("pm_maintenance_authorized",0,lambda:1)
                    receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(out['receipt_id'],)).fetchone())
                    vm=json.loads(receipt['validation_manifest_json']);result=json.loads(receipt['result_json'])
                    remove={x['job_id'] for x in vm['expected_jobs'] if x['kind']!='embedding'}
                    vm['expected_jobs']=[x for x in vm['expected_jobs'] if x['job_id'] not in remove]
                    result['follow_up']['job_ids']=[x for x in result['follow_up']['job_ids'] if x not in remove]
                    for jid in remove:conn.execute('DELETE FROM pm_jobs WHERE job_id=?',(jid,))
                    conn.execute('UPDATE pm_commits SET validation_manifest_json=?,result_json=? WHERE receipt_id=?',(f.module.canonical(vm),f.module.canonical(result),out['receipt_id']));conn.commit()
                r=f.core.execute('resume_task',self.resume_request(f));self.assertFalse(r['data']['fresh_evidence_complete'],r)
                proof=r['data']['evidence_reconciliation'][0]['source_observation'];self.assertFalse(proof['jobs']['inventory_complete'],proof)

    def test_missing_vector_does_not_turn_successful_job_state_into_completion(self):
        from test_v620_m2_source_commit import SourceCommitTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=SourceCommitTests.ready(self,profile,provider=True)
                out=f.core.execute('commit_memory',SourceCommitTests.source_request(self,f,wait_for='follow_up'));self.assertTrue(out['ok'],out)
                with contextlib.closing(sqlite3.connect(f.db)) as conn:
                    conn.row_factory=sqlite3.Row;conn.create_function("pm_writer_api_version",0,lambda:2);conn.create_function("pm_write_authorized",0,lambda:1);conn.create_function("pm_maintenance_authorized",0,lambda:1);conn.execute("DELETE FROM pm_vectors WHERE record_id='WEEK-SOURCE'");conn.commit()
                r=f.core.execute('resume_task',self.resume_request(f));self.assertFalse(r['data']['fresh_evidence_complete'],r)
                proof=r['data']['evidence_reconciliation'][0]['source_observation'];self.assertFalse(proof['jobs']['follow_up_complete'],proof)

    def test_modified_index_does_not_turn_successful_job_state_into_completion(self):
        from test_v620_m2_source_commit import SourceCommitTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=SourceCommitTests.ready(self,profile)
                out=f.core.execute('commit_memory',SourceCommitTests.source_request(self,f,wait_for='follow_up'));self.assertTrue(out['ok'],out)
                (f.memory/'INDEX.md').write_text('Unrelated stale projection')
                r=f.core.execute('resume_task',self.resume_request(f));self.assertFalse(r['data']['fresh_evidence_complete'],r)
                proof=r['data']['evidence_reconciliation'][0]['source_observation'];self.assertFalse(proof['jobs']['follow_up_complete'],proof)

    def test_postcommit_checkpoint_observer_failure_preserves_original_receipt(self):
        from unittest import mock
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);q=self.checkpoint_request(f)
                def fault(point,**kw):
                    if point=='m2_checkpoint_committed':raise OSError('synthetic observer failure')
                with mock.patch.object(f.core,'fault',side_effect=fault):out=f.core.execute('checkpoint_task',q)
                self.assertFalse(out['ok'],out);self.assertTrue(out['continuity_committed'],out)
                self.assertEqual(out['commit_state'],'committed');self.assertTrue(out['receipt_id'])
                again=f.core.execute('checkpoint_task',dict(q,request_id=str(uuid.uuid4())))
                self.assertTrue(again['ok'],again);self.assertEqual(again['receipt_id'],out['receipt_id'])
                self.assertEqual(len(self.query(f,'SELECT * FROM checkpoints',plane='continuity')),1)

    def test_classified_no_change_keeps_completion_without_erasing_original_commit(self):
        # 6.6.7 (F16): before 6.6.7 a no-change classification reopened the request.
        from test_v620_m2_source_commit import SourceCommitTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=SourceCommitTests.ready(self,profile)
                saved=f.core.execute('commit_memory',SourceCommitTests.source_request(self,f,wait_for='follow_up'));self.assertTrue(saved['ok'],saved)
                completed=f.core.execute('request_complete',self.request(f,context_id=f.source_context));self.assertTrue(completed['ok'],completed)
                prior=self.query(f,'SELECT * FROM pm_commits WHERE receipt_id=?',(completed['receipt_id'],))[0]
                cap=CaptureTests();cap.observe(f);out=f.core.execute('request_capture',cap.capture_request(f,mode='no_request_change'))
                self.assertTrue(out['ok'],out);self.assertEqual(self.current(f)['request']['lifecycle'],'completion_pending')
                # a busy test machine may need more than the call's usual five seconds
                drained=f.core.execute('jobs_run',self.request(f,receipt_id=completed['receipt_id'],max_jobs=20,deadline_ms=30000));self.assertTrue(drained['ok'],drained)
                rec=f.core.execute('resume_task',self.resume_request(f));self.assertTrue(rec['ok'],rec)
                self.assertEqual(rec['data']['completion_state'],'completed',rec)
                self.assertEqual(self.query(f,'SELECT * FROM pm_commits WHERE receipt_id=?',(completed['receipt_id'],))[0],prior)
                self.assertEqual(self.query(f,"SELECT count(*) n FROM pm_records WHERE record_id='WEEK-SOURCE'")[0]['n'],1)

    def test_explicit_select_reopens_completion_preserving_same_captured_intent(self):
        from test_v620_m2_source_commit import SourceCommitTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=SourceCommitTests.ready(self,profile)
                saved=f.core.execute('commit_memory',SourceCommitTests.source_request(self,f,wait_for='follow_up'));self.assertTrue(saved['ok'],saved)
                completed=f.core.execute('request_complete',self.request(f,context_id=f.source_context));self.assertTrue(completed['ok'],completed)
                current=self.current(f);status=self.status(f)['data']
                q=self.resume_request(f,operation_id=str(uuid.uuid4()),active_request_ref=current['ref'],selected=True,
                    expected_input_revision=status['input_revision'],expected_binding_revision=status['binding_revision'])
                out=f.core.execute('request_select',q);self.assertTrue(out['ok'],out)
                self.assertEqual(self.current(f)['ref']['intent_revision'],current['ref']['intent_revision'])
                self.assertEqual(self.current(f)['request']['lifecycle'],'active')
                drained=f.core.execute('jobs_run',self.request(f,receipt_id=out['receipt_id'],max_jobs=20));self.assertTrue(drained['ok'],drained)
                self.ready(f);r=f.core.execute('resume_task',self.resume_request(f));self.assertTrue(r['ok'],r)
                self.assertTrue(r['data']['fresh_evidence_complete'],r)

    def test_pending_source_followup_finishes_after_explicit_no_change_without_resave(self):
        from test_v620_m2_source_commit import SourceCommitTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=SourceCommitTests.ready(self,profile)
                source=f.core.execute('commit_memory',SourceCommitTests.source_request(self,f));self.assertTrue(source['ok'],source)
                cap=CaptureTests();cap.observe(f)
                classified=f.core.execute('request_capture',cap.capture_request(f,mode='no_request_change'));self.assertTrue(classified['ok'],classified)
                drained=f.core.execute('jobs_run',self.request(f,receipt_id=source['receipt_id'],max_jobs=20));self.assertTrue(drained['ok'],drained)
                self.ready(f);recovered=f.core.execute('resume_task',self.resume_request(f));self.assertTrue(recovered['ok'],recovered)
                proof=recovered['data']['evidence_reconciliation'][0]['source_observation']
                self.assertTrue(proof['jobs']['follow_up_complete'],proof);self.assertTrue(recovered['data']['fresh_evidence_complete'])
                self.assertEqual(proof['receipt_id'],source['receipt_id']);self.assertFalse(proof['may_resend'])
                self.assertEqual(self.query(f,"SELECT count(*) n FROM pm_versions WHERE record_id='WEEK-SOURCE'")[0]['n'],1)

    def test_u07_missing_binding_or_corrupt_pointer_refuses_without_repairing_surviving_work(self):
        for profile in PROFILES:
            for corruption in ('missing-binding','unselected','wrong-record-pointer'):
                with self.subTest(profile=profile,corruption=corruption):
                    f=self.fresh_captured(profile);self.observe_all_artifacts(f);prepared=self.ready(f)
                    self.assertTrue(prepared['data']['fresh_evidence']['fresh_evidence_complete'],prepared)
                    ref=copy.deepcopy(self.current(f)['ref']);context=prepared['data']['context_id']
                    artifacts={path:path.read_bytes() for path in f.core.project_root.glob('*.json')}
                    self.assertGreaterEqual(len(artifacts),3)
                    versions=self.query(f,'SELECT * FROM pm_versions ORDER BY kind,record_id,version')
                    requests={
                        'resume_task':self.resume_request(f),
                        'prepare_context':self.prepare_request(f),
                        'request_complete':self.resume_request(f,operation_id=str(uuid.uuid4()),active_request_ref=ref,context_id=context)}
                    if corruption=='missing-binding':
                        CaptureTests().mutate_db(f,'DELETE FROM pm_request_bindings WHERE task_run_id=? AND active_request_id=?',(f.identity['task_run_id'],ref['id']))
                    elif corruption=='unselected':
                        CaptureTests().mutate_db(f,'UPDATE pm_request_bindings SET selected=0 WHERE task_run_id=?',(f.identity['task_run_id'],))
                    else:
                        CaptureTests().mutate_db(f,'UPDATE pm_request_bindings SET request_record_id=? WHERE task_run_id=?',('REQ-'+str(uuid.uuid4()),f.identity['task_run_id']))
                    before=self.sqlstate(f)
                    for operation,request in requests.items():
                        with self.subTest(operation=operation):
                            out=f.core.execute(operation,request)
                            self.assertFalse(out['ok'],out)
                            self.assertFalse(out['data'].get('mutation_ready',False),out)
                            self.assertNotEqual(out['data'].get('completion_state'),'completed',out)
                            self.assertFalse(out['durable_committed'],out)
                            self.assertEqual(before,self.sqlstate(f))
                            self.assertEqual(versions,self.query(f,'SELECT * FROM pm_versions ORDER BY kind,record_id,version'))
                            self.assertEqual(artifacts,{path:path.read_bytes() for path in artifacts})
