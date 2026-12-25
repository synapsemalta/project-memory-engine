# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""An unrelated later change cannot block a request's completion forever (6.6.3).

Live test 12 (6.6.2): Claude Code saved its task record (INDEX refreshed to revision 151),
then a Codex helper chat opened an empty task, which inserted a session row and marked
INDEX dirty (source revision 152) without queuing a refresh. Completion demanded that
INDEX be exactly current, so every request_complete was refused with
COMPLETION_EVIDENCE_INCOMPLETE. From 6.6.3 effect proofs ask whether the published INDEX
includes the save (projected revision at least the job's), not whether nothing changed
since. Disposable stores only.
"""
import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_completion as completion_cases


class UnrelatedIndexChangeTests(completion_cases.CompletionTests):
    for _name in [n for n in vars(completion_cases.CompletionTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def index_state(self, f):
        return self.query(f, 'SELECT source_revision, projected_revision FROM index_projection_state')[0]

    def another_chat_opens_a_task(self, f):
        # The live path: another chat's task opens and inserts a durable session row.
        before = self.index_state(f)
        q = bootstrap_cases.BootstrapTests().open_request(f)
        q['task_id'] = 'TASK-OTHER-CHAT'; q['scope']['task_id'] = 'TASK-OTHER-CHAT'
        q['host_session_key'] = 'portable:bootstrap-B'
        q['identity_binding'] = dict(q['identity_binding'], source_ref='caller:bootstrap-B')
        opened = f.core.execute('task_open', q)
        self.assertTrue(opened['ok'], opened.get('error'))
        after = self.index_state(f)
        self.assertGreater(after['source_revision'], before['source_revision'], 'a session row marks INDEX dirty')
        self.assertLess(after['projected_revision'], after['source_revision'])
        return after

    def test_completion_succeeds_after_an_unrelated_index_change(self):
        f, saved = self.completion_fixture()
        self.another_chat_opens_a_task(f)
        out = f.core.execute('request_complete', self.complete_request(f))
        self.assertTrue(out['ok'], out.get('error'))
        self.assertEqual(out['data']['completion_state'], 'completion_pending')
        self.drain(f, out['receipt_id'])
        read = f.core.execute('resume_task', self.resume_request(f))
        self.assertTrue(read['ok'], read.get('error'))
        self.assertEqual(read['data']['completion_state'], 'completed', read)

    def test_final_completion_proof_survives_a_change_after_its_own_refresh(self):
        f, saved = self.completion_fixture()
        out = f.core.execute('request_complete', self.complete_request(f))
        self.assertTrue(out['ok'], out.get('error'))
        self.drain(f, out['receipt_id'])
        self.another_chat_opens_a_task(f)
        for _ in range(2):
            read = f.core.execute('resume_task', self.resume_request(f))
            self.assertTrue(read['ok'], read.get('error'))
            self.assertEqual(read['data']['completion_state'], 'completed', read)

    def test_a_save_whose_refresh_never_ran_still_cannot_complete(self):
        f = self.ready('local-direct'); self.saved(f)
        out = f.core.execute('request_complete', self.complete_request(f))
        self.assertFalse(out['ok'], out)


if __name__ == '__main__':
    import unittest; unittest.main()
