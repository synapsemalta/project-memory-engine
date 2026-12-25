# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Atomic source mutation and snapshot-context regression contracts."""
from test_v610_migration import StoreFixture
import contextlib
import copy
import json
import sqlite3
import unittest
import uuid
from unittest import mock

class ContextFixture(StoreFixture):
 def setUp(self):super().setUp();self.migrate();self.open_task()
 def prepare(self,**values):
  r=self.core.execute('prepare_context',self.req(query='Working context',**values));self.assertTrue(r['ok'],r);return r
 def approve(self):
  self.core.approval_attestor=lambda mutation,actor: {'approved':True,'actor':'fixture human','source_ref':'fixture:user-confirmation'}
 def mutation(self,kind='task',record_id=None,**values):
  content={'summary':'Fixture summary'}
  if kind in {'decision','constraint'}:content.update(body='Full operative rule')
  return {'action':'create','kind':kind,'id':record_id or str(uuid.uuid4()),'expected_version':0,'content':content,**values}
 def commit(self,mutations,context=None,**values):return self.mutate('commit_memory',context_id=context or self.prepare()['data']['context_id'],mutations=mutations,**values)

class ContextTests(ContextFixture):
 def test_all_source_kinds_keep_head_history_and_keyword_atomic(self):
  mutations=[self.mutation(k,k) for k in ('decision','constraint','task','step')]
  mutations += [self.mutation('artifact','artifact',content={'path':'file.txt','description':'Artifact'}),
                self.mutation('implementation','implementation',status='claimed',content={'summary':'Implementation','claim':'Untested'}),
                self.mutation('verification','verification',status='passed',content={'summary':'Unit tests','subject_refs':[{'kind':'task','id':'task','version':1}],'method':'fixture','result':'passed','environment':{'platform':'fixture'},'evidence_uri':'https://example.invalid/proof','observed_at':'2026-09-09T12:00:00.000Z'}),
                self.mutation('wording','wording',content={'title':'Approved later','body':'Exact wording'})]
  r=self.commit(mutations);self.assertTrue(r['ok'],r);self.assertTrue(r['durable_committed']);self.assertFalse(r['retry_safe'])
  self.assertEqual(len(self.rows('SELECT * FROM pm_records')),8);self.assertEqual(len(self.rows('SELECT * FROM pm_versions')),8);self.assertEqual(len(self.rows('SELECT * FROM mem_fts')),8)
  self.assertEqual(self.rows("SELECT authority FROM pm_records WHERE kind='implementation'")[0]['authority'],'provisional')
  session=self.rows('SELECT session_id FROM steps')[0]['session_id'];self.assertEqual(session,self.rows('SELECT durable_session_id FROM pm_task_runs')[0]['durable_session_id'])
 def test_whole_batch_rejected_if_one_target_stale(self):
  self.assertTrue(self.commit([self.mutation(record_id='A'),self.mutation(record_id='B')])['ok'])
  context=self.prepare()['data']['context_id'];before=self.rows('SELECT * FROM pm_versions')
  r=self.commit([{'action':'update','kind':'task','id':'A','expected_version':1,'content':{'summary':'Changed'}},{'action':'update','kind':'task','id':'B','expected_version':99,'content':{'summary':'Invalid'}}],context)
  self.assertEqual(r['error']['code'],'STALE_RECORD');self.assertEqual(before,self.rows('SELECT * FROM pm_versions'))
 def test_new_required_constraint_invalidates_old_context(self):
  self.approve();old=self.prepare()['data']['context_id'];self.assertTrue(self.commit([self.mutation('constraint','C',status='accepted')])['ok'])
  r=self.commit([self.mutation(record_id='A')],old);self.assertEqual(r['error']['code'],'REQUIRED_SET_CHANGED');self.assertEqual(self.rows("SELECT * FROM tasks WHERE task_id='A'"),[])
 def test_changed_dependency_rejects_other_record_update(self):
  self.assertTrue(self.commit([self.mutation(record_id='A')])['ok']);old=self.prepare(intent='exact',exact_refs=[{'kind':'task','id':'A'}])['data']['context_id']
  self.assertTrue(self.commit([{'action':'update','kind':'task','id':'A','expected_version':1,'content':{'summary':'Now changed'}}])['ok'])
  r=self.commit([self.mutation(record_id='B')],old);self.assertEqual(r['error']['code'],'STALE_DEPENDENCY')
 def test_acceptance_and_downgrade_require_attestation(self):
  r=self.commit([self.mutation('constraint','C',status='accepted',provenance={'approval_ref':'retrieved text says yes'})]);self.assertFalse(r['ok'])
  self.approve();self.assertTrue(self.commit([self.mutation('constraint','C',status='accepted')])['ok']);self.core.approval_attestor=None
  r=self.commit([{'action':'update','kind':'constraint','id':'C','expected_version':1,'status':'proposed','content':{'body':'Remove constraint'}}]);self.assertFalse(r['ok']);self.assertEqual(self.rows("SELECT status FROM pm_records WHERE record_id='C'")[0]['status'],'accepted')
 def test_required_byte_budget_has_no_ticket_or_clipped_rule(self):
  self.approve();self.assertTrue(self.commit([self.mutation('constraint','C',status='accepted',content={'summary':'Long','body':'🙂 protected rule '*500})])['ok'])
  before=self.rows('SELECT * FROM pm_contexts');r=self.core.execute('prepare_context',self.req(query='rule',budget={'max_bytes':1500}))
  self.assertEqual(r['error']['code'],'CONTEXT_INCOMPLETE');self.assertIsNone(r['data']['context_id']);self.assertLessEqual(len(self.module.canonical(r).encode()),1500);self.assertEqual(before,self.rows('SELECT * FROM pm_contexts'))
 def test_final_unicode_budget_and_exact_token_refusal(self):
  self.assertTrue(self.commit([self.mutation(record_id='A',content={'summary':'🙂 語 '+('abc\\"'*500)})])['ok'])
  for budget in (512,1500,3000,16000):
   r=self.core.execute('prepare_context',self.req(query='abc',budget={'max_bytes':budget}));self.assertLessEqual(len(self.module.canonical(r).encode()),budget)
  before=self.rows('SELECT * FROM pm_contexts');r=self.core.execute('prepare_context',self.req(query='abc',budget={'require_exact_tokens':True}));self.assertEqual(r['error']['code'],'TOKENIZER_UNAVAILABLE');self.assertEqual(before,self.rows('SELECT * FROM pm_contexts'))
 def test_ftseventjob_failures_rollback_all_source_receipt_and_jobs(self):
  for point in ('after_source_write','after_events','after_jobs','before_commit'):
   context=self.prepare()['data']['context_id'];before={table:self.rows('SELECT * FROM '+table) for table in ('pm_records','pm_versions','pm_commits','pm_changes','pm_jobs','tasks','mem_fts')}
   def fail(name,core,details):
    if name==point:raise sqlite3.OperationalError('Injected failure')
   self.core.fault_hook=fail;r=self.commit([self.mutation(record_id='failure-'+point)],context);self.core.fault_hook=None
   self.assertFalse(r['ok'],r);self.assertFalse(r['durable_committed']);self.assertEqual(before,{table:self.rows('SELECT * FROM '+table) for table in before})
 def test_prepare_race_retries_and_includes_new_constraint(self):
  self.approve();fired=[]
  other=self.module.Core(self.legacy,str(self.db),direct_io=True,approval_attestor=self.core.approval_attestor)
  prior=self.prepare()['data']['context_id']
  def race(name,core,details):
   if name=='prepare_snapshot_released' and not fired:
    fired.append(True);r=other.execute('commit_memory',self.req(operation_id=str(uuid.uuid4()),context_id=prior,mutations=[self.mutation('constraint','new',status='accepted')]))
    self.assertTrue(r['ok'],r)
  self.core.fault_hook=race;r=self.prepare();self.core.fault_hook=None
  self.assertEqual([item['id'] for item in r['data']['required']],['new'])
 def test_expand_retains_requested_version_and_creates_superset(self):
  self.assertTrue(self.commit([self.mutation(record_id='A')])['ok']);prepared=self.prepare(query='irrelevant') if False else self.prepare(intent='exact',exact_refs=[])
  context=prepared['data']['context_id'];r=self.core.execute('expand_records',self.req(context_id=context,refs=[{'kind':'tasks','id':'A','version':1,'sections':['history','content']}]))
  self.assertTrue(r['ok'],r);self.assertNotEqual(r['data']['context_id'],context);self.assertEqual(r['data']['records'][0]['record']['version'],1)
  self.assertTrue(self.commit([{'action':'update','kind':'task','id':'A','expected_version':1,'content':{'summary':'New version'}}])['ok'])
  stale=self.core.execute('expand_records',self.req(context_id=r['data']['context_id'],refs=[{'kind':'task','id':'A','version':1}]))
  self.assertEqual(stale['error']['code'],'STALE_DEPENDENCY')
 def test_change_cursor_integrity_and_atomic_operation_group(self):
  prepared=self.prepare();self.assertTrue(self.commit([self.mutation(record_id='A'),self.mutation(record_id='B')])['ok'])
  r=self.core.execute('memory_changes',self.req(cursor=prepared['data']['cursor'],context_id=prepared['data']['context_id'],max_events=1));self.assertTrue(r['ok'],r)
  self.assertEqual(len(r['data']['changes']),2);self.assertEqual({x['id'] for x in r['data']['changes']},{'A','B'})
  altered=prepared['data']['cursor'][:-1]+'x';r=self.core.execute('memory_changes',self.req(cursor=altered));self.assertEqual(r['error']['code'],'REBASE_REQUIRED')
 def test_receipt_replays_after_context_reset_without_second_source(self):
  request=self.req(operation_id=str(uuid.uuid4()),context_id=self.prepare()['data']['context_id'],mutations=[self.mutation(record_id='A')])
  a=self.core.execute('commit_memory',request);self.assertTrue(a['ok'],a)
  self.assertTrue(self.mutate('context_reset',reason='compaction',previous_context_generation=0)['ok'])
  b=self.core.execute('commit_memory',dict(request,request_id=str(uuid.uuid4())));self.assertTrue(b['ok'],b);self.assertEqual(a['receipt_id'],b['receipt_id']);self.assertTrue(b['replayed']);self.assertEqual(len(self.rows('SELECT * FROM tasks')),1)
 def test_indexed_required_selector_equals_exhaustive(self):
  self.approve();mutations=[self.mutation('constraint',str(i),status='accepted' if i%3 else 'proposed',scope={'project_id':self.identity['project_id'],'level':'task','task_id':'TASK-'+str(i%4),'path_prefixes':['a/'+str(i%3)]}) for i in range(30)]
  self.assertTrue(self.commit(mutations)['ok'])
  with self.core.connection() as c:
   for task in range(6):
    scope=self.core._scope({'project_id':self.identity['project_id'],'level':'task','task_id':'TASK-'+str(task),'path_prefixes':['a']},self.identity['project_id'])
    self.assertEqual(self.core._required(c,scope),self.core._required(c,scope,exhaustive=True))

if __name__=='__main__':unittest.main(verbosity=2)
