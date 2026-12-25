# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""R1 audit regressions: real outcomes on disposable direct and offline stores."""
import contextlib
import copy
import importlib.util
import json
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import unittest
import uuid

from test_v610_core import ROOT, SCRIPTS
from test_v610_migration import StoreFixture
import test_v610_workers as worker_fixtures


class R2Fixture(StoreFixture):
    cp = worker_fixtures.WorkerTests.cp
    enable_provider = worker_fixtures.WorkerTests.enable_provider
    worker = worker_fixtures.WorkerTests.worker
    prepare = worker_fixtures.WorkerTests.prepare
    approve = worker_fixtures.WorkerTests.approve
    mutation = worker_fixtures.WorkerTests.mutation
    commit = worker_fixtures.WorkerTests.commit


@contextlib.contextmanager
def fixture(profile='local-direct', migrate=True):
    t = R2Fixture()
    t.setUp()
    t.core.explicit_direct = profile == 'local-direct'
    try:
        if migrate:
            t.migrate()
            t.open_task()
        yield t
    finally:
        t.doCleanups()


@contextlib.contextmanager
def continuity_boundary(t, action):
    original = t.core.connection
    fired = []

    @contextlib.contextmanager
    def boundary(*args, **kwargs):
        if kwargs.get('write') and kwargs.get('plane') == 'continuity' and not fired:
            fired.append(True)
            action()
        with original(*args, **kwargs) as connection:
            yield connection

    t.core.connection = boundary
    try:
        yield fired
    finally:
        t.core.connection = original


CHILD = '''import json,pathlib,sys
sys.path.insert(0,sys.argv[1])
import memory_db,memory_v61
value=json.load(sys.stdin)
core=memory_v61.Core(memory_db,value['db'],direct_io=value['direct'])
print(json.dumps([core.execute(op,request) for op,request in value['calls']]))
'''


def child(t, calls):
    process = subprocess.run(
        [sys.executable, '-B', '-c', CHILD, str(SCRIPTS)],
        input=json.dumps({'db': str(t.db), 'direct': t.core.explicit_direct, 'calls': calls}),
        capture_output=True, text=True, timeout=15,
    )
    if process.returncode:
        raise AssertionError((process.stdout, process.stderr))
    return json.loads(process.stdout)


