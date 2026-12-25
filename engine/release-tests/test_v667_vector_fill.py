# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.7 (F47, F28): search vectors for every saved record. Disposable stores only.

F47 (found in a snapshot copy of a real project): the
1,188 records an upgrade carried over from the older store (956 steps, 115 files, 89 tasks,
62 decisions) had keyword entries but no search vectors, so search by meaning could not find
any of them; only the 162 records saved since had one. F28: a vector carries its model's
fingerprint, so after a model change no saved record matched until it was embedded again.
memory_v65_vector_fill gives each record a vector from the current model, newest first,
publishing each with a finished embedding job under one Setup receipt.
"""
import contextlib
import json
import sqlite3
import uuid

import test_saved_search as saved_cases
import test_v610_migration as migration_cases
import test_v620_m1 as m1_cases

MODEL_A = 'fixture-embed-a'
MODEL_B = 'fixture-embed-b'


def authorize(conn):
    """A plain connection standing in for another writer (the store's write guards ask these)."""
    conn.create_function('pm_write_authorized', 0, lambda: 1)
    conn.create_function('pm_writer_api_version', 0, lambda: 2)
    conn.create_function('pm_maintenance_authorized', 0, lambda: 1)


def meaning(texts, identity, timeout):
    """Brass and trumpets share a meaning; invoices do not. Model B adds one dimension."""
    out = []
    for text in texts:
        low = text.lower()
        vector = [1.0, 0.0, 0.1] if ('brass' in low or 'trumpet' in low) else [0.0, 1.0, 0.1]
        if identity['model_id'] == MODEL_B:
            vector = vector + [0.2]
        out.append(vector)
    return out


class VectorFillTests(m1_cases.M1Fixture):
    search_request = saved_cases.SavedSearchTests.search_request
    search = saved_cases.SavedSearchTests.search

    def imported(self, profile='local-direct', *, steps=24, decisions=6, model=MODEL_A, provider=meaning):
        """An upgraded project: older-store rows imported by migrate_project, then the API-2 store."""
        f = migration_cases.StoreFixture(); f.setUp(); self.addCleanup(f.doCleanups)
        f.core.explicit_direct = profile == 'local-direct'
        f.legacy_db()
        with contextlib.closing(sqlite3.connect(f.db)) as c:
            c.execute("INSERT INTO sessions VALUES('S','2020-01-01',NULL,NULL)")
            for n in range(steps):
                topic = 'brass section rehearsal' if n % 3 == 0 else 'catering invoice'
                c.execute('INSERT INTO steps(step_id,ts,session_id,type,summary,details) VALUES(?,?,?,?,?,?)',
                          (f'STEP-{n:02d}', f'2020-01-{n % 28 + 1:02d}T10:00:00Z', 'S', 'note',
                           f'Step {n} on the {topic}', f'Details {n}'))
            for n in range(decisions):
                c.execute('INSERT INTO decisions(decision_id,status,summary,rationale,tags) VALUES(?,?,?,?,?)',
                          (f'DEC-{n:02d}', 'accepted', f'Decision {n} on the catering invoice', 'Kept', 'fixture'))
            c.commit()
        f.migrate()
        f.identity2 = {k: f.identity[k] for k in ('project_id', 'store_epoch', 'host_session_key', 'agent_id')}
        r = f.core.execute('migrate_project', {'api_version': 2, 'request_id': str(uuid.uuid4()),
            'operation_id': str(uuid.uuid4()), **f.identity2, 'confirmed': True, 'quiesced': True, 'deadline_ms': 30000})
        self.assertTrue(r['ok'], r)
        self.use_model(f, model)
        f.core.provider = provider
        f.fill_module = f.module.load_module('pm65_vector_fill', 'memory_v65_vector_fill.py')
        f.expected = steps + decisions
        return f

    def use_model(self, f, model, *, mode='auto'):
        (f.memory / 'config.yaml').write_text(f'embeddings:\n  mode: {mode}\n  model: "{model}"\n')

    def setup_core(self, f, provider=meaning):
        # What Setup opens (activate.core_for): a fresh core on the same store.
        return f.module.Core(f.legacy, str(f.db), direct_io=f.core.explicit_direct, provider=provider)

    def vectors(self, f, model=None):
        sql = 'SELECT kind,record_id,model_id,job_id FROM pm_vectors'
        return self.query(f, sql + ' WHERE model_id=?', (model,)) if model else self.query(f, sql)

    def found(self, f, query):
        f.identity2['host_session_key'] = 'codex:unbound-read-chat'
        result = self.search(f, query=query, intent='conceptual')
        self.assertTrue(result['ok'], result)
        f.identity2['host_session_key'] = f.identity['host_session_key']
        return {item['id'] for item in result['data']['relevant']}

    def test_records_an_upgrade_imported_become_findable_by_meaning(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile):
                f = self.imported(profile)
                self.assertEqual(self.vectors(f), [])
                before = f.fill_module.coverage(self.setup_core(f))
                self.assertEqual((before['records'], before['searchable'], before['missing']), (f.expected, 0, f.expected))
                self.assertIn('found by keywords only', before['line'])
                # Trumpets share no word with the brass steps: before the fill nothing is found.
                self.assertFalse({i for i in self.found(f, 'trumpet players') if i.startswith('STEP-')})
                result = f.fill_module.fill(self.setup_core(f), batch=5)
                self.assertEqual((result['state'], result['published'], result['skipped']), ('complete', f.expected, 0), result)
                after = f.fill_module.coverage(self.setup_core(f))
                self.assertEqual((after['searchable'], after['missing']), (f.expected, 0))
                self.assertTrue(after['line'].startswith(f'All {f.expected} saved notes'), after['line'])
                hits = {i for i in self.found(f, 'trumpet players') if i.startswith('STEP-')}
                self.assertEqual(hits, {f'STEP-{n:02d}' for n in range(0, 24, 3)})

    def test_the_health_report_says_how_many_notes_meaning_can_find(self):
        f = self.imported()
        def report():
            out = f.core.execute('health_status', {'api_version': 2, 'request_id': str(uuid.uuid4()),
                'project_id': f.identity2['project_id'], 'store_epoch': f.identity2['store_epoch'],
                'host_session_key': 'codex:health', 'agent_id': 'root'})
            self.assertTrue(out['ok'], out)
            return out['data']['report']['search']
        before = report()
        self.assertEqual((before['notes'], before['notes_with_vector']), (f.expected, 0))
        self.assertIn(f'About 0 of {f.expected} saved notes can be found by meaning', before['line'])
        self.assertIn('Install / update', before['line'])
        f.fill_module.fill(self.setup_core(f))
        after = report()
        self.assertEqual(after['notes_with_vector'], f.expected)
        self.assertIn(f'Every saved note ({f.expected}) can be found by meaning.', after['line'])

    def test_each_vector_has_a_finished_job_under_one_setup_receipt(self):
        f = self.imported()
        result = f.fill_module.fill(self.setup_core(f), batch=7)
        receipts = self.query(f, "SELECT * FROM pm_commits WHERE operation_type='maintenance'")
        self.assertEqual([r['receipt_id'] for r in receipts], [result['receipt_id']])
        manifest = json.loads(receipts[0]['validation_manifest_json'])
        self.assertEqual((manifest['setup_maintenance'], manifest['action']), (True, 'fill_search_vectors'))
        self.assertIsNone(receipts[0]['task_run_id'])
        self.assertEqual(json.loads(receipts[0]['result_json'])['data']['published'], f.expected)
        jobs = {j['job_id']: j for j in self.query(f, "SELECT * FROM pm_jobs WHERE kind='embedding'")}
        self.assertEqual(len(jobs), f.expected)
        for vector in self.vectors(f):
            job = jobs[vector['job_id']]
            self.assertEqual((job['state'], job['receipt_id']), ('succeeded', result['receipt_id']))
            target = json.loads(job['target_json'])
            self.assertEqual((target['kind'], target['id'], target['provider']['model_id']),
                             (vector['kind'], vector['record_id'], MODEL_A))
        # A worker finds nothing left to do, and nothing became obsolete.
        self.assertEqual(self.query(f, "SELECT COUNT(*) AS n FROM pm_jobs WHERE state NOT IN ('succeeded')")[0]['n'],
                         len(self.query(f, "SELECT job_id FROM pm_jobs WHERE kind!='embedding' AND state!='succeeded'")))

    def test_a_stopped_run_keeps_its_work_and_the_next_run_continues(self):
        f = self.imported()
        calls = []
        first = f.fill_module.fill(self.setup_core(f), batch=4, stop=lambda: len(calls) >= 2,
                                   progress=lambda p: calls.append(p) if p['state'] == 'filling' else None)
        self.assertEqual((first['state'], first['published']), ('stopped', 8), first)
        self.assertEqual(len(self.vectors(f)), 8)
        second = f.fill_module.fill(self.setup_core(f), batch=10)
        self.assertEqual((second['state'], second['published'], second['already_searchable']),
                         ('complete', f.expected - 8, 8), second)
        third = f.fill_module.fill(self.setup_core(f))
        self.assertEqual((third['state'], third['to_fill'], third['receipt_id']), ('complete', 0, None), third)
        self.assertEqual(len(self.query(f, "SELECT * FROM pm_commits WHERE operation_type='maintenance'")), 2)

    def test_newest_records_are_filled_first(self):
        f = self.imported()
        with contextlib.closing(sqlite3.connect(f.db)) as c:
            authorize(c)
            c.execute("UPDATE pm_records SET updated_at_ms=updated_at_ms+100000 WHERE record_id IN ('STEP-05','STEP-07')")
            c.commit()
        f.fill_module.fill(self.setup_core(f), limit=2)
        self.assertEqual({v['record_id'] for v in self.vectors(f)}, {'STEP-05', 'STEP-07'})

    def test_a_record_changed_while_the_model_ran_is_left_to_its_own_save(self):
        f = self.imported(steps=6, decisions=0)
        def provider(texts, identity, timeout):
            with contextlib.closing(sqlite3.connect(f.db)) as c:
                authorize(c)
                c.execute("UPDATE pm_records SET deleted_at_ms=1 WHERE record_id='STEP-02'")
                c.commit()
            return meaning(texts, identity, timeout)
        result = f.fill_module.fill(self.setup_core(f, provider))
        self.assertEqual((result['published'], result['skipped']), (5, 1), result)
        self.assertNotIn('STEP-02', {v['record_id'] for v in self.vectors(f)})

    def test_a_model_switch_keeps_the_old_vectors_and_switching_back_needs_nothing(self):
        f = self.imported()
        f.fill_module.fill(self.setup_core(f))
        self.use_model(f, MODEL_B)
        switched = f.fill_module.coverage(self.setup_core(f))
        self.assertEqual((switched['model'], switched['searchable'], switched['other_model_vectors']),
                         (MODEL_B, 0, {MODEL_A: f.expected}))
        result = f.fill_module.fill(self.setup_core(f))
        self.assertEqual(result['published'], f.expected)
        self.assertEqual(len(self.vectors(f, MODEL_A)), f.expected)
        self.assertEqual(len(self.vectors(f, MODEL_B)), f.expected)
        self.assertIn('STEP-03', self.found(f, 'trumpet players'))
        self.use_model(f, MODEL_A)
        back = f.fill_module.coverage(self.setup_core(f))
        self.assertEqual((back['searchable'], back['missing']), (f.expected, 0))
        self.assertEqual(f.fill_module.fill(self.setup_core(f))['to_fill'], 0)

    def test_a_busy_store_keeps_what_is_done_and_counts_only_committed_work(self):
        f = self.imported()
        real = f.fill_module._write_batch
        calls = []

        def busy(core, g, *args):
            calls.append(1)
            if len(calls) == 2:
                raise g['PMError']('STORAGE_BUSY', 'Request deadline exhausted.')
            return real(core, g, *args)
        f.fill_module._write_batch = busy
        try:
            result = f.fill_module.fill(self.setup_core(f), batch=5)
        finally:
            f.fill_module._write_batch = real
        self.assertEqual((result['state'], result['published']), ('storage_busy', 5), result)
        self.assertEqual(len(self.vectors(f)), 5)
        again = f.fill_module.fill(self.setup_core(f), batch=50)
        self.assertEqual((again['state'], again['published']), ('complete', f.expected - 5))

    def test_an_unavailable_model_writes_nothing(self):
        f = self.imported()
        before = self.sqlstate(f)
        for answer in (None, [], [[float('nan'), 0.0, 1.0]] * 8, [[1.0, 0.0]] * 7 + [[1.0, 0.0, 0.0]]):
            with self.subTest(answer=str(answer)[:40]):
                result = f.fill_module.fill(self.setup_core(f, lambda texts, identity, timeout, a=answer: a), batch=8)
                self.assertEqual((result['state'], result['published'], result['receipt_id']),
                                 ('model_unavailable', 0, None), result)
                self.assertEqual(self.sqlstate(f), before)

    def test_a_model_changed_during_the_run_publishes_nothing_for_the_old_one(self):
        f = self.imported()
        def provider(texts, identity, timeout):
            self.use_model(f, MODEL_B)
            return meaning(texts, identity, timeout)
        before = self.sqlstate(f)
        result = f.fill_module.fill(self.setup_core(f, provider))
        self.assertEqual((result['state'], result['published']), ('configuration_changed', 0), result)
        self.assertEqual(self.sqlstate(f), before)

    def test_search_by_meaning_switched_off_is_left_alone(self):
        f = self.imported()
        self.use_model(f, MODEL_A, mode='off')
        before = self.sqlstate(f)
        self.assertEqual(f.fill_module.fill(self.setup_core(f))['state'], 'off')
        self.assertIn('off for this project', f.fill_module.coverage(self.setup_core(f))['line'])
        self.assertEqual(self.sqlstate(f), before)

    def test_a_new_models_cutoff_lets_through_the_same_share_of_pairs(self):
        import random
        generator = random.Random(4)
        base = {}
        def model_a(texts, identity, timeout):
            return [base.setdefault(t, [generator.uniform(-1, 1) for _ in range(6)]) for t in texts]
        def model_b(texts, identity, timeout):
            # Every pair is more alike under B (one shared direction added), in the same order.
            return [[x * 0.6 for x in base[t]] + [1.4] for t in texts]
        f = self.imported(steps=60, decisions=0, provider=model_a)
        f.fill_module.fill(self.setup_core(f, model_a))
        previous = self.setup_core(f, model_a)
        f.fill_module.ready(previous, 5)
        old_identity = previous._provider_identity()
        self.use_model(f, MODEL_B)
        f.fill_module.fill(self.setup_core(f, model_b))
        calibrated = f.fill_module.calibrate_cutoff(self.setup_core(f, model_b), old_identity, 0.45)
        self.assertEqual(calibrated['records_compared'], 60)
        self.assertGreater(calibrated['cutoff'], 0.6, calibrated)
        # Against itself a model keeps (about) its own cut-off.
        self.use_model(f, MODEL_A)
        same = f.fill_module.calibrate_cutoff(self.setup_core(f, model_a), old_identity, 0.45)
        self.assertLess(abs(same['cutoff'] - 0.45), 0.05, same)
        # Too few records with both models: no calibration, the model's own default applies.
        g = self.imported(steps=10, decisions=0)
        g.fill_module.fill(self.setup_core(g))
        h = self.setup_core(g); g.fill_module.ready(h, 5); identity_a = h._provider_identity()
        self.use_model(g, MODEL_B); g.fill_module.fill(self.setup_core(g))
        self.assertIsNone(g.fill_module.calibrate_cutoff(self.setup_core(g), identity_a, 0.45))


class SearchModelSettingsTests(m1_cases.M1Fixture):
    """F28, F31, F34: per-model cut-off, the question instruction, keep-alive by memory."""

    def store(self):
        f = migration_cases.StoreFixture(); f.setUp(); self.addCleanup(f.doCleanups)
        return f, f.legacy

    def config(self, f, body):
        (f.memory / 'config.yaml').write_text('embeddings:\n' + body)
        return f.legacy.embed_config(str(f.memory))

    def test_each_model_has_its_own_cutoff_unless_the_project_sets_one(self):
        f, L = self.store()
        L.MODEL_PROFILES['qwen3-embedding:4b'] = dict(L.MODEL_PROFILES['qwen3-embedding:4b'], vector_min_cos=0.52)
        self.assertEqual(self.config(f, '  model: "qwen3-embedding:4b"\n')['vector_min_cos'], 0.52)
        self.assertEqual(self.config(f, '  model: "qwen3-embedding:0.6b"\n')['vector_min_cos'], 0.45)
        self.assertEqual(self.config(f, '  model: "some-other-model"\n')['vector_min_cos'], L.DEFAULT_VECTOR_MIN_COS)
        self.assertEqual(self.config(f, '  model: "qwen3-embedding:4b"\n  vector_min_cos: 0.61\n')['vector_min_cos'], 0.61)
        for bad in ('nan', '7', 'x'):
            self.assertEqual(self.config(f, f'  model: "qwen3-embedding:4b"\n  vector_min_cos: {bad}\n')['vector_min_cos'], 0.52)

    def test_a_question_gets_the_qwen3_instruction_only_when_switched_on(self):
        f, L = self.store()
        auto = self.config(f, '  model: "qwen3-embedding:0.6b"\n')
        self.assertEqual(auto['query_instruction'], L.MODEL_PROFILES['qwen3-embedding:0.6b']['query_instruction'])
        # Measured 19 Oct 2026: the instruction improved the whole search for 0.6B and 4B, so every
        # offered Qwen3 model gets it unless the project says off; unknown models never do.
        for model in L.MODEL_PROFILES:
            self.assertTrue(self.config(f, f'  model: "{model}"\n')['query_instruction'], model)
        self.assertEqual(L.query_input('brass rota', auto), 'Instruct: ' + L.QWEN3_QUERY_TASK + '\nQuery:brass rota')
        self.assertFalse(self.config(f, '  model: "nomic-embed-text"\n')['query_instruction'])
        on = self.config(f, '  model: "qwen3-embedding:0.6b"\n  query_instruction: on\n')
        self.assertEqual(L.query_input('brass rota', on),
                         'Instruct: ' + L.QWEN3_QUERY_TASK + '\nQuery:brass rota')
        off = self.config(f, '  model: "qwen3-embedding:0.6b"\n  query_instruction: off\n')
        self.assertEqual(L.query_input('brass rota', off), 'brass rota')
        # A model whose instruction format is unknown never gets Qwen's.
        other = self.config(f, '  model: "nomic-embed-text"\n  query_instruction: on\n')
        self.assertEqual(L.query_input('brass rota', other), 'brass rota')

    def test_the_core_embeds_questions_with_the_instruction_and_documents_without(self):
        f = m1_cases.M1Fixture.fixture(self, 'local-direct')
        seen = []
        f.core.provider = lambda texts, identity, timeout: seen.extend(texts) or [[1.0, 0.0, 0.5] for _ in texts]
        (f.memory / 'config.yaml').write_text('embeddings:\n  mode: auto\n  model: "qwen3-embedding:0.6b"\n'
                                              '  query_instruction: on\n')
        f.core.embedding_config = f.legacy.embed_config(str(f.memory))
        self.assertTrue(f.core._query_text('when is rehearsal').startswith('Instruct: '))
        self.assertTrue(f.core._query_text('when is rehearsal').endswith('\nQuery:when is rehearsal'))
        f.core.embedding_config = dict(f.core.embedding_config, query_instruction=False)
        self.assertEqual(f.core._query_text('when is rehearsal'), 'when is rehearsal')

    def test_keep_alive_follows_the_models_share_of_memory(self):
        f, L = self.store()
        gb = 1024 ** 3
        self.assertEqual(L.keep_alive_for('qwen3-embedding:0.6b', 8 * gb), '5m')
        self.assertEqual(L.keep_alive_for('qwen3-embedding:0.6b', 12 * gb), '15m')
        self.assertEqual(L.keep_alive_for('qwen3-embedding:0.6b', 16 * gb), '30m')
        self.assertEqual(L.keep_alive_for('qwen3-embedding:0.6b', 32 * gb), '30m')
        # 4B holds 4.4 GB loaded (measured 19 Oct 2026): 27% of 16 GB, 18% of 24 GB, 14% of 32 GB.
        self.assertEqual(L.keep_alive_for('qwen3-embedding:4b', 16 * gb), '5m')
        self.assertEqual(L.keep_alive_for('qwen3-embedding:4b', 24 * gb), '15m')
        self.assertEqual(L.keep_alive_for('qwen3-embedding:4b', 32 * gb), '30m')
        self.assertEqual(L.keep_alive_for('qwen3-embedding:8b', 32 * gb), '15m')
        self.assertEqual(L.keep_alive_for('qwen3-embedding:8b', 48 * gb), '30m')
        self.assertEqual(L.keep_alive_for('unknown-model', 8 * gb), L.EMBED_KEEP_ALIVE)
        self.assertEqual(L.embed_request('qwen3-embedding:0.6b', ['x'])['keep_alive'], L.keep_alive_for('qwen3-embedding:0.6b'))
        # A project's own setting wins, and a malformed one is ignored.
        self.assertEqual(self.config(f, '  model: "qwen3-embedding:8b"\n  keep_alive: 45m\n')['keep_alive'], '45m')
        self.assertEqual(L.embed_request('qwen3-embedding:8b', [])['keep_alive'], '45m')
        self.assertEqual(self.config(f, '  model: "qwen3-embedding:0.6b"\n  keep_alive: forever\n')['keep_alive'],
                         L.keep_alive_for('qwen3-embedding:0.6b'))
        self.assertIsNotNone(L.total_memory_bytes())

    def test_a_model_counts_as_installed_only_by_its_exact_tag(self):
        f, L = self.store()
        from unittest import mock
        import io

        def answer(names):
            def respond(*args, **kwargs):
                body = json.dumps({'models': [{'name': n} for n in names]}).encode()
                response = mock.MagicMock(); response.__enter__.return_value = io.BytesIO(body)
                return response
            return respond
        with mock.patch.object(L.urllib.request, 'urlopen', side_effect=answer(['qwen3-embedding:0.6b'])), \
                mock.patch.object(L, 'embed_texts', return_value=[[0.1, 0.2]]):
            self.assertFalse(L.probe_endpoint('http://localhost:11434', 'qwen3-embedding:4b')['model_present'])
            self.assertTrue(L.probe_endpoint('http://localhost:11434', 'qwen3-embedding:0.6b')['model_present'])
        with mock.patch.object(L.urllib.request, 'urlopen', side_effect=answer(['nomic-embed-text:latest'])), \
                mock.patch.object(L, 'embed_texts', return_value=[[0.1, 0.2]]):
            self.assertTrue(L.probe_endpoint('http://localhost:11434', 'nomic-embed-text')['model_present'])


class SafeSwitchTests(VectorFillTests):
    """F28: vectors for the next model are made first; the project switches when they are ready."""
    for _name in [n for n in vars(VectorFillTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def test_the_next_models_vectors_are_made_before_the_project_switches(self):
        f = self.imported()
        f.fill_module.fill(self.setup_core(f))
        previous = f.fill_module.identity(self.setup_core(f))
        ahead = f.fill_module.fill(self.setup_core(f), model=MODEL_B, batch=6)
        self.assertEqual((ahead['state'], ahead['model'], ahead['published']), ('complete', MODEL_B, f.expected), ahead)
        # The project still searches with model A meanwhile, and finds what it found before.
        self.assertEqual(f.fill_module.coverage(self.setup_core(f))['model'], MODEL_A)
        self.assertIn('STEP-03', self.found(f, 'trumpet players'))
        ready = f.fill_module.coverage(self.setup_core(f), model=MODEL_B)
        self.assertEqual((ready['model'], ready['missing']), (MODEL_B, 0))
        # Switch: everything is already findable with B, and A's vectors stay for a switch back.
        self.use_model(f, MODEL_B)
        self.assertEqual(f.fill_module.coverage(self.setup_core(f))['missing'], 0)
        self.assertIn('STEP-03', self.found(f, 'trumpet players'))
        self.assertEqual(f.fill_module.identity(self.setup_core(f))['model_id'], MODEL_B)
        self.assertNotEqual(previous, f.fill_module.identity(self.setup_core(f)))
        self.assertEqual(len(self.vectors(f, MODEL_A)), f.expected)

    def test_a_settings_change_during_an_advance_fill_publishes_nothing(self):
        f = self.imported()
        def provider(texts, identity, timeout):
            (f.memory / 'config.yaml').write_text('embeddings:\n  mode: auto\n  model: "other"\n')
            return meaning(texts, identity, timeout)
        result = f.fill_module.fill(self.setup_core(f, provider), model=MODEL_B)
        self.assertEqual((result['state'], result['published']), ('configuration_changed', 0))
        self.assertEqual(self.vectors(f), [])
