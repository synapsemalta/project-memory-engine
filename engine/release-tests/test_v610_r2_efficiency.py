# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Derived-work reuse and an independent required-selector reference model."""
import json
import random
import unittest
from unittest import mock

from test_v610_r2 import fixture


def oracle_applies(record, query):
    # Deliberately independent of Core._scope_matches / _required_candidate.
    if record['status'] != 'accepted':
        return False
    scope = record['scope']
    if scope['project_id'] != query['project_id']:
        return False
    if scope['level'] == 'project':
        return True
    for axis in ('task_id', 'worktree_id', 'branch_ref', 'topic_keys'):
        a, b = scope.get(axis), query.get(axis)
        if a and b:
            a = set(a) if isinstance(a, list) else {a}
            b = set(b) if isinstance(b, list) else {b}
            if a.isdisjoint(b):
                return False
    left, right = scope.get('path_prefixes'), query.get('path_prefixes')
    if left and right:
        paths = lambda values: [tuple(x.split('/')) if x else () for x in values]
        if not any(a[:len(b)] == b or b[:len(a)] == a for a in paths(left) for b in paths(right)):
            return False
    return True


class EfficiencyRegressionTests(unittest.TestCase):
    def test_r2_delta_budget_refuses_without_losing_concurrent_receipt_groups(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile), fixture(profile) as t:
                prepared = t.prepare()
                # Four other writers can finish their ten-item batches between
                # a reader's prepare and changes calls. Reproduce that ordering
                # deterministically, without relying on thread scheduling.
                expected = set()
                for lane in range(4):
                    batch = [t.mutation(record_id=f'LANE-{lane}-{i}') for i in range(10)]
                    expected.update(item['id'] for item in batch)
                    result = t.commit(batch)
                    self.assertTrue(result['ok'], result)
                args = t.req(cursor=prepared['data']['cursor'], context_id=prepared['data']['context_id'])
                before = t.rows('SELECT * FROM pm_changes ORDER BY change_id')
                small = t.core.execute('memory_changes', args)
                self.assertFalse(small['ok'], small)
                self.assertEqual(small['error']['code'], 'CONTEXT_INCOMPLETE')
                self.assertIsNone(small['data']['context_id'])
                self.assertEqual(before, t.rows('SELECT * FROM pm_changes ORDER BY change_id'))
                large = t.core.execute('memory_changes', dict(args, budget={'max_bytes':262144}))
                self.assertTrue(large['ok'], large)
                events = large['data']['changes']
                self.assertEqual({item['id'] for item in events if item['kind'] == 'task'}, expected)
                self.assertEqual(len({item['sequence'] for item in events}), len(events))
                self.assertFalse(large['data']['has_more'])
                self.assertTrue(large['data']['mutation_ready'])
                self.assertEqual(before, t.rows('SELECT * FROM pm_changes ORDER BY change_id'))

    def test_r2_duplicate_jobs_reuse_current_vector_without_provider_call(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile), fixture(profile) as t:
                calls = []
                t.enable_provider(lambda texts, *args: calls.append(texts) or [[1.0, 0.5, 0.25] for _ in texts])
                t.commit([t.mutation(record_id='A')])
                t.mutate('request_backfill', confirmed=True, provider_permission=True, refs=[{'kind':'task','id':'A','version':1}])
                calls.clear()
                t.worker()
                self.assertEqual(len(calls), 1)
                canonical = t.rows('SELECT * FROM pm_vectors')
                t.mutate('request_backfill', confirmed=True, provider_permission=True, refs=[{'kind':'task','id':'A','version':1}])
                t.worker()
                self.assertEqual(len(calls), 1)
                self.assertEqual(t.rows('SELECT * FROM pm_vectors'), canonical)
                results = [json.loads(x['result_json']) for x in t.rows("SELECT result_json FROM pm_jobs WHERE kind='embedding'")]
                self.assertEqual(sum(x.get('reused_current_vector', False) for x in results), 2)

    def test_r2_projection_jobs_coalesce_and_edited_output_is_repaired(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile), fixture(profile) as t:
                for index in range(3):
                    t.commit([t.mutation(record_id='A'+str(index))])
                jobs = t.rows("SELECT job_id FROM pm_jobs WHERE kind='projection_refresh' ORDER BY job_id")
                with mock.patch.object(t.legacy, 'render_index_projection', wraps=t.legacy.render_index_projection) as render:
                    first = t.core._run_job(t.core._claim_job('first', [jobs[0]['job_id']]))
                    self.assertEqual(first['state'], 'succeeded')
                    second = t.core._run_job(t.core._claim_job('second', [jobs[1]['job_id']]))
                    self.assertTrue(second['result']['reused_current_projection'])
                    self.assertEqual(render.call_count, 1)
                    (t.memory/'INDEX.md').write_text('externally damaged projection')
                    third = t.core._run_job(t.core._claim_job('third', [jobs[2]['job_id']]))
                    self.assertEqual(third['state'], 'succeeded')
                    self.assertEqual(render.call_count, 2)
                text = (t.memory/'INDEX.md').read_text()
                for index in range(3):
                    self.assertIn('A'+str(index), text)
                t.worker()
                self.assertEqual({r['state'] for r in t.rows("SELECT state FROM pm_jobs WHERE kind='projection_refresh'")}, {'succeeded'})

    def test_r2_reuse_does_not_publish_obsolete_source_or_provider(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile), fixture(profile) as t:
                t.enable_provider()
                t.commit([t.mutation(record_id='A')]);t.worker()
                t.mutate('request_backfill', confirmed=True, provider_permission=True, refs=[{'kind':'task','id':'A','version':1}])
                old = t.rows("SELECT job_id FROM pm_jobs WHERE kind='embedding' AND state='queued'")[0]['job_id']
                t.commit([{'action':'update','kind':'task','id':'A','expected_version':1,'content':{'summary':'New source'}}])
                result = t.core._run_job(t.core._claim_job('obsolete', [old]))
                self.assertEqual(result['state'], 'obsolete')
                t.worker()
                path = t.memory/'config.yaml'
                path.write_text(path.read_text().replace('mode: auto','mode: auto\n  model: different-provider'))
                t.mutate('request_backfill', confirmed=True, provider_permission=True, refs=[{'kind':'task','id':'A','version':2}])
                calls = []
                t.core.provider = lambda texts,*args: calls.append(texts) or [[0.25,0.75,0.5] for _ in texts]
                t.worker()
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(t.rows('SELECT * FROM pm_vectors WHERE record_version=2')), 2)

    def test_r2_randomized_selector_matches_independent_scope_status_oracle(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile, seed=610), fixture(profile) as t:
                t.approve();rng = random.Random(610);project = t.identity['project_id']
                def scope():
                    level = rng.choice(['project','task','worktree','branch'])
                    value = {'project_id':project,'level':level}
                    if level == 'task':value['task_id'] = rng.choice(['TASK-A','OTHER'])
                    if level in ('worktree','branch'):value['worktree_id'] = rng.choice(['WT-main','WT-other'])
                    if level == 'branch':value['branch_ref'] = rng.choice(['refs/heads/A','refs/heads/B'])
                    value['path_prefixes'] = rng.choice([[],['src'],['src/api'],['src2'],['']])
                    value['topic_keys'] = rng.choice([[],['memory'],['queue'],['memory','queue']])
                    return value
                records = {str(i):{'scope':scope(),'status':rng.choice(['accepted','proposed','rejected']), 'version':1} for i in range(32)}
                saved = t.commit([t.mutation('constraint',key,scope=value['scope'],status=value['status'],content={'summary':'Rule '+key,'body':'Complete rule '+key+' Ω '*40}) for key,value in records.items()])
                self.assertTrue(saved['ok'],saved)
                for phase in range(5):
                    for _ in range(40):
                        query = scope()
                        with t.core.connection() as connection:
                            _, items, _ = t.core._required(connection,query)
                        expected = {key for key,value in records.items() if oracle_applies(value,query)}
                        self.assertEqual({x['id'] for x in items},expected,(phase,query))
                        for item in items:
                            self.assertEqual(item['version'],records[item['id']]['version'])
                            self.assertEqual(item['content']['body'],'Complete rule '+item['id']+' Ω '*40)
                    changes = []
                    for key in rng.sample(list(records),8):
                        value = records[key];new_scope = scope();status = rng.choice(['accepted','proposed','rejected','deleted'])
                        changes.append({'action':'delete' if status=='deleted' else 'update','kind':'constraint','id':key,'expected_version':value['version'],'scope':new_scope,'status':status,**({'reason':'oracle tombstone transition'} if status=='deleted' else {})})
                        value.update(scope=new_scope,status=status,version=value['version']+1)
                    result = t.commit(changes);self.assertTrue(result['ok'],result)
