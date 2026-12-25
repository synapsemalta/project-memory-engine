# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: one call to save a checkpoint.

- The short form: checkpoint_task takes the note alone; the engine fills in the project, task run, generation,
  request reference, scope and empty lists from this chat's bound task. The stored checkpoint is the long form's.
- waiting_input {"mode": "no_request_change", "reason"} files the messages that wait as changing nothing in the same
  call. Without it, input that waits still refuses the save.
- A checkpoint, and filing a message as changing nothing, no longer need a claim once a task was ever leased: they
  are accepted when this run holds the live lease or nobody holds a live one, and refused while another run's is live.
- A lease lasts 30 minutes unless the call names another time.
Disposable stores and labelled synthetic host input only.
"""
import copy
import json
import os
import sys
import unittest
import uuid

from test_v620_m1 import SCRIPTS
from test_v620_m2_full_recovery import FullRecoveryTests
import test_v620_m2_capture as capture_cases

sys.path.insert(0, str(SCRIPTS))
import memory_v65_lease as lease_module  # noqa: E402

NOTE = {'payload_version': 3, 'objective': 'Sort the harbour ledger', 'current_subtask': 'Compare the totals',
        'exact_next_action': 'Open the March sheet', 'last_completed': 'January and February agree'}


class OneCallSaveTests(FullRecoveryTests):
    for _name in [n for n in dir(FullRecoveryTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def short(self, f, **extra):
        q = self.resume_request(f, operation_id=str(uuid.uuid4()), payload=dict(NOTE), **extra)
        q.pop('active_request_ref', None)
        return q

    def stored(self, f, checkpoint_id):
        row = self.query(f, 'SELECT payload_json FROM checkpoints WHERE checkpoint_id=?', (checkpoint_id,), plane='continuity')[0]
        return json.loads(row['payload_json'])

    def leased(self, f):
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  v65_consolidation_enabled: true\n')

    def lease_row(self, f):
        rows = self.query(f, "SELECT * FROM pm_leases WHERE task_id='TASK-A'")
        return rows[0] if rows else {'fence': 0, 'owner_task_run_id': None, 'expires_at_ms': None}

    def lease(self, f, action, **changes):
        row = self.lease_row(f)
        request = {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()), **f.identity2,
                   'task_run_id': f.identity['task_run_id'], 'context_generation': f.identity['context_generation'],
                   'task_id': 'TASK-A', 'action': action, 'expected_fence': row['fence'],
                   'expected_owner_task_run_id': row['owner_task_run_id'], **changes}
        out = f.core.execute('task_lease', request)
        self.assertTrue(out['ok'], out)
        return out

    # the short form
    def test_the_short_form_stores_what_the_long_form_stores(self):
        f = self.fresh_captured('local-direct')
        long_request = self.checkpoint_request(f)
        long_request['payload'].update({k: v for k, v in NOTE.items() if k != 'payload_version'})
        long = f.core.execute('checkpoint_task', long_request)
        self.assertTrue(long['ok'], long)
        short = f.core.execute('checkpoint_task', self.short(f))
        self.assertTrue(short['ok'], short)
        self.assertEqual(short['data']['active_request_ref'], long['data']['active_request_ref'])
        self.assertEqual(self.stored(f, short['data']['checkpoint_id']), self.stored(f, long['data']['checkpoint_id']))
        self.assertEqual(short['data']['payload_sha256'], long['data']['payload_sha256'])
        self.assertLessEqual(len(json.dumps(short, separators=(',', ':'))), 1500)

    def test_a_retry_of_the_same_short_call_replays_and_saves_once(self):
        f = self.fresh_captured('local-direct')
        q = self.short(f)
        first = f.core.execute('checkpoint_task', copy.deepcopy(q))
        again = f.core.execute('checkpoint_task', dict(copy.deepcopy(q), request_id=str(uuid.uuid4())))
        self.assertTrue(first['ok'] and again['ok'], (first, again))
        self.assertTrue(again['replayed'])
        self.assertEqual(again['data']['checkpoint_id'], first['data']['checkpoint_id'])
        self.assertEqual(len(self.query(f, 'SELECT checkpoint_id FROM checkpoints', plane='continuity')), 1)

    def test_a_short_form_may_carry_part_of_the_long_one(self):
        f = self.fresh_captured('local-direct')
        q = self.short(f)
        q['payload'].update(working_files=['ledger/march.csv'], evidence=['January total 412'])
        out = f.core.execute('checkpoint_task', q)
        self.assertTrue(out['ok'], out)
        stored = self.stored(f, out['data']['checkpoint_id'])
        # A working file's path is kept as this system writes paths, as the long form keeps it.
        self.assertEqual(([item['path'] for item in stored['working_files']], stored['evidence'], stored['open_questions']),
                         ([os.path.join('ledger', 'march.csv')], ['January total 412'], []))

    def test_a_wrong_field_in_the_short_form_is_still_refused(self):
        f = self.fresh_captured('local-direct')
        before = self.sqlstate(f)
        q = self.short(f)
        q['payload']['scope'] = {'project_id': f.identity['project_id'], 'level': 'project'}
        out = f.core.execute('checkpoint_task', q)
        self.assertFalse(out['ok']); self.assertEqual(out['error']['code'], 'SCOPE_MISMATCH')
        q = self.short(f)
        q['payload'].pop('objective')
        out = f.core.execute('checkpoint_task', q)
        self.assertFalse(out['ok'], out)
        stale = self.checkpoint_request(f)
        stale['active_request_ref']['input_revision'] += 5      # a long form with a stale reference
        out = f.core.execute('checkpoint_task', stale)
        self.assertFalse(out['ok']); self.assertEqual(out['error']['code'], 'STALE_REQUEST')
        self.assertEqual(before, self.sqlstate(f))

    # a message that waits
    def test_input_that_waits_still_refuses_a_plain_save(self):
        f = self.fresh_captured('local-direct')
        capture_cases.CaptureTests().observe(f)
        out = f.core.execute('checkpoint_task', self.short(f))
        self.assertFalse(out['ok']); self.assertEqual(out['error']['code'], 'REQUEST_CAPTURE_PENDING')
        self.assertEqual(self.query(f, 'SELECT checkpoint_id FROM checkpoints', plane='continuity'), [])

    def test_waiting_input_is_filed_and_the_checkpoint_saved_in_one_call(self):
        f = self.fresh_captured('local-direct')
        before = self.current(f)['ref']
        helper = capture_cases.CaptureTests()
        helper.observe(f); helper.observe(f)
        q = self.short(f, waiting_input={'mode': 'no_request_change', 'reason': 'A thank-you and a status question.'})
        out = f.core.execute('checkpoint_task', copy.deepcopy(q))
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['waiting_input_filed'], 2)
        ref = out['data']['active_request_ref']
        self.assertEqual((ref['id'], ref['intent_revision']), (before['id'], before['intent_revision']), 'the request is unchanged')
        self.assertGreater(ref['input_revision'], before['input_revision'])
        status = helper.status(f)
        self.assertEqual(status['data']['pending_event_ids'], [])
        states = {row['state'] for row in self.query(f, 'SELECT state FROM pm_input_events')}
        self.assertNotIn('pending', states)
        again = f.core.execute('checkpoint_task', dict(copy.deepcopy(q), request_id=str(uuid.uuid4())))
        self.assertTrue(again['ok'] and again['replayed'], again)
        self.assertEqual(len(self.query(f, 'SELECT checkpoint_id FROM checkpoints', plane='continuity')), 1)

    def test_waiting_input_with_nothing_waiting_just_saves(self):
        f = self.fresh_captured('local-direct')
        out = f.core.execute('checkpoint_task', self.short(f, waiting_input={'mode': 'no_request_change', 'reason': 'Nothing new.'}))
        self.assertTrue(out['ok'], out)
        self.assertNotIn('waiting_input_filed', out['data'])

    def test_waiting_input_takes_only_no_request_change(self):
        f = self.fresh_captured('local-direct')
        capture_cases.CaptureTests().observe(f)
        for waiting in ({'mode': 'revise', 'reason': 'x'}, {'mode': 'no_request_change'}, 'no_request_change',
                        {'mode': 'no_request_change', 'reason': 'x', 'structured_request': {}}):
            with self.subTest(waiting=waiting):
                out = f.core.execute('checkpoint_task', self.short(f, waiting_input=waiting))
                self.assertFalse(out['ok']); self.assertEqual(out['error']['code'], 'VALIDATION_ERROR')
        self.assertEqual(self.query(f, 'SELECT checkpoint_id FROM checkpoints', plane='continuity'), [])

    # the lease
    def test_a_lease_lasts_thirty_minutes_by_default(self):
        self.assertEqual(lease_module.LEASE_SECONDS, 1800)
        f = self.fresh_captured('local-direct'); self.leased(f)
        out = self.lease(f, 'claim')
        self.assertEqual(out['data']['expires_at_ms'] - out['data']['observed_at_ms'], 1800000)
        named = self.lease(f, 'renew', lease_seconds=60)
        self.assertEqual(named['data']['expires_at_ms'] - named['data']['observed_at_ms'], 60000)

    def test_the_owner_saves_without_a_fence_and_a_wrong_fence_is_refused(self):
        f = self.fresh_captured('local-direct'); self.leased(f)
        fence = self.lease(f, 'claim')['data']['fence']
        self.assertTrue(f.core.execute('checkpoint_task', self.short(f))['ok'])
        self.assertTrue(f.core.execute('checkpoint_task', self.short(f, task_fence=fence))['ok'])
        wrong = f.core.execute('checkpoint_task', self.short(f, task_fence=fence + 1))
        self.assertFalse(wrong['ok']); self.assertEqual(wrong['error']['code'], 'FENCE_EXPIRED')

    def test_after_the_lease_ended_a_checkpoint_needs_no_new_claim(self):
        f = self.fresh_captured('local-direct'); self.leased(f)
        fence = self.lease(f, 'claim')['data']['fence']
        future = self.lease_row(f)['expires_at_ms'] + 1
        f.core.clock = lambda: future
        self.assertTrue(f.core.execute('checkpoint_task', self.short(f))['ok'], 'expired')
        self.assertTrue(f.core.execute('checkpoint_task', self.short(f, task_fence=fence))['ok'], 'expired, old fence sent')
        f.core.clock = lambda: future + 1000
        self.lease(f, 'claim'); self.lease(f, 'release')
        self.assertTrue(f.core.execute('checkpoint_task', self.short(f))['ok'], 'released')
        self.assertEqual(self.lease_row(f)['owner_task_run_id'], None, 'the checkpoint claimed nothing')

    def test_another_runs_live_lease_still_keeps_a_checkpoint_out(self):
        f = self.fresh_captured('local-direct'); self.leased(f)
        self.lease(f, 'claim')
        other = str(uuid.uuid4())
        import sqlite3
        with sqlite3.connect(str(f.db)) as raw:           # the test's own made-up store: another run owns the lease
            for name, value in (('pm_writer_api_version', 2), ('pm_write_authorized', 1), ('pm_maintenance_authorized', 1)):
                raw.create_function(name, 0, lambda value=value: value)
            raw.execute("UPDATE pm_leases SET owner_task_run_id=? WHERE task_id='TASK-A'", (other,))
        out = f.core.execute('checkpoint_task', self.short(f))
        self.assertFalse(out['ok']); self.assertEqual(out['error']['code'], 'FENCE_EXPIRED')
        self.assertEqual(out['error']['details']['cause'], 'task_lease_other_owner')
        capture_cases.CaptureTests().observe(f)
        filed = f.core.execute('checkpoint_task', self.short(f, waiting_input={'mode': 'no_request_change', 'reason': 'Thanks.'}))
        self.assertFalse(filed['ok'])
        self.assertIn('pending', {row['state'] for row in self.query(f, 'SELECT state FROM pm_input_events')})


if __name__ == '__main__':
    unittest.main()
