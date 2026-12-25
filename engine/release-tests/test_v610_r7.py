# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""R7 receipt-scoped acknowledgement of already-published projection work.

SQLite and peer processes are real. A fixed logical job clock makes the pre-due
boundary deterministic; caller tests simulate waiting, not storage/publication.
"""
import contextlib,json,time,unittest,uuid,subprocess,sys
from unittest import mock
from test_v610_r2 import fixture,SCRIPTS
from test_v610_r3 import seeded
from test_v610_r6_progress import read_rows
import benchmark_completed_workflows as measurement
PROFILES=('local-direct','offline-copy')

def child_at(t,calls,stamp):
    script='''import sys,json,os
sys.path.insert(0,sys.argv[1]);import memory_db,memory_v61
v=json.load(sys.stdin);c=memory_v61.Core(memory_db,v['db'],direct_io=v['direct']);c.clock=lambda:v['stamp']
print(json.dumps({'pid':os.getpid(),'results':[c.execute(op,r) for op,r in v['calls']]}))'''
    run=subprocess.run([sys.executable,'-B','-c',script,str(SCRIPTS)],input=json.dumps({'db':str(t.db),'direct':t.core.explicit_direct,'stamp':stamp,'calls':calls}),text=True,capture_output=True,timeout=15)
    assert run.returncode==0,(run.stdout,run.stderr)
    out=json.loads(run.stdout);assert all(x['ok'] for x in out['results']),out
    return out

@contextlib.contextmanager
def pending_projection(profile,publish=True):
    with fixture(profile) as t:
        saved=seeded(t);stamp=t.core.now()+2000;t.core.clock=lambda:stamp
        rows=read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id=?',(saved['receipt_id'],))
        own=next(j for j in rows if j['kind']=='projection_refresh')
        t.core.request=t.req();t.core.deadline=time.monotonic()+30
        job=t.core._claim_job('r7-original',[own['job_id']]);assert job
        peer=t.module.Core(t.legacy,str(t.db),direct_io=profile=='local-direct');peer.clock=lambda:stamp
        changes=[];events=[]
        def event(name,**data):events.append({'event':name,'at_monotonic_ns':time.monotonic_ns(),**data})
        def fault(name,core,details):
            if name=='projection_render_boundary':
                assert not t.legacy._conn_meta;event('render_snapshot',revision=details['revision'])
                prep=peer.execute('prepare_context',t.req(query='Race source'));assert prep['ok'],prep
                change=peer.execute('commit_memory',t.req(context_id=prep['data']['context_id'],operation_id=str(uuid.uuid4()),mutations=[t.mutation(record_id='R7-PEER-'+str(len(changes)))]));assert change['ok'],change
                changes.append(change);event('source_changed',receipt_id=change['receipt_id'])
            if name=='projection_peer_progress':event('guard_released_proof_opportunity',**details)
        t.core.fault_hook=fault;result=t.core._run_job(job);t.core.fault_hook=None
        assert result['state']=='retry_wait',result
        original=read_rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(own['job_id'],))[0]
        assert original['attempts']==1 and original['available_at_ms']-stamp>=1000
        event('retry_decision',result=result,stored_job=original)
        latest=changes[-1];peer_id=next(j['job_id'] for j in read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id=?',(latest['receipt_id'],)) if j['kind']=='projection_refresh')
        def publish_peer(at=stamp):
            out=child_at(t,[('jobs_run',t.req(receipt_id=latest['receipt_id'],job_ids=[peer_id],max_jobs=1,deadline_ms=30000))],at)
            assert out['results'][0]['data']['processed'][0]['state']=='succeeded',out
            event('peer_publication_after_retry',**out);return out
        if publish:publish_peer()
        t.r7={'saved':saved,'ids':[r['job_id'] for r in rows],'job_id':own['job_id'],'initial':original,'stamp':stamp,'events':events,'peer':peer,'publish':publish_peer,'renders':len(changes)}
        yield t

def run_own(t):
    x=t.r7
    return t.core.execute('jobs_run',t.req(receipt_id=x['saved']['receipt_id'],job_ids=[x['job_id']],max_jobs=1,deadline_ms=30000))

def stored(t):return read_rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(t.r7['job_id'],))[0]

class ProjectionCompletionTests(unittest.TestCase):
    def test_r7_peer_after_retry_acknowledged_without_early_execution(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile) as t:
                x=t.r7;foreign=read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id<>?',(x['saved']['receipt_id'],))
                with mock.patch.object(t.legacy,'render_index_projection',side_effect=AssertionError('No early render')),mock.patch.object(t.core,'_provider_embed',side_effect=AssertionError('No provider')):r=run_own(t)
                row=stored(t);self.assertTrue(r['ok'],r);self.assertEqual(row['state'],'succeeded',r)
                self.assertEqual(row['attempts'],1);self.assertEqual(row['claim_generation'],x['initial']['claim_generation']);self.assertEqual(row['available_at_ms'],x['initial']['available_at_ms'])
                self.assertIsNone(row['claim_token']);self.assertLess(row['updated_at_ms'],row['available_at_ms']);self.assertTrue(r['durable_committed']);self.assertEqual(len(r['data']['processed']),1)
                self.assertEqual(x['renders'],2);self.assertEqual(foreign,read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id<>?',(x['saved']['receipt_id'],)))

    def test_r7_no_proof_preserves_scheduled_retry_and_job(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile,False) as t:
                before=stored(t);r=run_own(t)
                self.assertTrue(r['ok']);self.assertEqual(r['data']['processed'],[]);self.assertFalse(r['durable_committed']);self.assertEqual(before,stored(t))

    def test_r7_corrupt_file_and_config_never_authenticate_completion(self):
        for profile in PROFILES:
            for change in ('file','config'):
                with self.subTest(profile=profile,change=change),pending_projection(profile) as t:
                    if change=='file':(t.memory/'INDEX.md').write_text('not the published file')
                    else:
                        p=t.memory/'config.yaml';p.write_text(p.read_text()+'\ncontext_budget:\n  index_target_lines: 137\n')
                    before=stored(t);r=run_own(t);self.assertTrue(r['ok']);self.assertEqual(r['data']['processed'],[]);self.assertFalse(r['durable_committed']);self.assertEqual(before,stored(t))

    def test_r7_source_change_between_proof_and_commit_refuses(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile) as t:
                hit=[]
                def fault(name,core,details):
                    if name=='projection_retry_proof' and not hit:
                        hit.append(True);peer=t.r7['peer'];p=peer.execute('prepare_context',t.req(query='Change proof'))
                        r=peer.execute('commit_memory',t.req(context_id=p['data']['context_id'],operation_id=str(uuid.uuid4()),mutations=[t.mutation(record_id='R7-LATE')]))
                        self.assertTrue(r['ok'],r)
                t.core.fault_hook=fault;r=run_own(t);t.core.fault_hook=None
                self.assertTrue(hit);self.assertEqual(r['data']['processed'],[]);self.assertEqual(stored(t)['state'],'retry_wait')

    def test_r7_new_claim_between_proof_and_commit_untouched(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile) as t:
                replacement=[]
                def fault(name,core,details):
                    if name=='projection_retry_proof' and not replacement:
                        peer=t.r7['peer'];now=t.r7['initial']['available_at_ms']+1;core.clock=peer.clock=lambda:now
                        peer.request=t.req();peer.deadline=time.monotonic()+30;replacement.append(peer._claim_job('r7-new-owner',[t.r7['job_id']]))
                t.core.fault_hook=fault;r=run_own(t);t.core.fault_hook=None
                self.assertTrue(replacement);self.assertIsNotNone(replacement[0]);self.assertEqual(r['data']['processed'],[])
                row=stored(t);self.assertEqual(row['state'],'running');self.assertEqual(row['claim_token'],replacement[0]['claim_token'])

    def test_r7_filters_intersect_before_coalescence(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile) as t:
                x=t.r7;foreign=read_rows(t,'SELECT * FROM pm_jobs WHERE receipt_id<>?',(x['saved']['receipt_id'],))[0]
                r=t.core.execute('jobs_run',t.req(receipt_id=foreign['receipt_id'],job_ids=[x['job_id']],max_jobs=1))
                self.assertTrue(r['ok']);self.assertFalse(r['durable_committed']);self.assertEqual(r['data']['processed'],[]);self.assertEqual(stored(t)['state'],'retry_wait')

    def test_r7_proof_deadline_preserves_pending_job(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile) as t:
                hit=[]
                def fault(name,core,details):
                    if name=='projection_retry_proof':hit.append(True);core.deadline=core.worker_cleanup_deadline=time.monotonic()-1
                t.core.fault_hook=fault;r=run_own(t);t.core.fault_hook=None
                self.assertTrue(hit);self.assertFalse(r['ok']);self.assertFalse(r['durable_committed']);self.assertEqual(stored(t),t.r7['initial'])

    def test_r7_known_postcommit_observer_preserves_processed_prefix(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile) as t:
                hit=[];armed=[]
                def fault(name,core,details):
                    if name=='projection_retry_proof':armed.append(True)
                    if name=='after_commit' and details['plane']=='durable' and armed:hit.append(True);raise OSError('coalescence observer failed')
                t.core.fault_hook=fault;r=run_own(t);t.core.fault_hook=None
                self.assertTrue(hit);self.assertFalse(r['ok']);self.assertTrue(r['durable_committed']);self.assertFalse(r['retry_safe']);self.assertEqual(stored(t)['state'],'succeeded')
                self.assertEqual(r['data']['processed'][0]['job_id'],t.r7['job_id'])

    def test_r7_caller_fresh_inventory_before_retry_due(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile,False) as t:
                x=t.r7;now=[0.0];published=[];calls=[]
                def wall():return x['stamp']+int(now[0]*1000)
                def sleep(seconds):
                    now[0]+=seconds
                    if now[0]>=.1 and not published:published.append(x['publish'](wall()))
                def op(stage,operation,**values):
                    values.pop('_pending',None);values.pop('_deadline',None);calls.append({'stage':stage,'at':now[0]});t.core.clock=wall
                    return t.core.execute(operation,t.req(**values,deadline_ms=30000))
                r=measurement.drain_receipt(op,x['saved']['receipt_id'],x['ids'],'enabled',clock=lambda:now[0],sleep=sleep,wall_ms=wall)
                self.assertTrue(r['follow_up_complete'],r);self.assertTrue(published);self.assertLess(now[0],1.0,calls)
                self.assertEqual(sum(c['stage']=='final_receipt_jobs' for c in calls),1);self.assertEqual(stored(t)['attempts'],1)

class ProjectionCompletionBoundaryTests(unittest.TestCase):
    def test_r7_unknown_acknowledgement_requires_stored_observation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile) as t:
                armed=[];hit=[]
                def fault(name,core,details):
                    if name=='projection_retry_proof':armed.append(True)
                original=t.legacy.MemoryConnection.commit if profile=='local-direct' else t.legacy._streamed_atomic_copy
                def uncertain(*args,**kwargs):
                    value=original(*args,**kwargs)
                    if armed and not hit:
                        hit.append(True)
                        if profile=='local-direct':args[0].commit_unknown=True
                        raise OSError('Acknowledgement publication outcome unknown')
                    return value
                owner=t.legacy.MemoryConnection if profile=='local-direct' else t.legacy
                name='commit' if profile=='local-direct' else '_streamed_atomic_copy'
                t.core.fault_hook=fault
                from compat_publication import publication_patch
                with publication_patch(t.core,owner,name,uncertain):r=run_own(t)
                t.core.fault_hook=None
                self.assertTrue(hit);self.assertFalse(r['ok']);self.assertEqual(r['commit_state'],'unknown')
                self.assertIsNone(r['durable_committed']);self.assertFalse(r['retry_safe']);self.assertIsNone(r['same_request_retry_safe'])
                self.assertEqual(r['data']['processed'],[]);self.assertEqual(r['data']['unresolved_coalescence']['job_id'],t.r7['job_id'])
                self.assertEqual(stored(t)['state'],'succeeded')
                observed=t.core.execute('jobs_status',t.req(receipt_id=t.r7['saved']['receipt_id'],include_completed=True,limit=100))
                self.assertTrue(observed['ok']);self.assertFalse(observed['data']['has_more'])
                self.assertEqual(next(j for j in observed['data']['jobs'] if j['job_id']==t.r7['job_id'])['state'],'succeeded')
                self.assertEqual(len(read_rows(t,"SELECT * FROM tasks WHERE task_id='R3-SOURCE-0'")),1)

    def test_r7_before_commit_failure_rolls_back_acknowledgement(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile) as t:
                armed=[];hit=[];before=stored(t)
                def fault(name,core,details):
                    if name=='projection_retry_proof':armed.append(True)
                    if name=='before_commit' and armed:hit.append(True);raise OSError('precommit failure')
                t.core.fault_hook=fault;r=run_own(t);t.core.fault_hook=None
                self.assertTrue(hit);self.assertFalse(r['ok']);self.assertFalse(r['durable_committed']);self.assertEqual(r['data']['processed'],[])
                self.assertEqual(stored(t),before)
                final=run_own(t);self.assertTrue(final['ok']);self.assertEqual(stored(t)['state'],'succeeded');self.assertEqual(stored(t)['attempts'],1)

    def test_r7_proof_input_changes_before_write_are_rejected(self):
        for profile in PROFILES:
            for change in ('file','config'):
                with self.subTest(profile=profile,change=change),pending_projection(profile) as t:
                    hit=[];before=stored(t)
                    def fault(name,core,details):
                        if name=='projection_retry_proof' and not hit:
                            hit.append(True)
                            if change=='file':(t.memory/'INDEX.md').write_text('changed after proof')
                            else:
                                p=t.memory/'config.yaml';p.write_text(p.read_text()+'\ncontext_budget:\n  index_target_lines: 149\n')
                    t.core.fault_hook=fault;r=run_own(t);t.core.fault_hook=None
                    self.assertTrue(hit);self.assertTrue(r['ok']);self.assertFalse(r['durable_committed']);self.assertEqual(stored(t),before)

    def test_r7_live_foreign_claim_is_not_a_completion_candidate(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile) as t:
                peer=t.r7['peer'];stamp=t.r7['initial']['available_at_ms']+1;t.core.clock=peer.clock=lambda:stamp
                peer.request=t.req();peer.deadline=time.monotonic()+30
                replacement=peer._claim_job('r7-live-owner',[t.r7['job_id']]);self.assertIsNotNone(replacement)
                before=stored(t);r=run_own(t)
                self.assertTrue(r['ok']);self.assertFalse(r['durable_committed']);self.assertEqual(r['data']['processed'],[]);self.assertEqual(stored(t),before)
                self.assertEqual(before['claim_expires_at_ms']-before['updated_at_ms'],120000)

    def test_r7_coalescence_does_not_use_an_embedding_slot(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),pending_projection(profile) as t:
                x=t.r7;peer=x['peer'];peer.request=t.req();peer.deadline=time.monotonic()+30
                embedding=next(j['job_id'] for j in read_rows(t,"SELECT * FROM pm_jobs WHERE kind='embedding' AND state='queued'"))
                busy=peer._claim_job('r7-slot-owner',[embedding]);self.assertIsNotNone(busy)
                before=read_rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(embedding,))[0]
                r=run_own(t);self.assertTrue(r['ok']);self.assertEqual(len(r['data']['processed']),1);self.assertEqual(stored(t)['state'],'succeeded')
                self.assertEqual(before,read_rows(t,'SELECT * FROM pm_jobs WHERE job_id=?',(embedding,))[0])
                self.assertEqual(read_rows(t,"SELECT COUNT(*) AS n FROM pm_jobs WHERE kind='embedding' AND state='running'")[0]['n'],1)

    def test_r7_caller_hint_cannot_authorize_other_failures_or_foreign_inventory(self):
        examples=[{}, {'kind':'embedding','state':'retry_wait','result':{'reason':'projection_snapshot_changed'}},
                  {'kind':'projection_refresh','state':'running','result':{'reason':'projection_snapshot_changed'}},
                  {'kind':'projection_refresh','state':'retry_wait','result':{'reason':'provider_unavailable'}},
                  {'kind':'projection_refresh','state':'retry_wait','result_json':'bad json'}]
        for number,value in enumerate(examples):
            with self.subTest(example=number):self.assertFalse(measurement.projection_completion_hint(value))
        row={'job_id':'one','receipt_id':'foreign','kind':'projection_refresh','state':'succeeded'}
        self.assertFalse(measurement.receipt_complete({'ok':True,'data':{'has_more':False,'jobs':[row]}},'own',['one'],'enabled'))
        self.assertFalse(measurement.receipt_complete({'ok':True,'data':{'has_more':True,'jobs':[dict(row,receipt_id='own')]}},'own',['one'],'enabled'))

class PreflightTraceTests(unittest.TestCase):
    def test_r7_exhausted_preflight_preserves_refusal_phase_and_job_bytes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile),fixture(profile) as t:
                saved=seeded(t);before=read_rows(t,'SELECT * FROM pm_jobs');old=t.core._guard;hit=[]
                def guard(path,**kw):   # 7.0.2: the storage guard takes shared= (shared read guard)
                    value=old(path,**kw)
                    if t.core.worker_progress is not None and not hit:
                        hit.append(str(path));t.core.deadline=time.monotonic()-1
                    return value
                with mock.patch.object(t.core,'_guard',side_effect=guard):
                    result=t.core.execute('jobs_run',t.req(receipt_id=saved['receipt_id'],max_jobs=1,deadline_ms=5000))
                trace=list(t.core.last_worker_trace)
                self.assertTrue(hit);self.assertFalse(result['ok']);self.assertEqual(result['error']['code'],'STORAGE_BUSY')
                self.assertFalse(result['durable_committed']);self.assertEqual(result['data']['processed'],[])
                self.assertTrue(any(e['event']=='admission_refused_after_acquisition' and e.get('phase')=='connection_preflight' for e in trace))
                self.assertEqual(before,read_rows(t,'SELECT * FROM pm_jobs'))

if __name__=='__main__':unittest.main(verbosity=2)
