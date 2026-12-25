# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Independent boundary cases beyond the original R1 audit reproductions."""
import concurrent.futures
import contextlib
import copy
import json
import sqlite3
import subprocess
import sys
import threading
import unittest
import uuid
from unittest import mock

from test_v610_core import SCRIPTS, load
from test_v610_r2 import child, continuity_boundary, fixture


class BoundaryRegressionTests(unittest.TestCase):
    def test_r2_checkpoint_coordinates_reset_close_and_worktree_registration(self):
        for profile in ('local-direct', 'offline-copy'):
            for action in ('context_reset', 'task_close', 'register_worktree'):
                with self.subTest(profile=profile, action=action), fixture(profile) as t:
                    t.prepare()
                    extra = {'context_reset': {'reason': 'compaction', 'previous_context_generation': 0},
                             'task_close': {'expected_status': 'active'},
                             'register_worktree': {'confirmed': True, 'worktree_id': 'WT-main', 'canonical_root': str(t.root), 'branch_ref': 'changed'}}[action]
                    request = t.req(operation_id=str(uuid.uuid4()), deadline_ms=200, **extra)
                    blocked = []
                    with continuity_boundary(t, lambda: blocked.extend(child(t, [(action, request)]))):
                        result = t.mutate('checkpoint_task', payload=t.cp(), deadline_ms=30000)
                    self.assertTrue(result['continuity_committed'], result)
                    self.assertFalse(blocked[0]['ok'], blocked)
                    self.assertEqual(blocked[0]['error']['code'], 'STORAGE_BUSY')
                    completed = child(t, [(action, dict(request, deadline_ms=5000))])[0]
                    self.assertTrue(completed['ok'], completed)
                    refused = t.mutate('checkpoint_task', payload=t.cp())
                    self.assertFalse(refused['ok'], refused)

    def test_r2_same_thread_other_core_cannot_reenter_task_coordination(self):
        with fixture() as t:
            t.prepare()
            lease = t.mutate('task_claim', task_id='TASK-A')
            other = t.module.Core(t.legacy, str(t.db), direct_io=True)
            observed = []
            request = t.req(operation_id=str(uuid.uuid4()), task_id='TASK-A', fence=lease['data']['fence'])
            with continuity_boundary(t, lambda: observed.append(other.execute('task_release', request))):
                result = t.mutate('checkpoint_task', payload=t.cp(), task_fence=lease['data']['fence'])
            self.assertTrue(result['continuity_committed'], result)
            self.assertEqual(observed[0]['error']['code'], 'STORAGE_BUSY')

    def test_r2_unrelated_source_commit_progresses_at_checkpoint_boundary(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile), fixture(profile) as t:
                a = dict(t.identity)
                t.identity = {k: v for k, v in a.items() if k not in ('task_run_id', 'context_generation')}
                t.identity['host_session_key'] = 'test:other-task'
                t.open_task(task_id='OTHER-TASK')
                ticket = t.prepare()['data']['context_id']
                request = t.req(operation_id=str(uuid.uuid4()), context_id=ticket, mutations=[t.mutation(record_id='independent-source')], deadline_ms=5000)
                t.identity = a
                t.prepare()
                observed = []
                with continuity_boundary(t, lambda: observed.extend(child(t, [('commit_memory', request)]))):
                    result = t.mutate('checkpoint_task', payload=t.cp(), deadline_ms=30000)
                self.assertTrue(result['continuity_committed'], result)
                self.assertTrue(observed[0]['durable_committed'], observed)
                self.assertEqual(t.rows("SELECT COUNT(*) n FROM tasks WHERE task_id='independent-source'")[0]['n'], 1)

    def test_r2_checkpoint_filesystem_observation_precedes_coordination(self):
        with fixture() as t:
            t.prepare()
            original = t.core._workspace_snapshot
            seen = []

            def snapshot(files):
                self.assertEqual(t.legacy._conn_meta, {})
                self.assertFalse(any(state.get('pm_coordination_owner') is not None for state in t.legacy._IO_STATES.values()))
                seen.append(True)
                return original(files)

            with mock.patch.object(t.core, '_workspace_snapshot', side_effect=snapshot):
                result = t.mutate('checkpoint_task', payload=t.cp())
            self.assertTrue(seen)
            self.assertTrue(result['continuity_committed'], result)

    def test_r2_obsolete_delivery_keeps_one_historical_checkpoint_after_crash(self):
        with fixture() as t:
            saved = t.commit([t.mutation(record_id='A')], continuity_update={'checkpoint': dict(t.cp(), current_subtask='old source intent')})
            current = t.mutate('checkpoint_task', payload=dict(t.cp(), current_subtask='current intent'))
            job_id = t.rows("SELECT job_id FROM pm_jobs WHERE kind='continuity_delivery' AND receipt_id='" + saved['receipt_id'] + "'")[0]['job_id']
            job = t.core._claim_job('before-crash', [job_id])

            def crash(name, core, details):
                if name == 'continuity_inbox_committed':
                    raise SystemExit('inbox committed before acknowledgment')

            t.core.fault_hook = crash
            with self.assertRaises(SystemExit):
                t.core._run_job(job)
            t.core.fault_hook = None
            checkpoints = t.rows('SELECT checkpoint_id,payload_sha256 FROM checkpoints', 'continuity')
            self.assertEqual(len(checkpoints), 2)
            future = t.core.now() + 120001
            t.core.clock = lambda: future
            done = t.core._run_job(t.core._claim_job('after-crash', [job_id]))
            self.assertEqual(done['state'], 'obsolete', done)
            self.assertEqual(t.rows('SELECT checkpoint_id,payload_sha256 FROM checkpoints', 'continuity'), checkpoints)
            self.assertEqual(t.core.execute('resume_task', t.req())['data']['checkpoint_id'], current['data']['checkpoint_id'])

    def test_r2_two_distinct_worker_receipts_publish_concurrently_without_overwrite(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile), fixture(profile) as t:
                t.enable_provider()
                config=t.memory/'config.yaml';config.write_text(config.read_text().replace('embedding_parallelism: 1','embedding_parallelism: 2',1))
                t.commit([t.mutation(record_id='A')])
                t.mutate('request_backfill', confirmed=True, provider_permission=True, refs=[{'kind': 'task', 'id': 'A', 'version': 1}])
                ids = [r['job_id'] for r in t.rows("SELECT job_id FROM pm_jobs WHERE kind='embedding' ORDER BY job_id")]
                self.assertEqual(len(ids), 2)
                jobs = [t.core._claim_job('separate-' + str(i), [job_id]) for i, job_id in enumerate(ids)]
                barrier = threading.Barrier(2)

                def run(index):
                    def provider(texts, identity, timeout):
                        barrier.wait(5)
                        return [[1.0, float(index), 0.5] for _ in texts]
                    core = t.module.Core(t.legacy, str(t.db), direct_io=t.core.explicit_direct, provider=provider)
                    core.request = t.req()
                    return core._run_job(jobs[index])

                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(run, (0, 1)))
                self.assertTrue(all(r['state'] == 'succeeded' for r in results), results)
                self.assertEqual(len(t.rows('SELECT * FROM pm_vectors')), 1)
                self.assertEqual({r['state'] for r in t.rows("SELECT state FROM pm_jobs WHERE kind='embedding'")}, {'succeeded'})

    def test_r2_ferry_and_worker_duplicate_target_keep_first_valid_vector(self):
        with fixture() as t:
            t.enable_provider()
            config=t.memory/'config.yaml';config.write_text(config.read_text().replace('embedding_parallelism: 1','embedding_parallelism: 2',1))
            t.commit([t.mutation(record_id='A')])
            t.mutate('request_backfill', confirmed=True, provider_permission=True, refs=[{'kind': 'task', 'id': 'A', 'version': 1}])
            ids = [r['job_id'] for r in t.rows("SELECT job_id FROM pm_jobs WHERE kind='embedding'")]
            first, second = [t.core._claim_job('test', [value]) for value in ids]
            target = json.loads(first['target_json'])
            identity = t.core._provider_identity()
            data = {'format_version': 2, 'project_id': t.identity['project_id'], 'store_epoch': t.identity['store_epoch'],
                    'job_id': first['job_id'], 'claim_token': first['claim_token'], 'claim_generation': first['claim_generation'],
                    'kind': target['kind'], 'id': target['id'], 'record_version': target['version'], 'input_sha256': target['input_sha256'],
                    'provider_fingerprint': t.module.digest(dict(identity, dimension=3)), 'model_id': identity['model_id'], 'model_revision': identity['model_revision'],
                    'dimension': 3, 'encoding': 'f32le', 'vector': [0.25, 0.5, 0.75]}
            path = t.root / 'ferry.json'
            path.write_text(json.dumps(data))
            request = t.req(operation_id=str(uuid.uuid4()), confirmed=True, path=str(path))
            imported = t.core.execute('import_ferry', request)
            self.assertTrue(imported['durable_committed'], imported)
            before = t.rows('SELECT * FROM pm_vectors')
            result = t.core._run_job(second)
            self.assertEqual(result['state'], 'succeeded', result)
            self.assertEqual(t.rows('SELECT * FROM pm_vectors'), before)
            replay = t.core.execute('import_ferry', request)
            self.assertTrue(replay['replayed'], replay)
            self.assertEqual(replay['receipt_id'], imported['receipt_id'])

    def test_r2_migration_unavailable_fts_uses_lexical_fallback_and_repair(self):
        with fixture(migrate=False) as t:
            t.legacy_db()
            with sqlite3.connect(t.db) as connection:
                connection.execute("INSERT INTO tasks(task_id,status,summary) VALUES('A','active','fallbackneedle wording')")
            with mock.patch.object(t.legacy, 'FTS_SCHEMA', 'CREATE VIRTUAL TABLE mem_fts USING unavailable_fts_module()'):
                t.migrate()
            t.open_task()
            found = t.core.execute('prepare_context', t.req(query='fallbackneedle'))
            self.assertTrue(found['ok'], found)
            self.assertIn('A', [x['id'] for x in found['data']['relevant']])
            repaired = t.mutate('maintenance', action='reindex_fts', confirmed=True)
            self.assertTrue(repaired['ok'], repaired)
            self.assertEqual(len(t.rows('SELECT * FROM mem_fts')), 1)

    def test_r2_damaged_migration_fts_refuses_without_losing_sources(self):
        with fixture(migrate=False) as t:
            t.legacy_db()
            with sqlite3.connect(t.db) as connection:
                connection.execute("INSERT INTO tasks(task_id,status,summary) VALUES('A','active','preserved wording')")
                connection.execute('CREATE TABLE mem_fts(wrong_column TEXT)')
            request = t.req(operation_id=str(uuid.uuid4()), confirmed=True, quiesced=True)
            result = t.core.execute('migrate_project', request)
            self.assertFalse(result['ok'], result)
            with sqlite3.connect(t.db) as connection:
                self.assertEqual(connection.execute('SELECT summary FROM tasks').fetchone()[0], 'preserved wording')
                self.assertEqual(connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '6')
                connection.execute('DROP TABLE mem_fts')
            retried = t.core.execute('migrate_project', request)
            self.assertTrue(retried['ok'], retried)

    def test_r2_worktree_change_during_prepare_refuses_new_ticket(self):
        with fixture() as t:
            other = t.module.Core(t.legacy, str(t.db), direct_io=True)
            request = t.req(operation_id=str(uuid.uuid4()), confirmed=True, worktree_id='WT-main', canonical_root=str(t.root), observed_commit='changed-while-preparing')
            seen = []

            def change(name, core, details):
                if name == 'prepare_snapshot_released' and not seen:
                    seen.append(other.execute('register_worktree', request))

            t.core.fault_hook = change
            result = t.core.execute('prepare_context', t.req(query='current worktree'))
            t.core.fault_hook = None
            self.assertTrue(seen and seen[0]['ok'], seen)
            self.assertFalse(result['ok'], result)
            self.assertFalse(result.get('data', {}).get('mutation_ready'), result)

    def test_r2_committed_receipts_replay_after_worktree_observation_change(self):
        with fixture() as t:
            ticket = t.prepare()['data']['context_id']
            request = t.req(operation_id=str(uuid.uuid4()), context_id=ticket, mutations=[t.mutation(record_id='A')])
            saved = t.core.execute('commit_memory', request)
            checkpoint_request = t.req(operation_id=str(uuid.uuid4()), payload=t.cp())
            checkpoint = t.core.execute('checkpoint_task', checkpoint_request)
            t.mutate('register_worktree', confirmed=True, worktree_id='WT-main', canonical_root=str(t.root), branch_ref='different')
            for operation, original, receipt in [('commit_memory', request, saved), ('checkpoint_task', checkpoint_request, checkpoint)]:
                result = t.core.execute(operation, original)
                self.assertTrue(result['replayed'], result)
                self.assertEqual(result['receipt_id'], receipt['receipt_id'])

    def test_r2_legacy_process_exit_contract_preserves_known_unknown_and_busy(self):
        script = '''import json,sys
sys.path.insert(0,sys.argv[1]);import memory_db
value=json.loads(sys.argv[2]);memory_db.execute_command=lambda args:value
memory_db.main(['unused.sqlite','upsert_task','--status','active','--summary','fixture'])
'''
        for label, value, expected in [
            ('refused', {'ok': False, 'commit_state': 'not_committed', 'error': {'code': 'STALE_RECORD'}}, 6),
            ('busy', {'ok': False, 'commit_state': 'not_committed', 'error': {'code': 'STORAGE_BUSY'}}, 2),
            ('unknown', {'ok': False, 'commit_state': 'unknown', 'error': {'code': 'COMMIT_UNKNOWN'}}, 9),
            ('saved', {'ok': True, 'commit_state': 'committed', 'durable_committed': True, 'warnings': [{'code': 'FOLLOW_UP_FAILED'}]}, 0),
            ('restore-incomplete', {'ok': False, 'commit_state': 'committed', 'durable_committed': True, 'error': {'code': 'RECOVERY_REQUIRED'}}, 6),
        ]:
            with self.subTest(outcome=label):
                value = dict(value, api_version=1)
                process = subprocess.run([sys.executable, '-B', '-c', script, str(SCRIPTS), json.dumps(value)], capture_output=True, text=True, timeout=15)
                self.assertEqual(process.returncode, expected, process.stderr)

    def test_r2_serialization_preserves_incomplete_restore_failure(self):
        adapter = load('r2_adapter_serialization', SCRIPTS / 'memory_v61_adapter.py')
        module = load('r2_core_serialization', SCRIPTS / 'memory_v61.py')
        value = {'api_version': 1, 'ok': False, 'commit_state': 'committed', 'durable_committed': True, 'continuity_committed': False,
                 'retry_safe': False, 'same_request_retry_safe': True, 'receipt_id': 'known', 'data': {'cannot_serialize': object()}}
        rendered = json.loads(adapter.serialize(module, value))
        self.assertFalse(rendered['ok'], rendered)
        self.assertTrue(rendered['durable_committed'])
        self.assertNotEqual(adapter.exit_code(rendered), 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
