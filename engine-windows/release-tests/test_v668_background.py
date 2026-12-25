# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F61, F49, G1-G3): background chores run by themselves; the store-wide tidy-up after
saves is throttled. Disposable fixture stores only; no real store, no network.

Quiet projects piled up hundreds of waiting jobs because only the owning chat's next save ran
them. A hook or tool call now starts (at most once per interval per store) a short detached
low-priority drain that runs due jobs of idle chats through the existing guarded worker.
"""
import asyncio
import contextlib
import contextvars
import importlib.util
import json
import os
import types
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

from test_v620_m1 import M1Fixture, SCRIPTS
import test_v620_m2_capture as capture_cases
import test_v650_auto_binding as auto_cases
import test_v667_fixes as fixes_cases
from test_v667_fixes import authorized

sys.path.insert(0, str(SCRIPTS))
import memory_db  # noqa: E402 - the module an in-process drain loads by name
import memory_v65_background as background  # noqa: E402
from memory_v65_config import SPECS  # noqa: E402

SERVER = Path(__file__).resolve().parents[1] / 'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'
CANARY = 'CANARY-violet-lighthouse-7f3a9c'
BACKGROUND_OWNER = {'host_session_key': 'background:project-memory', 'agent_id': 'root'}
MINUTE = 60000


def inherited_tests_off(cls):
    """Inherit a fixture class's helpers without running its tests again (own tests stay)."""
    for name in [n for n in dir(cls) if n.startswith('test') and n not in vars(cls)]:
        setattr(cls, name, None)
    return cls


class NtOs:
    """os as a module sees it on Windows (name only); everything else is the real os."""
    name = 'nt'

    def __getattr__(self, attribute):
        return getattr(os, attribute)


class PosixOs(NtOs):
    name = 'posix'


