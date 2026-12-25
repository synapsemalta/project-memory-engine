# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Independent review probes for truthful outcomes and acceptance barriers."""
from test_v620_m1 import M1Fixture
import test_v620_m2_source_commit as source_tests
from test_v620_m2_actions import PROFILES
import copy,json,uuid
from unittest import mock
from test_v620_m2_capture import CaptureTests
import test_v620_m2_full_recovery as full_recovery

class IndependentReviewTests(M1Fixture):
    for _name,_fn in vars(source_tests.SourceCommitTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def fresh_context(self,profile='local-direct'):
        f=self.fresh_captured(profile);self.adapter(f);return f,self.prepare_request(f)

    def assert_context_committed(self,f,out):
        self.assertTrue(out['durable_committed'],out)
        self.assertIsNotNone(out['data']['context_id'],out)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm_contexts WHERE context_id=?',(out['data']['context_id'],))),1)

    def test_context_success_reports_known_continuity_acknowledgement(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,q=self.fresh_context(profile);out=f.core.execute('prepare_context',q)
                self.assertTrue(out['ok'],out);self.assert_context_committed(f,out)
                self.assertTrue(out['data']['continuity_acknowledged']);self.assertIs(out['continuity_committed'],True,out)
                state=self.query(f,'SELECT * FROM pm_task_state WHERE task_run_id=?',(f.identity['task_run_id'],),plane='continuity')[0]
                self.assertEqual(state['recovered_generation'],f.identity['context_generation'])

    def test_context_known_continuity_postcommit_error_retains_both_planes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,q=self.fresh_context(profile)
                def fault(name,core,details):
                    if name=='after_commit' and details.get('plane')=='continuity':raise OSError('lost continuity observer')
                f.core.fault_hook=fault;out=f.core.execute('prepare_context',q);f.core.fault_hook=None
                self.assert_context_committed(f,out);self.assertIs(out['continuity_committed'],True,out)
                self.assertFalse(out['data']['continuity_acknowledged']);self.assertTrue(out['warnings'])

    def test_context_failed_durable_observer_retains_commit_without_response_authority(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,q=self.fresh_context(profile)
                def fault(name,core,details):
                    if name=='m2_context_committed':raise OSError('lost final context observer')
                f.core.fault_hook=fault;out=f.core.execute('prepare_context',q);f.core.fault_hook=None
                self.assertFalse(out['ok'],out);self.assert_context_committed(f,out)
                self.assertFalse(out['data']['mutation_ready']);self.assertFalse(out['data']['recovery_complete'])
                self.assertIsNone(out['data']['mutation_context_id'])

    def test_context_unknown_continuity_publication_retains_known_durable_context(self):
        for landed in (False,True):
            with self.subTest(landed=landed):
                f,q=self.fresh_context('offline-copy');original=f.legacy._streamed_atomic_copy;once=[]
                def publication(src,dst,*a,**kw):
                    if str(dst)==str(f.core.cdb) and not once:
                        once.append(True)
                        if landed:original(src,dst,*a,**kw)
                        raise f.module.PMError('COMMIT_UNKNOWN','injected uncertain continuity publication',commit_state='unknown')
                    return original(src,dst,*a,**kw)
                from compat_publication import copy_publication
                with copy_publication(f.core,publication):out=f.core.execute('prepare_context',q)
                self.assertTrue(once);self.assert_context_committed(f,out)
                self.assertIsNone(out['continuity_committed'],out);self.assertFalse(out['data']['continuity_acknowledged'])

    def test_U05_steering_refuses_old_source_completion_checkpoint_and_preserves_background(self):
        for profile in PROFILES:
            for mode in ('changed-dates','pause','resume','cancel','replace','additional'):
                for completed_source in (False,True):
                    with self.subTest(profile=profile,mode=mode,completed_source=completed_source):
                        f=self.ready(profile);cap=CaptureTests()
                        if completed_source:
                            _,source=self.saved(f,self.source_request(f,wait_for='follow_up'))
                        cap.observe(f)
                        background=cap.capture_request(f,mode='additional');bid=background['structured_request']['active_request_id']
                        saved=f.core.execute('request_capture',background);self.assertTrue(saved['ok'],saved)
                        if completed_source:
                            refreshed=f.core.execute('jobs_run',self.request(f,receipt_id=saved['receipt_id'],max_jobs=20,deadline_ms=30000))
                            self.assertTrue(refreshed['ok'],refreshed)
                        bversions=self.query(f,'SELECT * FROM pm_versions WHERE record_id=? ORDER BY version',(bid,))
                        self.adapter(f);prepared=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(prepared['ok'],prepared)
                        f.source_context=prepared['data']['context_id'];oldref=copy.deepcopy(self.current(f)['ref'])
                        if completed_source:
                            self.assertTrue(prepared['data']['fresh_evidence']['fresh_evidence_complete'],prepared)
                            requests={'request_complete':self.request(f,context_id=f.source_context)}
                        else:
                            requests={'commit_memory':self.source_request(f),
                                'checkpoint_task':full_recovery.FullRecoveryTests().checkpoint_request(f)}
                        if mode=='resume':
                            cap.observe(f);paused=f.core.execute('request_capture',cap.capture_request(f,mode='pause',rid=f.active_request_id))
                            self.assertTrue(paused['ok'],paused)
                        cap.observe(f)
                        if mode=='changed-dates':
                            body=cap.body(f,rid=f.active_request_id)
                            body['date_scope'].update(start='2026-09-28',end='2026-10-04',source_wording='28 September–4 October')
                            steering=cap.capture_request(f,mode='revise',rid=f.active_request_id,body=body)
                        elif mode in {'replace','additional'}:
                            steering=cap.capture_request(f,mode=mode,rid=f.active_request_id if mode=='replace' else None,
                                body=cap.body(f),select_new=True)
                        else:steering=cap.capture_request(f,mode=mode,rid=f.active_request_id)
                        changed=f.core.execute('request_capture',steering);self.assertTrue(changed['ok'],changed)
                        before=self.sqlstate(f)
                        for operation,request in requests.items():
                            with self.subTest(operation=operation):
                                out=f.core.execute(operation,request);self.assertFalse(out['ok'],out)
                                permitted={'STALE_REQUEST','REBASE_REQUIRED','REQUEST_CAPTURE_PENDING'}
                                if completed_source:permitted|={'COMPLETION_EVIDENCE_INCOMPLETE','REQUEST_RECOVERY_INCOMPLETE'}
                                self.assertIn(out['error']['code'],permitted,out)
                                self.assertFalse(out['durable_committed'],out);self.assertFalse(out['continuity_committed'],out)
                                self.assertFalse(out['data'].get('mutation_ready',False));self.assertNotEqual(out['data'].get('completion_state'),'completed')
                                self.assertEqual(before,self.sqlstate(f));self.assertEqual(request['active_request_ref'],oldref)
                        self.assertEqual(bversions,self.query(f,'SELECT * FROM pm_versions WHERE record_id=? ORDER BY version',(bid,)))
                        self.assertEqual(self.query(f,"SELECT count(*) n FROM pm_versions WHERE record_id='WEEK-SOURCE'")[0]['n'],int(completed_source))
