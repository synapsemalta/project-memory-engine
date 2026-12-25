# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""R6: coalesce an already-published current INDEX at the render/publication race.

Real disposable SQLite stores and real peer Core operations are used. No source
rows, jobs, clock deadlines, retry intervals or leases are modified to pass.
"""
import copy
import contextlib
import json
import time
import unittest
import uuid
from unittest import mock
from test_v610_r2 import fixture, child
from test_v610_r3 import seeded
from test_v610_r5 import read_rows

PROFILES=('local-direct','offline-copy')


def race_fixture(profile,mode='last_render',tamper=None,independent=False):
    """Create source churn while our renderer is outside all storage ownership."""
    with fixture(profile) as t:
        source=seeded(t)
        own_id=next(row['job_id'] for row in read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id=?', (source['receipt_id'],)) if row['kind']=='projection_refresh')
        t.core.request=t.req(); t.core.deadline=time.monotonic()+30
        job=t.core._claim_job('r6-original',[own_id]); assert job
        other=t.module.Core(t.legacy,str(t.db),direct_io=profile=='local-direct')
        boundaries=[];peer=[];peer_rows=[];published=[];own_writes=[];in_peer=[False]
        original_write=t.legacy.atomic_write_text
        def write(path,*args,**kwargs):
            if str(path)==str(t.memory/'INDEX.md') and not in_peer[0]:own_writes.append(str(path))
            return original_write(path,*args,**kwargs)
        def invoke(op,values):
            if independent:return child(t,[(op,values)])[0]
            return other.execute(op,values)
        def boundary(name,core,details):
            if name!='projection_render_boundary':return
            assert not t.legacy._conn_meta, 'renderer owns a SQLite connection'
            boundaries.append(details['revision']);n=len(boundaries)
            in_peer[0]=True
            try:
                ready=invoke('prepare_context',t.req(query='Peer source',deadline_ms=30000)); assert ready['ok'],ready
                saved=invoke('commit_memory',t.req(operation_id=str(uuid.uuid4()),context_id=ready['data']['context_id'],
                    mutations=[t.mutation(record_id='R6-PEER-'+str(n))],deadline_ms=30000));assert saved['ok'],saved
                should_publish=mode=='first_render' or (mode=='last_render' and n==2)
                if should_publish:
                    jid=next(row['job_id'] for row in read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id=?',(saved['receipt_id'],)) if row['kind']=='projection_refresh')
                    outcome=invoke('jobs_run',t.req(receipt_id=saved['receipt_id'],job_ids=[jid],max_jobs=1,deadline_ms=30000))
                    assert outcome['ok'] and outcome['data']['processed'][0]['state']=='succeeded',outcome
                    peer.append(outcome);published.append((t.memory/'INDEX.md').read_bytes())
                    peer_rows[:]=read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id<>?',(source['receipt_id'],))
                    if tamper=='file':(t.memory/'INDEX.md').write_text('not the published index')
                    if tamper=='config':
                        path=t.memory/'config.yaml';before=t.legacy.index_config(str(t.memory))['config_sha256']
                        path.write_text(path.read_text()+'\ncontext_budget:\n  index_target_lines: 130\n')
                        assert t.legacy.index_config(str(t.memory))['config_sha256']!=before
                    if tamper=='expired':
                        now=core.now()+121000;core.clock=other.clock=lambda:now
                        other.request=t.req();other.deadline=time.monotonic()+30
                        replacement=other._claim_job('r6-new-owner',[own_id]);assert replacement
                        peer.append({'replacement':replacement})
            finally:in_peer[0]=False
        t.core.fault_hook=boundary
        with mock.patch.object(t.legacy,'atomic_write_text',side_effect=write):
            result=t.core._run_job(job)
        t.core.fault_hook=None
        final=read_rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(own_id,))[0]
        state=read_rows(t,'SELECT * FROM index_projection_state')[0]
        return {'profile':profile,'mode':mode,'tamper':tamper,'independent_process':independent,
            'render_revisions':boundaries,'result':result,'stored_job':final,'state':state,'peer':peer,
            'own_index_writes':own_writes,'published_peer_index_retained': bool(published) and (t.memory/'INDEX.md').read_bytes()==published[-1],
            'other_receipt_jobs_unchanged':not peer_rows or peer_rows==read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id<>?',(source['receipt_id'],)),
            'source_rows':read_rows(t,"SELECT task_id,status,summary FROM tasks ORDER BY task_id"),
            'deadline_unchanged':t.core.worker_cleanup_deadline is None}


class ProjectionPublicationTests(unittest.TestCase):
    def test_r6_last_render_peer_publication_avoids_delayed_retry(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                r=race_fixture(profile)
                self.assertEqual(len(r['render_revisions']),2,r)
                self.assertEqual(r['result']['state'],'succeeded',r)
                self.assertTrue(r['result']['result']['reused_current_projection'],r)
                self.assertEqual(r['stored_job']['attempts'],1)
                self.assertIsNone(r['stored_job']['claim_token'])
                self.assertEqual(r['own_index_writes'],[])
                self.assertTrue(r['published_peer_index_retained'])
                self.assertTrue(r['other_receipt_jobs_unchanged'])

    def test_r6_first_render_peer_publication_avoids_second_render(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                r=race_fixture(profile,'first_render')
                self.assertEqual(len(r['render_revisions']),1,r)
                self.assertEqual(r['result']['state'],'succeeded')
                self.assertTrue(r['published_peer_index_retained'])
                self.assertEqual(r['own_index_writes'],[])

    def test_r6_independent_peer_proves_publication_outside_renderer_ownership(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                r=race_fixture(profile,independent=True)
                self.assertEqual(r['result']['state'],'succeeded',r)
                self.assertEqual(r['stored_job']['attempts'],1)
                self.assertTrue(r['other_receipt_jobs_unchanged'])

    def test_r6_corrupted_peer_file_is_not_completion(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                r=race_fixture(profile,tamper='file')
                self.assertEqual(r['result']['state'],'retry_wait',r)
                self.assertEqual(len(r['render_revisions']),2)
                self.assertEqual(r['stored_job']['attempts'],1)
                self.assertGreaterEqual(r['result']['available_at_ms']-r['stored_job']['updated_at_ms'],1000)
                self.assertEqual(r['own_index_writes'],[])

    def test_r6_old_configuration_cannot_authenticate_peer_projection(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                r=race_fixture(profile,tamper='config')
                self.assertEqual(r['result']['state'],'retry_wait',r)
                self.assertGreaterEqual(r['result']['available_at_ms']-r['stored_job']['updated_at_ms'],1000)
                self.assertEqual(r['own_index_writes'],[])

    def test_r6_expired_owner_cannot_finish_from_valid_peer_file(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                r=race_fixture(profile,tamper='expired')
                self.assertEqual(r['result']['state'],'lost_claim',r)
                replacement=r['peer'][-1]['replacement']
                self.assertEqual(r['stored_job']['claim_token'],replacement['claim_token'])
                self.assertEqual(r['stored_job']['claim_generation'],replacement['claim_generation'])
                self.assertEqual(r['stored_job']['state'],'running')
                self.assertTrue(r['published_peer_index_retained'])

    def test_r6_continuous_churn_without_published_proof_keeps_retry_policy(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                r=race_fixture(profile,'never_publish')
                self.assertEqual(r['result']['state'],'retry_wait',r)
                self.assertEqual(len(r['render_revisions']),2)
                self.assertGreaterEqual(r['result']['available_at_ms']-r['stored_job']['updated_at_ms'],1000)
                self.assertEqual(r['own_index_writes'],[])

    def test_r6_same_revision_peer_publication_avoids_replacing_identical_current_file(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), fixture(profile) as t:
                source=seeded(t);second=t.commit([t.mutation(record_id='R6-SAME-REVISION')])
                ids={row['receipt_id']:row['job_id'] for row in read_rows(t,"SELECT * FROM pm_jobs WHERE kind='projection_refresh' AND state='queued'")}
                own=t.core._claim_job('r6-original',[ids[source['receipt_id']]])
                other=t.module.Core(t.legacy,str(t.db),direct_io=profile=='local-direct')
                fired=[];peer_file=[];own_writes=[];inside=[False];atomic=t.legacy.atomic_write_text
                def write(path,*args,**kwargs):
                    if str(path)==str(t.memory/'INDEX.md') and not inside[0]:own_writes.append(path)
                    return atomic(path,*args,**kwargs)
                def race(name,core,details):
                    if name=='projection_render_boundary' and not fired:
                        fired.append(details['revision']);inside[0]=True
                        try:
                            done=other.execute('jobs_run',t.req(receipt_id=second['receipt_id'],job_ids=[ids[second['receipt_id']]],max_jobs=1,deadline_ms=30000))
                            self.assertTrue(done['ok'],done);peer_file.append((t.memory/'INDEX.md').read_bytes())
                        finally:inside[0]=False
                t.core.fault_hook=race
                with mock.patch.object(t.legacy,'atomic_write_text',side_effect=write):result=t.core._run_job(own)
                t.core.fault_hook=None
                self.assertEqual(result['state'],'succeeded',result)
                self.assertEqual(own_writes,[])
                self.assertTrue(result['result']['reused_current_projection'])
                self.assertEqual(peer_file[0],(t.memory/'INDEX.md').read_bytes())

    def test_r6_final_stored_inventory_is_still_required(self):
        # A peer's proof only finishes this claimed projection. It does not
        # manufacture completion of this receipt's vector or continuity jobs.
        for profile in PROFILES:
            with self.subTest(profile=profile), fixture(profile) as t:
                source=seeded(t,count=10)
                jid=next(row['job_id'] for row in read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id=?',(source['receipt_id'],)) if row['kind']=='projection_refresh')
                run=t.core.execute('jobs_run',t.req(receipt_id=source['receipt_id'],job_ids=[jid],max_jobs=1,deadline_ms=30000))
                self.assertTrue(run['ok'],run)
                status=t.core.execute('jobs_status',t.req(receipt_id=source['receipt_id'],include_completed=True,limit=100,deadline_ms=5000))
                self.assertEqual(len(status['data']['jobs']),12)
                self.assertFalse(status['data']['has_more'])
                self.assertEqual(status['data']['counts'],{'queued':11,'succeeded':1})
                self.assertTrue(all(row['receipt_id']==source['receipt_id'] for row in status['data']['jobs']))

if __name__=='__main__':unittest.main(verbosity=2)
