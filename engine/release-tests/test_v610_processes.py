# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Independent spawned-process concurrency; barriers prove ordering without timing guesses."""
from test_v610_context import ContextFixture
from test_v610_core import load, SCRIPTS
import json
import multiprocessing
import os
import sys
import traceback
import unittest
import uuid


def process_call(db,operation,request,barrier,pipe,crash=None,provider_channels=None):
 try:
  legacy=load('child_legacy',SCRIPTS/'memory_db.py');module=load('child_core',SCRIPTS/'memory_v61.py')
  def fault(name,core,details):
   if name==crash:
    pipe.send({'at_fault':name});os._exit(71)
  def provider(texts,identity,timeout):
   ready,release=provider_channels
   ready.set()
   if not release.wait(15):raise RuntimeError('Provider release was not signaled')
   return [[1.0,0.0,0.5] for _ in texts]
  core=module.Core(legacy,db,direct_io=True,fault_hook=fault if crash else None,provider=provider if provider_channels else None)
  if barrier:barrier.wait(15)
  pipe.send(core.execute(operation,request))
 except BaseException as error:
  pipe.send({'process_error':str(error),'trace':traceback.format_exc()})
 finally:pipe.close()

class ProcessTests(ContextFixture):
 def start(self,operation,request,barrier=None,crash=None,provider_channels=None):
  ctx=multiprocessing.get_context('spawn');parent,child=ctx.Pipe(duplex=False)
  process=ctx.Process(target=process_call,args=(str(self.db),operation,request,barrier,child,crash,provider_channels));process.start();child.close()
  self.addCleanup(self.stop,process);return process,parent
 def stop(self,process):
  if process.is_alive():process.terminate()
  process.join(5)
 def finish(self,process,pipe):
  self.assertTrue(pipe.poll(20),'Independent process did not acknowledge completion');result=pipe.recv();pipe.close();process.join(5)
  self.assertNotIn('process_error',result,result);return result
 def test_three_and_five_processes_compare_and_swap_exactly_once(self):
  for count in (3,5):
   target='record-'+str(count);self.assertTrue(self.commit([self.mutation(record_id=target)])['ok']);context=self.prepare(intent='exact')['data']['context_id']
   ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(count+1)
   clients=[self.start('commit_memory',self.req(operation_id=str(uuid.uuid4()),deadline_ms=10000,context_id=context,mutations=[{'action':'update','kind':'task','id':target,'expected_version':1,'content':{'summary':'Client '+str(i)}}]),barrier) for i in range(count)]
   barrier.wait(15);results=[self.finish(*client) for client in clients]
   self.assertEqual(sum(r['ok'] for r in results),1,results);self.assertEqual([r['error']['code'] for r in results if not r['ok']],['STALE_RECORD']*(count-1))
   self.assertEqual(len(self.rows("SELECT * FROM pm_versions WHERE record_id='"+target+"'")),2)
 def test_concurrent_identical_retries_share_one_receipt_and_effect(self):
  request=self.req(operation_id=str(uuid.uuid4()),deadline_ms=10000,context_id=self.prepare()['data']['context_id'],mutations=[self.mutation(record_id='one-effect')])
  ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(6);clients=[self.start('commit_memory',dict(request,request_id=str(uuid.uuid4())),barrier) for _ in range(5)]
  barrier.wait(15);results=[self.finish(*client) for client in clients];self.assertTrue(all(r['ok'] for r in results),results)
  self.assertEqual(len({r['receipt_id'] for r in results}),1);self.assertEqual(sum(r['replayed'] for r in results),4)
  self.assertEqual(len(self.rows('SELECT * FROM tasks')),1)
 def test_process_death_before_and_after_source_commit(self):
  for point in ('before_commit','after_commit'):
   request=self.req(operation_id=str(uuid.uuid4()),context_id=self.prepare(intent='exact')['data']['context_id'],mutations=[self.mutation(record_id=point)])
   process,pipe=self.start('commit_memory',request,crash=point);at=self.finish(process,pipe);self.assertEqual(at['at_fault'],point)
   before=self.rows("SELECT * FROM tasks WHERE task_id='"+point+"'")
   self.assertEqual(bool(before),point=='after_commit')
   result=self.core.execute('commit_memory',request);self.assertTrue(result['ok'],result);self.assertEqual(result['replayed'],point=='after_commit')
 def test_other_process_reads_and_commits_while_provider_is_blocked(self):
  path=self.memory/'config.yaml';path.write_text(path.read_text().replace('mode: off','mode: auto'))
  self.assertTrue(self.commit([self.mutation(record_id='embed')])['ok']);context=self.prepare(intent='exact')['data']['context_id']
  ctx=multiprocessing.get_context('spawn');ready=ctx.Event();release=ctx.Event()
  worker=self.start('jobs_run',self.req(max_jobs=100,deadline_ms=30000),provider_channels=(ready,release))
  self.assertTrue(ready.wait(15),'Worker never reached provider barrier')
  try:
   reader=self.start('discover',self.request());read=self.finish(*reader);self.assertTrue(read['ok'],read)
   writer=self.start('commit_memory',self.req(operation_id=str(uuid.uuid4()),deadline_ms=10000,context_id=context,mutations=[self.mutation(record_id='independent')]))
   written=self.finish(*writer);self.assertTrue(written['ok'],written)
  finally:release.set()
  self.assertTrue(self.finish(*worker)['ok'])

if __name__=='__main__':unittest.main(verbosity=2)
