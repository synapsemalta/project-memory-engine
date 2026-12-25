# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Migration, owner isolation, monotonic fencing and receipt recovery."""
from test_v610_core import CoreFixture
import copy
import contextlib
import json
import sqlite3
import unittest
import uuid
from unittest import mock

class StoreFixture(CoreFixture):
 def setUp(self):
  super().setUp();self.identity={'host_session_key':'test:chat-A','agent_id':'root'}
 def req(self,**values):return self.request(**(self.identity|values))
 def mutate(self,op,**values):return self.core.execute(op,self.req(operation_id=str(uuid.uuid4()),**values))
 def migrate(self):
  # 7.0.2: set-up asks for the engine's longest deadline (30 s, not the 5 s default) so a busy machine cannot fail
  # the fixture before the test starts; deadline_ms is not part of a request's identity.
  r=self.mutate('migrate_project',confirmed=True,quiesced=True,deadline_ms=30000);self.assertTrue(r['ok'],r)
  self.identity.update(project_id=r['project_id'],store_epoch=r['store_epoch']);return r
 def open_task(self,task_id='TASK-A',scope=None):
  r=self.mutate('task_open',task_id=task_id,worktree_id='WT-main',objective='Exercise complete task contracts',scope=scope or {'project_id':self.identity['project_id'],'level':'project'},deadline_ms=30000)
  self.assertTrue(r['ok'],r);self.identity.update(task_run_id=r['data']['task_run_id'],context_generation=r['data']['context_generation']);return r
 def rows(self,query,plane='durable'):
  with self.core.connection(plane=plane,maintenance=True) as c:return [dict(r) for r in c.execute(query)]

class MigrationTests(StoreFixture):
 def test_migration_preserves_legacy_sources_vectors_and_metadata(self):
  self.legacy_db()
  with contextlib.closing(sqlite3.connect(self.db)) as c:
   c.execute("INSERT INTO sessions VALUES('S','2020-01-01',NULL,NULL)")
   c.execute("INSERT INTO decisions(decision_id,status,summary,rationale,tags) VALUES('D','implemented','Keep private','Actual legacy text','local')")
   c.execute("INSERT INTO embeddings VALUES('decisions','D','old-model',1,?, 'old')",(b'\x00\x00\x80\x3f',))
   c.execute("INSERT INTO meta VALUES('custom','preserve')");c.commit()
  before=self.rows('SELECT * FROM decisions');vectors=self.rows('SELECT * FROM embeddings')
  migrated=self.migrate()
  self.assertEqual(before,self.rows('SELECT * FROM decisions'));self.assertEqual(vectors,self.rows('SELECT * FROM embeddings'))
  revision=json.loads(self.rows('SELECT * FROM pm_versions')[0]['payload_json'])
  self.assertEqual(revision['authority'],'legacy_operative');self.assertEqual(revision['legacy']['status'],'implemented')
  self.assertEqual(self.rows("SELECT value FROM meta WHERE key='custom'")[0]['value'],'preserve')
  self.assertEqual(self.rows('SELECT * FROM pm_vectors'),[])
  self.assertTrue(migrated['data']['backups']['durable']['sha256'])
 def test_migration_dry_run_preserves_all_database_bytes(self):
  self.legacy_db();before=self.db.read_bytes();r=self.mutate('migrate_project',dry_run=True)
  self.assertTrue(r['ok'],r);self.assertEqual(self.db.read_bytes(),before);self.assertFalse((self.memory/'runtime/migration-v7.json').exists())
 def test_each_migration_stage_restarts_without_duplicate_history(self):
  for stage in range(1,8):
   with self.subTest(stage=stage):
    separate=StoreFixture();separate.setUp()
    try:
     operation=str(uuid.uuid4());req=separate.req(operation_id=operation,confirmed=True,quiesced=True)
     def crash(name,core,details):
      if name=='migration_stage_'+str(stage):raise SystemExit('simulated process stop')
     separate.core.fault_hook=crash
     with self.assertRaises(SystemExit):separate.core.execute('migrate_project',req)
     separate.core.fault_hook=None;r=separate.core.execute('migrate_project',req)
     self.assertTrue(r['ok'],r)
     self.assertEqual(separate.rows('SELECT COUNT(*) AS n FROM pm_commits')[0]['n'],1)
     self.assertEqual(separate.rows("SELECT value FROM meta WHERE key='schema_version'")[0]['value'],'7')
     self.assertEqual(separate.rows("SELECT value FROM continuity_meta WHERE key='schema_version'",'continuity')[0]['value'],'2')
     self.assertEqual(json.loads((separate.memory/'runtime/migration-v7.json').read_text())['stage'],7)
    finally:separate.doCleanups()
 def test_raw_writer_rejected_and_versions_immutable(self):
  self.legacy_db();self.migrate()
  with contextlib.closing(sqlite3.connect(self.db)) as c:
   with self.assertRaises(sqlite3.DatabaseError):c.execute("INSERT INTO tasks(task_id,status,summary) VALUES('bypass','active','bad')")
   with self.assertRaises(sqlite3.DatabaseError):c.execute("UPDATE meta SET value='6' WHERE key='schema_version'")
  self.assertEqual(self.rows('SELECT * FROM tasks'),[])
 def test_mandatory_preimage_failure_blocks_migration(self):
  self.legacy_db()
  with mock.patch.object(self.legacy,'_sqlite_snapshot',side_effect=OSError('backup failed')):r=self.mutate('migrate_project',confirmed=True,quiesced=True)
  self.assertFalse(r['ok']);self.assertEqual(self.rows("SELECT value FROM meta WHERE key='schema_version'")[0]['value'],'6')

