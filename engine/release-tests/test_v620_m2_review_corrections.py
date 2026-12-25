# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Independent M2 deadline and same-owner task-isolation review regressions."""
from test_v620_m1 import M1Fixture
import test_v620_m2_completion as completion_tests
from test_v620_m2_bootstrap import BootstrapTests
from test_v620_m2_actions import PROFILES
import copy
import time
import uuid

class ReviewCorrectionTests(M1Fixture):
    for _name,_fn in vars(completion_tests.CompletionTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def test_completion_deadline_exhaustion_before_commit_rolls_back_all_rows(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,_=self.completion_fixture(profile);req=self.complete_request(f);before=self.sqlstate(f)
                def expire(name,core,details):
                    if name=='m2_completion_before_commit':core.deadline=time.monotonic()-1
                f.core.fault_hook=expire;out=f.core.execute('request_complete',req);f.core.fault_hook=None
                self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STORAGE_BUSY')
                self.assertIsNot(out['durable_committed'],True);self.assertEqual(before,self.sqlstate(f))
                self.assertEqual(self.current(f)['request']['lifecycle'],'active')

    def test_same_owner_different_task_cannot_observe_or_run_original_jobs(self):
        for profile in PROFILES:
            for operation in ('jobs_status','jobs_run'):
                for selection in ('receipt','job_ids'):
                    with self.subTest(profile=profile,operation=operation,selection=selection):
                        f=self.ready(profile);_,saved=self.saved(f)
                        other=copy.copy(f);other.identity=copy.deepcopy(f.identity)
                        bootstrap=BootstrapTests().open_request(other,task_id='TASK-B')
                        bootstrap['scope']['task_id']='TASK-B'
                        opened=f.core.execute('task_open',bootstrap);self.assertTrue(opened['ok'],opened)
                        request=self.request(f,task_run_id=opened['data']['task_run_id'],context_generation=opened['data']['context_generation'])
                        if selection=='receipt':request['receipt_id']=saved['receipt_id']
                        else:request['job_ids']=[j['job_id'] for j in self.query(f,'SELECT job_id FROM pm_jobs WHERE receipt_id=?',(saved['receipt_id'],))]
                        if operation=='jobs_run':request['max_jobs']=20
                        before=self.sqlstate(f);out=f.core.execute(operation,request)
                        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'OWNER_MISMATCH')
                        self.assertEqual(before,self.sqlstate(f))
