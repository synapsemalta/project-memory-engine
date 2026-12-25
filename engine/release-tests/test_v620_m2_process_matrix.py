# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Deterministic process-bound persistence/race probes; no native host claim."""
import copy
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture,SCRIPTS
from test_v620_m2_completion import CompletionTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions import PROFILES

CHILD=r'''
import sys,json,os,time
sys.path.insert(0,sys.argv[1])
import memory_db as L
import memory_v61 as V
c=V.Core(L,sys.argv[2],direct_io=sys.argv[3]=='local-direct')
# Synthetic registered current-input confirmation, explicitly not real host proof.
c.recovery_input_attestor={'adapter_id':'process-matrix','source_sha256':'e'*64,'coverage':'portable_explicit',
 'attest':lambda ch:{'challenge_sha256':V.digest(ch),'current_input_confirmed':True,'coverage_revision':'process-fixture-current'}}
operation,request,point,mode=sys.argv[4],json.loads(sys.argv[5]),sys.argv[6],sys.argv[7]
seen=False
def fault(name,core,details):
 global seen
 if name!=point or seen:return
 seen=True
 if mode=='exit':os._exit(79)
 print('BARRIER',flush=True)
 if sys.stdin.readline().strip()!='CONTINUE':os._exit(78)
c.fault_hook=fault
if point=='request_before_dispatch':fault(point,c,{})
result=c.execute(operation,request)
print(json.dumps(result),flush=True)
'''


