# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""R4 Codex regressions: bounded observation, storage work, and projection races."""
import contextlib
import copy
import json
import sqlite3
import time
import unittest
from unittest import mock

from test_v610_core import ROOT
from test_v610_r2 import fixture, child
from test_v610_r3 import seeded
import benchmark_completed_workflows as measurement

PROFILES = ('local-direct', 'offline-copy')


def read_rows(t, query, parameters=()):
    t.core.deadline = time.monotonic() + 10
    with t.core.connection() as conn:
        return [dict(row) for row in conn.execute(query, parameters)]


def natural_observation(profile):
    """Only the waiting clock is simulated. All job transitions use the core."""
    with fixture(profile) as t:
        t.worker(); t.enable_provider()
        source = t.commit([t.mutation(record_id=f'OBS-{i}') for i in range(10)])
        rows = read_rows(t, 'SELECT * FROM pm_jobs WHERE receipt_id=?', (source['receipt_id'],))
        chosen = next(row['job_id'] for row in rows if row['kind'] == 'embedding')
        finished = t.core.execute('jobs_run', t.req(receipt_id=source['receipt_id'],
            job_ids=[row['job_id'] for row in rows if row['job_id'] != chosen],
            max_jobs=100, deadline_ms=30000))
        assert finished['ok'], finished
        claim = t.core._claim_job('other-core-worker', [chosen])
        assert claim and claim['state'] == 'running'
        reader = t.module.Core(t.legacy, str(t.db), direct_io=profile == 'local-direct')
        clock = [0.0]; start = t.core.now(); calls = []; external = []
        def op(label, name, **values):
            assert name == 'jobs_status', (label, name)
            payload = {k:v for k,v in values.items() if not k.startswith('_')}
            response = reader.execute(name, t.req(deadline_ms=5000, **payload))
            calls.append({'label':label, 'at':clock[0], 'ok':response['ok'],
                          'counts':(response.get('data') or {}).get('counts'),
                          'deadline':values['_deadline']})
            return response
        def sleep(seconds):
            end = clock[0] + seconds
            if clock[0] < .1 <= end and not external:
                clock[0] = .1; t.core.deadline = time.monotonic() + 30
                result = t.core._run_job(claim)
                assert result['state'] == 'succeeded', result
                stored = read_rows(t, 'SELECT * FROM pm_jobs WHERE receipt_id=?', (source['receipt_id'],))
                assert len(stored) == 12 and all(row['state'] == 'succeeded' for row in stored)
                external.append({'at':clock[0], 'stored_succeeded':12, 'result':result})
            clock[0] = end
        result = measurement.drain_receipt(op, source['receipt_id'], source['follow_up']['job_ids'],
            'enabled', clock=lambda:clock[0], sleep=sleep, wall_ms=lambda:start+int(clock[0]*1000),
            poll_base=.025 if profile == 'local-direct' else .1,
            poll_cap=.4 if profile == 'local-direct' else 1.0)
        assert result['follow_up_complete'], result
        return {'profile':profile, 'external':external, 'caller_at':clock[0], 'calls':calls,
                'final':result['final_job_state_evidence'],
                'sources':len(read_rows(t, "SELECT * FROM tasks WHERE task_id LIKE 'OBS-%'")),
                'vectors':len(read_rows(t, "SELECT * FROM pm_vectors WHERE record_id LIKE 'OBS-%'"))}


