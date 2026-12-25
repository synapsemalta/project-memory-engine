# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Fresh Attempt 01 / Milestone 1. Real temporary SQLite; no native host claims."""
from test_v610_migration import StoreFixture
import contextlib
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest import mock

ROOT=Path(__file__).resolve().parents[1]
SCRIPTS=ROOT/'codex-skills-folder/project-memory/scripts'

class M1Fixture(StoreFixture):
 def fixture(self,profile='local-direct',*,migrate=True,open_task=True):
  f=StoreFixture();f.setUp();self.addCleanup(f.doCleanups)
  f.core.explicit_direct=profile=='local-direct';f.migrate()
  if open_task:f.open_task()
  f.identity2={k:f.identity[k] for k in ('project_id','store_epoch','host_session_key','agent_id')}
  f.m1_request={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,'confirmed':True,'quiesced':True,'deadline_ms':30000}
  if migrate:
   result=f.core.execute('migrate_project',f.m1_request);self.assertTrue(result['ok'],result)
  return f
 def api(self,f,operation,**values):return f.core.execute(operation,{'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,**values})
 def notice(self,f,*,event=None,observation=None):
  return {'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
    'notice':{'event_id':event or 'EVT-'+str(uuid.uuid4()),'observation':observation or {}}}
 def query(self,f,sql,args=(),plane='durable'):
  path=f.db if plane=='durable' else f.memory/'runtime/continuity.sqlite'
  with contextlib.closing(sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True)) as c:
   c.row_factory=sqlite3.Row;return [dict(r) for r in c.execute(sql,args)]
 def sqlstate(self,f):
  out={}
  for plane in ('durable','continuity'):
   p=f.db if plane=='durable' else f.memory/'runtime/continuity.sqlite'
   with contextlib.closing(sqlite3.connect('file:'+str(p)+'?mode=ro',uri=True)) as c:
    out[plane]=list(c.iterdump())
  return out
 def foundation(self,f):
  m=f.module.load_module('pm62_test_foundation','memory_v62.py')
  return m,m.Foundation(f.core,vars(f.module))
 def notice_path(self,f,event_id,state):
  # M1-R2 owner namespace; retain the same existing content/mode assertions.
  _,foundation=self.foundation(f);foundation.request=f.identity2
  return foundation._notice_paths(event_id)[0 if state=='pending' else 1]
 def invoke_child(self,f,op,request,scripts=None):
  source=str(scripts or SCRIPTS)
  code="import sys,json;sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V;r=V.Core(L,sys.argv[2],direct_io=(sys.argv[3]=='local-direct')).execute(sys.argv[4],json.loads(sys.argv[5]));print(json.dumps(r))"
  p=subprocess.run([sys.executable,'-B','-c',code,source,str(f.db),f.core.profile(),op,json.dumps(request)],capture_output=True,text=True,timeout=25)
  self.assertEqual(p.returncode,0,p.stderr)
  return json.loads(p.stdout)

class MigrationFoundationTests(M1Fixture):
 def test_api2_discovery_is_readonly_and_incomplete_operations_are_blocked(self):
  for profile in ('local-direct','offline-copy'):
   with self.subTest(profile=profile):
    f=self.fixture(profile,migrate=False);before=self.sqlstate(f)
    r=self.api(f,'discover');self.assertTrue(r['ok'],r);self.assertEqual(r['status'],'migration_required')
    d=f.core.execute('migrate_project',{**f.m1_request,'dry_run':True});self.assertTrue(d['ok'],d)
    self.assertEqual(self.sqlstate(f),before);self.assertFalse((f.memory/'runtime/migration-v8.json').exists())
    for op in ('request_capture','request_complete','request_progress','request_select','request_plan_action','commit_memory','jobs_run','checkpoint_task','resume_task','task_open','restore_project','maintenance','context_reset'):
     r=self.api(f,op);self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'MILESTONE_UNAVAILABLE');self.assertFalse(r['data']['mutation_ready'])
 def test_migration_versions_preserves_all_original_columns_and_config(self):
  for profile in ('local-direct','offline-copy'):
   with self.subTest(profile=profile):
    f=self.fixture(profile,migrate=False);cfg=(f.memory/'config.yaml').read_bytes();m,x=self.foundation(f)
    old_commits=self.query(f,'SELECT * FROM pm_commits')
    old={}
    for plane in ('durable','continuity'):
     with f.core.connection(maintenance=True,plane=plane) as c:old[plane]=x._fingerprint(c)
    r=f.core.execute('migrate_project',f.m1_request);self.assertTrue(r['ok'],r);self.assertTrue(r['data']['paired_foundation_complete'])
    for plane,schema in [('durable','8'),('continuity','3')]:
     path=f.db if plane=='durable' else f.memory/'runtime/continuity.sqlite'
     with contextlib.closing(sqlite3.connect(path)) as c:
      now=x._fingerprint(c,{k:v['columns'] for k,v in old[plane].items()})
      if plane=='durable':
       self.assertEqual(self.query(f,"SELECT * FROM pm_commits WHERE operation_type!='migrate_project_v8'"),old_commits)
       self.assertEqual(now['pm_commits']['rows'],old[plane]['pm_commits']['rows']+1)
       now.pop('pm_commits');old[plane].pop('pm_commits')
      self.assertEqual(now,old[plane])
      table='meta' if plane=='durable' else 'continuity_meta';self.assertEqual(c.execute('SELECT value FROM '+table+" WHERE key='schema_version'").fetchone()[0],schema)
    self.assertEqual((f.memory/'config.yaml').read_bytes(),cfg)
    self.assertEqual(self.query(f,'SELECT request_mode,input_revision FROM pm_task_runs')[0],{'request_mode':'legacy_unbound','input_revision':0})
    self.assertFalse(r['data']['request_recovery_available']);self.assertFalse(r['data']['speed_enabled'])
 def test_each_stage_interruption_resumes_identical_operation_without_duplicate_receipt(self):
  for profile in ('local-direct','offline-copy'):
   for stage in range(1,7):
    with self.subTest(profile=profile,stage=stage):
     f=self.fixture(profile,migrate=False)
     def fault(name,c,d):
      if name=='m1_after_stage' and d['stage']==stage:raise SystemExit('simulated crash after durable journal stage')
     f.core.fault_hook=fault
     with self.assertRaises(SystemExit):f.core.execute('migrate_project',f.m1_request)
     f.core.fault_hook=None
     blocked=self.api(f,'request_complete');self.assertFalse(blocked['ok'])
     r=f.core.execute('migrate_project',f.m1_request);self.assertTrue(r['ok'],r)
     self.assertEqual(self.query(f,"SELECT COUNT(*) n FROM pm_commits WHERE operation_type='migrate_project_v8'")[0]['n'],1)
     before=self.sqlstate(f);again=f.core.execute('migrate_project',{**f.m1_request,'request_id':str(uuid.uuid4())});self.assertTrue(again['ok'],again);self.assertEqual(self.sqlstate(f),before)
 def test_known_commit_fault_and_final_journal_failure_are_incomplete_not_false_success(self):
  for profile in ('local-direct','offline-copy'):
   for window in ('after_commit','final_journal'):
    with self.subTest(profile=profile,window=window):
     f=self.fixture(profile,migrate=False);once=[]
     def fault(name,c,d):
      if not once and ((window=='after_commit' and name=='after_commit' and d['plane']=='continuity') or (window=='final_journal' and name=='m1_before_journal' and d['stage']==6)):
       once.append(1);raise OSError('injected journal/observer failure')
     f.core.fault_hook=fault;r=f.core.execute('migrate_project',f.m1_request);self.assertFalse(r['ok'],r);self.assertFalse(r['data']['paired_foundation_complete']);self.assertTrue(r['durable_committed']);self.assertTrue(r['continuity_committed'])
     self.assertLess(r['data']['persisted_stage'],6)
     f.core.fault_hook=None;self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])
 def test_backup_failure_conflict_and_corrupt_journal_refuse(self):
  f=self.fixture(migrate=False);before=self.sqlstate(f)
  with mock.patch.object(f.legacy,'_sqlite_snapshot_locked',side_effect=OSError('preimage unavailable')):
   r=f.core.execute('migrate_project',f.m1_request)
  self.assertFalse(r['ok']);self.assertEqual(self.sqlstate(f),before)
  r=f.core.execute('migrate_project',{**f.m1_request,'operation_id':str(uuid.uuid4())});self.assertEqual(r['error']['code'],'IDEMPOTENCY_KEY_REUSE')
  p=f.memory/'runtime/migration-v8.json';j=json.loads(p.read_text());j['stage']=6;p.write_text(json.dumps(j))
  r=f.core.execute('migrate_project',f.m1_request);self.assertFalse(r['ok']);self.assertEqual(self.sqlstate(f),before)
 def test_unknown_offline_publication_refuses_and_same_operation_recovers(self):
  f=self.fixture('offline-copy',migrate=False);original=f.legacy._streamed_atomic_copy;once=[]
  def uncertain(src,dest,*args,**kwargs):
   result=original(src,dest,*args,**kwargs)
   if str(dest)==str(f.db) and not once:once.append(1);raise f.module.PMError('COMMIT_UNKNOWN','injected after replacement',commit_state='unknown')
   return result
  from compat_publication import copy_publication
  with copy_publication(f.core,uncertain):r=f.core.execute('migrate_project',f.m1_request)
  self.assertFalse(r['ok']);self.assertEqual(r['commit_state'],'unknown');self.assertIsNone(r['durable_committed']);self.assertFalse(r['retry_safe'])
  self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])
 def test_older_api_and_raw_authorized_writer_refused_without_mutation(self):
  for profile in ('local-direct','offline-copy'):
   with self.subTest(profile=profile):
    f=self.fixture(profile);before=self.sqlstate(f)
    for op in ('commit_memory','checkpoint_task','migrate_project','maintenance','jobs_run'):
     r=f.core.execute(op,f.req(operation_id=str(uuid.uuid4()),**({'max_jobs':1} if op=='jobs_run' else {})))
     self.assertFalse(r['ok'],r)
    for plane,path in [('durable',f.db),('continuity',f.memory/'runtime/continuity.sqlite')]:
     with contextlib.closing(sqlite3.connect(path)) as c:
      c.create_function('pm_write_authorized',0,lambda:1);c.create_function('pm_maintenance_authorized',0,lambda:1)
      table='meta' if plane=='durable' else 'continuity_meta'
      with self.assertRaises(sqlite3.Error):c.execute('UPDATE '+table+" SET value='7' WHERE key='schema_version'")
    self.assertEqual(self.sqlstate(f),before)
 def test_unconfirmed_copied_and_unknown_future_migrations_refuse(self):
  f=self.fixture(migrate=False);r=f.core.execute('migrate_project',{**f.m1_request,'quiesced':False});self.assertEqual(r['error']['code'],'CONFIRMATION_REQUIRED')
  with tempfile.TemporaryDirectory() as t:
   copyroot=Path(t)/'copy';shutil.copytree(f.memory,copyroot/'project_memory')
   copied=f.module.Core(f.legacy,str(copyroot/'project_memory/memory.sqlite'),direct_io=True)
   r=copied.execute('migrate_project',f.m1_request);self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'SCOPE_MISMATCH')
 def test_actual_process_exit_after_stage_restarts(self):
  f=self.fixture(migrate=False)
  code="import sys,json,os;sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V;c=V.Core(L,sys.argv[2],direct_io=True);c.fault_hook=lambda n,c,d:os._exit(77) if n=='m1_after_stage' and d['stage']==2 else None;c.execute('migrate_project',json.loads(sys.argv[3]))"
  p=subprocess.run([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),json.dumps(f.m1_request)],capture_output=True,text=True,timeout=25)
  self.assertEqual(p.returncode,77);r=f.core.execute('migrate_project',f.m1_request);self.assertTrue(r['ok'],r)