@contextlib.contextmanager
def store_busy(db):
    """Hold the engine's own exclusive storage guard of a fixture store, as another writer would."""
    holder = open(str(db) + '.io.lock', 'a+b')
    try:
        if os.name == 'nt':
            import msvcrt
            holder.seek(0); msvcrt.locking(holder.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        holder.close()       # closing releases the lock


@contextlib.contextmanager
def chores_on():
    with mock.patch.dict(os.environ):
        os.environ.pop('PROJECT_MEMORY_BACKGROUND', None)
        yield


def age_store(f, ms):
    """Move every activity time of a fixture store `ms` into the past (test-only direct write)."""
    with authorized(f.db) as conn:
        conn.execute('UPDATE pm_task_runs SET updated_at_ms=updated_at_ms-?, created_at_ms=created_at_ms-?', (ms, ms))
        conn.execute('UPDATE pm_commits SET committed_at_ms=committed_at_ms-?', (ms,))
        conn.execute('UPDATE pm_jobs SET created_at_ms=created_at_ms-?, updated_at_ms=updated_at_ms-?, '
                     'available_at_ms=available_at_ms-?', (ms, ms, ms))
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='pm_input_events'").fetchone():
            conn.execute('UPDATE pm_input_events SET observed_at_ms=observed_at_ms-?', (ms,))
        conn.commit()
    with authorized(f.memory / 'runtime/continuity.sqlite') as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='pm65_watch'").fetchone():
            conn.execute('UPDATE pm65_watch SET updated_ms=updated_ms-?', (ms,))
        conn.commit()


class KickTests(unittest.TestCase):
    """kick(): one stat when not due; when due exactly one detached drain, never a pipe of ours."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pm668-kick-'); self.addCleanup(self.temp.cleanup)
        self.memory = Path(self.temp.name) / 'project_memory'; self.memory.mkdir()
        (self.memory / 'memory.sqlite').write_bytes(b'')
        (self.memory / 'config.yaml').write_text('embeddings:\n  mode: off\n')
        self.stamp = self.memory / 'runtime/background/next-due'
        env = mock.patch.dict(os.environ, {'PROJECT_MEMORY_HOOK_PROCESS': '1', 'PROJECT_MEMORY_BACKGROUND_REASON': 'stale'})
        env.start(); self.addCleanup(env.stop)
        os.environ.pop('PROJECT_MEMORY_BACKGROUND', None)

    def kick(self, popen=None, reason='hook:Stop'):
        popen = popen or mock.Mock()
        with mock.patch.object(background.subprocess, 'Popen', popen):
            return background.kick(self.memory, reason), popen

    def test_not_due_starts_nothing(self):
        self.stamp.parent.mkdir(parents=True)
        self.stamp.touch(); when = time.time() + 100; os.utime(self.stamp, (when, when))
        started, popen = self.kick()
        self.assertFalse(started); popen.assert_not_called()

    def test_due_starts_exactly_one_detached_drain(self):
        with mock.patch.object(background, 'os', PosixOs()):
            started, popen = self.kick()
        self.assertTrue(started); popen.assert_called_once()
        args, kwargs = popen.call_args
        self.assertEqual(args[0], [sys.executable, '-I', '-B', os.path.abspath(background.__file__), '--drain', str(self.memory)])
        for stream in ('stdin', 'stdout', 'stderr'):
            self.assertIs(kwargs[stream], subprocess.DEVNULL, stream)
        self.assertIs(kwargs['close_fds'], True)
        self.assertIs(kwargs['start_new_session'], True)
        self.assertNotIn('creationflags', kwargs)
        self.assertNotIn('PROJECT_MEMORY_HOOK_PROCESS', kwargs['env'])
        self.assertEqual(kwargs['env']['MEMORY_DIRECT_IO'], '1')
        self.assertEqual(kwargs['env']['PROJECT_MEMORY_BACKGROUND_REASON'], 'hook:Stop')
        # The stamp moved forward before the start: the next kick is not due.
        self.assertGreater(self.stamp.stat().st_mtime, time.time() + 100)
        again, _ = self.kick(popen)
        self.assertFalse(again); popen.assert_called_once()

    def test_windows_tries_to_leave_the_host_job_first(self):
        refused = mock.Mock(side_effect=[OSError('breakaway not allowed'), mock.Mock()])
        with mock.patch.object(background, 'os', NtOs()):
            started, popen = self.kick(refused)
        self.assertTrue(started); self.assertEqual(popen.call_count, 2)
        first, second = popen.call_args_list
        group, no_window, breakaway = 0x200, 0x8000000, 0x1000000
        self.assertEqual(first.kwargs['creationflags'], group | no_window | breakaway)
        self.assertEqual(second.kwargs['creationflags'], group | no_window)
        for call in (first, second):
            self.assertNotIn('start_new_session', call.kwargs)
            self.assertIs(call.kwargs['stdout'], subprocess.DEVNULL); self.assertIs(call.kwargs['close_fds'], True)

    def test_switched_off_by_environment_or_setting(self):
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_BACKGROUND': '0'}):
            started, popen = self.kick()
        self.assertFalse(started); popen.assert_not_called(); self.assertFalse(self.stamp.exists())
        with (self.memory / 'config.yaml').open('a') as stream:
            stream.write('continuity:\n  background_chores_enabled: false\n')
        started, popen = self.kick()
        self.assertFalse(started); popen.assert_not_called()
        self.assertGreater(self.stamp.stat().st_mtime, time.time() + 500, 'not read again for ten minutes')

    def test_no_store_and_an_unwritable_stamp_start_nothing(self):
        (self.memory / 'memory.sqlite').unlink()
        started, popen = self.kick()
        self.assertFalse(started); popen.assert_not_called()
        self.assertFalse((self.memory / 'runtime').exists(), 'nothing is created where there is no store')
        (self.memory / 'memory.sqlite').write_bytes(b'')
        (self.memory / 'runtime').mkdir(); (self.memory / 'runtime/background').write_text('not a folder')
        started, popen = self.kick()
        self.assertFalse(started); popen.assert_not_called()

    def test_a_failed_start_never_raises(self):
        started, _ = self.kick(mock.Mock(side_effect=OSError('no executable')))
        self.assertFalse(started)

    def test_settings_are_public_and_bounded(self):
        self.assertEqual(SPECS['housekeeping_sweep_minutes'], (10, 'int', 0, 1440))
        self.assertEqual(SPECS['background_chores_enabled'], (True, 'bool', None, None))
        self.assertEqual(SPECS['background_interval_seconds'], (120, 'int', 30, 3600))


@inherited_tests_off
class DrainTests(fixes_cases.LeftTaskRunTests):
    """The drain itself on real disposable stores, in process."""

    def drain(self, f, seconds=4.0, provider=None):
        with chores_on():
            result = background.drain(f.memory, seconds=seconds, reason='test', provider=provider)
        path = f.memory / 'runtime/background/status.json'
        return result, (json.loads(path.read_text()) if path.is_file() else None)

    def job(self, f, job_id):
        return self.query(f, 'SELECT * FROM pm_jobs WHERE job_id=?', (job_id,))[0]

    def delivery(self, f):
        rows = self.waiting(f, f.identity['task_run_id'])
        self.assertEqual(len(rows), 1, rows)
        return self.job(f, rows[0]['job_id'])

    def index_job(self, f):
        return self.query(f, "SELECT * FROM pm_jobs WHERE kind='projection_refresh'")[0]

    def copy_job(self, f, job_id):
        with authorized(f.db) as conn:
            conn.row_factory = sqlite3.Row
            row = dict(conn.execute('SELECT * FROM pm_jobs WHERE job_id=?', (job_id,)).fetchone())
            row.update(job_id=str(uuid.uuid4()), dedupe_key=str(uuid.uuid4()))
            conn.execute('INSERT INTO pm_jobs(' + ','.join(row) + ') VALUES (' + ','.join('?' * len(row)) + ')', tuple(row.values()))
            conn.commit()
        return row['job_id']

    def test_an_idle_chats_delivery_and_the_index_run_with_counts_only(self):
        f = self.fixture(); run = f.identity['task_run_id']
        delivery = self.delivery(f)['job_id']
        # Content in the store the drain must never carry into what it writes.
        with authorized(f.db) as conn:
            payload = json.loads(conn.execute('SELECT payload_json FROM pm_jobs WHERE job_id=?', (delivery,)).fetchone()[0])
            payload['note'] = CANARY
            conn.execute('UPDATE pm_jobs SET payload_json=? WHERE job_id=?', (json.dumps(payload, sort_keys=True, separators=(',', ':')), delivery))
            conn.execute('UPDATE pm_task_runs SET objective=? WHERE task_run_id=?', (CANARY, run))
            conn.commit()
        age_store(f, 10 * MINUTE)
        leases = self.query(f, 'SELECT * FROM pm_leases')
        result, status = self.drain(f)
        self.assertEqual(result, 'done', status)
        self.assertEqual(self.job(f, delivery)['state'], 'succeeded')
        self.assertEqual(self.index_job(f)['state'], 'succeeded')
        self.assertEqual((status['deliveries']['done'], status['index']['done'], status['left']), (1, 1, 0))
        self.assertEqual(self.query(f, 'SELECT * FROM pm_leases'), leases, 'no task lease is ever taken')
        raw = (f.memory / 'runtime/background/status.json').read_text()
        self.assertNotIn(CANARY, raw)
        # 7.2: and the checkpoint index's step (counts, states and codes, like the rest).
        allowed = {'format', 'started_at_ms', 'finished_at_ms', 'duration_ms', 'next_due_at_ms', 'kicked_by', 'result',
                   'reason', 'error_code', 'tidy_up', 'index', 'reclaimed', 'deliveries', 'embeddings', 'left',
                   'again_soon', 'interval_seconds', 'checkpoint_search',
                   'earlier_notes', 'passes_week',      # 8.0.1: the list of earlier notes, what passes did this week
                   'proposals'}                         # 8.3.0: how full the person's approval list is
        self.assertEqual(set(status), allowed)
        def leaves(value):
            if isinstance(value, dict):
                for item in value.values():yield from leaves(item)
            else:yield value
        for value in leaves(status):
            self.assertTrue(value is None or type(value) in (int, bool) or (isinstance(value, str) and len(value) <= 40), value)
        # Nothing is due now: the next run is in ten minutes.
        self.assertGreaterEqual(status['next_due_at_ms'] - status['finished_at_ms'], 600000 - 1000)
        from memory_v65_health_report import jobs_part
        with contextlib.closing(sqlite3.connect('file:' + str(f.db) + '?mode=ro', uri=True)) as conn:
            line = jobs_part(conn, run, directory=f.memory)['line']
        self.assertIn('Background chores: last ran just now (1 continuity update, 1 INDEX job)', line)
        self.assertNotIn(CANARY, line)

    def test_a_chat_in_use_keeps_its_delivery(self):
        f = self.fixture()
        before = self.delivery(f)
        result, status = self.drain(f)
        self.assertEqual(result, 'done', status)
        after = self.job(f, before['job_id'])
        self.assertEqual((after['state'], after['attempts'], after['claim_generation']), (before['state'], 0, 0))
        self.assertEqual(status['deliveries']['waiting_for_idle_chat'], 1)
        self.assertEqual(self.index_job(f)['state'], 'succeeded', 'INDEX jobs belong to no chat')
        self.assertLessEqual(status['next_due_at_ms'] - status['finished_at_ms'], 120000 + 1000, 'work left: again soon')

    def test_an_owner_with_pending_input_is_never_claimed(self):
        f = self.fixture(); run = f.identity['task_run_id']
        note = f.core.execute('request_notice', self.notice(f, observation={'task_run_id': run}))
        self.assertTrue(note['ok'], note)
        before = self.delivery(f)
        age_store(f, 10 * MINUTE)
        result, status = self.drain(f)
        self.assertEqual(result, 'done', status)
        after = self.job(f, before['job_id'])
        self.assertEqual((after['state'], after['attempts'], after['claim_generation']), (before['state'], 0, 0),
                         'not claimed: it would fail REQUEST_CAPTURE_PENDING and spend an attempt')
        self.assertEqual(status['deliveries']['waiting_for_capture'], 1)

    def test_one_index_render_then_covered_jobs_are_marked_done(self):
        f = self.fixture()
        first = self.index_job(f)['job_id']
        copies = [self.copy_job(f, first) for _ in range(2)]
        result, status = self.drain(f)
        self.assertEqual(result, 'done', status)
        rows = [self.job(f, job_id) for job_id in [first] + copies]
        self.assertTrue(all(row['state'] == 'succeeded' for row in rows), rows)
        self.assertEqual(sorted(row['claim_generation'] for row in rows), [0, 0, 1], 'exactly one INDEX job was run')
        covered = [row for row in rows if row['claim_generation'] == 0]
        self.assertTrue(all(json.loads(row['result_json']).get('covered_by_published_index') for row in covered))
        self.assertEqual((status['index']['done'], status['index']['retired_covered']), (1, 2))
        owner = f.module.digest(BACKGROUND_OWNER)
        receipt = self.query(f, "SELECT owner_key,result_json FROM pm_commits WHERE operation_type='maintenance'")
        self.assertEqual([r['owner_key'] for r in receipt], [owner])
        self.assertEqual(json.loads(receipt[0]['result_json'])['data']['action'], 'retire_covered_projection_jobs')

    def test_a_held_write_lock_stops_at_the_first_busy_without_spending_attempts(self):
        f = self.fixture(); age_store(f, 10 * MINUTE)
        before = self.query(f, 'SELECT job_id,state,attempts,claim_generation FROM pm_jobs ORDER BY job_id')
        holder = sqlite3.connect(str(f.db), timeout=0.1, isolation_level=None)
        holder.execute('BEGIN IMMEDIATE')
        try:
            result, status = self.drain(f, seconds=1.5)
        finally:
            holder.rollback(); holder.close()
        self.assertEqual(result, 'busy', status)
        self.assertEqual(self.query(f, 'SELECT job_id,state,attempts,claim_generation FROM pm_jobs ORDER BY job_id'), before)
        self.assertGreaterEqual(status['next_due_at_ms'] - status['finished_at_ms'], 300000 - 1000)
        self.assertLess(status['duration_ms'], 6000)

    def test_offline_copy_jobs_disabled_or_switched_off_change_nothing(self):
        cases = []
        f = self.fixture('offline-copy'); cases.append((f, 'offline_copy'))
        f = self.fixture(); config = f.memory / 'config.yaml'
        config.write_text(config.read_text().replace('jobs:\n    enabled: true', 'jobs:\n    enabled: false')); cases.append((f, 'jobs_disabled'))
        f = self.fixture()
        with (f.memory / 'config.yaml').open('a') as stream:stream.write('\ncontinuity:\n  background_chores_enabled: false\n')
        cases.append((f, 'switched_off'))
        for f, reason in cases:
            with self.subTest(reason=reason):
                age_store(f, 10 * MINUTE); before = self.sqlstate(f)
                result, status = self.drain(f)
                self.assertEqual((result, status['reason']), ('skipped', reason))
                self.assertEqual(self.sqlstate(f), before)
                self.assertFalse(list((f.memory / 'runtime').glob('housekeeping-sweep-*')), 'no tidy-up either')
        f = self.fixture(); age_store(f, 10 * MINUTE); before = self.sqlstate(f)
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_BACKGROUND': '0'}):
            self.assertEqual(background.drain(f.memory), 'switched_off')
        self.assertEqual(self.sqlstate(f), before)
        self.assertFalse((f.memory / 'runtime/background').exists())
        # A copied store is never touched (its receipts would land in the copy).
        copy_root = Path(tempfile.mkdtemp(prefix='pm668-copy-')); self.addCleanup(shutil.rmtree, copy_root, True)
        shutil.copytree(f.memory, copy_root / 'project_memory')
        copied = copy_root / 'project_memory'
        def dump(path):
            with contextlib.closing(sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True)) as conn:
                return list(conn.iterdump())
        before = (dump(copied / 'memory.sqlite'), dump(copied / 'runtime/continuity.sqlite'))
        with chores_on():
            self.assertEqual(background.drain(copied), 'skipped')
        status = json.loads((copied / 'runtime/background/status.json').read_text())
        self.assertEqual((status['reason'], status['error_code']), ('not_ready', 'SCOPE_MISMATCH'))
        self.assertEqual((dump(copied / 'memory.sqlite'), dump(copied / 'runtime/continuity.sqlite')), before)
        self.assertFalse(list((copied / 'runtime').glob('housekeeping-sweep-*')))

    def test_a_second_drain_exits_while_one_holds_the_lock(self):
        f = self.fixture(); age_store(f, 10 * MINUTE)
        folder = f.memory / 'runtime/background'; folder.mkdir(parents=True)
        held = background._lock(str(folder)); self.assertIsNotNone(held)
        try:
            before = self.sqlstate(f)
            result, status = self.drain(f)
            self.assertEqual((result, status), ('already_running', None))
            self.assertEqual(self.sqlstate(f), before)
        finally:
            background._unlock(held)
        self.assertEqual(self.drain(f)[0], 'done')

    def test_an_expired_claim_of_a_stopped_worker_is_taken_over(self):
        f = self.fixture(); age_store(f, 10 * MINUTE)
        delivery = self.delivery(f)['job_id']
        with authorized(f.db) as conn:
            conn.execute("UPDATE pm_jobs SET state='running',claim_owner='stopped-worker',claim_token=?,claim_generation=2,"
                         "attempts=1,claim_expires_at_ms=? WHERE job_id=?", ('t' * 48, int(time.time() * 1000) - 1000, delivery))
            conn.commit()
        result, status = self.drain(f)
        self.assertEqual(result, 'done', status)
        after = self.job(f, delivery)
        self.assertEqual((after['state'], after['claim_generation'], after['attempts']), ('succeeded', 3, 2))
        self.assertEqual(status['reclaimed'], 1)

    def test_a_claim_that_has_not_expired_is_left_alone(self):
        f = self.fixture(); age_store(f, 10 * MINUTE)
        delivery = self.delivery(f)['job_id']
        with authorized(f.db) as conn:
            conn.execute("UPDATE pm_jobs SET state='running',claim_owner='live-worker',claim_token=?,claim_generation=2,"
                         "attempts=1,claim_expires_at_ms=? WHERE job_id=?", ('t' * 48, int(time.time() * 1000) + 60000, delivery))
            conn.commit()
        self.drain(f)
        after = self.job(f, delivery)
        self.assertEqual((after['state'], after['claim_owner'], after['claim_generation']), ('running', 'live-worker', 2))

    def test_the_last_attempt_stays_with_the_chat(self):
        f = self.fixture(); age_store(f, 10 * MINUTE)
        delivery = self.delivery(f)['job_id']
        with authorized(f.db) as conn:
            conn.execute("UPDATE pm_jobs SET state='retry_wait',attempts=4 WHERE job_id=?", (delivery,)); conn.commit()
        result, status = self.drain(f)
        after = self.job(f, delivery)
        self.assertEqual((after['state'], after['attempts']), ('retry_wait', 4))
        self.assertEqual(status['deliveries']['left_for_own_chat'], 1)

    def test_g3_housekeeping_takes_over_an_expired_claim_of_its_task(self):
        f = self.fixture(); run = f.identity['task_run_id']; _, foundation = self.foundation(f)
        delivery = self.delivery(f)['job_id']
        with authorized(f.db) as conn:   # the task's own delivery, claimed by a worker that stopped
            conn.execute("UPDATE pm_commits SET task_run_id=?,owner_key=? WHERE operation_type='task_open'",
                         (run, f.module.digest({'host_session_key': 'test:chat-A', 'agent_id': 'root'})))
            conn.execute("UPDATE pm_jobs SET state='running',claim_owner='stopped-worker',claim_token=?,claim_generation=2,"
                         "attempts=1,claim_expires_at_ms=? WHERE job_id=?", ('t' * 48, int(time.time() * 1000) - 1000, delivery))
            conn.commit()
        meta = self.meta(f)
        request = {'project_id': meta['pm_project_id'], 'store_epoch': meta['pm_store_epoch'], 'host_session_key': 'test:chat-A',
                   'agent_id': 'root', 'task_run_id': run, 'context_generation': 0}
        # 7.3.0 Windows build (W28): as after a save on a slow PC, which gives housekeeping up to 4 s (F43). Called
        # directly it had only the configured second, too little on a slow hosted machine.
        foundation._call_elapsed_ms = 4000
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_HOUSEKEEPING': '1', 'PROJECT_MEMORY_HOOK_PROCESS': ''}):
            foundation._housekeeping('commit_memory', request, {'ok': True, 'commit_state': 'committed', 'durable_committed': True})
        after = self.job(f, delivery)
        self.assertNotEqual(after['state'], 'running'); self.assertEqual(after['claim_generation'], 3)

    def test_the_drain_enters_the_windows_storage_context(self):
        f = self.fixture(); module, foundation = self.foundation(f)
        context = contextvars.ContextVar('synthetic-windows-backend', default=None); entered = []
        # Windows build 2 (a hosted test run): on native Windows the engine really uses the backend it
        # finds in this context (a path check), so the stand-in is the real one there.
        # Elsewhere a stand-in with the one call the Windows engine makes here (it checks the path).
        backend = (f.legacy._load_windows_fs() if os.name == 'nt'
                   else types.SimpleNamespace(validate_prefix=lambda path: path))

        @contextlib.contextmanager
        def operation(root, remaining, fault):
            entered.append((root, remaining, fault)); token = context.set(backend)
            try:yield backend
            finally:context.reset(token)
        with mock.patch.object(f.legacy, '_windows_fs_context', context, create=True), \
                mock.patch.object(f.legacy, '_windows_operation', operation, create=True), \
                mock.patch.object(module, 'os', NtOs()):
            progress, error = foundation.background_drain([], maximum=1, seconds=2.0)
            self.assertIsNone(error); self.assertEqual(progress['stop_reason'], 'no_due_job')
            self.assertEqual(len(entered), 1)
            root, remaining, fault = entered[0]
            self.assertEqual((root, remaining, fault), (f.core.directory, f.core.remaining, f.core.fault))
            with operation(f.core.directory, None, None):          # already inside one: not entered again
                foundation.background_drain([], maximum=1, seconds=2.0)
            self.assertEqual(len(entered), 2)
        with mock.patch.object(f.legacy, '_windows_fs_context', context, create=True), \
                mock.patch.object(f.legacy, '_windows_operation', operation, create=True), \
                mock.patch.object(background, 'os', NtOs()):
            with background._storage(f.core):
                self.assertEqual(context.get(), backend)
        self.assertEqual(len(entered), 3)
        foundation.background_drain([], maximum=1, seconds=2.0)      # elsewhere: no context at all
        with background._storage(f.core):pass
        self.assertEqual(len(entered), 3)


class EmbeddingDrainTests(M1Fixture):
    """Search vectors run only while the model is loaded; a cold or unknown model is never woken."""
    locals().update({n: fn for n, fn in vars(capture_cases.CaptureTests).items() if callable(fn) and not n.startswith('test')})
    drain = DrainTests.drain

    def provider(self, texts, identity, timeout):
        return [[1.0, 0.0, 0.5] for _ in texts]

    def embedding_fixture(self):
        f = self.fixture('local-direct')
        config = f.memory / 'config.yaml'
        config.write_text(config.read_text(encoding='utf-8').replace('mode: off', 'mode: auto', 1), encoding='utf-8')
        f.core.provider = self.provider
        self.capture(f)
        jobs = self.query(f, "SELECT * FROM pm_jobs WHERE kind='embedding'")
        self.assertEqual(len(jobs), 1, jobs)
        return f, jobs[0]

    def test_a_cold_or_unknown_model_is_never_claimed_or_woken(self):
        for state in ('cold', 'unknown'):
            with self.subTest(state=state):
                f, job = self.embedding_fixture()
                warm_up = mock.Mock(return_value=True)
                with mock.patch.object(memory_db, 'embedding_model_state', return_value=(state, {})), \
                        mock.patch.object(memory_db, 'embed_warm_up', warm_up), \
                        mock.patch.object(memory_db, 'embed_texts', side_effect=AssertionError('no text is sent')):
                    result, status = self.drain(f)
                self.assertEqual(result, 'done', status)
                after = self.query(f, 'SELECT state,attempts,claim_generation FROM pm_jobs WHERE job_id=?', (job['job_id'],))[0]
                self.assertEqual(after, {'state': 'queued', 'attempts': 0, 'claim_generation': 0})
                warm_up.assert_not_called()
                self.assertEqual(status['embeddings'], {'done': 0, 'model': state, 'other_endpoint': 0})

    def test_a_loaded_model_gets_its_vectors_but_not_another_endpoints_jobs(self):
        f, job = self.embedding_fixture()
        result, status = self.drain(f, provider=self.provider)
        self.assertEqual(result, 'done', status)
        self.assertEqual(self.query(f, 'SELECT state FROM pm_jobs WHERE job_id=?', (job['job_id'],))[0]['state'], 'succeeded')
        self.assertEqual(status['embeddings']['done'], 1)
        f, job = self.embedding_fixture()
        target = json.loads(job['target_json'])
        target['provider'].update(endpoint='http://192.0.2.7:11434', config_generation='0' * 64)
        with authorized(f.db) as conn:
            conn.execute('UPDATE pm_jobs SET target_json=? WHERE job_id=?', (json.dumps(target, sort_keys=True, separators=(',', ':')), job['job_id']))
            conn.commit()
        result, status = self.drain(f, provider=self.provider)
        after = self.query(f, 'SELECT state,attempts FROM pm_jobs WHERE job_id=?', (job['job_id'],))[0]
        self.assertEqual(after, {'state': 'queued', 'attempts': 0}, 'running it here would only mark it obsolete')
        self.assertEqual(status['embeddings']['other_endpoint'], 1)


@inherited_tests_off
class ShellAndGenerationTests(auto_cases.AutomaticBindingTests):
    """G1: an automatic shell whose hooks reset its context is closed when idle; G2: deliveries
    for an older context generation than their run's are retired without running them."""

    def caller(self, f):
        meta = self.meta(f)
        return {'project_id': meta['pm_project_id'], 'store_epoch': meta['pm_store_epoch'],
                'host_session_key': 'codex:someone-else', 'agent_id': 'root', 'task_run_id': None}

    def child(self, f):
        core = f.core; core.pm65_recovery_internal = True
        core.request = {}; core.deadline = time.monotonic() + 30
        return core

    def shell_after_session_start(self):
        f = self.fresh(); run = self.command(f)['task_run_id']
        # A host restart (SessionStart startup; compaction too) resets the shell's context.
        event = self.event(f, message='m-startup', hook_event_name='SessionStart', source='startup')
        with mock.patch.dict(os.environ, {'MEMORY_DIRECT_IO': '1', 'PROJECT_MEMORY_TASK_RUN_ID': ''}):
            handled, _ = f.hook.handle(str(f.db.parent.parent), str(f.db), str(SCRIPTS / 'memory_db.py'), event, 'codex')
        self.assertTrue(handled)
        receipts = [r['operation_type'] for r in self.query(f, 'SELECT operation_type FROM pm_commits WHERE task_run_id=?', (run,))]
        self.assertIn('context_reset', receipts, 'the hook reset the shell context')
        return f, run

    def deliveries(self, f, run):
        return [dict(r, payload=json.loads(r['payload_json'])) for r in
                self.query(f, "SELECT job_id,state,payload_json,result_json FROM pm_jobs WHERE kind='continuity_delivery'")
                if json.loads(r['payload_json']).get('task_run_id') == run]

    def test_g1_a_shell_with_a_hook_context_reset_is_closed_when_idle(self):
        from memory_v65_auto_bind import close_idle
        f, run = self.shell_after_session_start()
        self.assertIsNone(close_idle(self.child(f), f.module, self.caller(f), 24), 'used today: not idle')
        age_store(f, 25 * 60 * MINUTE)
        closed = close_idle(self.child(f), f.module, self.caller(f), 24)
        self.assertEqual(closed['closed_task_run_ids'], [run])
        self.assertEqual(self.query(f, 'SELECT status FROM pm_task_runs WHERE task_run_id=?', (run,)), [{'status': 'closed'}])
        self.assertFalse([d for d in self.deliveries(f, run) if d['state'] in ('queued', 'retry_wait')])

    def test_g2_a_delivery_for_an_older_generation_is_retired(self):
        from memory_v65_auto_bind import retire_settled_deliveries
        f, run = self.shell_after_session_start()
        generation = self.query(f, 'SELECT context_generation FROM pm_task_runs WHERE task_run_id=?', (run,))[0]['context_generation']
        self.assertGreater(generation, 0)
        older = [d['job_id'] for d in self.deliveries(f, run) if d['payload']['context_generation'] < generation and d['state'] in ('queued', 'retry_wait')]
        current = [d['job_id'] for d in self.deliveries(f, run) if d['payload']['context_generation'] == generation]
        self.assertTrue(older and current)
        done = retire_settled_deliveries(self.child(f), f.module, self.caller(f))
        self.assertEqual(sorted(done['job_ids']), sorted(older))
        self.assertEqual(done['older_context_generation_job_ids'], done['job_ids'])
        for d in self.deliveries(f, run):
            if d['job_id'] in older:
                self.assertEqual((d['state'], json.loads(d['result_json'])['reason']), ('obsolete', 'older_context_generation'))
            if d['job_id'] in current:
                self.assertIn(d['state'], ('queued', 'retry_wait'), 'the current generation still runs')
        self.assertIsNone(retire_settled_deliveries(self.child(f), f.module, self.caller(f)))


@inherited_tests_off
class SweepThrottleTests(fixes_cases.LeftTaskRunTests):
    """F49: the store-wide tidy-up runs at most once per sweep interval per store, not after every save."""

    def run_housekeeping(self, f, foundation, request, results=None):
        calls = []
        original = foundation.v.load_module

        def load(name, filename):
            module = original(name, filename)
            if filename == 'memory_v65_auto_bind.py':
                for fn in ('close_idle', 'close_idle_manual', 'retire_settled_deliveries'):
                    real = getattr(module, fn)

                    def spy(*a, _real=real, _fn=fn, **k):
                        calls.append(_fn)
                        return (results or {}).get(_fn) or _real(*a, **k)
                    setattr(module, fn, spy)
            return module
        foundation.v.load_module = load
        try:
            with mock.patch.dict(os.environ, {'PROJECT_MEMORY_HOUSEKEEPING': '1', 'PROJECT_MEMORY_HOOK_PROCESS': ''}):
                foundation._housekeeping('commit_memory', request, {'ok': True, 'commit_state': 'committed', 'durable_committed': True})
        finally:
            foundation.v.load_module = original
        return calls

    def stamp(self, f):
        return list((f.memory / 'runtime').glob('housekeeping-sweep-*'))

    def request(self, f):
        return dict(self.caller(f, run=str(uuid.uuid4())), context_generation=0)

    def test_second_save_within_ten_minutes_skips_the_sweep(self):
        f = self.fixture(); left = f.identity['task_run_id']; self.age(f, 20)
        _, foundation = self.foundation(f); request = self.request(f)
        f.core.deadline = time.monotonic() + 60          # a busy test machine may need more than the usual five seconds
        first = self.run_housekeeping(f, foundation, request)
        self.assertEqual(sorted(set(first)), ['close_idle', 'close_idle_manual', 'retire_settled_deliveries'])
        self.assertEqual(self.query(f, 'SELECT status FROM pm_task_runs WHERE task_run_id=?', (left,)), [{'status': 'closed'}])
        self.assertEqual(len(self.stamp(f)), 1)
        self.assertEqual(self.run_housekeeping(f, foundation, request), [], 'throttled: no store-wide scan on the next save')
        old = time.time() - 601; os.utime(self.stamp(f)[0], (old, old))
        self.assertTrue(self.run_housekeeping(f, foundation, request), 'ten minutes later it runs again')

    def test_zero_minutes_sweeps_after_every_save(self):
        f = self.fixture()
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  housekeeping_sweep_minutes: 0\n')
        _, foundation = self.foundation(f); request = self.request(f)
        self.assertTrue(self.run_housekeeping(f, foundation, request))
        self.assertTrue(self.run_housekeeping(f, foundation, request))
        self.assertEqual(self.stamp(f), [])

    def test_an_unwritable_stamp_never_breaks_a_save(self):
        f = self.fixture(); _, foundation = self.foundation(f); request = self.request(f)
        with mock.patch('pathlib.Path.mkdir', side_effect=PermissionError('read-only')):
            self.assertTrue(self.run_housekeeping(f, foundation, request))
        self.assertEqual(self.stamp(f), [])
        self.assertTrue(self.run_housekeeping(f, foundation, request), 'no stamp: the next save sweeps again')
        old = time.time() - 601; os.utime(self.stamp(f)[0], (old, old))
        with mock.patch('os.utime', side_effect=PermissionError('read-only')):
            self.assertTrue(self.run_housekeeping(f, foundation, request), 'a stamp that cannot be set never fails the save')

    def test_a_step_at_its_limit_makes_the_next_sweep_due_soon(self):
        f = self.fixture(); _, foundation = self.foundation(f); request = self.request(f)
        full = {'close_idle_manual': {'closed_task_run_ids': [str(uuid.uuid4()) for _ in range(16)], 'retired_jobs': 0}}
        self.assertTrue(self.run_housekeeping(f, foundation, request, results=full))
        due_in = 600 - (time.time() - self.stamp(f)[0].stat().st_mtime)
        self.assertTrue(0 < due_in <= 31, due_in)
        self.assertEqual(self.run_housekeeping(f, foundation, request), [], 'not before then')
        old = time.time() - 600 - 1; os.utime(self.stamp(f)[0], (old, old))
        self.assertTrue(self.run_housekeeping(f, foundation, request))

    def test_the_background_drain_shares_the_throttle(self):
        f = self.fixture(); _, foundation = self.foundation(f); request = self.request(f)
        self.assertTrue(self.run_housekeeping(f, foundation, request))
        result, status = DrainTests.drain(self, f)
        self.assertEqual(result, 'done', status)
        self.assertFalse(status['tidy_up']['ran'], 'swept a moment ago by a save')
        old = time.time() - 601; os.utime(self.stamp(f)[0], (old, old))
        self.assertTrue(DrainTests.drain(self, f)[1]['tidy_up']['ran'])


@inherited_tests_off
class FrontDoorTests(auto_cases.AutomaticBindingTests):
    """The hook front door starts the chores after Stop, SessionStart and UserPromptSubmit, and
    its answer never waits for them (the dispatcher waits on the hook's own pipes)."""

    def install(self, f):
        shutil.copytree(SCRIPTS, f.memory / 'scripts', dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        return f.memory / 'scripts/continuity_hook.py'

    def front_door(self):
        spec = importlib.util.spec_from_file_location('pm668_test_front_door', SCRIPTS / 'continuity_hook.py')
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        return module

    def test_only_the_three_turn_events_start_chores(self):
        self.assertEqual(self.front_door().KICK_EVENTS, ('Stop', 'SessionStart', 'UserPromptSubmit'))

    def test_the_front_door_checks_one_stamp_before_loading_anything(self):
        f = self.fresh(); hook = self.front_door()
        hook._KICK.update(memory=str(f.memory), scripts=str(SCRIPTS), reason='hook:Stop')
        stamp = f.memory / 'runtime/background/next-due'; stamp.parent.mkdir(parents=True)
        stamp.touch(); later = time.time() + 100; os.utime(stamp, (later, later))
        with chores_on(), mock.patch('importlib.util.spec_from_file_location', side_effect=AssertionError('loaded')), \
                mock.patch('subprocess.Popen') as popen:
            hook._kick_background()
        popen.assert_not_called()
        os.utime(stamp, (time.time() - 1, time.time() - 1))
        with chores_on(), mock.patch('subprocess.Popen') as popen:
            hook._kick_background()
        popen.assert_called_once()
        self.assertEqual(popen.call_args.args[0][-2:], ['--drain', str(f.memory)])
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_BACKGROUND': '0'}), mock.patch('subprocess.Popen') as popen:
            os.utime(stamp, (time.time() - 1, time.time() - 1)); hook._kick_background()
        popen.assert_not_called()

    def test_the_hook_returns_while_its_drain_still_runs(self):
        f = self.fresh(); script = self.install(f)
        event = self.event(f)
        env = {k: v for k, v in os.environ.items() if not k.startswith('PROJECT_MEMORY_')}
        env.update(MEMORY_DIRECT_IO='1')
        started = time.time()
        done = subprocess.run([sys.executable, '-B', str(script), '--host', 'codex'], input=json.dumps(event).encode(),
                              cwd=event['cwd'], env=env, capture_output=True, timeout=120)
        returned = time.time()
        status_path = f.memory / 'runtime/background/status.json'
        deadline = time.time() + 90
        # Keep the store busy for the drain that just started: it waits for it (about 3 s),
        # long after the hook has answered through its pipes.
        with store_busy(f.db):
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn('CAPTURE REQUIRED', json.loads(done.stdout)['hookSpecificOutput']['additionalContext'])
            while not status_path.is_file() and time.time() < deadline:
                time.sleep(0.1)
        status = json.loads(status_path.read_text())
        folder = str(f.memory / 'runtime/background')
        while time.time() < deadline:      # the drain has released its lock and exited
            held = background._lock(folder)
            if held is not None:
                background._unlock(held); break
            time.sleep(0.1)
        self.assertEqual(status['kicked_by'], 'hook:UserPromptSubmit')
        self.assertGreaterEqual(status['started_at_ms'], int(started * 1000) - 1000)
        self.assertLess(int(returned * 1000), status['finished_at_ms'], 'the hook answered before its drain finished')
        self.assertIn(status['result'], ('busy', 'done'))


class ServerKickTests(unittest.TestCase):
    """Both MCP servers start the chores after each tool call returns (never before it)."""

    def server(self):
        before = list(sys.path); self.addCleanup(lambda: sys.path.__setitem__(slice(None), before))
        spec = importlib.util.spec_from_file_location('pm668_test_server', SERVER)
        server = importlib.util.module_from_spec(spec); spec.loader.exec_module(server)
        return server

    def test_a_tool_call_starts_the_chores_after_it_returns(self):
        server = self.server(); order = []
        health = mock.Mock(); health.begin.return_value = object(); health.finish.return_value = {'state': 'unknown'}
        stub = importlib.util.module_from_spec(importlib.util.spec_from_file_location('memory_v651_standing_grant',
                                                                                       SCRIPTS / 'memory_v651_standing_grant.py'))
        stub.__spec__.loader.exec_module(stub); stub.claude_code_switch = lambda root: {'active': False, 'reason': 'switch_off'}
        with mock.patch.dict(sys.modules, {'memory_v651_standing_grant': stub}), \
                mock.patch.object(server, 'resolve_project', return_value='/synthetic/project'), \
                mock.patch.object(server, 'invoke_v61', side_effect=lambda *a, **k: order.append('call') or {'ok': True, 'data': {}}), \
                mock.patch.object(server, 'SERVER_HEALTH', health), \
                mock.patch.object(server, 'attach_report', side_effect=lambda result, *a, **k: result), \
                mock.patch.object(server, 'kick_background', side_effect=lambda root: order.append(('kick', root))):
            asyncio.run(server.invoke_native('/synthetic/project', 'discover', {'api_version': 2}))
        self.assertEqual(order, ['call', ('kick', '/synthetic/project')])

    def test_the_kick_names_the_project_memory_folder_and_never_raises(self):
        server = self.server()
        with chores_on(), mock.patch.object(background, 'kick', side_effect=RuntimeError('boom')) as kick:
            server.kick_background('/synthetic/project')
        kick.assert_called_once_with(os.path.join('/synthetic/project', 'project_memory'), 'mcp')
        with chores_on(), mock.patch.object(background, 'kick') as kick, mock.patch.object(server, 'DIRECT_IO', False):
            server.kick_background('/synthetic/project')
        kick.assert_not_called()
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_BACKGROUND': '0'}), mock.patch.object(background, 'kick') as kick:
            server.kick_background('/synthetic/project')
        kick.assert_not_called()


if __name__ == '__main__':
    unittest.main()