class ObservationTests(unittest.TestCase):
    def test_r5_natural_other_worker_completion_is_reobserved(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                result = natural_observation(profile)
                self.assertEqual(result['external'][0]['at'], .1)
                self.assertLess(result['caller_at'], 2.0, result)
                self.assertEqual((result['sources'], result['vectors']), (10, 10))
                self.assertEqual(sum(x['label'] == 'final_receipt_jobs' for x in result['calls']), 1)
                self.assertTrue(all(x['deadline'] == 30 for x in result['calls'][:-1]))

    def test_r5_wait_refresh_preserves_pending_and_final_deadline(self):
        for outcome in ('pending', 'busy', 'foreign', 'truncated'):
            with self.subTest(outcome=outcome):
                clock=[0.0]; calls=[]
                row={'job_id':'a','receipt_id':'own','kind':'embedding','state':'running',
                     'attempts':1,'claim_generation':1,'claim_expires_at_ms':120000}
                def op(label,name,**values):
                    self.assertEqual(name,'jobs_status'); calls.append((label,clock[0],values['_deadline']))
                    if label == 'final_receipt_jobs':
                        if outcome=='busy':return {'ok':False,'error':{'code':'STORAGE_BUSY'}}
                        final=dict(row,receipt_id='other' if outcome=='foreign' else 'own')
                        return {'ok':True,'data':{'jobs':[final],'has_more':outcome=='truncated'}}
                    return {'ok':True,'data':{'jobs':[dict(row)],'has_more':False}}
                result=measurement.drain_receipt(op,'own',['a'],'enabled',clock=lambda:clock[0],
                    sleep=lambda seconds:clock.__setitem__(0,clock[0]+seconds),wall_ms=lambda:int(clock[0]*1000))
                self.assertFalse(result['follow_up_complete'])
                self.assertGreater(len(calls),2)
                self.assertEqual(calls[-1],('final_receipt_jobs',clock[0],clock[0]+5))
                self.assertLessEqual(clock[0],30.00001)

    def test_r5_refreshed_ownership_error_cannot_be_hidden_by_final_success(self):
        now=[0.0]; calls=[]
        row={'job_id':'a','receipt_id':'own','kind':'embedding','state':'running',
             'attempts':1,'claim_generation':1,'claim_expires_at_ms':120000}
        def op(label,name,**values):
            calls.append(label)
            if label=='final_receipt_jobs':return {'ok':True,'data':{'jobs':[dict(row,state='succeeded')],'has_more':False}}
            if len(calls)>1:return {'ok':False,'error':{'code':'OWNER_MISMATCH'}}
            return {'ok':True,'data':{'jobs':[dict(row)],'has_more':False}}
        result=measurement.drain_receipt(op,'own',['a'],'enabled',clock=lambda:now[0],
            sleep=lambda seconds:now.__setitem__(0,now[0]+seconds),wall_ms=lambda:0)
        self.assertFalse(result['follow_up_complete'])
        self.assertEqual(result['stop_error']['code'],'OWNER_MISMATCH')
        self.assertLess(now[0],2)


class StorageProgressTests(unittest.TestCase):
    def test_r5_readonly_observation_avoids_full_database_copy(self):
        for profile in PROFILES:
            for plane in ('durable','continuity'):
                with self.subTest(profile=profile,plane=plane), fixture(profile) as t:
                    t.worker(); before={p:p.read_bytes() for p in (t.db,t.memory/'runtime/continuity.sqlite')}
                    with mock.patch.object(t.legacy,'_sqlite_snapshot_locked',wraps=t.legacy._sqlite_snapshot_locked) as snapshots:
                        with t.core.connection(plane=plane) as conn:
                            self.assertFalse(conn.in_transaction is False)
                            self.assertIsNone(t.legacy._conn_meta[id(conn)]['tmp'])
                            with self.assertRaises(sqlite3.OperationalError):conn.execute('CREATE TABLE forbidden_read_write (v)')
                    self.assertEqual(snapshots.call_count,0)
                    self.assertEqual({p:p.read_bytes() for p in before},before)

    def test_r5_final_receipt_read_does_not_enter_snapshot_or_publication(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), fixture(profile) as t:
                source=seeded(t); t.worker()
                from compat_publication import copy_publication
                with mock.patch.object(t.legacy,'_sqlite_snapshot_locked',side_effect=AssertionError('unexpected full copy')), \
                     mock.patch.object(t.legacy,'_streamed_atomic_copy',side_effect=AssertionError('observer publication')), \
                     copy_publication(t.core,AssertionError('observer publication')):
                    result=t.core.execute('jobs_status',t.req(receipt_id=source['receipt_id'],include_completed=True,limit=100,deadline_ms=5000))
                self.assertTrue(result['ok'],result)
                self.assertFalse(result['data']['has_more'])
                self.assertTrue(all(row['state']=='succeeded' for row in result['data']['jobs']))

    def test_r5_guarded_read_still_refuses_wal_and_never_bootstraps(self):
        with fixture('local-direct') as t:
            t.core.explicit_direct=False
            with mock.patch.object(t.legacy,'_bootstrap_tables',side_effect=AssertionError('bootstrap')):
                result=t.core.execute('discover',t.req())
            self.assertFalse(result['ok']);self.assertEqual(result['error']['code'],'UNSAFE_COPY_MODE')

    def test_r5_empty_and_global_slot_blocked_offline_polls_avoid_copy(self):
        for blocked in (False,True):
            with self.subTest(blocked=blocked), fixture('offline-copy') as t:
                source=seeded(t)
                if blocked:
                    embedding=next(row for row in read_rows(t,'SELECT * FROM pm_jobs') if row['receipt_id']==source['receipt_id'] and row['kind']=='embedding')
                    claim=t.core._claim_job('other',[embedding['job_id']]);self.assertTrue(claim)
                    other=t.commit([t.mutation(record_id='BLOCKED-OTHER')])
                    ids=[row['job_id'] for row in read_rows(t,"SELECT * FROM pm_jobs WHERE receipt_id=? AND kind='embedding'",(other['receipt_id'],))]
                else:
                    t.worker();ids=source['follow_up']['job_ids']
                before=read_rows(t,'SELECT * FROM pm_jobs');clock=read_rows(t,"SELECT * FROM meta WHERE key='pm_last_clock_ms'")
                with mock.patch.object(t.legacy,'_sqlite_snapshot_locked',wraps=t.legacy._sqlite_snapshot_locked) as snapshots:
                    result=t.core.execute('jobs_run',t.req(job_ids=ids,max_jobs=10,deadline_ms=30000))
                self.assertTrue(result['ok'],result);self.assertEqual(result['data']['processed'],[])
                self.assertFalse(result['durable_committed']);self.assertEqual(snapshots.call_count,0)
                self.assertEqual(read_rows(t,'SELECT * FROM pm_jobs'),before)
                self.assertEqual(read_rows(t,"SELECT * FROM meta WHERE key='pm_last_clock_ms'"),clock)

    def test_r5_offline_poll_preflight_rechecks_competing_slot(self):
        with fixture('offline-copy') as t:
            source=seeded(t); another=t.commit([t.mutation(record_id='COMPETING-SLOT')])
            first=next(row for row in read_rows(t,'SELECT * FROM pm_jobs') if row['receipt_id']==source['receipt_id'] and row['kind']=='embedding')
            second=next(row for row in read_rows(t,'SELECT * FROM pm_jobs') if row['receipt_id']==another['receipt_id'] and row['kind']=='embedding')
            other=t.module.Core(t.legacy,str(t.db),direct_io=False);other.request=t.req();other.deadline=time.monotonic()+30
            hit=[]
            def fault(name,core,details):
                if name=='job_poll_preflight' and not hit:
                    claim=other._claim_job('competing-owner',[second['job_id']]);self.assertTrue(claim);hit.append(claim)
            t.core.fault_hook=fault
            result=t.core.execute('jobs_run',t.req(job_ids=[first['job_id']],max_jobs=1,deadline_ms=30000))
            t.core.fault_hook=None
            self.assertTrue(hit);self.assertTrue(result['ok']);self.assertEqual(result['data']['processed'],[])
            self.assertEqual(len(read_rows(t,"SELECT * FROM pm_jobs WHERE state='running'")),1)
            self.assertEqual(read_rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(first['job_id'],))[0]['attempts'],0)

    def test_r5_read_guard_still_excludes_independent_processes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), fixture(profile) as t:
                source=seeded(t)
                with t.core.connection() as conn:
                    refused=child(t,[('jobs_status',t.req(receipt_id=source['receipt_id'],deadline_ms=100))])[0]
                    self.assertFalse(refused['ok']);self.assertEqual(refused['error']['code'],'STORAGE_BUSY')
                    self.assertTrue(conn.in_transaction)
                observed=child(t,[('jobs_status',t.req(receipt_id=source['receipt_id'],deadline_ms=1000))])[0]
                self.assertTrue(observed['ok'],observed)

    def test_r5_cooperative_yield_allows_independent_receipt_observation(self):
        with fixture('offline-copy') as t:
            source=seeded(t); observed=[]
            def yield_boundary(name,core,details):
                if name=='worker_yield_boundary' and not observed:
                    result=child(t,[('jobs_status',t.req(receipt_id=source['receipt_id'],deadline_ms=1000))])[0]
                    self.assertTrue(result['ok'],result);observed.append(result)
            t.core.fault_hook=yield_boundary
            result=t.core.execute('jobs_run',t.req(receipt_id=source['receipt_id'],max_jobs=100,deadline_ms=30000))
            t.core.fault_hook=None
            self.assertTrue(result['ok'],result);self.assertTrue(observed)
            self.assertTrue(any(row['event']=='cooperative_yield' for row in t.core.last_worker_trace))