class AuditRegressionTests(unittest.TestCase):
    def test_r2_branch_switch_requires_explicit_compatible_rebinding(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile), fixture(profile) as t:
                project = dict(t.identity)
                t.approve()
                self.assertTrue(t.mutate('register_worktree', confirmed=True, worktree_id='WT-main', canonical_root=str(t.root), branch_ref='refs/heads/A')['ok'])
                scope_a = {'project_id': project['project_id'], 'level': 'branch', 'worktree_id': 'WT-main', 'branch_ref': 'refs/heads/A'}
                t.open_task(task_id='branch-task', scope=scope_a)
                original = dict(t.identity)
                old_ticket = t.prepare()['data']['context_id']
                t.identity = project
                scope_b = dict(scope_a, branch_ref='refs/heads/B')
                # A project-wide run must explicitly acknowledge its changed worktree too.
                reset = t.mutate('context_reset', reason='scope_change', previous_context_generation=0, scope={'project_id': project['project_id'], 'level': 'project'})
                self.assertTrue(reset['ok'], reset)
                t.identity['context_generation'] = reset['data']['context_generation']
                self.assertTrue(t.commit([t.mutation('constraint', 'RULE-B', status='accepted', scope=scope_b)])['ok'])
                self.assertTrue(t.mutate('register_worktree', confirmed=True, worktree_id='WT-main', canonical_root=str(t.root), branch_ref='refs/heads/B')['ok'])
                t.identity = original
                prepared = t.core.execute('prepare_context', t.req(query='new branch', intent='exact', exact_refs=[]))
                self.assertFalse(prepared['ok'], prepared)
                self.assertIn(prepared['error']['code'], {'REBASE_REQUIRED', 'SCOPE_MISMATCH'})
                self.assertFalse(t.commit([t.mutation(record_id='must-not-write')], old_ticket)['ok'])
                wrong = t.mutate('context_reset', reason='scope_change', previous_context_generation=0, scope=scope_a)
                self.assertFalse(wrong['ok'], wrong)
                reset = t.mutate('context_reset', reason='scope_change', previous_context_generation=0, scope=scope_b)
                self.assertTrue(reset['ok'], reset)
                t.identity['context_generation'] = reset['data']['context_generation']
                ready = t.prepare(intent='exact', exact_refs=[])
                self.assertEqual([x['id'] for x in ready['data']['required']], ['RULE-B'])
                self.assertTrue(t.commit([t.mutation(record_id='correct-branch')], ready['data']['context_id'])['ok'])

    def test_r2_commit_observation_change_and_unknown_branch_require_rebind(self):
        with fixture() as t:
            original = t.prepare()['data']['context_id']
            changed = t.mutate('register_worktree', confirmed=True, worktree_id='WT-main', canonical_root=str(t.root), observed_commit='commit-A')
            self.assertTrue(changed['ok'], changed)
            result = t.core.execute('prepare_context', t.req(query='changed commit'))
            self.assertFalse(result['ok'], result)
            self.assertFalse(t.commit([t.mutation(record_id='stale')], original)['ok'])
            bad = t.mutate('context_reset', reason='scope_change', previous_context_generation=0, scope={'project_id': t.identity['project_id'], 'level': 'branch', 'branch_ref': 'refs/heads/unknown'})
            self.assertFalse(bad['ok'], bad)

    def test_r2_checkpoint_and_clone_coordinate_foreign_process_takeover(self):
        for profile in ('local-direct', 'offline-copy'):
            for operation in ('checkpoint_task', 'rebind_task_checkpoint'):
                with self.subTest(profile=profile, operation=operation), fixture(profile) as t:
                    a = dict(t.identity)
                    t.identity = {k: v for k, v in a.items() if k not in ('task_run_id', 'context_generation')}
                    t.identity['host_session_key'] = 'test:chat-B'
                    t.open_task()
                    b = dict(t.identity)
                    t.identity = a
                    t.prepare()
                    checkpoint = t.mutate('checkpoint_task', payload=t.cp())
                    lease = t.mutate('task_claim', task_id='TASK-A')
                    fence = lease['data']['fence']
                    release = t.req(operation_id=str(uuid.uuid4()), task_id='TASK-A', fence=fence, deadline_ms=200)
                    takeover = t.request(**b, operation_id=str(uuid.uuid4()), task_id='TASK-A', expected_fence=fence, deadline_ms=200)
                    outcomes = []
                    args = {'payload': t.cp()} if operation == 'checkpoint_task' else {'checkpoint_id': checkpoint['data']['checkpoint_id'], 'confirmed': True}
                    with continuity_boundary(t, lambda: outcomes.extend(child(t, [('task_release', release), ('task_claim', takeover)]))) as fired:
                        result = t.mutate(operation, task_fence=fence, deadline_ms=30000, **args)
                    self.assertTrue(fired)
                    self.assertTrue(result['continuity_committed'], result)
                    self.assertFalse(outcomes[0]['ok'], outcomes)
                    self.assertEqual(outcomes[0]['error']['code'], 'STORAGE_BUSY')
                    self.assertEqual(t.rows('SELECT owner_task_run_id FROM pm_leases')[0]['owner_task_run_id'], a['task_run_id'])
                    completed = child(t, [('task_release', dict(release, deadline_ms=5000)), ('task_claim', dict(takeover, deadline_ms=5000))])
                    self.assertTrue(all(x['ok'] for x in completed), completed)
                    stale = t.mutate('checkpoint_task', payload=t.cp(), task_fence=fence)
                    self.assertFalse(stale['ok'], stale)

    def test_r2_checkpoint_and_clone_reject_backwards_clock_and_expiry(self):
        for operation in ('checkpoint_task', 'rebind_task_checkpoint'):
            for transition in ('backwards', 'expired'):
                with self.subTest(operation=operation, transition=transition), fixture() as t:
                    t.prepare()
                    original = t.mutate('checkpoint_task', payload=t.cp())
                    t.core.clock = lambda: 2000000000000
                    lease = t.mutate('task_claim', task_id='TASK-A')
                    args = {'payload': t.cp()} if operation == 'checkpoint_task' else {'checkpoint_id': original['data']['checkpoint_id'], 'confirmed': True}
                    if transition == 'backwards':
                        t.core.clock = lambda: 1900000000000
                        result = t.mutate(operation, task_fence=lease['data']['fence'], **args)
                    else:
                        with continuity_boundary(t, lambda: setattr(t.core, 'clock', lambda: 2000000400000)):
                            result = t.mutate(operation, task_fence=lease['data']['fence'], **args)
                    if transition == 'expired':
                        # 8.3.0: nobody claimed the task since, so its run's own late turn goes on.
                        self.assertTrue(result['ok'], result)
                        continue
                    self.assertFalse(result['ok'], result)
                    self.assertFalse(result.get('continuity_committed'), result)

    def test_r2_delayed_delivery_preserves_newer_same_generation_checkpoint(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile), fixture(profile) as t:
                t.prepare()
                old = dict(t.cp(), current_subtask='older queued')
                saved = t.commit([t.mutation(record_id='A')], continuity_update={'checkpoint': old})
                current = t.mutate('checkpoint_task', payload=dict(t.cp(), current_subtask='newer direct'))
                job_id = t.rows("SELECT job_id FROM pm_jobs WHERE kind='continuity_delivery' AND receipt_id='" + saved['receipt_id'] + "'")[0]['job_id']
                done = t.core._run_job(t.core._claim_job('test', [job_id]))
                self.assertEqual(done['state'], 'obsolete', done)
                resumed = t.core.execute('resume_task', t.req())
                self.assertEqual(resumed['data']['checkpoint_id'], current['data']['checkpoint_id'])
                self.assertEqual(resumed['data']['payload']['current_subtask'], 'newer direct')

    def test_r2_reverse_order_source_deliveries_keep_latest_checkpoint(self):
        with fixture() as t:
            saved = []
            for name in ('first', 'second'):
                saved.append(t.commit([t.mutation(record_id=name)], continuity_update={'checkpoint': dict(t.cp(), current_subtask=name)}))
            for source in reversed(saved):
                job_id = t.rows("SELECT job_id FROM pm_jobs WHERE kind='continuity_delivery' AND receipt_id='" + source['receipt_id'] + "'")[0]['job_id']
                done = t.core._run_job(t.core._claim_job('test', [job_id]))
                self.assertEqual(done['state'], 'succeeded' if source is saved[-1] else 'obsolete', done)
            self.assertEqual(t.core.execute('resume_task', t.req())['data']['payload']['current_subtask'], 'second')

    def test_r2_backfill_and_original_job_publish_one_vector_without_retry_collision(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile), fixture(profile) as t:
                t.enable_provider()
                t.commit([t.mutation(record_id='A')])
                first = t.mutate('request_backfill', confirmed=True, provider_permission=True, refs=[{'kind': 'task', 'id': 'A', 'version': 1}])
                t.worker()
                second = t.mutate('request_backfill', confirmed=True, provider_permission=True, refs=[{'kind': 'task', 'id': 'A', 'version': 1}])
                t.worker()
                self.assertEqual(len(t.rows('SELECT * FROM pm_vectors')), 1)
                for receipt in (first['receipt_id'], second['receipt_id']):
                    states = t.rows("SELECT state,last_error_json FROM pm_jobs WHERE receipt_id='" + receipt + "'")
                    self.assertTrue(all(x['state'] == 'succeeded' and x['last_error_json'] is None for x in states), states)

    def test_r2_migration_populates_absent_and_stale_lexical_index(self):
        for profile in ('local-direct', 'offline-copy'):
            for existing in (False, True):
                with self.subTest(profile=profile, existing=existing), fixture(profile, migrate=False) as t:
                    t.legacy_db()
                    with sqlite3.connect(t.db) as connection:
                        connection.execute("INSERT INTO tasks(task_id,status,summary) VALUES('OLD-T','active','quartzneedle original task')")
                        connection.executemany('INSERT INTO tasks(task_id,status,summary) VALUES(?,?,?)',
                                               [(f'BULK-{i}', 'active', f'Imported source {i}') for i in range(200)])
                        if existing:
                            connection.execute(t.legacy.FTS_SCHEMA)
                            connection.execute("INSERT INTO mem_fts(kind,ref_id,summary) VALUES('tasks','OLD-T','obsolete text')")
                    statements = []
                    original = t.core.connection
                    @contextlib.contextmanager
                    def traced(*args, **kwargs):
                        with original(*args, **kwargs) as connection:
                            connection.set_trace_callback(statements.append)
                            yield connection
                    t.core.connection = traced
                    try:
                        t.migrate()
                    finally:
                        t.core.connection = original
                    # An empty-table rebuild must not do a growing-table scan
                    # for every imported source. Ordinary updates still replace.
                    self.assertFalse([sql for sql in statements if sql.startswith('DELETE FROM mem_fts WHERE')])
                    t.open_task()
                    result = t.core.execute('prepare_context', t.req(query='quartzneedle'))
                    self.assertTrue(result['ok'], result)
                    self.assertIn('OLD-T', [x['id'] for x in result['data']['relevant']])
                    self.assertEqual({row['ref_id'] for row in t.rows('SELECT * FROM mem_fts')},
                                     {'OLD-T'} | {f'BULK-{i}' for i in range(200)})
                    changed = t.commit([{'action':'update','kind':'task','id':'OLD-T','expected_version':1,
                                         'content':{'summary':'quartzneedle changed task'}}])
                    self.assertTrue(changed['ok'], changed)
                    indexed = t.rows("SELECT * FROM mem_fts WHERE ref_id='OLD-T'")
                    self.assertEqual(len(indexed), 1)
                    self.assertEqual(indexed[0]['summary'], 'quartzneedle changed task')

    def test_r2_legacy_cli_refusal_has_nonzero_exit_and_no_source_write(self):
        with fixture() as t:
            process = subprocess.run([sys.executable, '-B', str(SCRIPTS / 'memory_db.py'), '--direct-io', str(t.db), 'upsert_task', '--id', 'refused', '--status', 'active', '--summary', 'No task identity'], capture_output=True, text=True, timeout=15)
            response = json.loads(process.stdout)
            self.assertFalse(response['ok'], response)
            self.assertNotEqual(process.returncode, 0)
            self.assertEqual(t.rows('SELECT * FROM tasks'), [])

    def test_r2_worker_blocked_transition_reports_durable_control_commit(self):
        with fixture() as t:
            t.enable_provider()
            t.commit([t.mutation(record_id='A')])
            t.worker()
            request = t.mutate('request_backfill', confirmed=True, provider_permission=True, refs=[{'kind': 'task', 'id': 'A', 'version': 1}])
            config = t.memory / 'config.yaml'
            config.write_text(config.read_text().replace('mode: auto', 'mode: off'))
            result = t.core.execute('jobs_run', t.req(max_jobs=10))
            self.assertEqual(t.rows("SELECT state FROM pm_jobs WHERE receipt_id='" + request['receipt_id'] + "'")[0]['state'], 'blocked')
            self.assertTrue(result['durable_committed'], result)
            self.assertEqual(result['commit_state'], 'committed')

    def test_r2_copied_continuity_receipt_refuses_but_later_generation_replays(self):
        with fixture() as t:
            t.prepare()
            request = t.req(operation_id=str(uuid.uuid4()), payload=t.cp())
            saved = t.core.execute('checkpoint_task', request)
            copied = t.root / 'copied' / 'project_memory'
            shutil.copytree(t.memory, copied)
            clone = t.module.Core(t.legacy, str(copied / 'memory.sqlite'), direct_io=True)
            replay = clone.execute('checkpoint_task', request)
            self.assertFalse(replay['ok'], replay)
            self.assertEqual(replay['error']['code'], 'SCOPE_MISMATCH')
            t.mutate('context_reset', reason='compaction', previous_context_generation=0)
            replay = t.core.execute('checkpoint_task', request)
            self.assertTrue(replay['replayed'], replay)
            self.assertEqual(replay['receipt_id'], saved['receipt_id'])

    def test_r2_promotion_inherits_checkpoint_source_dependencies(self):
        with fixture() as t:
            t.commit([t.mutation(record_id='A')])
            payload = dict(t.cp(), source_refs=[{'kind': 'task', 'id': 'A', 'version': 1}])
            checkpoint = t.mutate('checkpoint_task', payload=payload)
            t.commit([{'action': 'update', 'kind': 'task', 'id': 'A', 'expected_version': 1, 'content': {'summary': 'Changed source'}}])
            ticket = t.prepare(intent='exact', exact_refs=[])['data']['context_id']
            result = t.mutate('promote_task_checkpoint', checkpoint_id=checkpoint['data']['checkpoint_id'], context_id=ticket, items=[t.mutation(record_id='from-old-claim')])
            self.assertFalse(result['ok'], result)
            self.assertEqual(result['error']['code'], 'STALE_DEPENDENCY')
            fresh = t.mutate('checkpoint_task', payload=dict(payload, source_refs=[{'kind': 'task', 'id': 'A', 'version': 2}]))
            result = t.mutate('promote_task_checkpoint', checkpoint_id=fresh['data']['checkpoint_id'], context_id=ticket, items=[t.mutation(record_id='reviewed-current-claim')])
            self.assertTrue(result['durable_committed'], result)

    def test_r2_late_restore_failure_keeps_receipt_and_typed_incomplete_status(self):
        with fixture() as t:
            t.commit([t.mutation(record_id='before')])
            t.worker()
            durable, continuity = t.memory / 'selected-durable.bak', t.memory / 'selected-continuity.bak'
            t.legacy._sqlite_snapshot(str(t.db), str(durable))
            t.legacy._sqlite_snapshot(t.core.cdb, str(continuity))
            t.commit([t.mutation(record_id='after')])
            request = t.req(operation_id=str(uuid.uuid4()), confirmed=True, accept_data_loss=True, durable_backup=str(durable), continuity_backup=str(continuity), reason='Disposable fault regression', deadline_ms=30000)

            def fault(name, core, details):
                if name == 'restore_durable_receipt_committed':
                    raise OSError('injected late continuity failure')

            t.core.fault_hook = fault
            result = t.core.execute('restore_project', request)
            t.core.fault_hook = None
            self.assertFalse(result['ok'], result)
            self.assertTrue(result['durable_committed'], result)
            self.assertFalse(result['retry_safe'], result)
            self.assertIsNotNone(result['receipt_id'])
            self.assertEqual(result['error']['details']['restore_stage'], 4)
            replay = t.core.execute('restore_project', request)
            self.assertTrue(replay['ok'], replay)
            self.assertEqual(replay['receipt_id'], result['receipt_id'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
