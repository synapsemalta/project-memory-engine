# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Actual bounded saved-checkpoint reader without hook or episode fixtures."""
from test_v620_m1 import M1Fixture
import test_v620_m2_full_recovery as recovery_cases


class AssistedRetrievalTests(M1Fixture):
    def test_requested_saved_details_work_without_any_lifecycle_episode(self):
        helper=recovery_cases.FullRecoveryTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh_captured('local-direct')
        q=helper.checkpoint_request(f)
        saved=f.core.execute('checkpoint_task',q);self.assertTrue(saved['ok'],saved)
        before=self.sqlstate(f)
        request=helper.resume_request(f,budget={'max_bytes':11688})
        result=f.core.execute('resume_task',request)
        self.assertEqual(result['error']['code'],'REQUEST_RECOVERY_INCOMPLETE',result)
        cp=result['data']['checkpoint']
        self.assertTrue(cp['details_complete'],result);self.assertTrue(cp['compatible'])
        self.assertEqual(cp['checkpoint_id'],saved['data']['checkpoint_id'])
        self.assertEqual(cp['payload_sha256'],saved['data']['payload_sha256'])
        self.assertEqual(cp['working_details']['exact_next_action'],q['payload']['exact_next_action'])
        self.assertFalse(result['data']['mutation_ready']);self.assertFalse(result['data']['recovery_complete'])
        self.assertLessEqual(len(f.module.canonical(result).encode())+600,12288)
        self.assertEqual(before,self.sqlstate(f))
        # 6.7.4: a guarded recovery read keeps the refusal; an ordinary read gets the saved
        # request and details past a too-small budget, with a budget note, still read-only.
        f.core.pm65_recovery_internal=True
        try:small=f.core.execute('resume_task',helper.resume_request(f,budget={'max_bytes':2048}))
        finally:del f.core.pm65_recovery_internal
        self.assertEqual(small['error']['code'],'CONTEXT_INCOMPLETE')
        self.assertFalse(small['data']['mutation_ready'])
        self.assertEqual(before,self.sqlstate(f))
        small=f.core.execute('resume_task',helper.resume_request(f,budget={'max_bytes':2048}))
        self.assertEqual(small['error']['code'],'REQUEST_RECOVERY_INCOMPLETE',small)
        self.assertTrue(small['data']['budget_note']['past_requested_budget'])
        self.assertTrue(small['data']['checkpoint']['details_complete'],small)
        self.assertFalse(small['data']['mutation_ready'])
        self.assertEqual(before,self.sqlstate(f))