class ProjectionProgressTests(unittest.TestCase):
    def job(self,t):
        source=seeded(t)
        job=next(row for row in read_rows(t,'SELECT * FROM pm_jobs') if row['receipt_id']==source['receipt_id'] and row['kind']=='projection_refresh')
        return t.core._claim_job('projection-owner',[job['job_id']])

    def test_r5_one_projection_snapshot_change_completes_without_retry_delay(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), fixture(profile) as t:
                job=self.job(t);other=t.module.Core(t.legacy,str(t.db),direct_io=profile=='local-direct');hit=[]
                def race(name,core,details):
                    if name=='projection_render_boundary' and not hit:
                        hit.append(details['revision'])
                        ready=other.execute('prepare_context',t.req(query='new source',deadline_ms=30000))
                        result=other.execute('commit_memory',t.req(operation_id=str(measurement.uuid.uuid4()),
                            context_id=ready['data']['context_id'],mutations=[t.mutation(record_id='PROJECTION-NEW')],deadline_ms=30000))
                        self.assertTrue(result['ok'],result)
                t.core.fault_hook=race
                with mock.patch.object(t.legacy,'render_index_projection',wraps=t.legacy.render_index_projection) as render:
                    result=t.core._run_job(job);self.assertEqual(render.call_count,2)
                t.core.fault_hook=None
                self.assertEqual(result['state'],'succeeded',result)
                stored=read_rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(job['job_id'],))[0]
                self.assertEqual(stored['attempts'],1);self.assertIsNone(stored['claim_token'])
                state=read_rows(t,'SELECT * FROM index_projection_state')[0]
                self.assertEqual(state['source_revision'],state['projected_revision'])
                self.assertIn('PROJECTION-NEW',(t.memory/'INDEX.md').read_text())

    def test_r5_continuous_projection_churn_retains_existing_retry_policy(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), fixture(profile) as t:
                job=self.job(t);other=t.module.Core(t.legacy,str(t.db),direct_io=profile=='local-direct');hit=[]
                def race(name,core,details):
                    if name=='projection_render_boundary':
                        hit.append(details['revision'])
                        ready=other.execute('prepare_context',t.req(query='churn',deadline_ms=30000))
                        saved=other.execute('commit_memory',t.req(operation_id=str(measurement.uuid.uuid4()),context_id=ready['data']['context_id'],
                            mutations=[t.mutation(record_id=f'CHURN-{len(hit)}')],deadline_ms=30000))
                        self.assertTrue(saved['ok'],saved)
                t.core.fault_hook=race;before=t.core.now();result=t.core._run_job(job);t.core.fault_hook=None
                self.assertEqual(len(hit),2);self.assertEqual(result['state'],'retry_wait',result)
                self.assertGreaterEqual(result['available_at_ms'],before+1000)
                stored=read_rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(job['job_id'],))[0]
                self.assertEqual(stored['attempts'],1);self.assertIsNone(stored['claim_token'])
                t.core.clock=lambda:result['available_at_ms']+1
                recovered=t.core.execute('jobs_run',t.req(job_ids=[job['job_id']],max_jobs=1,deadline_ms=30000))
                self.assertTrue(recovered['ok']);self.assertEqual(recovered['data']['processed'][0]['state'],'succeeded')

    def test_r5_rebase_does_not_publish_under_a_replaced_claim(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), fixture(profile) as t:
                job=self.job(t);original=(t.memory/'INDEX.md').read_bytes();other=t.module.Core(t.legacy,str(t.db),direct_io=profile=='local-direct');hit=[]
                def race(name,core,details):
                    if name=='projection_render_boundary' and not hit:
                        future=core.now()+121000;core.clock=other.clock=lambda:future
                        other.request=t.req();other.deadline=time.monotonic()+30
                        replacement=other._claim_job('replacement',[job['job_id']]);self.assertTrue(replacement);hit.append(replacement)
                t.core.fault_hook=race;result=t.core._run_job(job);t.core.fault_hook=None
                self.assertTrue(hit);self.assertEqual(result['state'],'lost_claim')
                self.assertEqual((t.memory/'INDEX.md').read_bytes(),original)
                stored=read_rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(job['job_id'],))[0]
                self.assertEqual(stored['claim_token'],hit[0]['claim_token'])


if __name__=='__main__': unittest.main(verbosity=2)
