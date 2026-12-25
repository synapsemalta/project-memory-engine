# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0: the person accepts, declines or retires a decision or rule in the control panel.

Disposable stores. Records are proposed by a chat (no approval) or accepted with the fixture's
explicit approval, exactly like a real save; the review runs through memory_v70_person_review with
a control panel session, as the panel server calls it. Checked: the new version and its approval,
the change event, the receipt and follow-up jobs, replay by operation ID, the compare-and-set on
what the person saw, the status rules, a copied memory refusing, the always-applies set following
the review, and that no route a model can use reaches the review.
"""
import importlib.util
import json
from pathlib import Path
import shutil
import uuid

from test_v620_m1 import M1Fixture, SCRIPTS


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REVIEW = load('pm700_review_under_test', 'memory_v70_person_review.py')
SESSION = 'a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d'


class PersonReviewTests(M1Fixture):
    for _name in [n for n in dir(M1Fixture) if n.startswith('test')]:   # only this file's tests run here
        locals()[_name] = None

    def seeded(self):
        f = self.fixture('local-direct', migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        c = f.core.execute('prepare_context', f.req(query='Seed', budget={'max_bytes': 65536}))
        self.assertTrue(c['ok'], c)
        proposed = [
            {'action': 'create', 'kind': 'decision', 'id': 'DEC-PROPOSED', 'expected_version': 0,
             'content': {'summary': 'Use pure black on OLED phones', 'body': 'Saves battery on OLED screens.'}},
            {'action': 'create', 'kind': 'constraint', 'id': 'RULE-PROPOSED', 'expected_version': 0,
             'content': {'summary': 'Shared links expire after 30 days', 'body': 'Unless renewed.'}},
            {'action': 'create', 'kind': 'decision', 'id': 'DEC-OTHER', 'expected_version': 0,
             'content': {'summary': 'Add a diary study', 'body': 'Two weeks of short daily notes.'}}]
        saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()), context_id=c['data']['context_id'],
                                                      mutations=proposed))
        self.assertTrue(saved['ok'], saved)
        f.core.approval_attestor = lambda mutation, actor: {
            'approved': True, 'actor': 'synthetic fixture human', 'source_ref': 'fixture:explicit-seed'}
        c = f.core.execute('prepare_context', f.req(query='Seed', budget={'max_bytes': 65536}))
        accepted = [{'action': 'create', 'kind': 'decision', 'id': 'DEC-ACCEPTED', 'expected_version': 0, 'status': 'accepted',
                     'content': {'summary': 'Sync merges by paragraph', 'body': 'The newer paragraph wins.'}}]
        saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()), context_id=c['data']['context_id'],
                                                      mutations=accepted))
        self.assertTrue(saved['ok'], saved)
        f.core.approval_attestor = None
        migrated = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(migrated['ok'], migrated)
        return f

    def head(self, f, kind, record_id):
        row = self.query(f, 'SELECT * FROM pm_records WHERE kind=? AND record_id=?', (kind, record_id))[0]
        payload = json.loads(self.query(f, 'SELECT payload_json FROM pm_versions WHERE kind=? AND record_id=? AND version=?',
                                        (kind, record_id, row['current_version']))[0]['payload_json'])
        return row, payload

    def store_identity(self, f):
        meta = {r['key']: r['value'] for r in self.query(f, 'SELECT key, value FROM meta')}
        return meta['pm_project_id'], meta['pm_store_epoch']

    def review(self, f, kind, record_id, action, *, db=None, operation_id=None, reason=None, version=None, sha=None):
        row, _ = self.head(f, kind, record_id)
        project_id, epoch = self.store_identity(f)
        core = REVIEW.prepare_core(f.module, f.legacy, db or f.db)
        return REVIEW.review(core, f.module, kind=kind, record_id=record_id,
                             expected_version=row['current_version'] if version is None else version,
                             expected_sha256=row['payload_sha256'] if sha is None else sha, action=action,
                             operation_id=operation_id or str(uuid.uuid4()), project_id=project_id, store_epoch=epoch,
                             session=SESSION, actor='alex', reason=reason)

    def test_accepting_a_proposed_decision_records_the_persons_approval(self):
        f = self.seeded()
        before, _ = self.head(f, 'decision', 'DEC-PROPOSED')
        self.assertEqual((before['status'], before['required_candidate']), ('proposed', 0))
        operation = str(uuid.uuid4())
        out = self.review(f, 'decision', 'DEC-PROPOSED', 'accept', operation_id=operation)
        self.assertFalse(out['replayed'])
        row, payload = self.head(f, 'decision', 'DEC-PROPOSED')
        self.assertEqual((row['status'], row['authority'], row['required_candidate']), ('accepted', 'accepted', 1))
        self.assertEqual(row['current_version'], before['current_version'] + 1)
        self.assertEqual(payload['content']['summary'], 'Use pure black on OLED phones')
        approval = payload['provenance']['approval_attestation']
        self.assertEqual(approval, {'approved': True, 'actor': 'alex', 'method': 'control_panel', 'action': 'accept',
                                    'source_ref': 'control-panel:' + SESSION + ':' + operation})
        self.assertEqual(payload['provenance']['trust'], 'adapter_attested')
        version = self.query(f, 'SELECT * FROM pm_versions WHERE kind=? AND record_id=? AND version=?',
                             ('decision', 'DEC-PROPOSED', row['current_version']))[0]
        self.assertEqual(json.loads(version['author_json']),
                         {'host_session_key': 'panel:' + SESSION, 'agent_id': 'person', 'task_run_id': None})
        receipt = self.query(f, 'SELECT * FROM pm_commits WHERE receipt_id=?', (out['receipt_id'],))[0]
        self.assertEqual((receipt['operation_type'], receipt['task_run_id']), ('person_review', None))
        change = self.query(f, 'SELECT * FROM pm_changes WHERE receipt_id=?', (out['receipt_id'],))
        self.assertEqual([(c['action'], c['record_id'], c['required_impact']) for c in change], [('accepted', 'DEC-PROPOSED', 1)])
        jobs = self.query(f, 'SELECT kind, state FROM pm_jobs WHERE receipt_id=? ORDER BY kind', (out['receipt_id'],))
        self.assertEqual([j['kind'] for j in jobs], ['embedding', 'projection_refresh'])
        self.assertEqual(out['record']['payload_sha256'], row['payload_sha256'])
        # The same click again: the same result, nothing new written.
        again = self.review(f, 'decision', 'DEC-PROPOSED', 'accept', operation_id=operation,
                            version=before['current_version'], sha=before['payload_sha256'])
        self.assertTrue(again['replayed'])
        self.assertEqual(again['receipt_id'], out['receipt_id'])
        self.assertEqual(len(self.query(f, "SELECT * FROM pm_commits WHERE operation_type='person_review'")), 1)
        with self.assertRaises(REVIEW.ReviewError) as caught:
            self.review(f, 'decision', 'DEC-OTHER', 'accept', operation_id=operation)
        self.assertEqual(caught.exception.code, 'IDEMPOTENCY_KEY_REUSE')

    def test_declining_and_retiring(self):
        f = self.seeded()
        self.review(f, 'constraint', 'RULE-PROPOSED', 'decline')
        row, payload = self.head(f, 'constraint', 'RULE-PROPOSED')
        self.assertEqual((row['status'], row['required_candidate']), ('rejected', 0))
        self.assertEqual(payload['provenance']['approval_attestation']['action'], 'decline')
        out = self.review(f, 'decision', 'DEC-ACCEPTED', 'retire', reason='We moved to whole-note sync.')
        row, payload = self.head(f, 'decision', 'DEC-ACCEPTED')
        self.assertEqual((row['status'], row['required_candidate']), ('deleted', 0))
        self.assertIsNotNone(row['deleted_at_ms'])
        self.assertEqual(payload['reason'], 'We moved to whole-note sync.')
        self.assertEqual([c['action'] for c in self.query(f, 'SELECT * FROM pm_changes WHERE receipt_id=?', (out['receipt_id'],))],
                         ['deleted'])
        self.assertEqual([j['kind'] for j in self.query(f, 'SELECT kind FROM pm_jobs WHERE receipt_id=?', (out['receipt_id'],))],
                         ['projection_refresh'])
        history = self.query(f, 'SELECT version FROM pm_versions WHERE record_id=? ORDER BY version', ('DEC-ACCEPTED',))
        self.assertEqual(len(history), 2, 'the history stays')
        self.review(f, 'decision', 'DEC-OTHER', 'accept')
        out = self.review(f, 'decision', 'DEC-OTHER', 'retire', reason='   ')
        self.assertEqual(self.head(f, 'decision', 'DEC-OTHER')[1]['reason'], REVIEW.DEFAULT_REASON)

    def test_the_status_rules(self):
        f = self.seeded()
        for kind, record_id, action, code in [('decision', 'DEC-ACCEPTED', 'accept', 'NOT_PROPOSED'),
                                              ('decision', 'DEC-ACCEPTED', 'decline', 'NOT_PROPOSED'),
                                              ('decision', 'DEC-PROPOSED', 'retire', 'NOT_OPERATIVE')]:
            with self.subTest(action=action, record=record_id):
                with self.assertRaises(REVIEW.ReviewError) as caught:
                    self.review(f, kind, record_id, action)
                self.assertEqual(caught.exception.code, code)
        with self.assertRaises(REVIEW.ReviewError) as caught:
            self.review(f, 'decision', 'DEC-PROPOSED', 'accept', reason='no reasons on accept')
        self.assertEqual(caught.exception.code, 'VALIDATION_ERROR')
        self.assertEqual(self.query(f, "SELECT * FROM pm_commits WHERE operation_type='person_review'"), [])

    def test_only_what_the_person_saw_can_change(self):
        f = self.seeded()
        row, _ = self.head(f, 'decision', 'DEC-PROPOSED')
        before = self.sqlstate(f)
        for change in ({'version': row['current_version'] + 1}, {'sha': '0' * 64}):
            with self.subTest(change=change):
                with self.assertRaises(REVIEW.ReviewError) as caught:
                    self.review(f, 'decision', 'DEC-PROPOSED', 'accept', **change)
                self.assertEqual(caught.exception.code, 'STALE_RECORD')
        self.assertEqual(before, self.sqlstate(f), 'nothing was written')

    def test_a_copied_memory_never_changes(self):
        f = self.seeded()
        copy_root = Path(str(f.root) + '-copy')
        shutil.copytree(f.root, copy_root)
        self.addCleanup(shutil.rmtree, copy_root, True)
        with self.assertRaises(Exception) as caught:
            self.review(f, 'decision', 'DEC-PROPOSED', 'accept', db=copy_root / 'project_memory' / 'memory.sqlite')
        self.assertEqual(getattr(caught.exception, 'code', None), 'SCOPE_MISMATCH')
        self.assertEqual(self.head(f, 'decision', 'DEC-PROPOSED')[0]['status'], 'proposed')

    def test_a_store_in_the_middle_of_a_restore_or_an_update_never_takes_a_review(self):
        f = self.seeded()
        runtime = f.memory / 'runtime'

        def sealed(body):
            body = dict(body)
            body['integrity_sha256'] = f.module.digest(body)
            return json.dumps(body)
        restore = runtime / 'restore-v8.json'
        restore.write_text(sealed({'stage': 3, 'restore_id': str(uuid.uuid4())}), encoding='utf-8')
        before = self.sqlstate(f)
        with self.assertRaises(REVIEW.ReviewError) as caught:
            self.review(f, 'decision', 'DEC-PROPOSED', 'accept')
        self.assertEqual(caught.exception.code, 'RECOVERY_REQUIRED')
        self.assertEqual(before, self.sqlstate(f), 'nothing was written')
        restore.write_text(sealed({'stage': 6, 'restore_id': str(uuid.uuid4())}), encoding='utf-8')   # finished: no reason to refuse
        self.review(f, 'decision', 'DEC-OTHER', 'decline')
        restore.unlink()
        migration = runtime / 'migration-v8.json'
        kept = migration.read_bytes()
        body = json.loads(kept)
        body.pop('integrity_sha256')
        body['stage'] = 5
        migration.write_text(sealed(body), encoding='utf-8')
        before = self.sqlstate(f)
        with self.assertRaises(REVIEW.ReviewError) as caught:
            self.review(f, 'decision', 'DEC-PROPOSED', 'accept')
        self.assertEqual(caught.exception.code, 'RECOVERY_REQUIRED')
        self.assertEqual(before, self.sqlstate(f), 'nothing was written')
        migration.write_bytes(kept)
        self.assertFalse(self.review(f, 'decision', 'DEC-PROPOSED', 'accept')['replayed'])

    def test_the_always_applies_set_follows_the_review(self):
        f = self.seeded()
        core = REVIEW.prepare_core(f.module, f.legacy, f.db)
        project_id, _ = self.store_identity(f)

        def required():
            with core.connection(maintenance=True) as conn:
                _, items, _ = core._required(conn, {'project_id': project_id, 'level': 'project'})
            return sorted(item['id'] for item in items)
        self.assertEqual(required(), ['DEC-ACCEPTED'])
        self.review(f, 'decision', 'DEC-PROPOSED', 'accept')
        self.assertEqual(required(), ['DEC-ACCEPTED', 'DEC-PROPOSED'])
        self.review(f, 'decision', 'DEC-ACCEPTED', 'retire')
        self.assertEqual(required(), ['DEC-PROPOSED'])

    def test_the_background_run_refreshes_the_index_after_a_review(self):
        import os
        from unittest import mock
        f = self.seeded()
        out = self.review(f, 'decision', 'DEC-PROPOSED', 'accept')
        background = load('pm700_background_under_test', 'memory_v65_background.py')
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_BACKGROUND': '1'}):
            result = background.drain(str(f.memory), seconds=20)
        self.assertEqual(result, 'done')
        jobs = self.query(f, "SELECT state FROM pm_jobs WHERE receipt_id=? AND kind='projection_refresh'", (out['receipt_id'],))
        self.assertEqual(jobs, [{'state': 'succeeded'}])
        self.assertIn('Use pure black on OLED phones', (f.memory / 'INDEX.md').read_text(encoding='utf-8'))

    def test_no_route_a_model_can_use_reaches_the_review(self):
        f = self.seeded()
        project_id, epoch = self.store_identity(f)
        out = f.core.execute('person_review', {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
                                               'project_id': project_id, 'store_epoch': epoch,
                                               'host_session_key': 'codex:chat', 'agent_id': 'root'})
        self.assertFalse(out['ok'], out)
        self.assertEqual(self.query(f, "SELECT * FROM pm_commits WHERE operation_type='person_review'"), [])
        root = SCRIPTS.parents[2]
        for server in root.glob('*-plugin-folder/project-memory/mcp-server/project_memory_server.py'):
            self.assertNotIn('person_review', server.read_text(encoding='utf-8'), server)
        self.assertNotIn('person_review', (SCRIPTS / 'memory_v61_adapter.py').read_text(encoding='utf-8'))
        self.assertNotIn('person_review', f.module.OP_FIELDS)
        self.assertNotIn('person_review', f.module.API2_OPS)
