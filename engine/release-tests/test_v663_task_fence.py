# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""A fenced task says which part of the fence failed and the next call (6.6.3).

Live test 12 (6.6.2, Claude Code): the model claimed the task lease (fence 1, 15 minutes)
to open a tidy-up pass. The lease outlives the pass, so every later save in that task
needs task_fence. Its next checkpoint left task_fence out, was refused FENCE_EXPIRED
"Current task ownership and a live fence are required.", and the model concluded the
lease had run out while it was still live for nine minutes. From 6.6.3 the refusal names
the cause (missing, stale, expired, released, another chat), the fence and the next call,
in fixed templates that also survive the bounded read diagnostic. Disposable stores only.
"""
import test_v650_lease as lease_cases


class FenceRefusalTests(lease_cases.LeaseTests):
    for _name in [n for n in vars(lease_cases.LeaseTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def refused(self, out, cause, retry):
        self.assertFalse(out['ok'], out)
        error = out['error']
        self.assertEqual(error['code'], 'FENCE_EXPIRED', error)
        self.assertEqual((error.get('details') or {}).get('cause'), cause, error)
        self.assertEqual(error['retry_action'], retry, error)
        return error

    def test_a_missing_task_fence_says_to_repeat_with_it(self):
        f = self.fresh(1)
        out = f.core.execute('prepare_context', f.h.prepare_request(f))
        error = self.refused(out, 'task_fence_missing', 'repeat_with_task_fence')
        self.assertIn(f'(fence {f.fence}, yours until ', error['message'])
        # 8.2.0: a changed call under the old operation_id is refused as a conflict, so the text asks for a new call.
        self.assertIn(f'Send it as a new call (new operation_id) with task_fence {f.fence}', error['message'])
        self.assertNotIn('expired', error['message'])
        again = f.core.execute('prepare_context', f.h.prepare_request(f, task_fence=f.fence))
        self.assertTrue(again['ok'], again.get('error'))

    def test_a_stale_task_fence_says_to_prepare_again(self):
        f = self.fresh(1)
        out = f.core.execute('prepare_context', f.h.prepare_request(f, task_fence=f.fence + 4))
        error = self.refused(out, 'task_fence_stale', 'prepare_again_with_current_task_fence')
        self.assertIn(f'carries task_fence {f.fence + 4}, but the task lease is at fence {f.fence}', error['message'])

    def test_a_turn_that_ran_out_is_still_its_runs_and_goes_on(self):
        """8.3.0: nobody claimed the task since (every claim raises the fence), so the next call goes on, and one that saves
        makes the turn last again. Before, it was refused and the chat had to claim and prepare again."""
        f = self.fresh(1)
        self.expire(f)
        out = f.core.execute('prepare_context', f.h.prepare_request(f, task_fence=f.fence))
        self.assertTrue(out['ok'], out.get('error'))
        row = self.lease_row(f)
        self.assertEqual((row['fence'], row['owner_task_run_id']), (f.fence, f.identity['task_run_id']))
        self.assertGreater(row['expires_at_ms'], f.core.now() + 25 * 60000)

    def test_without_the_fence_a_turn_that_ran_out_lets_the_call_through_and_stays_over(self):
        f = self.fresh(1)
        self.expire(f); before = self.lease_row(f)
        out = f.core.execute('prepare_context', f.h.prepare_request(f))
        self.assertTrue(out['ok'], out.get('error'))
        self.assertEqual(self.lease_row(f), before)

    def test_another_run_must_claim_a_turn_that_ran_out(self):
        f = self.boot(); g = self.second(f)
        claimed = f.core.execute('task_lease', self.lease_request(f, 'claim'))
        self.assertTrue(claimed['ok'], claimed)
        self.expire(f)
        task = self.query(f, 'SELECT * FROM pm_task_runs WHERE task_run_id=?', (g.identity['task_run_id'],))[0]
        caught = self.direct_check(g, task, claimed['data']['fence'])
        self.assertEqual(caught.exception.details['cause'], 'task_lease_expired')
        self.assertIn(f'expected_fence {claimed["data"]["fence"]}', str(caught.exception))
        # Once it did, the first run's fence is an old one: it is refused, however late its turn was.
        taken = g.core.execute('task_lease', self.lease_request(g, 'claim'))
        self.assertTrue(taken['ok'], taken)
        task = self.query(f, 'SELECT * FROM pm_task_runs WHERE task_run_id=?', (f.identity['task_run_id'],))[0]
        caught = self.direct_check(f, task, claimed['data']['fence'])
        self.assertEqual(caught.exception.details['cause'], 'task_lease_other_owner')

    def test_a_released_lease_says_to_claim_again(self):
        f = self.boot()
        claimed = f.core.execute('task_lease', self.lease_request(f, 'claim'))
        self.assertTrue(claimed['ok'], claimed)
        released = f.core.execute('task_lease', self.lease_request(f, 'release'))
        self.assertTrue(released['ok'], released)
        row = self.lease_row(f)
        task = self.query(f, 'SELECT * FROM pm_task_runs WHERE task_run_id=?', (f.identity['task_run_id'],))[0]
        caught = self.direct_check(f, task, row['fence'])
        self.assertEqual(caught.exception.details['cause'], 'task_lease_released')
        self.assertIn(f'expected_fence {row["fence"]}', str(caught.exception))

    def test_another_chats_live_lease_says_to_wait(self):
        f = self.boot(); g = self.second(f)
        claimed = f.core.execute('task_lease', self.lease_request(f, 'claim'))
        self.assertTrue(claimed['ok'], claimed)
        task = self.query(f, 'SELECT * FROM pm_task_runs WHERE task_run_id=?', (g.identity['task_run_id'],))[0]
        caught = self.direct_check(g, task, claimed['data']['fence'])
        self.assertEqual(caught.exception.details['cause'], 'task_lease_other_owner')
        self.assertIn('Another chat holds this task lease', str(caught.exception))

    def test_every_template_survives_the_bounded_read_diagnostic(self):
        accounting = self.module_of('memory_v65_response_accounting.py')
        messages = {
            'repeat_with_task_fence': 'This task is under a lease (fence 3, yours until 16:14:34 UTC). Send it as a new call (new operation_id) with task_fence 3; nothing was saved.',
            'prepare_again_with_current_task_fence': 'This call carries task_fence 2, but the task lease is at fence 3. Prepare again and use the current fence; nothing was saved.',
            'claim_task_lease_then_prepare': 'The task lease (fence 3) expired at 16:14:34 UTC. Claim it again (task_lease action claim, expected_fence 3), prepare again and pass the new task_fence; nothing was saved.',
            'wait_for_task_lease': 'Another chat holds this task lease (fence 3) until 16:14:34 UTC. Check task_lease_status and wait; nothing was saved.',
        }
        for retry, message in messages.items():
            out = accounting.diagnostic({'error': {'code': 'FENCE_EXPIRED', 'message': message,
                                                   'details': {'cause': 'task_fence_missing'}}, 'data': {}})
            self.assertEqual(out['error']['message'], message)
            self.assertEqual(out['error']['retry_action'], retry)
        released = ('This task lease (fence 3) was released. Claim it again (task_lease action claim, expected_fence 3), '
                    'prepare again and pass the new task_fence; nothing was saved.')
        out = accounting.diagnostic({'error': {'code': 'FENCE_EXPIRED', 'message': released, 'details': {}}, 'data': {}})
        self.assertEqual(out['error']['message'], released)
        other = accounting.diagnostic({'error': {'code': 'FENCE_EXPIRED', 'message': 'private text 12345', 'details': {}}, 'data': {}})
        self.assertNotIn('private text', other['error']['message'])

    def direct_check(self, f, task, fence):
        # The guard every write runs, read on the v8 store the API-2 routes use.
        f.core._supported_durable_schema = 8; f.core._supported_continuity_schema = 3; f.core._writer_protocol = 2
        with self.assertRaises(f.module.PMError) as caught:
            with f.core.connection() as conn:
                f.core.request = {'task_fence': fence}
                f.core._lease_check(conn, task)
        self.assertEqual(caught.exception.code, 'FENCE_EXPIRED')
        return caught

    def module_of(self, name):
        import importlib.util
        from test_v620_m1 import SCRIPTS
        spec = importlib.util.spec_from_file_location('pm663_' + name[:-3], SCRIPTS / name)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        return module


if __name__ == '__main__':
    import unittest; unittest.main()
