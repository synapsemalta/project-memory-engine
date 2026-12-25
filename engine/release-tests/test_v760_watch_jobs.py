# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the watcher's first flags on one Mac. Disposable stores only.

The 7.5.0 watcher showed red "background jobs stuck" in four projects. On copies of the stores every waiting job was a
continuity delivery, and the background chores reported them all as waiting_for_capture: their chats had a message
left uncaptured (read-only questions are left so by design), so the chores never ran them, for weeks.
- The facts file now names the jobs by kind, with expired claims and the failures of the last 7 days only.
- A delivery that has waited a week, for a chat that has done nothing for a week, is retired as obsolete (never one
  that carries a checkpoint, as before).
"""
import contextlib
import hashlib
import json
import sqlite3
import time
import unittest
import uuid

import test_v650_lifecycle as lifecycle_cases
from test_v620_m1 import M1Fixture, SCRIPTS

WEEK_MS = 7 * 86400000


def load(name, filename):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


facts = load('pm760_test_facts', 'memory_v75_watch_facts.py')


def authorized(path):
    """Test-only direct write to a disposable fixture store (guards satisfied)."""
    conn = sqlite3.connect(str(path))
    conn.create_function('pm_write_authorized', 0, lambda: 1)
    conn.create_function('pm_maintenance_authorized', 0, lambda: 1)
    conn.create_function('pm_writer_api_version', 0, lambda: 2)
    return contextlib.closing(conn)


class StaleDeliveryTests(M1Fixture):
    def meta(self, f):
        return {r['key']: r['value'] for r in self.query(f, 'SELECT key,value FROM meta')}

    def caller(self, f):
        meta = self.meta(f)
        return {'project_id': meta['pm_project_id'], 'store_epoch': meta['pm_store_epoch'],
                'host_session_key': 'background:project-memory', 'agent_id': 'root', 'task_run_id': None}

    def child(self, f):
        core = f.core; core.pm65_recovery_internal = True
        core._supported_durable_schema = 8; core._supported_continuity_schema = 3; core._writer_protocol = 2
        core.request = {}; core.deadline = time.monotonic() + 30
        return core

    def retire(self, f):
        from memory_v65_auto_bind import retire_settled_deliveries
        return retire_settled_deliveries(self.child(f), f.module, self.caller(f))

    def deliveries(self, f, run):
        return [r for r in self.query(f, "SELECT job_id,state,payload_json,result_json FROM pm_jobs "
                                         "WHERE kind='continuity_delivery'")
                if json.loads(r['payload_json']).get('task_run_id') == run]

    def waiting(self, f, run):
        return [r for r in self.deliveries(f, run) if r['state'] in ('queued', 'retry_wait')]

    def age(self, f, days, *, chat=True):
        """Everything waiting gets older; with chat=False the chat itself stays fresh (it is still in use)."""
        shift = days * 86400000
        with authorized(f.db) as conn:
            conn.execute("UPDATE pm_jobs SET created_at_ms=created_at_ms-?,updated_at_ms=updated_at_ms-? "
                         "WHERE kind='continuity_delivery'", (shift, shift))
            if chat:
                conn.execute('UPDATE pm_task_runs SET updated_at_ms=updated_at_ms-?, created_at_ms=created_at_ms-?',
                             (shift, shift))
                conn.execute('UPDATE pm_commits SET committed_at_ms=committed_at_ms-?', (shift,))
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pm_input_events'").fetchone():
                    conn.execute('UPDATE pm_input_events SET observed_at_ms=observed_at_ms-?', (shift,))
            conn.commit()

    def carrying_copy(self, f, job_id):
        with authorized(f.db) as conn:
            conn.row_factory = sqlite3.Row
            row = dict(conn.execute('SELECT * FROM pm_jobs WHERE job_id=?', (job_id,)).fetchone())
            payload = json.loads(row['payload_json'])
            payload['continuity_update'] = {'checkpoint': {'summary': 'kept as history'}}
            row.update(job_id=str(uuid.uuid4()), dedupe_key=str(uuid.uuid4()),
                       payload_json=json.dumps(payload, sort_keys=True, separators=(',', ':')))
            conn.execute('INSERT INTO pm_jobs(' + ','.join(row) + ') VALUES (' + ','.join('?' * len(row)) + ')',
                         tuple(row.values()))
            conn.commit()
        return row['job_id']

    def test_a_delivery_that_waited_a_week_for_an_idle_chat_is_retired(self):
        f = self.fixture(); run = f.identity['task_run_id']
        waiting = self.waiting(f, run); self.assertTrue(waiting)
        carrying = self.carrying_copy(f, waiting[0]['job_id'])
        self.assertIsNone(self.retire(f), 'nothing is settled while the chat is in use')
        self.age(f, 6)
        self.assertIsNone(self.retire(f), 'six days is not a week')
        self.age(f, 2)
        done = self.retire(f)
        self.assertEqual(sorted(done['waited_a_week_job_ids']), sorted(r['job_id'] for r in waiting))
        self.assertEqual(done['reason'], 'certainly_obsolete')
        states = {r['job_id']: r['state'] for r in self.deliveries(f, run)}
        self.assertEqual(states.pop(carrying), 'queued', 'a delivery that carries a checkpoint is never retired')
        self.assertEqual(set(states.values()), {'obsolete'})
        reasons = {json.loads(r['result_json'])['reason'] for r in self.deliveries(f, run) if r['state'] == 'obsolete'}
        self.assertEqual(reasons, {'waited_a_week'})
        self.assertEqual(self.query(f, 'SELECT status FROM pm_task_runs WHERE task_run_id=?', (run,)),
                         [{'status': 'active'}], 'the chat itself stays as it is')
        self.assertIsNone(self.retire(f))

    def test_a_chat_still_in_use_keeps_its_old_deliveries(self):
        f = self.fixture(); run = f.identity['task_run_id']
        self.age(f, 30, chat=False)
        self.assertIsNone(self.retire(f))
        self.assertTrue(self.waiting(f, run))


class RunNowTests(M1Fixture):
    """7.6.0: the watcher's fix buttons start a store's chores now (the drain's rules unchanged)."""

    def test_start_now_with_or_without_the_tidy_up(self):
        import os
        from unittest import mock
        patched = mock.patch.dict(os.environ)       # the suite keeps chores off (conftest); on for this test only
        patched.start()
        self.addCleanup(patched.stop)
        os.environ.pop('PROJECT_MEMORY_BACKGROUND', None)
        background = load('pm760_background', 'memory_v65_background.py')
        f = self.fixture()
        memory = f.db.parent
        started = []
        background._spawn = lambda folder, reason: started.append((os.path.abspath(folder), reason))
        stamp = memory / 'runtime' / 'housekeeping-sweep-0123456789abcdef'
        stamp.parent.mkdir(exist_ok=True)
        stamp.write_text('')
        self.assertTrue(background.run_now(str(memory), 'watcher_run_jobs'))
        self.assertGreater(stamp.stat().st_mtime, 0, 'without the tidy-up its stamp stays')
        self.assertTrue(background.run_now(str(memory), 'watcher_retire_jobs', tidy_up=True))
        self.assertEqual(stamp.stat().st_mtime, 0, 'moved back, never removed')
        self.assertTrue(stamp.exists())
        self.assertEqual(started, [(os.path.abspath(memory), 'watcher_run_jobs'),
                                   (os.path.abspath(memory), 'watcher_retire_jobs')])
        os.environ['PROJECT_MEMORY_BACKGROUND'] = '0'
        self.assertFalse(background.run_now(str(memory), 'watcher_run_jobs'))
        os.environ.pop('PROJECT_MEMORY_BACKGROUND')
        self.assertFalse(background.run_now(str(memory.parent / 'nowhere'), 'watcher_run_jobs'))
        self.assertEqual(len(started), 2)


class FactsJobsByKindTests(M1Fixture):
    def setup(self):
        helper = lifecycle_cases.LifecycleTests()
        self.addCleanup(helper.doCleanups)
        f, b = helper.setup_lifecycle()
        f.helper = helper
        return f, b

    def facts(self, f):
        return json.loads((f.db.parent / 'runtime' / 'watch-facts.json').read_text())

    def test_jobs_are_named_by_kind_with_expired_claims_and_a_weeks_failures(self):
        f, b = self.setup()
        b.sample(f, 100000)
        now = int(time.time() * 1000)
        with authorized(f.db) as conn:
            conn.row_factory = sqlite3.Row
            template = dict(conn.execute("SELECT * FROM pm_jobs LIMIT 1").fetchone() or {})
            self.assertTrue(template, 'the fixture has a job to copy')

            def add(kind, state, created, **extra):
                row = dict(template, job_id=str(uuid.uuid4()), dedupe_key=str(uuid.uuid4()), kind=kind, state=state,
                           created_at_ms=created, updated_at_ms=extra.pop('updated', created), claim_owner=None,
                           claim_token=None, claim_expires_at_ms=None, attempts=extra.pop('attempts', 0))
                row.update(extra)
                conn.execute('INSERT INTO pm_jobs(' + ','.join(row) + ') VALUES (' + ','.join('?' * len(row)) + ')',
                             tuple(row.values()))

            add('embedding', 'blocked', now - 3 * WEEK_MS)
            add('continuity_delivery', 'running', now - WEEK_MS, claim_owner='gone', claim_token='t',
                claim_expires_at_ms=now - 86400000)
            add('embedding', 'failed', now - 3 * WEEK_MS, updated=now - 3 * WEEK_MS)
            add('projection_refresh', 'failed', now - 3600000, updated=now - 3600000)
            conn.commit()
        f.helper.ok(f, 'SessionStart', source='startup')
        data = self.facts(f)
        kinds = data['jobs_by_kind']
        self.assertEqual(kinds['embedding']['blocked']['count'], 1)
        running = kinds['continuity_delivery']['running']
        self.assertEqual((running['count'], running['claim_expired']), (1, 1))
        self.assertEqual(data['jobs_failed_7d'], {'projection_refresh': 1}, 'an old failure no longer counts')
        since = data['deliveries_since_ms']                     # 8.3.0: when the waiting updates for chats were made, newest first
        self.assertEqual((since[-1], since), (now - WEEK_MS, sorted(since, reverse=True)))
        self.assertIn('jobs', data, '7.5 watchers still read the old shape')
        self.assertLessEqual((f.db.parent / 'runtime' / 'watch-facts.json').stat().st_size, facts.MAX_FACTS_BYTES)


if __name__ == '__main__':
    unittest.main()