class TaskTests(StoreFixture):
 def setUp(self):super().setUp();self.migrate();self.open_task()
 def test_separate_runs_bind_explicit_owner_and_session(self):
  first=dict(self.identity);self.identity.pop('task_run_id');self.identity.pop('context_generation');self.identity['host_session_key']='test:chat-B';second=self.open_task()
  self.assertNotEqual(first['task_run_id'],second['data']['task_run_id'])
  self.assertEqual(len(self.rows('SELECT * FROM sessions')),2)
  r=self.core.execute('task_claim',self.req(operation_id=str(uuid.uuid4()),task_run_id=first['task_run_id'],task_id='TASK-A'))
  self.assertEqual(r['error']['code'],'OWNER_MISMATCH')
 def test_claim_release_reclaim_fence_never_resets(self):
  self.core.clock=lambda:2000000000000
  a=self.mutate('task_claim',task_id='TASK-A');self.assertTrue(a['ok'],a);fence=a['data']['fence']
  released=self.mutate('task_release',task_id='TASK-A',fence=fence);self.assertTrue(released['ok'],released)
  close=self.mutate('task_close');self.assertEqual(close['error']['code'],'FENCE_EXPIRED')
  b=self.mutate('task_claim',task_id='TASK-A',expected_fence=fence);self.assertEqual(b['data']['fence'],fence+1)
  stale=self.mutate('task_close',task_fence=fence);self.assertEqual(stale['error']['code'],'FENCE_EXPIRED')
 def test_receipt_replay_precedes_changed_generation_and_reuses_fence(self):
  req=self.req(operation_id=str(uuid.uuid4()),task_id='TASK-A');a=self.core.execute('task_claim',req)
  b=self.core.execute('task_claim',dict(req,request_id=str(uuid.uuid4()),deadline_ms=10000));self.assertEqual(a['receipt_id'],b['receipt_id']);self.assertTrue(b['replayed'])
  changed=self.core.execute('task_claim',dict(req,lease_seconds=40));self.assertEqual(changed['error']['code'],'IDEMPOTENCY_KEY_REUSE')
  resetreq=self.req(operation_id=str(uuid.uuid4()),reason='compaction',previous_context_generation=0,observed_host_generation=1)
  reset=self.core.execute('context_reset',resetreq);self.assertEqual(reset['data']['context_generation'],1)
  replay=self.core.execute('context_reset',resetreq);self.assertTrue(replay['replayed']);self.assertEqual(replay['receipt_id'],reset['receipt_id'])
 def test_a_late_turn_goes_on_and_clock_regression_fails_closed(self):
  # 8.3.0: a turn that ran out by the clock stays its run's while nobody else claimed the task; a wrong fence never passes.
  self.core.clock=lambda:2000000000000;a=self.mutate('task_claim',task_id='TASK-A',lease_seconds=30);fence=a['data']['fence']
  self.core.clock=lambda:2000000030001;r=self.mutate('task_close',task_fence=fence+1);self.assertEqual(r['error']['code'],'FENCE_EXPIRED')
  self.core.clock=lambda:1900000000000;r=self.mutate('task_claim',task_id='TASK-A');self.assertEqual(r['error']['code'],'RECOVERY_REQUIRED')
  self.core.clock=lambda:2000000030001;r=self.mutate('task_close',task_fence=fence);self.assertTrue(r['ok'],r)
 def test_postcommit_fault_retains_successful_result(self):
  def fault(name,core,details):
   if name=='after_commit':raise OSError('post-commit observer failed')
  self.core.fault_hook=fault;r=self.mutate('task_claim',task_id='TASK-A');self.assertTrue(r['ok'],r);self.assertTrue(r['durable_committed']);self.assertFalse(r['retry_safe']);self.assertIsNotNone(r['receipt_id'])
  self.assertEqual(r['warnings'][0]['code'],'FOLLOW_UP_FAILED')

if __name__=='__main__':unittest.main(verbosity=2)