class ProcessMatrixTests(M1Fixture):
    for _name,_fn in vars(CompletionTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def child(self,f,op,request,point,mode='exit'):
        return subprocess.Popen([sys.executable,'-B','-c',CHILD,str(SCRIPTS),str(f.db),f.core.profile(),op,json.dumps(request),point,mode],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)

    def abrupt(self,f,op,request,point):
        p=self.child(f,op,request,point)
        out,err=p.communicate(timeout=30)
        self.assertEqual(p.returncode,79,(out,err))

    def barrier(self,f,op,request,point):
        p=self.child(f,op,request,point,'barrier')
        self.addCleanup(lambda:p.kill() if p.poll() is None else None)
        ready,_,_=select.select([p.stdout],[],[],25)
        self.assertTrue(ready,'Child did not reach deterministic barrier')
        line=p.stdout.readline();self.assertEqual(line.strip(),'BARRIER',line)
        return p

    def release(self,p):
        out,err=p.communicate('CONTINUE\n',timeout=30)
        self.assertEqual(p.returncode,0,(out,err))
        return json.loads(out)

    def test_I08_source_atomic_exit_before_and_after_commit_same_operation(self):
        for profile in PROFILES:
            for point,committed in [('m2_source_before_commit',False),('m2_source_after_commit',True)]:
                with self.subTest(profile=profile,window=point):
                    f=self.ready(profile);q=self.source_request(f)
                    self.abrupt(f,'commit_memory',q,point)
                    rows=self.query(f,'SELECT * FROM pm_commits WHERE operation_id=?',(q['operation_id'],))
                    self.assertEqual(len(rows),int(committed))
                    versions=self.query(f,'SELECT * FROM pm_versions WHERE operation_id=?',(q['operation_id'],))
                    self.assertEqual(len(versions),2 if committed else 0)
                    out=f.core.execute('commit_memory',q);self.assertTrue(out['ok'],out)
                    self.assertEqual(len(self.query(f,'SELECT * FROM pm_versions WHERE operation_id=?',(q['operation_id'],))),2)
                    self.assertEqual(self.row(f,q['action_id'])['observation_revision'],1)

    def test_I11_completion_exit_preserves_candidate_without_false_completion(self):
        for profile in PROFILES:
            for point,committed in [('m2_completion_before_commit',False),('m2_completion_after_commit',True)]:
                with self.subTest(profile=profile,window=point):
                    f,_=self.completion_fixture(profile);q=self.complete_request(f)
                    self.abrupt(f,'request_complete',q,point)
                    rows=self.query(f,'SELECT * FROM pm_commits WHERE operation_id=?',(q['operation_id'],))
                    self.assertEqual(len(rows),int(committed))
                    if committed:self.assertEqual(self.current(f)['request']['lifecycle'],'completion_pending')
                    out=f.core.execute('request_complete',q);self.assertTrue(out['ok'],out)
                    self.assertEqual(out['data']['completion_state'],'completion_pending')
                    self.drain(f,out['receipt_id']);read=f.core.execute('resume_task',self.resume_request(f))
                    self.assertEqual(read['data']['completion_state'],'completed',read)

    def test_I04_I05_capture_exit_before_and_after_commit_preserves_pending_meaning(self):
        for profile in PROFILES:
            for point,committed in [('m2_capture_before_commit',False),('m2_capture_after_commit',True)]:
                with self.subTest(profile=profile,window=point):
                    f=self.fresh_captured(profile);CaptureTests().observe(f)
                    q=CaptureTests().capture_request(f,mode='revise',rid=f.active_request_id)
                    self.abrupt(f,'request_capture',q,point)
                    self.assertEqual(len(self.query(f,'SELECT * FROM pm_commits WHERE operation_id=?',(q['operation_id'],))),int(committed))
                    out=f.core.execute('request_capture',q);self.assertTrue(out['ok'],out)
                    self.assertEqual(self.current(f)['ref']['intent_revision'],2)

    def test_I02_I03_notice_exit_on_both_sides_of_database_import(self):
        for profile in PROFILES:
            for point in ('m1_notice_persisted','m1_notice_imported'):
                with self.subTest(profile=profile,window=point):
                    f=self.fresh_captured(profile);q=self.notice(f,observation={'task_run_id':f.identity['task_run_id'],'worktree_id':'WT-main'})
                    self.abrupt(f,'request_notice',q,point)
                    self.adapter(f);read=f.core.execute('resume_task',self.resume_request(f))
                    self.assertFalse(read['ok'],read);self.assertIn(read['error']['code'],{'REQUEST_CAPTURE_PENDING','REQUEST_RECOVERY_INCOMPLETE'})
                    replay=f.core.execute('request_notice',q);self.assertTrue(replay['ok'],replay)
                    rows=self.query(f,'SELECT * FROM pm_input_events WHERE event_id=?',(q['notice']['event_id'],))
                    self.assertEqual(len(rows),1);self.assertEqual(rows[0]['state'],'pending')

    def test_progress_exit_keeps_original_action_and_no_duplicate_revision(self):
        for profile in PROFILES:
            for point,committed in [('m2_action_before_commit',False),('m2_action_after_commit',True)]:
                with self.subTest(profile=profile,window=point):
                    f=self.fresh_captured(profile);plan,_=self.reserve(f);path,evidence=self.artifact(f,plan)
                    q=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[evidence],complete=['batch-manifest'])
                    original=path.read_bytes();self.abrupt(f,'request_progress',q,point)
                    self.assertEqual(self.row(f,plan['action']['action_id'])['observation_revision'],int(committed))
                    out=f.core.execute('request_progress',q);self.assertTrue(out['ok'],out)
                    self.assertEqual(self.row(f,plan['action']['action_id'])['observation_revision'],1)
                    self.assertEqual(path.read_bytes(),original)

    def test_U03_late_inbox_after_steering_cannot_replace_current_request(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);_,saved=self.saved(f)
                delivery=next(j for j in self.query(f,'SELECT * FROM pm_jobs WHERE receipt_id=?',(saved['receipt_id'],)) if j['kind']=='continuity_delivery')
                q=self.request(f,receipt_id=saved['receipt_id'],job_ids=[delivery['job_id']],max_jobs=1,deadline_ms=30000)
                child=self.barrier(f,'jobs_run',q,'job_claimed')
                self.steer(f,'revise');current=self.current(f)
                out=self.release(child);self.assertTrue(out['ok'],out)
                job=self.query(f,'SELECT * FROM pm_jobs WHERE job_id=?',(delivery['job_id'],))[0]
                self.assertEqual(job['state'],'obsolete')
                self.assertEqual(self.current(f)['request'],current['request'])
                self.assertEqual(json.loads(job['result_json'])['reason'],'request_binding_changed')

    def test_I13_new_input_between_completion_proof_and_acceptance_wins(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,_=self.completion_fixture(profile);q=self.complete_request(f)
                child=self.barrier(f,'request_complete',q,'m2_recovery_confirmation_prepared')
                notice=self.notice(f,observation={'task_run_id':f.identity['task_run_id'],'worktree_id':'WT-main'})
                observed=f.core.execute('request_notice',notice);self.assertTrue(observed['ok'],observed)
                out=self.release(child);self.assertFalse(out['ok'],out)
                self.assertEqual(self.query(f,'SELECT * FROM pm_commits WHERE operation_id=?',(q['operation_id'],)),[])
                self.assertEqual(self.current(f)['request']['lifecycle'],'active')

    def test_I12_final_read_busy_does_not_erase_completion_candidate_or_repeat_work(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,_=self.completion_fixture(profile);q=self.complete_request(f);out=f.core.execute('request_complete',q)
                self.assertTrue(out['ok'],out);self.drain(f,out['receipt_id']);before=self.sqlstate(f)
                def fail(name,core,details):
                    if name=='m2_recovery_confirmation_prepared':raise f.module.PMError('STORAGE_BUSY','Final read unavailable')
                f.core.fault_hook=fail;read=f.core.execute('resume_task',self.resume_request(f));f.core.fault_hook=None
                self.assertFalse(read['ok'],read);self.assertNotEqual(read['data'].get('completion_state'),'completed')
                self.assertEqual(before,self.sqlstate(f))
                read=f.core.execute('resume_task',self.resume_request(f));self.assertEqual(read['data']['completion_state'],'completed',read)
                self.assertEqual(before,self.sqlstate(f))

    def test_U03_late_checkpoint_same_generation_is_refused_after_steering(self):
        from test_v620_m2_full_recovery import FullRecoveryTests
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);q=FullRecoveryTests.checkpoint_request(self,f)
                child=self.barrier(f,'checkpoint_task',q,'request_before_dispatch')
                self.steer(f,'revise');before=self.sqlstate(f);out=self.release(child)
                self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STALE_REQUEST')
                self.assertEqual(before,self.sqlstate(f));self.assertEqual(f.identity['context_generation'],q['context_generation'])

    def test_U03_late_progress_CAS_preserves_winning_observation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);plan,_=self.reserve(f);_,proof=self.artifact(f,plan)
                q=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[proof],complete=['batch-manifest'])
                child=self.barrier(f,'request_progress',q,'m2_action_evidence_prepared')
                winning=copy.deepcopy(q);winning.update(request_id=str(uuid.uuid4()),operation_id=str(uuid.uuid4()))
                out=f.core.execute('request_progress',winning);self.assertTrue(out['ok'],out);before=self.sqlstate(f)
                delayed=self.release(child);self.assertFalse(delayed['ok'],delayed)
                self.assertEqual(before,self.sqlstate(f));self.assertEqual(self.row(f,plan['action']['action_id'])['observation_revision'],1)

    def test_U07_unreadable_pending_notice_never_restores_previous_objective(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);notice=self.notice(f,observation={'task_run_id':f.identity['task_run_id']})
                self.abrupt(f,'request_notice',notice,'m1_notice_persisted')
                path=self.notice_path(f,notice['notice']['event_id'],'pending');mode=path.stat().st_mode
                path.chmod(0)
                try:
                    out=f.core.execute('resume_task',self.resume_request(f));self.assertFalse(out['ok'],out)
                    self.assertFalse(out['data']['mutation_ready']);self.assertNotEqual(out['data'].get('completion_state'),'completed')
                finally:path.chmod(mode)
                out=f.core.execute('resume_task',self.resume_request(f));self.assertFalse(out['ok'],out)
                self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING')

    def second_run(self,f,*,same_task=False,other_tree=False):
        from test_v620_m2_bootstrap import BootstrapTests
        t=copy.copy(f);t.identity=copy.deepcopy(f.identity);t.identity2=copy.deepcopy(f.identity2)
        t.identity2.update(host_session_key='portable:second-chat',agent_id='second-agent');t.identity.update(t.identity2)
        tree='WT-main'
        if other_tree:
            tree='WT-second';path=f.core.project_root/'second-tree';path.mkdir()
            q=self.request(f,context_id=f.source_context,worktree_id=tree,canonical_root=str(path),confirmed=True)
            registered=f.core.execute('register_worktree',q);self.assertTrue(registered['ok'],registered)
        row=self.query(f,'SELECT * FROM pm_worktrees WHERE worktree_id=?',(tree,))[0]
        q=BootstrapTests().open_request(t);q['task_id']='TASK-A' if same_task else 'TASK-B';q['worktree_id']=tree
        q['expected_worktree_sha256']=f.core._worktree_fingerprint(row)
        q['scope'].update(task_id=q['task_id'],worktree_id=tree)
        out=t.core.execute('task_open',q);self.assertTrue(out['ok'],out)
        t.identity.update(task_run_id=out['data']['task_run_id'],context_generation=out['data']['context_generation'])
        return t

    def test_U04_two_process_chats_keep_distinct_weeks_and_worktrees(self):
        for profile in PROFILES:
            for other_tree in (False,True):
                with self.subTest(profile=profile,other_tree=other_tree):
                    f=self.ready(profile);t=self.second_run(f,other_tree=other_tree);cap=CaptureTests()
                    cap.observe(f);cap.observe(t)
                    a=cap.capture_request(f,mode='revise',rid=f.active_request_id)
                    body=cap.body(t);body['date_scope'].update(start='2026-09-28',end='2026-10-04',source_wording='28 September to 4 October')
                    body['scope'].update(task_id='TASK-B',worktree_id='WT-second' if other_tree else 'WT-main')
                    b=cap.capture_request(t,body=body);t.active_request_id=body['active_request_id']
                    one=self.barrier(f,'request_capture',a,'request_before_dispatch');two=self.barrier(t,'request_capture',b,'request_before_dispatch')
                    for proc in (one,two):proc.stdin.write('CONTINUE\n');proc.stdin.flush()
                    for proc in (one,two):
                        stdout,stderr=proc.communicate(timeout=30);self.assertEqual(proc.returncode,0,stderr);result=json.loads(stdout);self.assertTrue(result['ok'],result)
                    self.adapter(f);self.adapter(t)
                    ar=f.core.execute('resume_task',self.resume_request(f));br=t.core.execute('resume_task',self.resume_request(t))
                    self.assertTrue(ar['ok'],ar);self.assertTrue(br['ok'],br)
                    self.assertEqual(ar['data']['selected_request']['request']['date_scope']['start'],'2026-09-21')
                    self.assertEqual(br['data']['selected_request']['request']['date_scope']['start'],'2026-09-28')
                    self.assertNotEqual(ar['data']['selected_request']['ref']['id'],br['data']['selected_request']['ref']['id'])

    def test_U04_two_agents_same_task_have_one_fenced_claim_winner(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);t=self.second_run(f,same_task=True);cap=CaptureTests();cap.observe(t)
                q=cap.capture_request(t);out=t.core.execute('request_capture',q);self.assertTrue(out['ok'],out);t.active_request_id=q['structured_request']['active_request_id']
                self.adapter(t);context=t.core.execute('prepare_context',self.prepare_request(t));self.assertTrue(context['ok'],context);t.source_context=context['data']['context_id']
                a=self.request(f,context_id=f.source_context,task_id='TASK-A',expected_fence=0,lease_seconds=60)
                b=self.request(t,context_id=t.source_context,task_id='TASK-A',expected_fence=0,lease_seconds=60)
                one=self.barrier(f,'task_claim',a,'request_before_dispatch');two=self.barrier(t,'task_claim',b,'request_before_dispatch')
                for proc in (one,two):proc.stdin.write('CONTINUE\n');proc.stdin.flush()
                results=[]
                for proc in (one,two):
                    stdout,stderr=proc.communicate(timeout=30);self.assertEqual(proc.returncode,0,stderr);results.append(json.loads(stdout))
                self.assertEqual(sum(r['ok'] for r in results),1,results)
                lease=self.query(f,'SELECT * FROM pm_leases WHERE task_id=?',('TASK-A',))[0]
                winner=next(r for r in results if r['ok']);self.assertEqual(lease['owner_task_run_id'],winner['data']['owner_task_run_id'])
                self.assertEqual(lease['fence'],1)

    def test_file_only_notice_blocks_previously_claimable_source_delivery(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);_,saved=self.saved(f)
                job=next(j for j in self.query(f,'SELECT * FROM pm_jobs WHERE receipt_id=?',(saved['receipt_id'],)) if j['kind']=='continuity_delivery')
                notice=self.notice(f,observation={'task_run_id':f.identity['task_run_id']})
                work=self.request(f,receipt_id=saved['receipt_id'],max_jobs=20,deadline_ms=30000)
                self.abrupt(f,'request_notice',notice,'m1_notice_persisted')
                out=f.core.execute('jobs_run',work)
                state=self.query(f,'SELECT state FROM pm_jobs WHERE job_id=?',(job['job_id'],))[0]['state']
                self.assertNotEqual(state,'succeeded',out)
                self.assertEqual(self.query(f,'SELECT * FROM pm_delivery_inbox WHERE delivery_id=?',(job['job_id'],),plane='continuity'),[])
                read=f.core.execute('resume_task',self.resume_request(f));self.assertFalse(read['ok'],read)
                self.assertEqual(read['error']['code'],'REQUEST_CAPTURE_PENDING')

    def test_missing_predecessor_is_saved_and_flagged_not_refused(self):
        # 6.6.8 (F60): messages naming a predecessor this store never saw
        # are captured and flagged; saving never stops on order alone. One message alone has
        # only one order and is never flagged (6.6.8 review).
        for profile in PROFILES:
            with self.subTest(profile=profile, case='one message'):
                f=self.ready(profile);notice=self.notice(f,observation={'task_run_id':f.identity['task_run_id']})
                notice['notice']['predecessor_event_id']='EVT-'+str(uuid.uuid4())
                out=f.core.execute('request_notice',notice);self.assertTrue(out['ok'],out)
                q=CaptureTests().capture_request(f,mode='revise',rid=f.active_request_id)
                out=f.core.execute('request_capture',q);self.assertTrue(out['ok'],out)
                result=out['data']['persisted_operation_result']
                self.assertEqual((result['order_basis'],result['order_flagged']),('single',False))
            with self.subTest(profile=profile, case='the message before them was never recorded'):
                f=self.ready(profile);first=self.notice(f,observation={'task_run_id':f.identity['task_run_id']})
                first['notice']['predecessor_event_id']='EVT-'+str(uuid.uuid4())
                self.assertTrue(f.core.execute('request_notice',first)['ok'])
                second=self.notice(f,observation={'task_run_id':f.identity['task_run_id']})
                self.assertTrue(f.core.execute('request_notice',second)['ok'])        # links to the first
                q=CaptureTests().capture_request(f,mode='revise',rid=f.active_request_id)
                out=f.core.execute('request_capture',q);self.assertTrue(out['ok'],out)
                result=out['data']['persisted_operation_result']
                self.assertEqual((result['order_basis'],result['order_flagged']),('recorded_chain',True))
                self.assertIn('never recorded here',result['order_note'])
            with self.subTest(profile=profile, case='their order was not recorded'):
                f=self.ready(profile);first=self.notice(f,observation={'task_run_id':f.identity['task_run_id']})
                self.assertTrue(f.core.execute('request_notice',first)['ok'])
                second=self.notice(f,observation={'task_run_id':f.identity['task_run_id']})
                second['notice']['predecessor_event_id']='EVT-'+str(uuid.uuid4())   # not the first one
                self.assertTrue(f.core.execute('request_notice',second)['ok'])
                q=CaptureTests().capture_request(f,mode='revise',rid=f.active_request_id)
                out=f.core.execute('request_capture',q);self.assertTrue(out['ok'],out)
                result=out['data']['persisted_operation_result']
                self.assertEqual((result['order_basis'],result['order_flagged']),('arrival_inferred',True))
                self.assertEqual(q['pending_event_ids'],[first['notice']['event_id'],second['notice']['event_id']])
                self.assertIn('order they arrived',result['order_note'])

    def test_I13_notice_after_fresh_completed_read_blocks_old_completion_next_time(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,_=self.completion_fixture(profile);q=self.complete_request(f);done=f.core.execute('request_complete',q)
                self.assertTrue(done['ok'],done);self.drain(f,done['receipt_id']);before=self.sqlstate(f)
                for _ in range(3):
                    child=self.child(f,'resume_task',self.resume_request(f),'no-injected-fault','barrier')
                    stdout,stderr=child.communicate(timeout=30);self.assertEqual(child.returncode,0,stderr);read=json.loads(stdout)
                    self.assertTrue(read['ok'],read);self.assertEqual(read['data']['completion_state'],'completed',read)
                self.assertEqual(before,self.sqlstate(f))
                notice=CaptureTests().observe(f)[1];self.assertTrue(notice['notice_persisted'])
                before=self.sqlstate(f)
                for operation,request in [('resume_task',self.resume_request(f)),('request_status',CaptureTests().req(f))]:
                    read=f.core.execute(operation,request);self.assertFalse(read['ok'],read)
                    self.assertEqual(read['error']['code'],'REQUEST_CAPTURE_PENDING');self.assertNotEqual(read['data'].get('completion_state'),'completed')
                old=f.core.execute('request_complete',dict(q,request_id=str(uuid.uuid4())))
                self.assertTrue(old['durable_committed'],old);self.assertFalse(old['data']['completion_verified']);self.assertEqual(old['receipt_id'],done['receipt_id'])
                self.assertEqual(before,self.sqlstate(f))

    def test_U07_real_store_permission_outage_preserves_notice_and_blocks_old_intent(self):
        if hasattr(os,'geteuid') and os.geteuid()==0:
            self.skipTest('needs a real permission outage: root ignores file permissions (run as a normal user)')
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);q=self.notice(f,observation={'task_run_id':f.identity['task_run_id']});mode=f.db.stat().st_mode
                f.db.chmod(0)
                try:
                    out=self.invoke_child(f,'request_notice',q)
                    self.assertFalse(out['ok'],out);self.assertTrue(out['notice_persisted'],out)
                    self.assertFalse(out['notice_imported'],out);self.assertFalse(out['durable_committed'],out)
                finally:f.db.chmod(mode)
                path=self.notice_path(f,q['notice']['event_id'],'pending');original=path.read_bytes()
                read=f.core.execute('resume_task',self.resume_request(f));self.assertFalse(read['ok'],read)
                self.assertEqual(read['error']['code'],'REQUEST_CAPTURE_PENDING')
                replay=f.core.execute('request_notice',dict(q,request_id=str(uuid.uuid4())))
                self.assertTrue(replay['ok'],replay);self.assertTrue(replay['notice_imported'])
                row=self.query(f,'SELECT * FROM pm_input_events WHERE event_id=?',(q['notice']['event_id'],))
                self.assertEqual(len(row),1);self.assertEqual(row[0]['state'],'pending')
                archived=self.notice_path(f,q['notice']['event_id'],'archive');self.assertEqual(archived.read_bytes(),original)
