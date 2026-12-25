# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Task bootstrap only. Real disposable SQLite; injected faults are NOT host tests."""
from test_v620_m1 import M1Fixture, SCRIPTS
from test_v620_m2_capture import CaptureTests
import copy, contextlib, hashlib, json, os, sqlite3, subprocess, sys, time, unittest, uuid
from pathlib import Path
from unittest import mock
from support_clone_721 import no_native_clone
PROFILES=('local-direct','offline-copy')

class BootstrapTests(M1Fixture):
 def fresh(self,profile):
  f=self.fixture(profile,open_task=False)
  f.identity2['host_session_key']='portable:bootstrap-A'
  self.assertEqual(self.query(f,'SELECT * FROM pm_task_runs'),[])
  return f
 def open_request(self,f,**kw):
  row=self.query(f,"SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
  return {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
   'task_id':'TASK-A','worktree_id':'WT-main','context_generation':0,
   'expected_worktree_sha256':f.core._worktree_fingerprint(row),
   'identity_binding':{'mode':'portable_explicit','host':'portable','source_ref':'caller:bootstrap-A'},
   'scope':{'project_id':f.identity2['project_id'],'level':'task','task_id':'TASK-A','worktree_id':'WT-main',
    'branch_ref':row['branch_ref'],'observed_commit':row['observed_commit']},'deadline_ms':10000,**kw}
 def opened(self,f,**kw):
  req=self.open_request(f,**kw);r=f.core.execute('task_open',req);self.assertTrue(r['ok'],r)
  f.identity.update(task_run_id=r['data']['task_run_id'],context_generation=r['data']['context_generation'])
  return req,r
 def record(self,case,**data):
  p=os.environ.get('PM_M2_BOOTSTRAP_OBSERVATIONS')
  if p:
   with open(p,'a') as out:out.write(json.dumps({'case':case,**data},default=str)+'\n')
 def assert_receipt(self,f,r):
  row=self.query(f,'SELECT * FROM pm_commits WHERE receipt_id=?',(r['receipt_id'],))[0]
  self.assertEqual(r['data']['persisted_receipt'],row)
  self.assertEqual(r['data']['persisted_operation_result'],json.loads(row['result_json']))
  self.assertTrue(r['durable_committed']);self.assertEqual(r['commit_state'],'committed')
  self.assertFalse(r['retry_safe']);self.assertTrue(r['same_request_retry_safe']);return row
 def capture_bound(self,f):
  cap=CaptureTests();req=cap.capture_request(f);r=f.core.execute('request_capture',req);self.assertTrue(r['ok'],r);return req,r

 def test_fresh_bootstrap_returns_exact_enforced_identity_and_pending_followup(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);req,r=self.opened(f);receipt=self.assert_receipt(f,r)
    task=self.query(f,'SELECT * FROM pm_task_runs')[0]
    self.assertEqual(task['task_run_id'],r['data']['task_run_id']);self.assertEqual(task['host_session_key'],req['host_session_key'])
    self.assertEqual(task['request_mode'],'enforced');self.assertEqual(task['input_revision'],0)
    self.assertEqual(task['context_generation'],0);self.assertEqual(task['baseline_required'],1)
    self.assertIsNone(task['request_recovered_generation']);self.assertFalse(r['data']['mutation_ready'])
    self.assertEqual(self.query(f,'SELECT * FROM pm_request_bindings'),[])
    self.assertEqual(self.query(f,'SELECT * FROM pm_contexts'),[])
    jobs=self.query(f,'SELECT * FROM pm_jobs WHERE receipt_id=?',(r['receipt_id'],))
    self.assertEqual(len(jobs),1);self.assertEqual(jobs[0]['kind'],'continuity_delivery');self.assertEqual(jobs[0]['state'],'queued')
    self.assertEqual(r['data']['identity_provenance']['attested'],False)
    self.record('fresh',profile=profile,response=r,task=task,jobs=jobs)

 def test_discover_then_fresh_task_notice_bind_capture_status_without_seeded_run(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile)
    d=f.core.execute('discover',{'api_version':2,'request_id':str(uuid.uuid4())});self.assertTrue(d['ok'],d)
    listed=next(x for x in d['data']['registered_worktrees'] if x['worktree_id']=='WT-main')
    n=self.notice(f);nr=f.core.execute('request_notice',n);self.assertTrue(nr['ok'],nr)
    req,r=self.opened(f,expected_worktree_sha256=listed['observation_sha256'])
    self.assertIsNone(self.query(f,'SELECT * FROM pm_input_events')[0]['task_run_id'])
    self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],0)
    cap=CaptureTests();s=cap.status(f);self.assertFalse(s['ok']);self.assertEqual(s['error']['code'],'REQUEST_CAPTURE_PENDING')
    bind={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
      'event_id':nr['data']['event_id'],'expected_envelope_sha256':nr['data']['envelope_sha256'],'task_run_id':r['data']['task_run_id'],'confirmed':True}
    bound=f.core.execute('notice_bind',bind);self.assertTrue(bound['ok'],bound)
    cr,rr=self.capture_bound(f);s=cap.status(f);self.assertTrue(s['ok'],s)
    self.assertEqual(s['data']['requests'][0]['request']['date_scope']['start'],'2026-09-21')
    self.assertFalse(s['data']['mutation_ready']);self.assertFalse(s['data']['request_recovery_available'])
    self.record('end-to-end',profile=profile,bootstrap=r,bind=bound,capture=rr,status=s)

 def test_same_open_and_notice_retries_do_not_repeat_any_revisions(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);req,r=self.opened(f)
    notice=self.notice(f,observation={'task_run_id':r['data']['task_run_id']})
    a=f.core.execute('request_notice',notice);self.assertTrue(a['ok'],a)
    before=self.sqlstate(f)
    for _ in range(2):
     again=f.core.execute('task_open',{**req,'request_id':str(uuid.uuid4())});self.assertTrue(again['ok'],again)
     self.assert_receipt(f,again);self.assertEqual(again['receipt_id'],r['receipt_id']);self.assertTrue(again['replayed'])
     self.assertTrue(f.core.execute('request_notice',{**notice,'request_id':str(uuid.uuid4())})['ok'])
    self.assertEqual(self.sqlstate(f),before)
    self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],1)

 def test_changed_operation_content_refuses_without_second_run(self):
  for profile in PROFILES:
   for field in ('task_id','worktree_id','identity_binding','scope','context_generation'):
    with self.subTest(profile=profile,field=field):
     f=self.fresh(profile);req,r=self.opened(f);bad=copy.deepcopy(req)
     if field=='scope':bad[field]['topic_keys']=['different']
     elif field=='identity_binding':bad[field]['source_ref']='caller:other'
     elif field=='context_generation':bad[field]=1
     else:bad[field]+='-other'
     before=self.sqlstate(f);out=f.core.execute('task_open',bad);self.assertFalse(out['ok']);self.assertEqual(before,self.sqlstate(f))

 def test_wrong_project_epoch_generation_or_missing_scope_refuses(self):
  for profile in PROFILES:
   for field,value in [('project_id','wrong-project'),('store_epoch','wrong-epoch'),('context_generation',1),('scope',None)]:
    with self.subTest(profile=profile,field=field):
     f=self.fresh(profile);req=self.open_request(f);req[field]=value;before=self.sqlstate(f)
     r=f.core.execute('task_open',req);self.assertFalse(r['ok'],r);self.assertEqual(before,self.sqlstate(f))

 def test_wrong_worktree_fingerprint_branch_and_unregistered_id_refuse(self):
  for profile in PROFILES:
   for mode in ('fingerprint','branch','id'):
    with self.subTest(profile=profile,mode=mode):
     f=self.fresh(profile);req=self.open_request(f)
     if mode=='fingerprint':req['expected_worktree_sha256']='0'*64
     elif mode=='branch':req['scope']['branch_ref']='other-branch'
     else:req['worktree_id']='not-registered';req['scope']['worktree_id']='not-registered'
     before=self.sqlstate(f);r=f.core.execute('task_open',req);self.assertFalse(r['ok']);self.assertEqual(before,self.sqlstate(f))

 def test_portable_and_explicit_host_identity_are_never_attestation(self):
  for profile in PROFILES:
   for mode,host in [('portable_explicit','portable'),('host_explicit','codex')]:
    with self.subTest(profile=profile,mode=mode):
     f=self.fresh(profile);f.identity2['host_session_key']=host+':session-A'
     req,r=self.opened(f,identity_binding={'mode':mode,'host':host,'source_ref':'caller:exact-session'})
     self.assertFalse(r['data']['identity_provenance']['attested']);self.assertFalse(r['data']['identity_provenance']['stable_per_message_verified'])
     self.assertEqual(r['data']['host_session_key'],req['host_session_key'])

 def test_missing_guessed_mismatched_or_sensitive_identity_is_rejected(self):
  for profile in PROFILES:
   for mode in ('missing','host-mismatch','attested','secret','path-secret'):
    with self.subTest(profile=profile,mode=mode):
     f=self.fresh(profile);r=self.open_request(f)
     if mode=='missing':del r['host_session_key']
     elif mode=='host-mismatch':r['identity_binding']['host']='claude-code'
     elif mode=='attested':r['identity_binding']['mode']='native_attested'
     elif mode=='secret':r['identity_binding']['source_ref']='token:00000000-0000-4000-8000-000000000000'
     else:r['scope']['path_prefixes']=['sk-00000000-0000-4000-8000-000000000000']
     before=self.sqlstate(f);out=f.core.execute('task_open',r);self.assertFalse(out['ok']);self.assertEqual(before,self.sqlstate(f))

 def test_no_automatic_pending_import_epoch_resolution_or_binding(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);n=self.notice(f);n['store_epoch']=None
    notice=f.core.execute('request_notice',n);self.assertFalse(notice['ok']);event=notice['data']['event_id']
    req,r=self.opened(f);self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[])
    cap=CaptureTests();status=cap.status(f);self.assertFalse(status['ok'])
    path=self.notice_path(f,event,'pending');raw=path.read_bytes();wrapped=json.loads(raw);wrapped.pop('integrity_sha256')
    resolve={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
       'event_id':event,'expected_envelope_sha256':f.module.digest(wrapped),'confirmed':True,'reason':'same_store_after_outage'}
    resolved=f.core.execute('notice_resolve_epoch',resolve);self.assertTrue(resolved['ok'],resolved)
    self.assertIsNone(self.query(f,'SELECT * FROM pm_input_events')[0]['task_run_id'])
    bind={**resolve,'operation_id':str(uuid.uuid4()),'task_run_id':r['data']['task_run_id']};bind.pop('reason')
    self.assertTrue(f.core.execute('notice_bind',bind)['ok']);self.capture_bound(f)
    self.assertEqual(self.notice_path(f,event,'processed').read_bytes(),raw)

 def test_foreign_notice_and_unknown_task_hint_do_not_attach_on_open(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);foreign=self.notice(f);foreign['host_session_key']='portable:other'
    a=f.core.execute('request_notice',foreign);self.assertTrue(a['ok'],a)
    own=self.notice(f,observation={'task_run_id':str(uuid.uuid4())});b=f.core.execute('request_notice',own);self.assertTrue(b['ok'],b)
    before=self.query(f,'SELECT * FROM pm_input_events');_,r=self.opened(f)
    self.assertEqual(before,self.query(f,'SELECT * FROM pm_input_events'))
    self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],0)

 def test_no_capture_or_write_or_lease_authority_from_bootstrap(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);req,r=self.opened(f);before=self.sqlstate(f)
    for op in ('commit_memory','request_plan_action','request_progress','request_complete','resume_task','prepare_context','checkpoint_task','task_claim','task_close','context_reset','jobs_run','maintenance','restore_project','register_worktree'):
     out=f.core.execute(op,{'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,'task_run_id':r['data']['task_run_id'],'context_generation':0})
     self.assertFalse(out['ok'],(op,out));self.assertFalse(out['data']['mutation_ready'])
    self.assertEqual(before,self.sqlstate(f));self.assertEqual(self.query(f,'SELECT * FROM pm_leases'),[])

 def test_migration_incomplete_and_api1_paths_stay_blocked(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fixture(profile,open_task=False,migrate=False)
    def stop(n,c,d):
     if n=='m1_after_stage' and d['stage']==1:raise SystemExit('injected stage1 stop')
    f.core.fault_hook=stop
    with self.assertRaises(SystemExit):f.core.execute('migrate_project',f.m1_request)
    f.core.fault_hook=None;before=self.sqlstate(f)
    out=f.core.execute('task_open',self.open_request(f));self.assertFalse(out['ok'])
    out=f.core.execute('task_open',f.req(operation_id=str(uuid.uuid4()),task_id='X',worktree_id='WT-main',objective='blocked'))
    self.assertFalse(out['ok']);self.assertEqual(before,self.sqlstate(f));self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])

 def test_known_after_commit_failures_preserve_receipt_and_exact_replay(self):
  for profile in PROFILES:
   for point in ('after_commit','m2_bootstrap_after_commit'):
    with self.subTest(profile=profile,point=point):
     f=self.fresh(profile);req=self.open_request(f);once=[]
     def fail(n,c,d):
      if n==point and not once:once.append(1);raise OSError('injected postcommit observer')
     f.core.fault_hook=fail;r=f.core.execute('task_open',req);f.core.fault_hook=None
     self.assertFalse(r['ok'],r);self.assert_receipt(f,r);before=self.sqlstate(f)
     again=f.core.execute('task_open',req);self.assertTrue(again['ok'],again);self.assertEqual(r['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))
     self.record('postcommit',profile=profile,point=point,response=r,replay=again)

 def test_before_commit_rollback_preserves_tasks_sessions_jobs_and_receipts(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);req=self.open_request(f);before=self.sqlstate(f)
    def fail(n,c,d):
     if n=='m2_bootstrap_before_commit':raise OSError('injected precommit')
    f.core.fault_hook=fail;r=f.core.execute('task_open',req);f.core.fault_hook=None
    self.assertFalse(r['ok']);self.assertFalse(r['durable_committed']);self.assertEqual(before,self.sqlstate(f))
    again=f.core.execute('task_open',req);self.assertTrue(again['ok'],again)

 def test_unknown_offline_publication_landed_and_not_landed(self):
  for landed in (False,True):
   with self.subTest(profile='offline-copy',landed=landed):
    f=self.fresh('offline-copy');req=self.open_request(f);original=f.legacy._streamed_atomic_copy;once=[]
    def uncertain(src,dest,*args,**kw):
     if str(dest)==str(f.db) and not once:
      once.append(1)
      if landed:original(src,dest,*args,**kw)
      raise f.module.PMError('COMMIT_UNKNOWN','injected publication uncertainty',commit_state='unknown',plane='durable')
     return original(src,dest,*args,**kw)
    from compat_publication import copy_publication
    with copy_publication(f.core,uncertain):r=f.core.execute('task_open',req)
    self.assertFalse(r['ok']);self.assertEqual(r['commit_state'],'unknown');self.assertIsNone(r['durable_committed']);self.assertIsNone(r.get('receipt_id'))
    self.assertEqual(len(self.query(f,'SELECT * FROM pm_task_runs')),int(landed))
    again=f.core.execute('task_open',req);self.assertTrue(again['ok'],again);self.assert_receipt(f,again)
    self.assertEqual(bool(again.get('replayed')),landed);self.assertEqual(len(self.query(f,'SELECT * FROM pm_task_runs')),1)
    self.record('unknown-copy',landed=landed,response=r,recovered=again)

 def test_unknown_direct_commit_with_real_persisted_effect_requires_observation(self):
  f=self.fresh('local-direct');req=self.open_request(f);original=f.legacy.MemoryConnection.commit;once=[]
  def uncertain(conn,*a,**kw):
   value=original(conn,*a,**kw)
   if getattr(conn,'pm_authorized',False) and not once:
    once.append(1);conn.commit_unknown=True;raise f.module.PMError('COMMIT_UNKNOWN','injected landed direct uncertainty',commit_state='unknown',plane='durable')
   return value
  with mock.patch.object(f.legacy.MemoryConnection,'commit',uncertain):r=f.core.execute('task_open',req)
  self.assertFalse(r['ok']);self.assertEqual(r['commit_state'],'unknown');self.assertIsNone(r['durable_committed'])
  replay=f.core.execute('task_open',req);self.assertTrue(replay['ok']);self.assert_receipt(f,replay);self.assertTrue(replay['replayed'])

 def test_authenticated_historical_receipt_survives_new_input_and_unknown_observer(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);req,r=self.opened(f);n=self.notice(f,observation={'task_run_id':r['data']['task_run_id']});self.assertTrue(f.core.execute('request_notice',n)['ok'])
    before=self.sqlstate(f)
    def fail(n,c,d):
     if n=='m2_bootstrap_receipt_authenticated':raise f.module.PMError('COMMIT_UNKNOWN','injected replay observer uncertainty',commit_state='unknown',plane='durable')
    f.core.fault_hook=fail;again=f.core.execute('task_open',req);f.core.fault_hook=None
    self.assertFalse(again['ok']);self.assert_receipt(f,again);self.assertEqual(again['data']['current_transaction_outcome'],'unknown')
    self.assertEqual(again['data']['persisted_operation_result'],r['data']['persisted_operation_result']);self.assertEqual(before,self.sqlstate(f))

 def concurrent(self,f,requests):
  script="import sys,json;sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V;print('ready',flush=True);input();print(json.dumps(V.Core(L,sys.argv[2],direct_io=sys.argv[3]=='local-direct').execute('task_open',json.loads(sys.argv[4]))),flush=True)"
  children=[subprocess.Popen([sys.executable,'-B','-c',script,str(SCRIPTS),str(f.db),f.core.profile(),json.dumps(r)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for r in requests]
  try:
   for p in children:self.assertEqual(p.stdout.readline().strip(),'ready')
   for p in children:p.stdin.write('\n');p.stdin.flush()
   outputs=[]
   for p in children:
    out,err=p.communicate(timeout=25);self.assertEqual(p.returncode,0,err);outputs.append(json.loads(out.strip()))
   return outputs
  finally:
   for p in children:
    if p.poll() is None:p.kill();p.wait()

 def test_independent_process_identical_open_has_one_effect_receipt(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);req=self.open_request(f);out=self.concurrent(f,[req,{**req,'request_id':str(uuid.uuid4())}])
    self.assertTrue(all(x['ok'] for x in out),out);self.assertEqual(out[0]['receipt_id'],out[1]['receipt_id'])
    self.assertEqual(len(self.query(f,'SELECT * FROM pm_task_runs')),1);self.record('parallel-identical',profile=profile,responses=out)

 def test_independent_process_conflicting_open_same_operation_one_wins(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);a=self.open_request(f);b=copy.deepcopy(a);b['identity_binding']['source_ref']='caller:different'
    out=self.concurrent(f,[a,b]);self.assertEqual(sum(x['ok'] for x in out),1,out)
    self.assertEqual(next(x for x in out if not x['ok'])['error']['code'],'IDEMPOTENCY_KEY_REUSE')
    self.assertEqual(len(self.query(f,'SELECT * FROM pm_task_runs')),1)

 def test_distinct_operations_do_not_silently_duplicate_same_active_owner_task(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);a=self.open_request(f);b={**a,'operation_id':str(uuid.uuid4())}
    out=self.concurrent(f,[a,b]);self.assertEqual(sum(x['ok'] for x in out),1,out)
    self.assertEqual(next(x for x in out if not x['ok'])['error']['code'],'TASK_ALREADY_OPEN')
    self.assertEqual(len(self.query(f,'SELECT * FROM pm_task_runs')),1)

 def test_distinct_owner_runs_and_distinct_tasks_remain_separate(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);a,ar=self.opened(f)
    b=copy.deepcopy(a);b.update(operation_id=str(uuid.uuid4()),host_session_key='portable:bootstrap-B');b['identity_binding']['source_ref']='caller:bootstrap-B'
    br=f.core.execute('task_open',b);self.assertTrue(br['ok'],br)
    c=copy.deepcopy(a);c.update(operation_id=str(uuid.uuid4()),task_id='TASK-C');c['scope']['task_id']='TASK-C'
    cr=f.core.execute('task_open',c);self.assertTrue(cr['ok'],cr)
    self.assertEqual(len({x['data']['task_run_id'] for x in (ar,br,cr)}),3)
    self.assertEqual(len({x['data']['durable_session_id'] for x in (ar,br,cr)}),3)

 def test_existing_lease_and_clock_are_not_reset_or_bypassed(self):
  for profile in PROFILES:
   for variant in ('live','expired','clock'):
    with self.subTest(profile=profile,variant=variant):
     f=self.fixture(profile,migrate=False,open_task=True)
     claim=f.core.execute('task_claim',f.req(operation_id=str(uuid.uuid4()),task_id='TASK-A'));self.assertTrue(claim['ok'],claim)
     self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok']);f.identity2['host_session_key']='portable:new-owner'
     if variant=='expired':f.core.clock=lambda:2200000000000
     if variant=='clock':f.core.clock=lambda:1
     before=self.sqlstate(f);r=f.core.execute('task_open',self.open_request(f));self.assertFalse(r['ok']);self.assertEqual(before,self.sqlstate(f))

 def test_core_and_cli_fresh_paths_return_same_saved_identity(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);req=self.open_request(f);flags=['--direct-io'] if profile=='local-direct' else ['--no-direct-io']
    cmd=[sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(f.db),'task_open','--request-json','-',*flags]
    p=subprocess.run(cmd,input=json.dumps(req),capture_output=True,text=True,timeout=25);self.assertEqual(p.returncode,0,p.stderr)
    r=json.loads(p.stdout);self.assertTrue(r['ok'],r);self.assert_receipt(f,r)
    replay=f.core.execute('task_open',req);self.assertTrue(replay['replayed']);self.assertEqual(r['receipt_id'],replay['receipt_id'])

 def test_bootstrap_does_not_write_host_binding_files_or_continuity_checkpoint(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);before=self.sqlstate(f)['continuity'];req,r=self.opened(f)
    self.assertEqual(before,self.sqlstate(f)['continuity']);self.assertFalse(r['continuity_committed'])
    self.assertEqual(self.query(f,'SELECT * FROM pm_contexts'),[])
    self.assertFalse(r['data']['request_recovery_available']);self.assertFalse(r['data']['speed_enabled'])
    self.assertEqual(r['data']['input_binding'],'explicit_notice_controls_required')

 def test_unknown_direct_unlanded_commit_keeps_result_unproven(self):
  f=self.fresh('local-direct');req=self.open_request(f);original=f.legacy.MemoryConnection.commit;once=[]
  def uncertain(conn,*a,**kw):
   if getattr(conn,'pm_authorized',False) and not once:
    once.append(1);conn.commit_unknown=True;raise f.module.PMError('COMMIT_UNKNOWN','injected precommit uncertainty',commit_state='unknown',plane='durable')
   return original(conn,*a,**kw)
  with mock.patch.object(f.legacy.MemoryConnection,'commit',uncertain):r=f.core.execute('task_open',req)
  self.assertEqual(r['commit_state'],'unknown');self.assertIsNone(r['durable_committed']);self.assertIsNone(r.get('receipt_id'))
  self.assertEqual(self.query(f,'SELECT * FROM pm_task_runs'),[])
  again=f.core.execute('task_open',req);self.assertTrue(again['ok']);self.assertFalse(again.get('replayed'));self.assert_receipt(f,again)
  self.record('unknown-direct-unlanded',response=r,recovered=again)

 def test_failed_receipt_observation_does_not_guess_a_committed_id(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);req,r=self.opened(f);before=self.sqlstate(f)
    with mock.patch.object(f.core,'_guard',side_effect=f.module.PMError('STORAGE_BUSY','injected guard outage')):
     unseen=f.core.execute('task_open',req)
    self.assertFalse(unseen['ok']);self.assertEqual(unseen['commit_state'],'unknown');self.assertIsNone(unseen.get('receipt_id'));self.assertIsNone(unseen['durable_committed'])
    self.assertFalse(unseen['retry_safe']);self.assertEqual(before,self.sqlstate(f));self.assert_receipt(f,f.core.execute('task_open',req))

 def test_two_noticed_inputs_sharing_turn_hint_stay_distinct_and_keep_their_order(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);notices=[]
    for _ in range(2):
     n=self.notice(f,observation={'turn_id':'same-active-turn'});r=f.core.execute('request_notice',n);self.assertTrue(r['ok'],r);notices.append(r)
    _,r=self.opened(f);self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],0)
    for notice in notices:
     bind={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
       'event_id':notice['data']['event_id'],'expected_envelope_sha256':notice['data']['envelope_sha256'],
       'task_run_id':r['data']['task_run_id'],'confirmed':True}
     self.assertTrue(f.core.execute('notice_bind',bind)['ok']);self.assertTrue(f.core.execute('notice_bind',bind)['ok'])
    self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],2)
    # 6.6.8 (F55/F60): the second notice names the first as its predecessor, so one capture
    # records both, distinct and in that order, without a person confirming the order.
    cap=CaptureTests();capture=cap.capture_request(f)
    self.assertEqual(capture['pending_event_ids'],[n['data']['event_id'] for n in notices])
    out=f.core.execute('request_capture',capture);self.assertTrue(out['ok'],out)
    result=out['data']['persisted_operation_result']
    self.assertEqual((result['order_basis'],result['order_flagged']),('recorded_chain',False))
    self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE state='captured'")),2)

 def test_semantic_backup_failure_aborts_identity_and_preserves_pair(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);req=self.open_request(f);before=self.sqlstate(f)
    # 7.2.1 (Mac checks): the fallback backup on every computer (a Mac would clone; see support_clone_721).
    with mock.patch.object(f.legacy,'_sqlite_snapshot_locked',side_effect=OSError('injected semantic preimage failure')),no_native_clone():
     r=f.core.execute('task_open',req)
    self.assertFalse(r['ok']);self.assertEqual(self.sqlstate(f),before)
    self.assertTrue(f.core.execute('task_open',req)['ok'])

 def test_new_task_never_adopts_foreign_run_from_supplied_run_id(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);a,ar=self.opened(f);other=copy.deepcopy(a)
    other.update(operation_id=str(uuid.uuid4()),host_session_key='portable:B',task_run_id=ar['data']['task_run_id'])
    before=self.sqlstate(f);r=f.core.execute('task_open',other);self.assertFalse(r['ok']);self.assertEqual(before,self.sqlstate(f))
    status={'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,'host_session_key':'portable:B','task_run_id':ar['data']['task_run_id']}
    r=f.core.execute('request_status',status);self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'OWNER_MISMATCH')

 def test_historical_bootstrap_replay_preserves_result_after_later_generation(self):
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);req,r=self.opened(f)
    # Simulate a later authorized future control; not a new supported product API.
    cap=CaptureTests();cap.mutate_db(f,'UPDATE pm_task_runs SET context_generation=2 WHERE task_run_id=?',(r['data']['task_run_id'],))
    before=self.sqlstate(f);again=f.core.execute('task_open',req)
    self.assertTrue(again['ok']);self.assertTrue(again['replayed']);self.assertEqual(again['data']['context_generation'],0)
    self.assertEqual(again['data']['persisted_operation_result'],r['data']['persisted_operation_result']);self.assertEqual(before,self.sqlstate(f))
    self.assertFalse(again['data']['mutation_ready']);self.assertEqual(again['data']['applies_to_current_input'],'not_revalidated_on_replay')

 def test_scope_paths_use_requested_registered_root_not_prior_observation(self):
  import tempfile
  for profile in PROFILES:
   with self.subTest(profile=profile):
    f=self.fresh(profile);req=self.open_request(f);req['scope']['path_prefixes']=['safe']
    with tempfile.TemporaryDirectory() as t:
     old=Path(t)/'old';old.mkdir();outside=Path(t)/'outside';outside.mkdir()
     (old/'safe').symlink_to(outside,target_is_directory=True)
     f.core.workspace_root=old
     r=f.core.execute('task_open',req);self.assertTrue(r['ok'],r)
     self.assertEqual(f.core.workspace_root,f.core.project_root)
     # A path that escapes the ACTUAL registered root remains prohibited.
     (f.core.project_root/'escape').symlink_to(outside,target_is_directory=True)
     bad=self.open_request(f);bad['task_id']='TASK-B';bad['scope']['task_id']='TASK-B';bad['scope']['path_prefixes']=['escape']
     before=self.sqlstate(f);denied=f.core.execute('task_open',bad)
     self.assertFalse(denied['ok']);self.assertEqual(denied['error']['code'],'SCOPE_MISMATCH');self.assertEqual(before,self.sqlstate(f))
