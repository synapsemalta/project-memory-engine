# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Explicit two-owner transfer using supported APIs and synthetic confirmations."""
from test_v620_m1 import M1Fixture
from test_v620_m2_full_recovery import FullRecoveryTests
from test_v620_m2_bootstrap import BootstrapTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions import PROFILES
import copy
import uuid
import json
import contextlib
import subprocess
import sys
import time
from unittest import mock
from test_v620_m1 import SCRIPTS
from test_v620_m2_source_commit import SourceCommitTests

class TransferTests(M1Fixture):
    for _name,_fn in vars(FullRecoveryTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name]=_fn
    def two_runs(self,profile='local-direct'):
        source=self.fresh_captured(profile);return source,self.target_run(source)
    def target_run(self,source,**changes):
        target=copy.copy(source)
        target.identity=dict(source.identity,host_session_key='portable:target-'+str(uuid.uuid4()),agent_id='receiver')
        target.identity2={k:target.identity[k] for k in ('project_id','store_epoch','host_session_key','agent_id')}
        q=BootstrapTests().open_request(target,**changes);out=target.core.execute('task_open',q);self.assertTrue(out['ok'],out)
        target.identity.update(task_run_id=out['data']['task_run_id'],context_generation=out['data']['context_generation'])
        return target
    def offer_request(self,s,t):
        return self.resume_request(s,operation_id=str(uuid.uuid4()),active_request_ref=copy.deepcopy(self.current(s)['ref']),
            mode='offer',confirmed=True,target_task_run_id=t.identity['task_run_id'],target_context_generation=t.identity['context_generation'],target_input_revision=0)
    def offered(self,s,t):
        q=self.offer_request(s,t);out=s.core.execute('request_transfer',q);self.assertTrue(out['ok'],out);return q,out
    def accept_request(self,s,t,offer):
        return self.resume_request(t,operation_id=str(uuid.uuid4()),active_request_ref=copy.deepcopy(offer['data']['persisted_operation_result']['offer']['source_ref']),
            mode='accept',confirmed=True,offer_receipt_id=offer['receipt_id'])
    def accepted(self,s,t):
        oq,offer=self.offered(s,t);self.adapter(t);q=self.accept_request(s,t,offer)
        out=t.core.execute('request_transfer',q);self.assertTrue(out['ok'],out);return q,out

    def test_offer_alone_does_not_transfer_or_authorize_receiver(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);q,out=self.offered(s,t)
                self.assertFalse(out['data']['persisted_operation_result']['transfer_authority_granted']);self.assertEqual(self.current(s)['ref'],q['active_request_ref'])
                status=self.status(t);self.assertTrue(status['ok'],status);self.assertEqual(status['data']['requests'],[])

    def test_accept_requires_receiving_owner_fresh_input_confirmation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);_,offer=self.offered(s,t);before=self.sqlstate(s)
                out=t.core.execute('request_transfer',self.accept_request(s,t,offer));self.assertFalse(out['ok'],out)
                self.assertEqual(out['error']['code'],'REQUEST_RECOVERY_INCOMPLETE');self.assertEqual(before,self.sqlstate(s))

    def test_accept_preserves_original_capture_and_enables_fresh_receiver_context(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);old=self.current(s);q,out=self.accepted(s,t)
                self.assertTrue(out['data']['persisted_operation_result']['transfer_authority_granted']);self.assertFalse(out['data']['mutation_ready'])
                status=self.status(t);self.assertTrue(status['ok'],status)
                current=self.current(t);self.assertEqual(current['request'],old['request'])
                self.assertEqual(current['ref']['intent_revision'],old['ref']['intent_revision'])
                rows=self.query(t,'SELECT * FROM pm_request_bindings WHERE task_run_id=?',(t.identity['task_run_id'],))
                self.assertEqual(rows[0]['originating_run'],s.identity['task_run_id'])
                ready=self.ready(t);self.assertTrue(ready['data']['mutation_ready'],ready)
                sourcebinding=self.query(s,'SELECT * FROM pm_request_bindings WHERE task_run_id=?',(s.identity['task_run_id'],))[0]
                self.assertEqual(sourcebinding['binding_state'],'history');self.assertEqual(sourcebinding['selected'],0)

    def test_original_owner_pending_notice_blocks_receiver_before_work(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);_,accepted=self.accepted(s,t)
                ref=accepted['data']['persisted_operation_result']['active_request_ref']
                CaptureTests().observe(s)
                out=t.core.execute('prepare_context',self.resume_request(t,query='Transferred weekly work',active_request_ref=ref))
                self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING')

    def test_original_reserved_source_executes_once_under_receiving_context(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s=SourceCommitTests.ready(self,profile);t=self.target_run(s)
                original=copy.deepcopy(s.source_plan['action']);self.accepted(s,t)
                ctx=self.ready(t);t.source_context=ctx['data']['context_id']
                q=SourceCommitTests.source_request(self,t,wait_for='follow_up')
                out=t.core.execute('commit_memory',q);self.assertTrue(out['ok'],out)
                self.assertEqual(out['operation_id'],original['original_operation_id'])
                recovery=t.core.execute('resume_task',self.resume_request(t));self.assertTrue(recovery['ok'],recovery)
                self.assertTrue(recovery['data']['fresh_evidence_complete'],recovery)
                self.assertEqual(self.current(t)['actions'][0]['reservation']['task_run_id'],s.identity['task_run_id'])
                historical=self.status(s);self.assertTrue(historical['ok'],historical)
                self.assertEqual(historical['data']['requests'][0]['lifecycle'],'transferred')
                self.assertEqual(historical['data']['requests'][0]['actions'],[])

    def test_original_committed_source_remains_known_after_transfer_without_resave(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s=SourceCommitTests.ready(self,profile);t=self.target_run(s)
                q=SourceCommitTests.source_request(self,s,wait_for='follow_up')
                saved=s.core.execute('commit_memory',q);self.assertTrue(saved['ok'],saved)
                self.accepted(s,t);self.ready(t)
                r=t.core.execute('resume_task',self.resume_request(t));self.assertTrue(r['ok'],r)
                proof=r['data']['evidence_reconciliation'][0]['source_observation']
                self.assertTrue(proof['receipt_authenticated'],proof);self.assertTrue(proof['source_records_complete'],proof)
                self.assertTrue(proof['applies_to_active_request'],proof);self.assertFalse(proof['may_resend'])
                self.assertEqual(proof['receipt_id'],saved['receipt_id'])
                self.assertEqual(self.query(t,"SELECT count(*) n FROM pm_records WHERE record_id='WEEK-SOURCE'")[0]['n'],1)

    def test_identical_transfer_replay_retains_exact_receipts_and_revisions(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);q,out=self.accepted(s,t);before=self.sqlstate(t)
                replay=t.core.execute('request_transfer',dict(q,request_id=str(uuid.uuid4())))
                self.assertTrue(replay['ok'],replay);self.assertTrue(replay['replayed'])
                self.assertEqual(out['receipt_id'],replay['receipt_id']);self.assertEqual(before,self.sqlstate(t))

    def test_late_original_notice_after_context_blocks_atomic_source_without_replay(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s=SourceCommitTests.ready(self,profile);t=self.target_run(s);self.accepted(s,t)
                t.source_context=self.ready(t)['data']['context_id'];q=SourceCommitTests.source_request(self,t)
                CaptureTests().observe(s);before=self.sqlstate(t)
                out=t.core.execute('commit_memory',q);self.assertFalse(out['ok'],out)
                self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING');self.assertEqual(before,self.sqlstate(t))
                self.assertFalse(self.query(t,"SELECT 1 FROM pm_records WHERE record_id='WEEK-SOURCE'"))

    def test_target_notice_during_confirmation_refuses_without_transferring(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);_,offer=self.offered(s,t);self.adapter(t)
                real=t.core.recovery_input_attestor['attest'];calls=[]
                def witness(challenge):
                    result=real(challenge)
                    if not calls:
                        calls.append(True)
                        notice=self.notice(t,observation={'task_run_id':t.identity['task_run_id']})
                        self.assertTrue(self.invoke_child(t,'request_notice',notice)['ok'])
                    return result
                t.core.recovery_input_attestor['attest']=witness
                out=t.core.execute('request_transfer',self.accept_request(s,t,offer));self.assertFalse(out['ok'],out)
                self.assertIn(out['error']['code'],('REQUEST_CAPTURE_PENDING','STALE_REQUEST','DEADLINE_EXCEEDED'))
                self.assertFalse(self.query(t,'SELECT * FROM pm_request_bindings WHERE task_run_id=?',(t.identity['task_run_id'],)))

    def test_original_owner_cannot_reselect_transferred_request(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);self.accepted(s,t);status=self.status(s)['data'];row=status['requests'][0]
                q=self.resume_request(s,operation_id=str(uuid.uuid4()),active_request_ref=row['ref'],selected=True,
                    expected_input_revision=status['input_revision'],expected_binding_revision=status['binding_revision'])
                before=self.sqlstate(s);out=s.core.execute('request_select',q);self.assertFalse(out['ok'],out)
                self.assertEqual(out['error']['code'],'OWNER_MISMATCH');self.assertEqual(before,self.sqlstate(s))

    def test_receiver_can_capture_later_correction_preserving_original_creating_run(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);self.accepted(s,t);cap=CaptureTests();cap.observe(t)
                body=cap.body(t,rid=t.active_request_id);body['objective']='Prepare corrected exact weekly batch and preserve dates.'
                q=cap.capture_request(t,mode='revise',rid=t.active_request_id,body=body)
                out=t.core.execute('request_capture',q);self.assertTrue(out['ok'],out)
                self.ready(t);r=t.core.execute('resume_task',self.resume_request(t));self.assertTrue(r['ok'],r)
                self.assertEqual(r['data']['selected_request']['request']['objective'],body['objective'])
                self.assertEqual(r['data']['selected_request']['ref']['intent_revision'],2)

    def test_target_unbound_pending_notice_refuses_acceptance(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);_,offer=self.offered(s,t);self.adapter(t)
                notice=t.core.execute('request_notice',self.notice(t));self.assertTrue(notice['ok'],notice)
                out=t.core.execute('request_transfer',self.accept_request(s,t,offer));self.assertFalse(out['ok'],out)
                self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING')
                self.assertFalse(self.query(t,'SELECT * FROM pm_request_bindings WHERE task_run_id=?',(t.identity['task_run_id'],)))

    def test_different_registered_worktree_cannot_inherit_or_complete_source_intent(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s=self.fresh_captured(profile);ctx=self.ready(s);other=s.root/'other-worktree';other.mkdir()
                q=self.resume_request(s,operation_id=str(uuid.uuid4()),confirmed=True,active_request_ref=self.current(s)['ref'],context_id=ctx['data']['context_id'],worktree_id='WT-other',
                    canonical_root=str(other),branch_ref='refs/heads/other')
                registered=s.core.execute('register_worktree',q);self.assertTrue(registered['ok'],registered)
                row=self.query(s,"SELECT * FROM pm_worktrees WHERE worktree_id='WT-other'")[0]
                scope={'project_id':s.identity['project_id'],'level':'task','task_id':'TASK-A','worktree_id':'WT-other',
                    'branch_ref':row['branch_ref'],'observed_commit':row['observed_commit']}
                t=self.target_run(s,worktree_id='WT-other',scope=scope,expected_worktree_sha256=s.core._worktree_fingerprint(row))
                before=self.sqlstate(s);out=s.core.execute('request_transfer',self.offer_request(s,t));self.assertFalse(out['ok'],out)
                self.assertEqual(out['error']['code'],'SCOPE_MISMATCH');self.assertEqual(before,self.sqlstate(s))

    def test_transfer_preserves_other_receiving_requests_without_implicit_selection(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);cap=CaptureTests();q,other=cap.capture(t)
                other_id=q['structured_request']['active_request_id'];old=self.current(t,other_id)
                offered=self.offer_request(s,t);offered['target_input_revision']=self.task(t)['input_revision']
                offer=s.core.execute('request_transfer',offered);self.assertTrue(offer['ok'],offer);self.adapter(t)
                accepted=t.core.execute('request_transfer',self.accept_request(s,t,offer));self.assertTrue(accepted['ok'],accepted)
                status=self.status(t);self.assertTrue(status['ok'],status);rows=status['data']['requests']
                retained=next(r for r in rows if r['ref']['id']==other_id)
                self.assertFalse(retained['selected']);self.assertEqual(retained['request'],old['request'])
                self.assertEqual(status['data']['selected_request_id'],s.active_request_id)

    def test_corrupt_transfer_chain_never_authorizes_original_capture(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);_,accepted=self.accepted(s,t)
                CaptureTests().mutate_db(t,"UPDATE pm_commits SET validation_manifest_json='{}' WHERE receipt_id=?",(accepted['receipt_id'],))
                before=self.sqlstate(t);out=t.core.execute('resume_task',self.resume_request(t));self.assertFalse(out['ok'],out)
                self.assertEqual(out['error']['code'],'REQUEST_RECOVERY_INCOMPLETE');self.assertEqual(before,self.sqlstate(t))

    def test_receiving_worker_finishes_only_transferred_original_source_inventory(self):
        for profile in PROFILES:
            for selection in ('receipt','jobs'):
                with self.subTest(profile=profile,selection=selection):
                    s=SourceCommitTests.ready(self,profile);t=self.target_run(s)
                    saved=s.core.execute('commit_memory',SourceCommitTests.source_request(self,s));self.assertTrue(saved['ok'],saved)
                    _,accepted=self.accepted(s,t)
                    args={'receipt_id':saved['receipt_id']} if selection=='receipt' else {'job_ids':saved['data']['persisted_operation_result']['follow_up']['job_ids']}
                    out=t.core.execute('jobs_run',self.request(t,max_jobs=20,**args));self.assertTrue(out['ok'],out)
                    published=t.core.execute('jobs_run',self.request(t,receipt_id=accepted['receipt_id'],max_jobs=20));self.assertTrue(published['ok'],published)
                    self.ready(t);r=t.core.execute('resume_task',self.resume_request(t));self.assertTrue(r['ok'],r)
                    proof=r['data']['evidence_reconciliation'][0]['source_observation']
                    self.assertTrue(proof['jobs']['follow_up_complete'],proof);self.assertTrue(r['data']['fresh_evidence_complete'],r)
                    self.assertEqual(self.query(t,"SELECT count(*) n FROM pm_versions WHERE record_id='WEEK-SOURCE'")[0]['n'],1)

    def test_confirmation_registration_swap_after_final_callback_refuses_transfer(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);_,offer=self.offered(s,t);self.adapter(t)
                initial=t.core.recovery_input_attestor;real=initial['attest']
                def witness(challenge):
                    result=real(challenge)
                    if challenge['phase']=='final':t.core.recovery_input_attestor=dict(initial)
                    return result
                initial['attest']=witness
                out=t.core.execute('request_transfer',self.accept_request(s,t,offer));self.assertFalse(out['ok'],out)
                self.assertEqual(out['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')
                self.assertFalse(self.query(t,'SELECT * FROM pm_request_bindings WHERE task_run_id=?',(t.identity['task_run_id'],)))

    def test_transfer_arriving_between_empty_origin_read_and_guard_is_refused(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);_,offer=self.offered(s,t);accept=self.accept_request(s,t,offer)
                real_load=t.module.load_module;foundation=real_load('pm62_guard_race','memory_v62.py');real_guard=foundation.Foundation._guard;seen=[]
                code="import sys,json;sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V;c=V.Core(L,sys.argv[2],direct_io=sys.argv[3]=='local-direct');c.recovery_input_attestor={'adapter_id':'portable-fixture','source_sha256':'a'*64,'coverage':'portable_explicit','attest':lambda q:{'challenge_sha256':V.digest(q),'current_input_confirmed':True,'coverage_revision':'exact-stream-1'}};print(json.dumps(c.execute('request_transfer',json.loads(sys.argv[4]))))"
                @contextlib.contextmanager
                def guard(obj,path):
                    if obj.operation=='request_status' and not seen and path.name.startswith('input-'):
                        seen.append(True)
                        child=subprocess.run([sys.executable,'-B','-c',code,str(SCRIPTS),str(t.db),profile,json.dumps(accept)],capture_output=True,text=True,timeout=30)
                        self.assertEqual(child.returncode,0,child.stderr);result=json.loads(child.stdout);self.assertTrue(result['ok'],result)
                    with real_guard(obj,path):yield
                foundation.Foundation._guard=guard
                def load(name,filename):return foundation if filename=='memory_v62.py' else real_load(name,filename)
                with mock.patch.object(t.module,'load_module',side_effect=load):out=self.status(t)
                self.assertEqual(seen,[True]);self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STALE_REQUEST')
                self.assertTrue(self.status(t)['ok'])

    def test_transferred_artifact_and_external_history_keep_original_provenance(self):
        for profile in PROFILES:
            for kind in ('artifact','external'):
                with self.subTest(profile=profile,kind=kind):
                    s,t=self.two_runs(profile)
                    if kind=='artifact':plan,path,evidence=self.observed_artifact(s)
                    else:
                        plan,evidence,witness=self.observed_external(s);self.external_adapter(s,witness)
                    original=copy.deepcopy(self.current(s)['actions'][0]['reservation'])
                    self.accepted(s,t);self.ready(t)
                    out=t.core.execute('resume_task',self.resume_request(t));self.assertTrue(out['ok'],out)
                    item=out['data']['evidence_reconciliation'][0];self.assertEqual(item['status'],'verified',item)
                    self.assertFalse(item['may_resend']);self.assertEqual(self.current(t)['actions'][0]['reservation'],original)
                    self.assertFalse(out['data']['external_action_authorized'])

    def test_unknown_transferred_external_effect_retains_key_without_dispatch_authority(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);plan,_=self.reserve(s,typ='external_operation')
                observed=s.core.execute('request_progress',self.observe_req(s,plan['action']['action_id']));self.assertTrue(observed['ok'],observed)
                self.accepted(s,t);self.ready(t)
                out=t.core.execute('resume_task',self.resume_request(t));self.assertTrue(out['ok'],out)
                item=out['data']['evidence_reconciliation'][0];self.assertEqual(item['stored_state'],'unknown')
                self.assertEqual(item['external_key'],plan['action']['external_key']);self.assertFalse(item['may_resend'])
                self.assertFalse(out['data']['fresh_evidence_complete']);self.assertFalse(out['data']['external_action_authorized'])

    def test_transfer_witness_cannot_extend_original_deadline(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                s,t=self.two_runs(profile);_,offer=self.offered(s,t);self.adapter(t)
                real=t.core.recovery_input_attestor['attest']
                def late(challenge):
                    t.core.deadline+=100;time.sleep(.25);return real(challenge)
                t.core.recovery_input_attestor['attest']=late
                q=self.accept_request(s,t,offer);q['deadline_ms']=180
                out=t.core.execute('request_transfer',q);self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STORAGE_BUSY')
                self.assertFalse(self.query(t,'SELECT * FROM pm_request_bindings WHERE task_run_id=?',(t.identity['task_run_id'],)))

    def test_original_ingress_explicit_classification_or_new_capture_releases_barrier(self):
        for profile in PROFILES:
            for mode in ('no_request_change','new'):
                with self.subTest(profile=profile,mode=mode):
                    s=SourceCommitTests.ready(self,profile);t=self.target_run(s);self.accepted(s,t)
                    old=self.current(t);self.ready(t);pending_request=self.prepare_request(t);cap=CaptureTests();cap.observe(s)
                    refused=t.core.execute('prepare_context',pending_request)
                    self.assertFalse(refused['ok'],refused);self.assertEqual(refused['error']['code'],'REQUEST_CAPTURE_PENDING')
                    q=cap.capture_request(s,mode=mode)
                    if mode=='new':
                        q['structured_request']['objective']='Prepare a separate explicitly captured request in the original chat.'
                    result=s.core.execute('request_capture',q);self.assertTrue(result['ok'],result)
                    self.assertEqual(cap.status(s)['data']['pending_event_ids'],[])
                    self.assertEqual(self.current(t)['request'],old['request'])
                    current=self.ready(t);t.source_context=current['data']['context_id']
                    write=t.core.execute('commit_memory',SourceCommitTests.source_request(self,t,wait_for='follow_up'))
                    self.assertTrue(write['ok'],write)
                    self.assertEqual(write['operation_id'],s.source_plan['action']['original_operation_id'])
                    recovered=t.core.execute('resume_task',self.resume_request(t));self.assertTrue(recovered['ok'],recovered)
                    self.assertTrue(recovered['data']['fresh_evidence_complete'],recovered)
                    self.assertFalse(recovered['data']['external_action_authorized'])
