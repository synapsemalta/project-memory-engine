# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""R6 proof-only progress after releasing publication ownership; real SQLite."""
import json,time,unittest,uuid
from unittest import mock
from test_v610_r2 import fixture,child
from test_v610_r3 import seeded
from test_v610_r5 import read_rows as fixture_read_rows

def read_rows(t, query, parameters=()):
    """Do not let the inherited diagnostic helper reset the actor deadline."""
    deadline = t.core.deadline
    try:
        return fixture_read_rows(t, query, parameters)
    finally:
        t.core.deadline = deadline

PROFILES=('local-direct','offline-copy')

def release_race(profile,publish=True,takeover=False):
    with fixture(profile) as t:
        saved=seeded(t);own=next(j['job_id'] for j in read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id=?',(saved['receipt_id'],)) if j['kind']=='projection_refresh')
        t.core.request=t.req();t.core.deadline=time.monotonic()+30;deadline=t.core.deadline
        job=t.core._claim_job('r6-original',[own]);assert job
        peer=t.module.Core(t.legacy,str(t.db),direct_io=profile=='local-direct')
        renders=[];peer_save=[];peer_out=[];pub_state=[None];pub_calls=[0];released=[False];progress=[False];pauses=[];replacement=[]
        acquire=t.core._guard;release=t.legacy._release_io_guard;sleep=time.sleep
        def guarded(path,**kw):   # 7.0.2: the storage guard takes shared= (shared read guard)
            state=acquire(path,**kw)
            if str(path).endswith('INDEX.md.publication'):
                pub_state[0]=state;pub_calls[0]+=1
            return state
        def released_guard(state):
            is_pub=state is pub_state[0]
            release(state)
            if is_pub and pub_calls[0]==4 and len(renders)==2 and not released[0]:
                released[0]=True
                assert state['depth']==0 and not t.legacy._conn_meta,'release barrier still owns storage'
                if publish:
                    latest=peer_save[-1]
                    jid=next(x['job_id'] for x in read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id=?',(latest['receipt_id'],)) if x['kind']=='projection_refresh')
                    outcome=child(t,[('jobs_run',t.req(receipt_id=latest['receipt_id'],job_ids=[jid],max_jobs=1,deadline_ms=30000))])[0]
                    assert outcome['ok'] and outcome['data']['processed'][0]['state']=='succeeded',outcome
                    peer_out.append(outcome)
                if takeover:
                    now=t.core.now()+121000;t.core.clock=peer.clock=lambda:now
                    peer.request=t.req();peer.deadline=time.monotonic()+30
                    new=peer._claim_job('r6-new-owner',[own]);assert new
                    replacement.append(new)
        def fault(name,core,details):
            if name=='projection_render_boundary':
                assert not t.legacy._conn_meta
                renders.append(details['revision'])
                ready=peer.execute('prepare_context',t.req(query='Peer',deadline_ms=30000));assert ready['ok'],ready
                result=peer.execute('commit_memory',t.req(context_id=ready['data']['context_id'],operation_id=str(uuid.uuid4()),mutations=[t.mutation(record_id='R6-RELEASE-'+str(len(renders)))],deadline_ms=30000));assert result['ok'],result
                peer_save.append(result)
            if name=='projection_peer_progress':
                progress[0]=True
                assert details['maximum_pause_ms']==20
                assert not t.legacy._conn_meta
                assert pub_state[0]['depth']==0
        def sleeping(seconds):
            if progress[0] and not pauses:
                assert not t.legacy._conn_meta and pub_state[0]['depth']==0
                pauses.append({'seconds':seconds,'remaining_before_seconds':t.core.deadline-time.monotonic()})
            return sleep(seconds)
        t.core.fault_hook=fault
        with mock.patch.object(t.core,'_guard',side_effect=guarded),mock.patch.object(t.legacy,'_release_io_guard',side_effect=released_guard),mock.patch.object(t.module.time,'sleep',side_effect=sleeping):
            result=t.core._run_job(job)
        t.core.fault_hook=None
        final=read_rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(own,))[0]
        return {'profile':profile,'publish':publish,'takeover':takeover,'result':result,'stored_job':final,'replacement':replacement,'renders':renders,'peer_outcomes':peer_out,'peer_publication_at_release':released[0], 'pause':pauses,'deadline_unchanged':t.core.deadline==deadline,'state':read_rows(t,'SELECT * FROM index_projection_state')[0]}

class ProjectionPeerProgressTests(unittest.TestCase):
    def test_r6_peer_publishes_after_release_before_retry_classification(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                r=release_race(profile)
                self.assertTrue(r['peer_publication_at_release'],r)
                self.assertEqual(len(r['peer_outcomes']),1)
                self.assertEqual(r['result']['state'],'succeeded',r)
                self.assertTrue(r['result']['result']['reused_current_projection'])
                self.assertEqual(r['stored_job']['attempts'],1)
                self.assertTrue(r['deadline_unchanged'])
                self.assertEqual(len(r['renders']),2)

    def test_r6_proof_opportunity_is_bounded_and_does_not_change_retry_policy(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                r=release_race(profile,publish=False)
                self.assertEqual(r['result']['state'],'retry_wait',r)
                self.assertEqual(len(r['renders']),2)
                self.assertEqual(len(r['pause']),1,r)
                self.assertGreater(r['pause'][0]['seconds'],0)
                self.assertLessEqual(r['pause'][0]['seconds'],.02)
                self.assertLess(r['pause'][0]['seconds'],r['pause'][0]['remaining_before_seconds'])
                self.assertTrue(r['deadline_unchanged'])
                self.assertGreaterEqual(r['result']['available_at_ms']-r['stored_job']['updated_at_ms'],1000)

    def test_r6_new_owner_during_released_proof_window_is_untouched(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                r=release_race(profile,takeover=True)
                self.assertEqual(r['result']['state'],'lost_claim',r)
                self.assertEqual(r['stored_job']['state'],'running')
                self.assertEqual(r['stored_job']['claim_token'],r['replacement'][0]['claim_token'])
                self.assertEqual(r['stored_job']['claim_generation'],r['replacement'][0]['claim_generation'])
                self.assertTrue(r['deadline_unchanged'])

if __name__=='__main__':unittest.main(verbosity=2)