class NoticeFoundationTests(M1Fixture):
 def test_portable_notice_is_private_metadata_and_remains_pending_capture(self):
  for profile in ('local-direct','offline-copy'):
   with self.subTest(profile=profile):
    f=self.fixture(profile);req=self.notice(f);r=f.core.execute('request_notice',req);self.assertTrue(r['ok'],r)
    self.assertTrue(r['notice_persisted']);self.assertTrue(r['notice_imported']);self.assertFalse(r['data']['mutation_ready'])
    path=self.notice_path(f,r['data']['event_id'],'processed');self.assertEqual(path.stat().st_mode&0o777,0o600)
    body=json.loads(path.read_text());integrity=body.pop('integrity_sha256');self.assertEqual(f.module.digest(body),integrity)
    self.assertEqual(body['immutable_sha256'],f.module.digest(body['immutable']))
    self.assertNotIn('prompt',path.read_text());self.assertEqual(self.query(f,'SELECT state FROM pm_input_events')[0]['state'],'pending')
    self.assertEqual(self.api(f,'notice_status')['data']['pending_capture_count'],1)
 def test_retry_after_generation_or_binding_observation_reuses_original_envelope(self):
  for profile in ('local-direct','offline-copy'):
   with self.subTest(profile=profile):
    f=self.fixture(profile);req=self.notice(f,observation={'context_generation':0});r=f.core.execute('request_notice',req);self.assertTrue(r['ok'],r)
    path=self.notice_path(f,r['data']['event_id'],'processed');before=path.read_bytes()
    again=copy.deepcopy(req);again['notice']['observation']={'context_generation':9,'task_run_id':f.identity['task_run_id'],'turn_id':'later-delivery'}
    r2=f.core.execute('request_notice',again);self.assertTrue(r2['ok'],r2);self.assertTrue(r2['data']['replayed']);self.assertEqual(path.read_bytes(),before)
    self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],1)
 def test_two_new_inputs_same_turn_and_identical_text_not_used_as_dedup(self):
  f=self.fixture();events=[]
  for _ in range(2):
   r=f.core.execute('request_notice',self.notice(f,observation={'turn_id':'same-turn'}));self.assertTrue(r['ok'],r);events.append(r['data']['event_id'])
  self.assertNotEqual(*events);self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],2)
  req=self.notice(f);req['notice']['prompt']='same words';r=f.core.execute('request_notice',req);self.assertFalse(r['ok']);self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),2)
 def test_stable_internal_message_identity_distinguishes_turn_from_input_and_detects_conflict(self):
  for profile in ('local-direct','offline-copy'):
   with self.subTest(profile=profile):
    f=self.fixture(profile);m,x=self.foundation(f)
    def incoming(mid,kind='user_message',generation=0):
     req=self.notice(f,observation={'turn_id':'same-turn','context_generation':generation});req['notice'].pop('event_id');req['notice']['event_kind']=kind
     return x.execute('request_notice',req,ingress=m.IngressEvidence('synthetic-fixture','fixture-v1-input',mid,stable_per_message=True))
    a=incoming('input-1');self.assertTrue(a['ok'],a);b=incoming('input-1',generation=7);self.assertTrue(b['ok'],b);self.assertEqual(a['data']['event_id'],b['data']['event_id'])
    conflict=incoming('input-1','user_correction');self.assertFalse(conflict['ok']);self.assertEqual(conflict['error']['code'],'INPUT_IDENTITY_CONFLICT')
    distinct=incoming('input-2');self.assertTrue(distinct['ok']);self.assertNotEqual(a['data']['event_id'],distinct['data']['event_id'])
    self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),2)
 def test_pending_survives_database_outage_then_imports_once(self):
  for profile in ('local-direct','offline-copy'):
   with self.subTest(profile=profile):
    f=self.fixture(profile);req=self.notice(f)
    with mock.patch.object(f.core,'connection',side_effect=f.module.PMError('STORAGE_BUSY','injected unavailable store')):r=f.core.execute('request_notice',req)
    self.assertFalse(r['ok']);self.assertTrue(r['notice_persisted']);self.assertFalse(r['durable_committed'])
    self.assertTrue((self.notice_path(f,req['notice']['event_id'],'pending')).is_file())
    new=f.module.Core(f.legacy,str(f.db),direct_io=profile=='local-direct');r=new.execute('request_notice',req);self.assertTrue(r['ok'],r)
    self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],1)
 def test_import_before_archive_crash_replays_without_second_input_revision(self):
  for profile in ('local-direct','offline-copy'):
   with self.subTest(profile=profile):
    f=self.fixture(profile);req=self.notice(f)
    def stop(n,c,d):
     if n=='m1_notice_imported':raise SystemExit('stop before archive')
    f.core.fault_hook=stop
    with self.assertRaises(SystemExit):f.core.execute('request_notice',req)
    f.core.fault_hook=None;r=f.core.execute('request_notice',req);self.assertTrue(r['ok'],r);self.assertTrue(r['data']['replayed'])
    self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],1)
 def test_before_commit_rolls_back_import_and_incidental_run_revision(self):
  f=self.fixture();req=self.notice(f)
  def fail(n,c,d):
   if n=='m1_notice_before_commit':raise OSError('injected before commit')
  f.core.fault_hook=fail;r=f.core.execute('request_notice',req);self.assertFalse(r['ok']);self.assertTrue(r['notice_persisted']);self.assertFalse(r['durable_committed'])
  self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[]);self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],0)
  f.core.fault_hook=None;self.assertTrue(f.core.execute('request_notice',req)['ok'])
 def test_after_commit_notice_observer_keeps_known_import_true(self):
  f=self.fixture();req=self.notice(f)
  def fail(n,c,d):
   if n=='after_commit' and d['plane']=='durable':raise OSError('observer after known commit')
  f.core.fault_hook=fail;r=f.core.execute('request_notice',req);self.assertFalse(r['ok']);self.assertTrue(r['durable_committed']);self.assertTrue(r['notice_imported'],r)
  f.core.fault_hook=None;r=f.core.execute('request_notice',req);self.assertTrue(r['ok']);self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),1)
 def test_unknown_epoch_requires_explicit_resolution_retains_original_hash_and_late_binding(self):
  for profile in ('local-direct','offline-copy'):
   with self.subTest(profile=profile):
    f=self.fixture(profile);req=self.notice(f);req['store_epoch']=None;r=f.core.execute('request_notice',req)
    self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'NOTICE_EPOCH_UNRESOLVED');self.assertTrue(r['notice_persisted'])
    event=req['notice']['event_id'];path=self.notice_path(f,event,'pending');raw=path.read_bytes();body=json.loads(raw);body.pop('integrity_sha256');envhash=f.module.digest(body)
    resolve=self.api(f,'notice_resolve_epoch',event_id=event,expected_envelope_sha256=envhash,confirmed=True,reason='same_store_after_outage',operation_id=str(uuid.uuid4()));self.assertTrue(resolve['ok'],resolve)
    processed=self.notice_path(f,event,'processed');self.assertEqual(processed.read_bytes(),raw)
    bind=self.api(f,'notice_bind',event_id=event,expected_envelope_sha256=envhash,task_run_id=f.identity['task_run_id'],confirmed=True,operation_id=str(uuid.uuid4()));self.assertTrue(bind['ok'],bind)
    self.assertEqual(processed.read_bytes(),raw);self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],1)
    retry={**req,'store_epoch':f.identity2['store_epoch']};retry['notice']['observation']={'context_generation':12};self.assertTrue(f.core.execute('request_notice',retry)['ok'])
 def test_corrupt_file_missing_file_and_cross_owner_reuse_are_explicit_failures(self):
  f=self.fixture();req=self.notice(f);r=f.core.execute('request_notice',req);self.assertTrue(r['ok'],r)
  path=self.notice_path(f,req['notice']['event_id'],'processed');old=path.read_bytes()
  other={**req,'host_session_key':'test:other'};r=f.core.execute('request_notice',other);self.assertEqual(r['error']['code'],'INPUT_IDENTITY_CONFLICT');self.assertEqual(path.read_bytes(),old)
  body=json.loads(old);body['first_observation']['context_generation']=90;path.write_text(json.dumps(body));r=f.core.execute('request_notice',req);self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'RECOVERY_REQUIRED')
  path.unlink();status=self.api(f,'notice_status');self.assertFalse(status['ok']);self.assertEqual(status['error']['code'],'NOTICE_NOT_FOUND')
 def test_notice_sidecar_publish_process_exit_restarts_once(self):
  f=self.fixture();req=self.notice(f)
  code="import sys,json,os;sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V;c=V.Core(L,sys.argv[2],direct_io=True);c.fault_hook=lambda n,c,d:os._exit(78) if n=='m1_notice_persisted' else None;c.execute('request_notice',json.loads(sys.argv[3]))"
  p=subprocess.run([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),json.dumps(req)],capture_output=True,text=True,timeout=25);self.assertEqual(p.returncode,78)
  self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[])
  result=self.invoke_child(f,'request_notice',req);self.assertTrue(result['ok'],result);self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],1)
 def test_simultaneous_independent_delivery_deduplicates(self):
  for profile in ('local-direct','offline-copy'):
   with self.subTest(profile=profile):
    f=self.fixture(profile);req=self.notice(f)
    code="import sys,json;sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V;print('READY',flush=True);sys.stdin.readline();print(json.dumps(V.Core(L,sys.argv[2],direct_io=(sys.argv[3]=='local-direct')).execute('request_notice',json.loads(sys.argv[4]))),flush=True)"
    children=[subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),profile,json.dumps(req)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for _ in range(2)]
    try:
     for p in children:self.assertEqual(p.stdout.readline().strip(),'READY')
     for p in children:p.stdin.write('GO\n');p.stdin.flush()
     results=[]
     for p in children:
      out,err=p.communicate(timeout=25);self.assertEqual(p.returncode,0,err);results.append(json.loads(out))
     self.assertTrue(all(r['ok'] for r in results),results);self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),1);self.assertEqual(self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision'],1)
    finally:
     for p in children:
      if p.poll() is None:p.kill();p.wait()
 def test_unknown_notice_publication_keeps_pending_and_requires_observation(self):
  f=self.fixture('offline-copy');req=self.notice(f);real=f.legacy._streamed_atomic_copy;once=[]
  def uncertain(src,dest,*a,**k):
   result=real(src,dest,*a,**k)
   if str(dest)==str(f.db) and not once:once.append(1);raise OSError('uncertain offline replace')
   return result
  from compat_publication import copy_publication
  with copy_publication(f.core,uncertain):r=f.core.execute('request_notice',req)
  self.assertFalse(r['ok']);self.assertEqual(r['commit_state'],'unknown');self.assertIsNone(r['durable_committed']);self.assertTrue(r['notice_persisted'])
  self.assertTrue(f.core.execute('request_notice',req)['ok']);self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),1)
 def test_overflow_symlink_and_native_json_claim_refuse(self):
  f=self.fixture();folder=f.memory/'runtime/pending/intents';folder.mkdir(parents=True)
  for _ in range(65):(folder/('EVT-'+str(uuid.uuid4())+'.json')).write_text('{}')
  r=f.core.execute('request_notice',self.notice(f));self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')
  for p in folder.glob('*'):p.unlink()
  folder.rmdir();folder.symlink_to(f.root,target_is_directory=True)
  r=f.core.execute('request_notice',self.notice(f));self.assertEqual(r['error']['code'],'SCOPE_MISMATCH')
  req=self.notice(f);req['native_authority']=True;r=f.core.execute('request_notice',req);self.assertEqual(r['error']['code'],'VALIDATION_ERROR')
 def test_api2_cli_and_registered_tool_dispatch_do_not_open_completion(self):
  f=self.fixture();req=self.notice(f);reqfile=f.root/'request.json';reqfile.write_text(json.dumps(req))
  p=subprocess.run([sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(f.db),'request_notice','--request-json',str(reqfile),'--direct-io'],text=True,capture_output=True,timeout=25)
  self.assertEqual(p.returncode,0,p.stderr);self.assertTrue(json.loads(p.stdout)['notice_imported'])
  p=subprocess.run([sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(f.db),'request_complete','--request-json',str(reqfile),'--direct-io'],text=True,capture_output=True,timeout=25)
  self.assertNotEqual(p.returncode,0);self.assertEqual(json.loads(p.stdout)['error']['code'],'MILESTONE_UNAVAILABLE')
  # Same actual helper entry point used by the full facade. No transport claim.
  r=f.legacy.execute_v61(str(f.db),'request_complete',req,direct_io=True)
  self.assertFalse(r['ok']);self.assertFalse(r['data']['request_recovery_available'])

if __name__=='__main__':unittest.main(verbosity=2)
