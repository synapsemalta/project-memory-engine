# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Cowork can verify a completed request under the standing grant (6.5.7).

The Cowork saving test on the real QA project (6.5.6) saved and completed a
request, but resume_task still reported completion_pending: only a native
per-turn capture could verify completion. The trusted Cowork connector registers
the person's standing-grant observer on every call while Setup's switch is on.
Disposable stores; the observer is wired here the way the connector does it.
"""
import test_v620_m2_completion as completion_cases
import test_v620_m2_full_recovery as recovery_cases
import test_v650_cowork_standing_grant as grant_cases


class CoworkCompletionTests(grant_cases.GrantHelpers):
    SESSION, HOST = 'cowork:chat-A', 'cowork'
    # Only the completion helpers: the grant fixture keeps its own Cowork chat.
    drain = completion_cases.CompletionTests.drain
    complete_request = completion_cases.CompletionTests.complete_request
    checkpoint_request = recovery_cases.FullRecoveryTests.checkpoint_request

    def call(self, f, grant):
        # A new connector call: no attestor carried over; the observer is
        # registered again only while the grant is on (grant=None: switched off).
        f.core.recovery_input_attestor = None
        if grant is None:self.revoke(f)
        else:self.grant(f, grant['grant_id'])

    def completed_pending(self):
        f = self.ready();self.capture_current(f);grant = self.grant(f)
        prepared = self.prepare_granted(f);self.assertTrue(prepared['ok'], prepared.get('error'))
        f.source_context = prepared['data']['context_id']
        self.call(f, grant)
        saved = f.core.execute('commit_memory', self.source_request(f));self.assertTrue(saved['ok'], saved.get('error'))
        self.drain(f, saved['receipt_id'])
        self.call(f, grant)
        out = f.core.execute('request_complete', self.complete_request(f));self.assertTrue(out['ok'], out.get('error'))
        self.assertEqual(out['data']['completion_state'], 'completion_pending')
        self.drain(f, out['receipt_id'])
        return f, grant

    def test_granted_cowork_chat_verifies_its_completion(self):
        f, grant = self.completed_pending()
        self.call(f, grant)
        read = f.core.execute('resume_task', self.resume_request(f))
        self.assertTrue(read['ok'], read.get('error'))
        self.assertEqual(read['data']['completion_state'], 'completed', read['data'].get('incomplete_reasons'))
        self.assertFalse(read['data']['mutation_ready'])
        self.assertFalse(read['data']['current_input_confirmed'])

    def test_with_the_switch_off_completion_stays_pending(self):
        f, _ = self.completed_pending()
        self.call(f, None)
        before = self.sqlstate(f)
        read = f.core.execute('resume_task', self.resume_request(f))
        self.assertNotEqual(read['data'].get('completion_state'), 'completed')
        self.assertEqual(before, self.sqlstate(f))

    def test_newer_input_is_never_verified_by_the_grant(self):
        f, grant = self.completed_pending()
        self.observe(f);self.call(f, grant)
        read = f.core.execute('resume_task', self.resume_request(f))
        self.assertNotEqual(read['data'].get('completion_state'), 'completed')

    def test_checkpoint_after_completion_says_why_it_is_refused(self):
        # Cowork (6.5.6) only saw "Checkpoint requires the selected active request."
        f, grant = self.completed_pending()
        self.call(f, grant)
        before = self.sqlstate(f)
        out = f.core.execute('checkpoint_task', self.checkpoint_request(f))
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'], 'STALE_REQUEST')
        self.assertIn('this request is completion pending', out['error']['message'])
        self.assertEqual(before, self.sqlstate(f))


if __name__ == '__main__':
    import unittest;unittest.main()
