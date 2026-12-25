# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded M3 worker contracts on disposable stores; no installed state touched."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest import mock
from test_v610_r2 import fixture
from test_v610_r3 import seeded
from handoff_experiment import experimental_handoff

PROFILES=('local-direct','offline-copy')
PLAN_HASH=hashlib.sha256(b'M3 fixed W/R/F/P/S test plan v1').hexdigest()

def configure(t,on=True,parallel=1):
    p=t.memory/'config.yaml'
    p.write_text('embeddings:\n  mode: auto\nmemory_interface:\n  jobs:\n    completion_claim_handoff: '+str(on).lower()+'\n    embedding_parallelism: '+str(parallel)+'\n')
    t.core.interface=t.module.read_interface(p);t.core.embedding_config=t.legacy.embed_config(str(t.memory))
    if not hasattr(t.core,'_handoff_module'):t.core._handoff_module=t.module.load_module('pm62_handoff','memory_v62_handoff.py')
    return experimental_handoff(t.core._handoff_module,t.core,plan_id='M3-fixed-safety',plan_sha256=PLAN_HASH)

def query(t,sql,args=()):
    t.core.deadline=max(t.core.deadline,time.monotonic()+10)
    with t.core.connection(maintenance=True) as c:return [dict(x) for x in c.execute(sql,args)]

def ids(t,receipt):
    return [r['job_id'] for r in query(t,"SELECT job_id FROM pm_jobs WHERE receipt_id=? AND kind='embedding' ORDER BY created_at_ms,job_id",(receipt,))]

def drain(t,receipt,**kwargs):
    return t.core.execute('jobs_run',t.req(receipt_id=receipt,deadline_ms=30000,max_jobs=kwargs.pop('max_jobs',100),**kwargs))

def transitions(t):return [r for r in t.core.last_worker_trace if r['event']=='embedding_transition_published' and r['decision']=='handed_off']

