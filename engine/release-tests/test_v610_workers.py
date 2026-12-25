# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Durable jobs, late results, crash-replayed delivery and task checkpoints."""
from test_v610_context import ContextFixture
import copy
import json
import os
import sqlite3
import unittest
import uuid
from unittest import mock

class WorkerTests(ContextFixture):
 def enable_provider(self,provider=None):
  path=self.memory/'config.yaml';path.write_text(path.read_text().replace('mode: off','mode: auto'))
  self.core.provider=provider or (lambda texts,identity,timeout:[[1.0,0.0,0.5] for _ in texts])
 def worker(self):
  r=self.core.execute('jobs_run',self.req(max_jobs=100));self.assertTrue(r['ok'],r);return r
 def cp(self):
  return {'payload_version':2,**{k:self.identity[k] for k in ('project_id','task_run_id','context_generation')},
          'scope':{'project_id':self.identity['project_id'],'level':'project'},'objective':'Finish fixture','current_subtask':'Test recovery','exact_next_action':'Continue fixture','last_completed':'Saved source',
          **{k:[] for k in ('working_files','evidence','user_constraints','provisional_hypotheses','open_questions','active_task_ids','relevant_decision_ids')}}
 def test_worker_publishes_current_vector_after_guards_release(self):
  observed=[]
  def provider(texts,identity,timeout):
   self.assertEqual(self.legacy._conn_meta,{})
   observed.append(True);return [[1.0,0.0,0.5] for _ in texts]
  self.enable_provider(provider);self.assertTrue(self.commit([self.mutation(record_id='A')])['ok']);self.worker()
  self.assertTrue(observed);self.assertEqual(len(self.rows('SELECT * FROM pm_vectors')),1);self.assertTrue((self.memory/'INDEX.md').exists())
  self.assertEqual(self.rows("SELECT state FROM pm_jobs WHERE kind='embedding'")[0]['state'],'succeeded')
 def test_provider_late_source_change_makes_result_obsolete(self):
  self.enable_provider();self.assertTrue(self.commit([self.mutation(record_id='A')])['ok']);context=self.prepare(intent='exact')['data']['context_id']
  other=self.module.Core(self.legacy,str(self.db),direct_io=True)
  def provider(texts,identity,timeout):
   r=other.execute('commit_memory',self.req(operation_id=str(uuid.uuid4()),context_id=context,mutations=[{'action':'update','kind':'task','id':'A','expected_version':1,'content':{'summary':'Latest'}}]))
   self.assertTrue(r['ok'],r);return [[1.0,0.0,0.5]]
  self.core.provider=provider
  job=self.core._claim_job('fixture', [self.rows("SELECT job_id FROM pm_jobs WHERE kind='embedding'")[0]['job_id']]);result=self.core._run_job(job)
  self.assertEqual(result['state'],'obsolete');self.assertEqual(self.rows('SELECT * FROM pm_vectors'),[]);self.assertEqual(self.rows('SELECT summary FROM tasks')[0]['summary'],'Latest')
 def test_expired_worker_claim_cannot_publish_after_reclaim(self):
  self.enable_provider();self.core.clock=lambda:2000000000000;self.assertTrue(self.commit([self.mutation(record_id='A')])['ok'])
  ids=[self.rows("SELECT job_id FROM pm_jobs WHERE kind='embedding'")[0]['job_id']];first=self.core._claim_job('first',ids)
  self.core.clock=lambda:2000000120001;second=self.core._claim_job('second',ids);self.assertGreater(second['claim_generation'],first['claim_generation'])
  old=self.core._run_job(first);self.assertEqual(old['state'],'lost_claim');fresh=self.core._run_job(second);self.assertEqual(fresh['state'],'succeeded');self.assertEqual(len(self.rows('SELECT * FROM pm_vectors')),1)
 def test_delivery_crash_after_inbox_replays_without_duplicate_effect(self):
  self.core.clock=lambda:2000000000000;self.assertTrue(self.commit([self.mutation(record_id='A')])['ok'])
  ids=[r['job_id'] for r in self.rows("SELECT job_id FROM pm_jobs WHERE kind='continuity_delivery'")];job=self.core._claim_job('first',ids)
  def crash(name,core,details):
   if name=='continuity_inbox_committed':raise SystemExit('process died')
  self.core.fault_hook=crash
  with self.assertRaises(SystemExit):self.core._run_job(job)
  self.core.fault_hook=None;before=self.rows('SELECT * FROM pm_task_state','continuity');inboxes=self.rows('SELECT * FROM pm_delivery_inbox','continuity')
  self.core.clock=lambda:2000000120001;job=self.core._claim_job('second',[job['job_id']]);result=self.core._run_job(job)
  self.assertEqual(result['state'],'succeeded');self.assertEqual(before,self.rows('SELECT * FROM pm_task_state','continuity'));self.assertEqual(inboxes,self.rows('SELECT * FROM pm_delivery_inbox','continuity'))
 def test_old_delivery_does_not_clear_new_generation(self):
  self.assertTrue(self.mutate('context_reset',reason='compaction',previous_context_generation=0)['ok']);self.identity['context_generation']=1;self.worker()
  state=self.rows('SELECT * FROM pm_task_state','continuity')[0];self.assertEqual(state['context_generation'],1);self.assertEqual(state['resume_required'],1)
  self.assertIn('obsolete',[r['state'] for r in self.rows("SELECT state FROM pm_jobs WHERE kind='continuity_delivery'")])
 def test_checkpoint_receipt_and_cross_task_clone_preserve_original(self):
  self.prepare();request=self.req(operation_id=str(uuid.uuid4()),payload=self.cp());a=self.core.execute('checkpoint_task',request);self.assertTrue(a['ok'],a);self.assertTrue(a['continuity_committed']);self.assertFalse(a['durable_committed'])
  replay=self.core.execute('checkpoint_task',request);self.assertEqual(a['receipt_id'],replay['receipt_id']);self.assertTrue(replay['replayed'])
  original=self.rows('SELECT * FROM checkpoints','continuity')[0]
  self.identity.pop('task_run_id');self.identity.pop('context_generation');self.identity['host_session_key']='test:chat-B';self.open_task('TASK-B')
  b=self.mutate('checkpoint_task',payload=self.cp());self.assertTrue(b['ok'],b);self.assertNotEqual(a['data']['checkpoint_id'],b['data']['checkpoint_id'])
  clone=self.mutate('rebind_task_checkpoint',checkpoint_id=a['data']['checkpoint_id'],confirmed=True);self.assertTrue(clone['ok'],clone)
  self.assertEqual(original,self.rows("SELECT * FROM checkpoints WHERE checkpoint_id='"+a['data']['checkpoint_id']+"'",'continuity')[0]);self.assertEqual(len(self.rows('SELECT * FROM checkpoints','continuity')),3)
 def test_checkpoint_postcommit_failure_is_continuity_only_success(self):
  self.prepare()
  def fault(name,core,details):
   if name=='after_commit' and details['plane']=='continuity':raise OSError('projection failed')
  self.core.fault_hook=fault;r=self.mutate('checkpoint_task',payload=self.cp());self.assertTrue(r['ok'],r);self.assertTrue(r['continuity_committed']);self.assertFalse(r['durable_committed']);self.assertFalse(r['retry_safe'])
 def test_missing_provider_blocked_without_unbounded_attempts(self):
  self.assertTrue(self.commit([self.mutation(record_id='A')])['ok']);self.worker();job=self.rows("SELECT * FROM pm_jobs WHERE kind='embedding'")[0]
  self.assertEqual(job['state'],'blocked');self.assertEqual(job['attempts'],0)
  self.enable_provider();retried=self.mutate('jobs_retry',confirmed=True,job_ids=[job['job_id']]);self.assertTrue(retried['ok'],retried);self.worker();self.assertEqual(self.rows("SELECT state FROM pm_jobs WHERE kind='embedding'")[0]['state'],'succeeded')
 def test_projection_source_race_remains_dirty(self):
  self.assertTrue(self.commit([self.mutation(record_id='A')])['ok']);context=self.prepare(intent='exact')['data']['context_id'];other=self.module.Core(self.legacy,str(self.db),direct_io=True)
  fired=[]
  def race(name,core,details):
   if name=='projection_rechecked' and not fired:
    fired.append(True);r=other.execute('commit_memory',self.req(operation_id=str(uuid.uuid4()),context_id=context,mutations=[self.mutation(record_id='B')]))
    self.assertTrue(r['ok'],r)
  self.core.fault_hook=race;job=self.core._claim_job('fixture',[self.rows("SELECT job_id FROM pm_jobs WHERE kind='projection_refresh' LIMIT 1")[0]['job_id']]);r=self.core._run_job(job);self.core.fault_hook=None
  self.assertEqual(r['state'],'succeeded');state=self.rows('SELECT * FROM index_projection_state')[0];self.assertLess(state['projected_revision'],state['source_revision']);self.assertIsNotNone(state['dirty_reason'])
 def test_follow_up_failure_never_hides_source_receipt(self):
  for error in (OSError('postflight failed'),OverflowError('numeric overflow'),KeyError('provider field'),TypeError('provider response')):
   with self.subTest(error=type(error).__name__),mock.patch.object(self.core,'_wait_for_jobs',side_effect=error):
    r=self.commit([self.mutation(record_id=type(error).__name__)],wait_for='follow_up');self.assertTrue(r['ok'],r);self.assertTrue(r['durable_committed']);self.assertFalse(r['retry_safe']);self.assertIsNotNone(r['receipt_id'])
  for index,value in enumerate((1e100,-1e100,10**400,float('inf'),float('nan'),True)):
   with self.subTest(vector_value=repr(value)):
    context=self.prepare(intent='exact')['data']['context_id']
    self.enable_provider(lambda texts,identity,timeout:[[value,0.0,0.5] for _ in texts])
    request=self.req(operation_id=str(uuid.uuid4()),context_id=context,mutations=[self.mutation(record_id='invalid-vector-'+str(index))],wait_for='follow_up')
    result=self.core.execute('commit_memory',request);self.assertTrue(result['ok'],result);self.assertTrue(result['durable_committed']);self.assertFalse(result['retry_safe'])
    job=self.rows("SELECT state,last_error_json FROM pm_jobs WHERE kind='embedding' AND receipt_id='"+result['receipt_id']+"'")[0]
    self.assertEqual(job['state'],'failed');self.assertEqual(json.loads(job['last_error_json'])['code'],'PROVIDER_INVALID');self.assertEqual(self.rows('SELECT * FROM pm_vectors'),[])
    replay=self.core.execute('commit_memory',request);self.assertTrue(replay['replayed']);self.assertEqual(result['receipt_id'],replay['receipt_id'])
  context=self.prepare(intent='exact')['data']['context_id']
  self.enable_provider(mock.Mock(side_effect=KeyError('provider failure')))
  result=self.commit([self.mutation(record_id='provider-key-error')],context,wait_for='follow_up');self.assertTrue(result['durable_committed'],result)
  job=self.rows("SELECT state,last_error_json FROM pm_jobs WHERE kind='embedding' AND receipt_id='"+result['receipt_id']+"'")[0]
  self.assertEqual(job['state'],'retry_wait');self.assertEqual(json.loads(job['last_error_json'])['code'],'WORKER_ERROR')

if __name__=='__main__':unittest.main(verbosity=2)
