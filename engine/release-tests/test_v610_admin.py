# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Recovery, explicit maintenance, approval promotion and ferry publication."""
import test_v610_workers as worker_fixtures
from test_v610_context import ContextFixture
import copy
import json
import sqlite3
import unittest
import uuid
from unittest import mock

class AdminTests(ContextFixture):
 cp=worker_fixtures.WorkerTests.cp
 enable_provider=worker_fixtures.WorkerTests.enable_provider
 worker=worker_fixtures.WorkerTests.worker
 def test_duplicate_host_event_does_not_reset_a_recovered_baseline(self):
  request=self.req(operation_id=str(uuid.uuid4()),reason='compaction',previous_context_generation=0,observed_host_generation=3)
  a=self.core.execute('context_reset',request);self.assertTrue(a['ok'],a);self.identity['context_generation']=1;self.prepare()
  duplicate=self.core.execute('context_reset',dict(request,operation_id=str(uuid.uuid4())));self.assertTrue(duplicate['ok'],duplicate);self.assertTrue(duplicate['data']['deduplicated_host_event']);self.assertFalse(duplicate['data']['baseline_required'])
  self.assertEqual(self.rows('SELECT context_generation FROM pm_task_runs')[0]['context_generation'],1)
 def test_pending_emergency_blocks_old_ticket_and_is_reconciled_once(self):
  old=self.prepare()['data']['context_id'];request=self.req(operation_id=str(uuid.uuid4()),reason='compaction',previous_context_generation=0,observed_host_generation=4)
  path=self.core.write_pending_reset(request)
  r=self.commit([self.mutation(record_id='A')],old);self.assertEqual(r['error']['code'],'REBASE_REQUIRED');self.assertEqual(self.rows('SELECT * FROM tasks'),[])
  self.identity['context_generation']=1;prepared=self.prepare();self.assertTrue(prepared['data']['mutation_ready']);self.assertEqual(self.rows('SELECT context_generation FROM pm_task_runs')[0]['context_generation'],1)
 def test_promotion_is_receipted_and_ledger_prevents_new_id_duplicate(self):
  self.prepare();cp=self.mutate('checkpoint_task',payload=self.cp());self.assertTrue(cp['ok'],cp);self.approve()
  items=[self.mutation('decision','D',status='accepted')]
  request=self.req(operation_id=str(uuid.uuid4()),checkpoint_id=cp['data']['checkpoint_id'],context_id=self.prepare()['data']['context_id'],items=items)
  result=self.core.execute('promote_task_checkpoint',request);self.assertTrue(result['ok'],result)
  replay=self.core.execute('promote_task_checkpoint',request);self.assertTrue(replay['replayed']);self.assertEqual(result['receipt_id'],replay['receipt_id'])
  self.assertEqual(len(self.rows('SELECT * FROM checkpoint_promotions')),1);self.worker()
  self.assertEqual(self.rows('SELECT status FROM checkpoints','continuity')[0]['status'],'promoted')
 def test_cleanup_keeps_history_receipts_failed_jobs_and_rejects_old_cursor(self):
  self.core.clock=lambda:2000000000000;prepared=self.prepare();r=self.commit([self.mutation(record_id='A')]);self.worker()
  count=len(self.rows('SELECT * FROM pm_commits'));history=self.rows('SELECT * FROM pm_versions');self.core.clock=lambda:2004000000000
  result=self.mutate('maintenance',action='cleanup',confirmed=True,limit=1000);self.assertTrue(result['ok'],result)
  self.assertEqual(history,self.rows('SELECT * FROM pm_versions'));self.assertGreaterEqual(len(self.rows('SELECT * FROM pm_commits')),count)
  self.assertEqual(len(self.rows("SELECT * FROM pm_jobs WHERE state='blocked'")),1)
  stale=self.core.execute('memory_changes',self.req(cursor=prepared['data']['cursor'],context_id=prepared['data']['context_id']));self.assertEqual(stale['error']['code'],'REBASE_REQUIRED')
 def test_absent_fts_fallback_and_damaged_fts_failure_are_distinct(self):
  self.assertTrue(self.commit([self.mutation(record_id='A')])['ok'])
  with self.core.connection(write=True,maintenance=True) as c:
   c.pm_authorized=True;c.execute('DROP TABLE mem_fts');self.module.set_meta(c,'pm_fts_capability','unavailable')
  result=self.prepare();self.assertEqual(result['data']['retrieval']['keyword_status'],'unavailable_lexical_fallback')
  rebuilt=self.mutate('maintenance',action='reindex_fts',confirmed=True);self.assertTrue(rebuilt['ok'],rebuilt)
  with self.core.connection(write=True,maintenance=True) as c:c.pm_authorized=True;c.execute('DROP TABLE mem_fts')
  failed=self.core.execute('prepare_context',self.req(query='fixture'));self.assertEqual(failed['error']['code'],'RECOVERY_REQUIRED')
 def test_ferry_v2_consumption_follows_commit_and_receipt_replays(self):
  self.enable_provider();self.assertTrue(self.commit([self.mutation(record_id='A')])['ok']);self.core.embedding_config=self.legacy.embed_config(str(self.memory))
  job=self.core._claim_job('ferry',[self.rows("SELECT job_id FROM pm_jobs WHERE kind='embedding'")[0]['job_id']]);target=json.loads(job['target_json']);identity=self.core._provider_identity()
  payload={'format_version':2,'project_id':self.identity['project_id'],'store_epoch':self.identity['store_epoch'],'job_id':job['job_id'],'claim_token':job['claim_token'],'claim_generation':job['claim_generation'],
           'kind':target['kind'],'id':target['id'],'record_version':target['version'],'input_sha256':target['input_sha256'],'provider_fingerprint':self.module.digest(dict(identity,dimension=3)),
           'model_id':identity['model_id'],'model_revision':identity['model_revision'],'dimension':3,'encoding':'f32le','vector':[1.0,0.0,0.5]}
  path=self.root/'ferry.json'
  for value in (1e100,-1e100,10**400):
   with self.subTest(vector_value=value):
    invalid=dict(payload,vector=[value,0.0,0.5]);path.write_text(json.dumps(invalid))
    rejected=self.core.execute('import_ferry',self.req(operation_id=str(uuid.uuid4()),path=str(path),confirmed=True))
    self.assertFalse(rejected['ok']);self.assertEqual(rejected['error']['code'],'VALIDATION_ERROR');self.assertTrue(path.exists());self.assertEqual(self.rows('SELECT * FROM pm_vectors'),[])
  path.write_text(json.dumps(payload));req=self.req(operation_id=str(uuid.uuid4()),path=str(path),confirmed=True)
  def crash(name,core,details):
   if name=='ferry_published':raise OSError('ack lost')
  self.core.fault_hook=crash;a=self.core.execute('import_ferry',req);self.core.fault_hook=None;self.assertTrue(a['ok'],a);self.assertTrue(path.exists());self.assertTrue(a['durable_committed'])
  b=self.core.execute('import_ferry',req);self.assertTrue(b['replayed']);self.assertEqual(a['receipt_id'],b['receipt_id']);self.assertEqual(len(self.rows('SELECT * FROM pm_vectors')),1)
 def test_restore_rotates_epoch_retains_failed_state_and_invalidates_tickets(self):
  self.assertTrue(self.commit([self.mutation(record_id='before')])['ok']);self.worker()
  durable=self.memory/'selected-durable.bak';continuity=self.memory/'selected-continuity.bak';self.legacy._sqlite_snapshot(str(self.db),str(durable));self.legacy._sqlite_snapshot(self.core.cdb,str(continuity))
  old=self.prepare()['data']['context_id'];self.assertTrue(self.commit([self.mutation(record_id='after')])['ok']);old_epoch=self.identity['store_epoch']
  req=self.req(operation_id=str(uuid.uuid4()),confirmed=True,accept_data_loss=True,durable_backup=str(durable),continuity_backup=str(continuity),reason='Fixture explicit rollback',deadline_ms=30000)
  result=self.core.execute('restore_project',req);self.assertTrue(result['ok'],result);self.assertNotEqual(result['store_epoch'],old_epoch)
  self.assertEqual([r['task_id'] for r in self.rows('SELECT * FROM tasks')],['before']);self.assertTrue(result['data']['possible_data_loss'])
  rejected=self.commit([self.mutation(record_id='new')],old);self.assertEqual(rejected['error']['code'],'EPOCH_CHANGED')
  replay=self.core.execute('restore_project',req);self.assertTrue(replay['replayed']);self.assertEqual(result['receipt_id'],replay['receipt_id'])

if __name__=='__main__':unittest.main(verbosity=2)