class HandoffTests(unittest.TestCase):
    def test_ten_jobs_reduce_writes_with_distinct_complete_vectors(self):
        for profile in PROFILES:
            counts=[]
            for on in (False,True):
                with self.subTest(profile=profile,on=on),fixture(profile) as t:
                    source=seeded(t,10);receipt=source['receipt_id'];selected=ids(t,receipt)
                    with configure(t,on):r=drain(t,receipt,job_ids=selected)
                    self.assertTrue(r['ok'],r);self.assertEqual(len(r['data']['processed']),10)
                    self.assertEqual(len(transitions(t)),5 if on else 0)
                    counts.append(r['data']['committed_control_transactions']['durable'])
                    jobs=query(t,'SELECT * FROM pm_jobs WHERE receipt_id=? AND kind=?',(receipt,'embedding'))
                    self.assertEqual(len(jobs),10);self.assertEqual({j['state'] for j in jobs},{'succeeded'})
                    self.assertEqual({j['attempts'] for j in jobs},{1});self.assertEqual({j['claim_generation'] for j in jobs},{1})
                    self.assertEqual(len(query(t,'SELECT * FROM pm_vectors')),10)
                    self.assertTrue(drain(t,receipt)['ok'])
                    self.assertEqual({j['state'] for j in query(t,'SELECT state FROM pm_jobs WHERE receipt_id=?',(receipt,))},{'succeeded'})
            self.assertEqual(counts,[20,15])

    def test_next_provider_runs_without_storage_ownership(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t,2);seen=[]
                def provider(texts,identity,timeout):
                    self.assertEqual(t.legacy._conn_meta,{})
                    # A separate interpreter can read and take a write lock while
                    # this provider is paused; this is actual OS/SQLite ownership.
                    script="import sqlite3,sys;c=sqlite3.connect(sys.argv[1],timeout=.2);c.execute('BEGIN IMMEDIATE');print(c.execute('SELECT COUNT(*) FROM pm_jobs').fetchone()[0]);c.rollback()"
                    r=subprocess.run([sys.executable,'-c',script,str(t.db)],capture_output=True,text=True,timeout=3)
                    self.assertEqual(r.returncode,0,r.stderr);seen.append(1);return [[1.,0.,.5]]
                t.core.provider=provider
                with configure(t):r=drain(t,source['receipt_id'],job_ids=ids(t,source['receipt_id']))
                self.assertTrue(r['ok'],r);self.assertEqual(len(seen),2);self.assertEqual(len(transitions(t)),1)

    def test_limits_filters_and_two_job_burst(self):
        for profile in PROFILES:
            for maximum in (1,2,3):
                with self.subTest(profile=profile,max_jobs=maximum),fixture(profile) as t:
                    source=seeded(t,4);receipt=source['receipt_id'];selected=ids(t,receipt)
                    with configure(t):r=drain(t,receipt,max_jobs=maximum,job_ids=selected[:3])
                    self.assertTrue(r['ok'],r);self.assertEqual(len(r['data']['processed']),maximum)
                    self.assertEqual(len(transitions(t)),0 if maximum==1 else 1)
                    self.assertEqual(query(t,'SELECT state FROM pm_jobs WHERE job_id=?',(selected[3],))[0]['state'],'queued')
                    self.assertFalse(query(t,"SELECT * FROM pm_jobs WHERE state='running'"))

    def test_due_projection_or_delivery_keeps_queue_priority(self):
        for profile in PROFILES:
            for kind in ('projection_refresh','continuity_delivery'):
                with self.subTest(profile=profile,kind=kind),fixture(profile) as t:
                    source=seeded(t,2);receipt=source['receipt_id'];selected=ids(t,receipt)
                    other=query(t,'SELECT job_id FROM pm_jobs WHERE receipt_id=? AND kind=?',(receipt,kind))[0]['job_id']
                    # Controlled queue-order setup, without changing source truth.
                    with t.core.connection(write=True) as c:
                        c.pm_authorized=True
                        for i,j in enumerate([selected[0],other,selected[1]]):c.execute('UPDATE pm_jobs SET created_at_ms=? WHERE job_id=?',(100+i,j))
                    with configure(t):r=drain(t,receipt,max_jobs=2,job_ids=selected+[other])
                    self.assertTrue(r['ok'],r);self.assertFalse(transitions(t));self.assertEqual(r['data']['processed'][1]['job_id'],other)

    def test_global_slot_counts_other_receipts(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t,2);receipt=source['receipt_id'];other=t.commit([t.mutation(record_id='PEER')]);self.assertTrue(other['ok'])
                with configure(t,parallel=2):
                    # Simulate capacity reduction while A owns the second slot.
                    peer=t.core._claim_job('peer',ids(t,other['receipt_id']));self.assertIsNotNone(peer)
                    original=t.core.provider;permits=contextlib.ExitStack()
                    def provider(*a):
                        permits.enter_context(configure(t,parallel=1));return original(*a)
                    t.core.provider=provider
                    try:r=drain(t,receipt,job_ids=ids(t,receipt),max_jobs=2)
                    finally:permits.close()
                    self.assertTrue(r['ok'],r);self.assertFalse(transitions(t))
                    stored=query(t,'SELECT * FROM pm_jobs WHERE job_id=?',(peer['job_id'],))[0]
                    self.assertEqual(stored['claim_token'],peer['claim_token']);self.assertEqual(stored['state'],'running')

    def test_no_fresh_candidate_leaves_normal_completion(self):
        for profile in PROFILES:
            for state,attempts in [('retry_wait',1),('blocked',0),('queued',1)]:
                with self.subTest(profile=profile,state=state,attempts=attempts),fixture(profile) as t:
                    source=seeded(t,2);receipt=source['receipt_id'];selected=ids(t,receipt)
                    with t.core.connection(write=True) as c:
                        c.pm_authorized=True;c.execute('UPDATE pm_jobs SET state=?,attempts=? WHERE job_id=?',(state,attempts,selected[1]))
                    with configure(t):r=drain(t,receipt,job_ids=selected)
                    self.assertTrue(r['ok'],r);self.assertFalse(transitions(t));self.assertEqual(query(t,'SELECT state FROM pm_jobs WHERE job_id=?',(selected[0],))[0]['state'],'succeeded')

    def test_older_peer_work_prevents_handoff(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                old=seeded(t,1);source=t.commit([t.mutation(record_id='NEW-A'),t.mutation(record_id='NEW-B')]);receipt=source['receipt_id']
                with configure(t):r=drain(t,receipt,job_ids=ids(t,receipt))
                self.assertTrue(r['ok'],r);self.assertFalse(transitions(t))
                self.assertTrue(any(e.get('decision')=='peer_priority' for e in t.core.last_worker_trace))
                self.assertEqual(query(t,'SELECT state FROM pm_jobs WHERE job_id=?',(ids(t,old['receipt_id'])[0],))[0]['state'],'queued')

    def test_precommit_failure_rolls_back_both_effects(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t,2);receipt=source['receipt_id'];hit=[]
                def fault(name,c,d):
                    if name=='before_commit' and getattr(c,'_embedding_transition',None) and c._embedding_transition['next_claim'] and not hit:hit.append(1);raise OSError('injected precommit failure')
                t.core.fault_hook=fault
                with configure(t):r=drain(t,receipt,job_ids=ids(t,receipt))
                t.core.fault_hook=None;self.assertTrue(hit);self.assertFalse(r['ok']);self.assertFalse(query(t,'SELECT * FROM pm_vectors'))
                self.assertFalse(any(x['state']=='succeeded' for x in r['data']['processed']))
                jobs=query(t,'SELECT * FROM pm_jobs WHERE receipt_id=? AND kind=?',(receipt,'embedding'))
                self.assertEqual(sorted(x['state'] for x in jobs),['queued','retry_wait'])

    def test_postcommit_error_preserves_completed_prefix_and_next_claim(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t,2);receipt=source['receipt_id'];hit=[]
                def fault(name,c,d):
                    if name=='after_commit' and getattr(c,'_embedding_transition',None) and c._embedding_transition['next_claim'] and not hit:hit.append(c._embedding_transition['next_claim']['job_id']);raise OSError('known commit observer')
                t.core.fault_hook=fault
                with configure(t):r=drain(t,receipt,job_ids=ids(t,receipt))
                t.core.fault_hook=None;self.assertFalse(r['ok']);self.assertTrue(hit);self.assertTrue(r['durable_committed'])
                self.assertEqual([x['state'] for x in r['data']['processed']],['succeeded','retry_wait'])
                self.assertEqual(len(query(t,'SELECT * FROM pm_vectors')),1);self.assertFalse(query(t,"SELECT * FROM pm_jobs WHERE state='running'"))

    def test_unknown_publication_reports_both_jobs_without_next_provider(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t,2);receipt=source['receipt_id'];calls=[];t.core.provider=lambda *a:(calls.append(1) or [[1.,0.,.5]])
                original=t.legacy._streamed_atomic_copy;hit=[]
                def fault(name,c,d):
                    if profile=='local-direct' and name=='before_commit' and getattr(c,'_embedding_transition',None) and c._embedding_transition['next_claim']:
                        hit.append(1)
                        # Simulate a DB-API driver that cannot prove commit outcome.
                        raise t.module.PMError('COMMIT_UNKNOWN','injected ambiguous commit',commit_state='unknown')
                    if profile=='offline-copy' and name=='offline_after_replace' and getattr(c,'_embedding_transition',None) and c._embedding_transition['next_claim']:
                        hit.append(1);raise OSError('observer after offline replacement')
                t.core.fault_hook=fault
                with configure(t):r=drain(t,receipt,job_ids=ids(t,receipt))
                t.core.fault_hook=None;self.assertTrue(hit);self.assertEqual(r['commit_state'],'unknown');self.assertEqual(len(calls),1)
                u=r['data']['unresolved_transition'];self.assertIsNotNone(u['next_job_id']);self.assertEqual(u['publication'],'unknown');self.assertEqual(r['data']['processed'],[])
                self.assertNotIn('claim_token',json.dumps(u));self.assertIsNot(r['same_request_retry_safe'],True)
                self.assertEqual(len(query(t,'SELECT * FROM tasks')),2)

    def test_deadline_before_claim_and_after_publication(self):
        for profile in PROFILES:
            for when in ('handoff_before_claim','claim_preflight','after_commit'):
                with self.subTest(profile=profile,when=when),fixture(profile) as t:
                    source=seeded(t,2);receipt=source['receipt_id'];hit=[];offset=[0.];real=time.monotonic
                    # 6.6.7 (F45): the time left at the boundary covers one storage publication:
                    # 10 ms on Linux/macOS, 250 ms on Windows (an offline publication takes ~100 ms there).
                    margin=.25 if os.name=='nt' else .01
                    def fault(name,c,d):
                        tr=getattr(c,'_embedding_transition',None)
                        if name==when and tr and (when!='after_commit' or tr['next_claim']) and not hit:
                            hit.append(1);offset[0]=c.deadline-real()-margin
                    original=t.core._existing_vector
                    def preflight(conn,target,identity):
                        result=original(conn,target,identity)
                        if when=='claim_preflight' and getattr(t.core,'_embedding_transition',None) and not hit:
                            hit.append(1);offset[0]=t.core.deadline-real()-margin
                        return result
                    t.core.fault_hook=fault
                    with configure(t),mock.patch.object(t.module.time,'monotonic',side_effect=lambda:real()+offset[0]),mock.patch.object(t.core,'_existing_vector',side_effect=preflight):r=drain(t,receipt,job_ids=ids(t,receipt))
                    t.core.fault_hook=None;self.assertTrue(hit);self.assertFalse(query(t,"SELECT * FROM pm_jobs WHERE state='running'"))
                    self.assertEqual(len(query(t,'SELECT * FROM pm_vectors')),1)

    def test_cleanup_uses_original_deadline_and_later_lease_recovery(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t,2);receipt=source['receipt_id'];hit=[]
                def fault(name,c,d):
                    tr=getattr(c,'_embedding_transition',None)
                    if name=='after_commit' and tr and tr['next_claim'] and not hit:
                        hit.append(tr['next_claim']);c.deadline=c.worker_cleanup_deadline=time.monotonic()-1;raise OSError('no cleanup budget')
                t.core.fault_hook=fault
                with configure(t):r=drain(t,receipt,job_ids=ids(t,receipt))
                t.core.fault_hook=None;self.assertFalse(r['ok']);self.assertTrue(hit)
                # 6.6.7 (F35): on Windows offline-copy job 1 went missing from 'processed'; show the
                # whole answer and the worker trace when that happens, so the cause can be read.
                evidence=json.dumps({'response':r,'trace':getattr(t.core,'last_worker_trace',None)},default=str)[:6000]
                self.assertTrue(r['data']['processed'],evidence)
                self.assertEqual(r['data']['processed'][0]['state'],'succeeded',evidence)
                self.assertEqual(r['data']['unresolved_claim']['job_id'],hit[0]['job_id'],evidence)
                t.core.clock=lambda:hit[0]['claim_expires_at_ms']+1
                self.assertTrue(drain(t,receipt)['ok']);self.assertEqual(len(query(t,'SELECT * FROM pm_vectors')),2)

    def test_prior_known_prefix_survives_later_unknown_transition(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t,4);receipt=source['receipt_id'];staged=[]
                def fault(name,c,d):
                    if name=='embedding_transition_staged' and d['transition']['next_claim']:
                        staged.append(1)
                        if len(staged)==2:raise t.module.PMError('COMMIT_UNKNOWN','later ambiguous transition',commit_state='unknown')
                t.core.fault_hook=fault
                with configure(t):r=drain(t,receipt,job_ids=ids(t,receipt))
                t.core.fault_hook=None;self.assertEqual(len(staged),2);self.assertEqual(r['commit_state'],'unknown');self.assertTrue(r['durable_committed'])
                self.assertEqual(len(r['data']['processed']),2);self.assertEqual({x['state'] for x in r['data']['processed']},{'succeeded'})

    def test_competing_claim_cannot_be_released_or_published(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t,2);receipt=source['receipt_id'];replacement=[]
                def fault(name,c,d):
                    if name=='handoff_provider_boundary' and not replacement:
                        job=d['job'];c.clock=lambda:job['claim_expires_at_ms']+1
                        peer=t.module.Core(t.legacy,str(t.db),direct_io=profile=='local-direct',clock=c.clock);peer.request=t.req();peer.deadline=time.monotonic()+10
                        replacement.append(peer._claim_job('competing-worker',[job['job_id']]))
                t.core.fault_hook=fault
                with configure(t):r=drain(t,receipt,job_ids=ids(t,receipt),max_jobs=2)
                t.core.fault_hook=None;self.assertTrue(replacement);self.assertEqual(r['data']['processed'][-1]['state'],'lost_claim')
                stored=query(t,'SELECT * FROM pm_jobs WHERE job_id=?',(replacement[0]['job_id'],))[0]
                self.assertEqual(stored['claim_token'],replacement[0]['claim_token']);self.assertEqual(stored['state'],'running')
                self.assertEqual(len(query(t,'SELECT * FROM pm_vectors')),1)

    def test_storage_failure_preserves_source_and_backup(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t,2);receipt=source['receipt_id'];before=query(t,'SELECT * FROM tasks');backup=Path(str(t.db)+'.bak').read_bytes()
                with configure(t),mock.patch.object(t.core,'_publish_vector',side_effect=sqlite3.DatabaseError('disk full or damaged write')):r=drain(t,receipt,job_ids=ids(t,receipt),max_jobs=1)
                self.assertEqual(before,query(t,'SELECT * FROM tasks'));self.assertEqual(Path(str(t.db)+'.bak').read_bytes(),backup)
                self.assertEqual(query(t,'PRAGMA quick_check')[0]['quick_check'],'ok');self.assertFalse(query(t,'SELECT * FROM pm_vectors'))
                self.assertNotEqual(r['data']['processed'][0]['state'],'succeeded')

    def test_transition_diagnostics_hide_tokens_and_bound_trace(self):
        with fixture() as t:
            source=seeded(t,2)
            with configure(t):r=drain(t,source['receipt_id'],job_ids=ids(t,source['receipt_id']))
            self.assertTrue(transitions(t));self.assertNotIn('claim_token',json.dumps(r));self.assertNotIn('vector',json.dumps(t.core.last_worker_trace).replace('reused_current_vector','reuse'))
            for i in range(8300):t.core._trace_worker('bounded-test',index=i)
            self.assertEqual(len(t.core.last_worker_trace),8192);self.assertGreater(t.core.metrics['worker_trace_dropped'],0)

    def test_clock_epoch_and_expired_claim_refuse(self):
        for profile in PROFILES:
            for change in ('clock','epoch','expired'):
                with self.subTest(profile=profile,change=change),fixture(profile) as t:
                    t.core.clock=lambda:2000000000000
                    source=seeded(t,2);receipt=source['receipt_id'];calls=[]
                    def provider(*a):
                        calls.append(1)
                        if change=='clock':t.core.clock=lambda:1900000000000
                        elif change=='epoch':t.core.request['store_epoch']='00000000-0000-0000-0000-000000000000'
                        else:t.core.clock=lambda:2000000120001
                        return [[1.,0.,.5]]
                    t.core.provider=provider
                    with configure(t):r=drain(t,receipt,job_ids=ids(t,receipt),max_jobs=2)
                    t.core.clock=lambda:2000000120002
                    self.assertEqual(len(calls),2 if change=='expired' else 1)
                    vectors=query(t,'SELECT * FROM pm_vectors')
                    self.assertEqual(len(vectors),1 if change=='expired' else 0)
                    if change=='expired':self.assertEqual(r['data']['processed'][0]['state'],'lost_claim')
                    self.assertFalse(any(e.get('decision')=='handed_off' for e in t.core.last_worker_trace))

    def test_changed_source_or_provider_cannot_publish_stale_vector(self):
        for profile in PROFILES:
            for change in ('source','provider'):
                with self.subTest(profile=profile,change=change),fixture(profile) as t:
                    source=seeded(t,2);receipt=source['receipt_id'];selected=ids(t,receipt);hit=[]
                    def fault(name,c,d):
                        if name!='handoff_provider_boundary' or hit:return
                        hit.append(1)
                        if change=='provider':
                            p=t.memory/'config.yaml';p.write_text(p.read_text().replace('mode: auto','mode: off'))
                        else:
                            target=json.loads(d['job']['target_json']);peer=t.module.Core(t.legacy,str(t.db),direct_io=profile=='local-direct')
                            prepared=peer.execute('prepare_context',t.req(query='source correction'))
                            req=t.req(operation_id=__import__('uuid').uuid4().__str__(),context_id=prepared['data']['context_id'],mutations=[{'action':'update','kind':'task','id':target['id'],'expected_version':1,'content':{'summary':'New source'}}])
                            self.assertTrue(peer.execute('commit_memory',req)['ok'])
                    t.core.fault_hook=fault
                    with configure(t):r=drain(t,receipt,job_ids=selected,max_jobs=2)
                    t.core.fault_hook=None;self.assertTrue(hit);self.assertEqual(r['data']['processed'][-1]['state'],'obsolete')
                    self.assertEqual(len(query(t,'SELECT * FROM pm_vectors')),1)
                    # A persistent API-2 core must not authorize from cached settings.
                    config=t.memory/'config.yaml'
                    config.write_text(config.read_text().replace('completion_claim_handoff: true','completion_claim_handoff: false'))
                    t.core.interface['jobs']['completion_claim_handoff']=True
                    self.assertFalse(t.core._resolve_handoff()['requested'])

    def test_process_exit_after_handoff_preserves_facts(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                source=seeded(t,2);receipt=source['receipt_id'];selected=ids(t,receipt)
                with configure(t):pass
                script="""import sys,json,os
from pathlib import Path
from types import SimpleNamespace
from test_v610_core import load,SCRIPTS
from test_v620_m3_handoff import configure
legacy=load('crashlegacy',SCRIPTS/'memory_db.py');module=load('crashcore',SCRIPTS/'memory_v61.py')
core=module.Core(legacy,sys.argv[1],direct_io=sys.argv[2]=='local-direct',provider=lambda *a:[[1.,0.,.5]])
t=SimpleNamespace(memory=Path(sys.argv[1]).parent,core=core,module=module,legacy=legacy)
def fault(name,c,d):
 if name=='after_commit' and getattr(c,'_embedding_transition',None) and c._embedding_transition['next_claim']:os._exit(73)
core.fault_hook=fault
with configure(t):core.execute('jobs_run',json.loads(sys.argv[3]))
raise SystemExit(74)
"""
                req=t.req(receipt_id=receipt,job_ids=selected,max_jobs=2,deadline_ms=30000)
                child=subprocess.run([sys.executable,'-B','-c',script,str(t.db),profile,json.dumps(req)],capture_output=True,text=True,timeout=40,cwd=Path(__file__).parent)
                self.assertEqual(child.returncode,73,child.stderr)
                jobs=query(t,'SELECT * FROM pm_jobs WHERE receipt_id=? AND kind=?',(receipt,'embedding'))
                self.assertEqual(sorted(j['state'] for j in jobs),['running','succeeded']);running=next(j for j in jobs if j['state']=='running')
                self.assertEqual(len(query(t,'SELECT * FROM pm_vectors')),1)
                t.core.clock=lambda:running['claim_expires_at_ms']+1
                self.assertTrue(drain(t,receipt)['ok']);self.assertEqual(len(query(t,'SELECT * FROM pm_vectors')),2)
                self.assertEqual(len(query(t,'SELECT * FROM tasks')),2)

    def test_inline_unknown_followup_keeps_original_source_receipt(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                t.worker();t.enable_provider();hit=[]
                def fault(name,c,d):
                    if name=='embedding_transition_staged' and d['transition']['next_claim'] and not hit:
                        hit.append(1);raise t.module.PMError('COMMIT_UNKNOWN','injected followup uncertainty',commit_state='unknown')
                t.core.fault_hook=fault
                with configure(t):r=t.commit([t.mutation(record_id='INLINE-'+str(i)) for i in range(6)],wait_for='follow_up',deadline_ms=30000)
                t.core.fault_hook=None;self.assertTrue(hit);self.assertTrue(r['durable_committed']);self.assertIsNotNone(r['receipt_id'])
                self.assertEqual(r['follow_up']['worker_result']['commit_state'],'unknown')
                self.assertIn('unresolved_transition',r['follow_up']['worker_result']['data'])
                self.assertEqual(len(query(t,'SELECT * FROM tasks')),6)

if __name__=='__main__':unittest.main()
