# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""INDEX jobs the published INDEX already includes are marked done (6.6.4).

Live QA store after live tests 12b/13: 53 jobs waiting, 20 of them INDEX jobs
(projection_refresh) of chats that captured a request and never saved again, so no
chat could ever run them (each chat only runs its own). An INDEX job has one
effect, INDEX.md including its source revision; once the published INDEX covers
that revision, the effect exists. From 6.6.4 housekeeping marks such jobs done after
10 minutes, rendering and running nothing, and leaves claimed jobs, uncovered jobs,
continuity deliveries and embeddings alone. Disposable stores only.
"""
import contextlib
import json
import os
import sqlite3
import time
import unittest
from unittest import mock

import test_v620_m2_completion as completion_cases
from test_v620_m1 import SCRIPTS

AGE_MS = 11 * 60 * 1000


def authorized(path):
    """Test-only direct write to a disposable fixture store (guards satisfied)."""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.create_function('pm_write_authorized', 0, lambda: 1)
    conn.create_function('pm_maintenance_authorized', 0, lambda: 1)
    conn.create_function('pm_writer_api_version', 0, lambda: 2)
    return contextlib.closing(conn)


class CoveredIndexJobs(completion_cases.CompletionTests):
    for _name in [n for n in vars(completion_cases.CompletionTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def automatic(self, f):
        return f.module.load_module('pm664_auto_binding', 'memory_v65_auto_bind.py')

    def child(self, f):
        # The same separate core housekeeping uses, with the API-2 storage contract.
        c = f.core
        child = type(c)(c.L, c.db, c.explicit_direct, clock=c.clock, allowed_roots=c.allowed_roots,
                        approval_attestor=c.approval_attestor, fault_hook=c.fault_hook, provider=c.provider)
        child._supported_durable_schema = 8; child._supported_continuity_schema = 3; child._writer_protocol = 2
        child.request = {}; child.deadline = time.monotonic() + 30
        return child

    def caller(self, f, chat='codex:another-chat'):
        meta = self.meta(f)
        return {'project_id': meta['pm_project_id'], 'store_epoch': meta['pm_store_epoch'],
                'host_session_key': chat, 'agent_id': 'root'}

    def meta(self, f):
        with self.child(f).connection(maintenance=True) as conn:
            return f.module.metadata(conn)

    def retire(self, f, **extra):
        return self.automatic(f).retire_covered_projections(self.child(f), f.module, self.caller(f), **extra)

    def index_jobs(self, f, state='queued'):
        return self.query(f, "SELECT * FROM pm_jobs WHERE kind='projection_refresh' AND state=? ORDER BY created_at_ms", (state,))

    def projected(self, f):
        return self.query(f, 'SELECT projected_revision FROM index_projection_state')[0]['projected_revision']

    def age(self, f, job_ids, ms=AGE_MS):
        with authorized(f.db) as conn:
            for job_id in job_ids:
                conn.execute('UPDATE pm_jobs SET created_at_ms=created_at_ms-? WHERE job_id=?', (ms, job_id))
            conn.commit()

    def covered_fixture(self):
        # The capture's INDEX job stays queued (no housekeeping in the suite); the save's
        # own jobs are drained, so the published INDEX includes the capture's revision.
        f, saved = self.completion_fixture()
        waiting = self.index_jobs(f)
        self.assertTrue(waiting, 'the capture left its INDEX job queued')
        for job in waiting:
            self.assertLessEqual(json.loads(job['payload_json'])['revision'], self.projected(f))
        return f, saved, waiting

    def test_an_old_covered_index_job_is_marked_done_under_the_callers_receipt(self):
        f, saved, waiting = self.covered_fixture()
        others = self.query(f, "SELECT job_id,state,updated_at_ms FROM pm_jobs WHERE kind!='projection_refresh' AND state IN ('queued','retry_wait')")
        self.assertIsNone(self.retire(f), 'a job younger than 10 minutes is left for its own chat')
        self.assertEqual([j['job_id'] for j in self.index_jobs(f)], [j['job_id'] for j in waiting])
        self.age(f, [j['job_id'] for j in waiting])
        done = self.retire(f)
        self.assertEqual(done['job_ids'], [j['job_id'] for j in waiting])
        self.assertEqual(done['reason'], 'covered_by_published_index')
        receipts = self.query(f, "SELECT * FROM pm_commits WHERE operation_type='maintenance'")
        self.assertEqual(len(receipts), 1)
        receipt = receipts[0]
        self.assertIsNone(receipt['task_run_id'])
        self.assertEqual(json.loads(receipt['result_json'])['data']['job_ids'], done['job_ids'])
        self.assertTrue(json.loads(receipt['validation_manifest_json'])['automatic_housekeeping'])
        for before in waiting:
            after = self.query(f, 'SELECT * FROM pm_jobs WHERE job_id=?', (before['job_id'],))[0]
            self.assertEqual(after['state'], 'succeeded')
            result = json.loads(after['result_json'])
            self.assertTrue(result['covered_by_published_index'] and result['reused_current_projection'])
            self.assertEqual(result['retired_by_receipt'], receipt['receipt_id'])
            self.assertGreaterEqual(result['published_revision'], json.loads(before['payload_json'])['revision'])
            for key in ('attempts', 'claim_generation', 'available_at_ms', 'receipt_id', 'payload_json', 'input_sha256'):
                self.assertEqual(after[key], before[key], key)
        # Continuity deliveries and other kinds are never touched.
        self.assertEqual(others, self.query(f, "SELECT job_id,state,updated_at_ms FROM pm_jobs WHERE kind!='projection_refresh' AND state IN ('queued','retry_wait')"))
        self.assertIsNone(self.retire(f), 'nothing left to mark')
        # The request still completes and verifies afterwards.
        out = f.core.execute('request_complete', self.complete_request(f))
        self.assertTrue(out['ok'], out.get('error'))
        self.drain(f, out['receipt_id'])
        read = f.core.execute('resume_task', self.resume_request(f))
        self.assertTrue(read['ok'], read.get('error'))
        self.assertEqual(read['data']['completion_state'], 'completed', read)

    def test_an_index_job_the_published_index_does_not_include_is_kept(self):
        # The save's own INDEX job never ran: INDEX does not include its revision.
        f = self.ready('local-direct'); _, saved = self.saved(f)
        newest = self.index_jobs(f)[-1]
        self.assertGreater(json.loads(newest['payload_json'])['revision'], self.projected(f))
        self.age(f, [j['job_id'] for j in self.index_jobs(f)])
        self.retire(f)
        after = self.query(f, 'SELECT state,result_json FROM pm_jobs WHERE job_id=?', (newest['job_id'],))[0]
        self.assertEqual(after['state'], 'queued')
        self.assertEqual(after['result_json'], newest['result_json'])

    def test_a_claimed_index_job_is_kept(self):
        f, saved, waiting = self.covered_fixture()
        self.age(f, [j['job_id'] for j in waiting])
        with authorized(f.db) as conn:
            conn.execute("UPDATE pm_jobs SET claim_owner='worker-x',claim_token='t',claim_expires_at_ms=? WHERE job_id=?",
                         (f.core.now() + 600000, waiting[0]['job_id']))
            conn.commit()
        done = self.retire(f)
        self.assertNotIn(waiting[0]['job_id'], (done or {}).get('job_ids', []))
        self.assertEqual(self.query(f, 'SELECT state FROM pm_jobs WHERE job_id=?', (waiting[0]['job_id'],))[0]['state'], 'queued')

    def test_a_changed_index_file_is_not_proof(self):
        f, saved, waiting = self.covered_fixture()
        self.age(f, [j['job_id'] for j in waiting])
        index = f.memory / 'INDEX.md'
        index.write_text(index.read_text(encoding='utf-8') + '\nedited by hand\n', encoding='utf-8')
        self.assertIsNone(self.retire(f))
        self.assertEqual(len(self.index_jobs(f)), len(waiting))

    def test_housekeeping_after_a_save_marks_covered_jobs(self):
        f, saved, waiting = self.covered_fixture()
        self.age(f, [j['job_id'] for j in waiting])
        foundation = f.module.load_module('pm62_foundation_664', 'memory_v62.py').Foundation(f.core, vars(f.module))
        request = dict(self.caller(f, 'codex:chat-b'), task_run_id='RUN-not-this-task', context_generation=0)
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_HOUSEKEEPING': '1', 'PROJECT_MEMORY_HOOK_PROCESS': ''}):
            foundation._housekeeping('commit_memory', request, {'ok': True, 'commit_state': 'committed', 'durable_committed': True})
        self.assertEqual(self.index_jobs(f), [])
        self.assertEqual({j['state'] for j in self.query(f, 'SELECT state FROM pm_jobs WHERE job_id IN (%s)' %
                                                          ','.join('?' * len(waiting)), [j['job_id'] for j in waiting])}, {'succeeded'})

    def test_switched_off_housekeeping_marks_nothing(self):
        f, saved, waiting = self.covered_fixture()
        self.age(f, [j['job_id'] for j in waiting])
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  housekeeping_max_jobs: 0\n')
        foundation = f.module.load_module('pm62_foundation_664b', 'memory_v62.py').Foundation(f.core, vars(f.module))
        request = dict(self.caller(f, 'codex:chat-b'), task_run_id='RUN-not-this-task', context_generation=0)
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_HOUSEKEEPING': '1', 'PROJECT_MEMORY_HOOK_PROCESS': ''}):
            foundation._housekeeping('commit_memory', request, {'ok': True, 'commit_state': 'committed', 'durable_committed': True})
        self.assertEqual(len(self.index_jobs(f)), len(waiting))

    def test_health_backlog_names_this_chats_own_jobs(self):
        f, saved, waiting = self.covered_fixture()
        health = f.module.load_module('pm664_health_control', 'memory_v65_health_control.py')
        with self.child(f).connection(maintenance=True) as conn:
            mine = health.job_backlog(conn, f.core.now(), f.identity['task_run_id'])
            other = health.job_backlog(conn, f.core.now(), 'RUN-some-other-chat')
            total = health.job_backlog(conn, f.core.now())
        self.assertEqual(mine['waiting'], total['waiting'])
        self.assertEqual(mine['this_chat_waiting'] + mine['other_chats_waiting'], mine['waiting'])
        self.assertGreater(mine['this_chat_waiting'], 0)
        self.assertEqual(other['this_chat_waiting'], 0)
        self.assertNotIn('this_chat_waiting', total)
        self.assertIn('never block saving or completion', total['runs'])


class RecoveryCardWording(unittest.TestCase):
    def test_no_saved_next_action_is_said_plainly(self):
        import sys
        sys.path.insert(0, str(SCRIPTS))
        import test_v652_recovery_guidance as guidance
        card = guidance.card
        checkpoint = dict(guidance.CHECKPOINT, working_details={})
        text, complete = card.render(guidance.REQUEST, checkpoint, 2000, active_request_ref=guidance.REF)
        self.assertFalse(complete)
        self.assertIn('No saved next action (request complete or changed)', text)
        self.assertNotIn('CARD INCOMPLETE', text)


if __name__ == '__main__':
    unittest.main()
