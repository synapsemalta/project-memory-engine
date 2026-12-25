# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F51): a search-model switch Setup could not finish is finished in the background.

Before 6.6.8 the notes for a new search model got ready only while Setup was open; closed
early, a project stayed on its previous model until the next Install / update. Setup now
leaves a plan (runtime/background/search-vectors-plan.json, model names and counts only)
and each background step (memory_v65_search_plan.step) prepares a few more notes, switches
the project when they are ready, exactly as Setup does, and removes the plan when done.
Disposable stores only.
"""
import json
import os
import sys
from pathlib import Path

import test_v667_vector_fill as fill_cases
from test_v667_vector_fill import MODEL_A, MODEL_B, meaning

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts'))
import memory_v65_search_plan as plan_module  # noqa: E402


def stop_after(batches):
    calls = []

    def stop():
        calls.append(1)
        return len(calls) > batches
    return stop


class SearchPlanTests(fill_cases.VectorFillTests):
    for _name in [n for n in vars(fill_cases.VectorFillTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def step(self, f, **kw):
        kw.setdefault('version', '6.6.8')
        return plan_module.step(self.setup_core(f), f.memory, f.fill_module, **kw)

    def config(self, f):
        return (f.memory / 'config.yaml').read_text()

    def test_a_switch_setup_could_not_finish_finishes_step_by_step(self):
        f = self.imported()
        f.fill_module.fill(self.setup_core(f))                 # the project searches with A
        plan_module.leave(f.memory, action='switch', model=MODEL_B, previous_model=MODEL_A)
        first = self.step(f, batch=5, stop=stop_after(2))
        self.assertEqual((first['state'], first['published']), ('stopped', 10), first)
        # Not ready yet: the project keeps model A and still finds what it found before.
        self.assertEqual(plan_module.project_model(f.memory), MODEL_A)
        self.assertIn('STEP-03', self.found(f, 'trumpet players'))
        saved = plan_module.read(f.memory)
        self.assertEqual((saved['action'], saved['ready'], saved['records'], saved['steps']), ('switch', 10, f.expected, 1))
        self.assertIn(f'10 of {f.expected} notes ready', plan_module.describe(f.memory))
        second = self.step(f, batch=50)
        self.assertEqual(second['state'], 'switched', second)
        self.assertEqual(plan_module.project_model(f.memory), MODEL_B)
        backups = list((f.memory / 'upgrade-audits').glob('6.6.8-search-model-*/config-*.yaml'))
        self.assertEqual(len(backups), 1)
        self.assertIn(f'model: "{MODEL_A}"', backups[0].read_text())
        self.assertEqual(plan_module.read(f.memory)['action'], 'prepare')
        third = self.step(f)
        self.assertEqual(third['state'], 'done', third)
        self.assertIsNone(plan_module.read(f.memory))
        self.assertIsNone(self.step(f))
        self.assertEqual(f.fill_module.coverage(self.setup_core(f))['missing'], 0)
        self.assertIn('STEP-03', self.found(f, 'trumpet players'))

    def test_notes_saved_during_the_switch_are_caught_up_after_it(self):
        f = self.imported()
        plan_module.leave(f.memory, action='switch', model=MODEL_B, previous_model=MODEL_A)
        self.assertEqual(self.step(f, batch=50)['state'], 'switched')
        # A note saved meanwhile was embedded with A only; the catch-up gives it B.
        f.fill_module.fill(self.setup_core(f))
        plan_module.write(f.memory, dict(plan_module.read(f.memory), action='prepare'))
        self.assertEqual(self.step(f)['state'], 'done')

    def test_a_plan_overtaken_by_another_choice_is_dropped(self):
        f = self.imported()
        plan_module.leave(f.memory, action='switch', model=MODEL_B, previous_model=MODEL_A)
        self.use_model(f, 'fixture-embed-c')
        before = self.config(f)
        self.assertEqual(self.step(f)['state'], 'superseded')
        self.assertIsNone(plan_module.read(f.memory))
        self.assertEqual(self.config(f), before)
        self.assertEqual(self.vectors(f, MODEL_B), [])

    def test_a_cutoff_the_person_set_is_kept(self):
        f = self.imported()
        (f.memory / 'config.yaml').write_text(f'embeddings:\n  mode: auto\n  model: "{MODEL_A}"\n  vector_min_cos: 0.52\n')
        plan_module.leave(f.memory, action='switch', model=MODEL_B, previous_model=MODEL_A)
        out = self.step(f, batch=50)
        self.assertEqual((out['state'], out['own_cutoff_kept']), ('switched', 0.52), out)
        self.assertEqual(self.config(f), f'embeddings:\n  mode: auto\n  model: "{MODEL_B}"\n  vector_min_cos: 0.52\n')

    def test_setups_own_cutoff_is_replaced_and_marked(self):
        f = self.imported()
        (f.memory / 'config.yaml').write_text(
            f'embeddings:\n  mode: auto\n  model: "{MODEL_A}"\n  vector_min_cos: 0.450  {plan_module.SETUP_MARK} for {MODEL_A}\n'
            'continuity:\n  v65_scheduler_enabled: true\n')
        plan_module.leave(f.memory, action='switch', model=plan_module.DEFAULT_MODEL, previous_model=MODEL_A)
        f.core.provider = meaning
        out = self.step(f, batch=50)
        self.assertEqual((out['state'], out['cutoff']), ('switched', plan_module.BASE_CUTOFF), out)
        self.assertEqual(self.config(f), (f'embeddings:\n  mode: auto\n  model: "{plan_module.DEFAULT_MODEL}"\n'
                                          f'  vector_min_cos: 0.450  {plan_module.SETUP_MARK} for {plan_module.DEFAULT_MODEL}\n'
                                          'continuity:\n  v65_scheduler_enabled: true\n'))

    def test_a_prepare_plan_fills_the_projects_own_model_then_goes(self):
        f = self.imported()
        plan_module.leave(f.memory, action='prepare', model=MODEL_A)
        out = self.step(f, batch=6, stop=stop_after(1))
        self.assertEqual((out['state'], out['published']), ('stopped', 6), out)
        self.assertIn('Preparing notes for search by meaning', plan_module.describe(f.memory))
        self.assertEqual(self.step(f)['state'], 'done')
        self.assertIsNone(plan_module.read(f.memory))

    def test_search_by_meaning_switched_off_drops_the_plan(self):
        f = self.imported()
        plan_module.leave(f.memory, action='switch', model=MODEL_B, previous_model=MODEL_A)
        self.use_model(f, MODEL_A, mode='off')
        self.assertEqual(self.step(f)['state'], 'off')
        self.assertIsNone(plan_module.read(f.memory))
        self.assertEqual(self.vectors(f), [])

    def test_a_computer_without_room_for_both_models_waits_for_setup(self):
        class Small:
            MODEL_PROFILES = {MODEL_A: {'loaded_gb': 2.4}, MODEL_B: {'loaded_gb': 4.4}}

            @staticmethod
            def total_memory_bytes():
                return 8 * 1024 ** 3
        self.assertFalse(plan_module.room_for_both(Small, MODEL_A, MODEL_B))
        Small.total_memory_bytes = staticmethod(lambda: 16 * 1024 ** 3)
        self.assertTrue(plan_module.room_for_both(Small, MODEL_A, MODEL_B))
        Small.total_memory_bytes = staticmethod(lambda: None)
        self.assertTrue(plan_module.room_for_both(Small, MODEL_A, MODEL_B))

    def test_an_unreadable_or_foreign_plan_is_left_alone(self):
        f = self.imported()
        target = Path(plan_module.path(f.memory))
        target.parent.mkdir(parents=True, exist_ok=True)
        before = self.config(f)
        for raw in ('{not json', json.dumps({'format': 2, 'action': 'switch', 'model': MODEL_B, 'created_at': 1}),
                    json.dumps({'format': 1, 'action': 'delete', 'model': MODEL_B, 'created_at': 1}),
                    json.dumps({'format': 1, 'action': 'switch', 'model': 'x\ny', 'created_at': 1}),
                    ' ' * (plan_module.MAX_BYTES + 1)):
            with self.subTest(raw=raw[:30]):
                target.write_text(raw)
                self.assertIsNone(plan_module.read(f.memory))
                self.assertIsNone(self.step(f))
                self.assertEqual(self.config(f), before)
        self.assertEqual(self.vectors(f), [])

    def test_the_plan_holds_names_counts_and_times_only(self):
        f = self.imported()
        plan_module.leave(f.memory, action='switch', model=MODEL_B, previous_model=MODEL_A, setup_cutoff=0.45)
        self.step(f, batch=5, stop=stop_after(1))
        raw = json.loads(Path(plan_module.path(f.memory)).read_text())
        self.assertEqual(set(raw) - {'format', 'action', 'model', 'previous_model', 'setup_cutoff', 'created_at',
                                     'created_by', 'updated_at', 'ready', 'records', 'last_state', 'steps'}, set())
        self.assertNotIn('trumpet', json.dumps(raw))
        self.assertNotIn('brass', json.dumps(raw))
        if os.name != 'nt':
            self.assertEqual(Path(plan_module.path(f.memory)).stat().st_mode & 0o777, 0o600)

    def test_the_health_report_says_a_switch_is_finishing_in_the_background(self):
        import uuid
        f = self.imported()
        plan_module.leave(f.memory, action='switch', model=MODEL_B, previous_model=MODEL_A)
        self.step(f, batch=5, stop=stop_after(1))
        out = f.core.execute('health_status', {'api_version': 2, 'request_id': str(uuid.uuid4()),
            'project_id': f.identity2['project_id'], 'store_epoch': f.identity2['store_epoch'],
            'host_session_key': 'codex:health', 'agent_id': 'root'})
        self.assertTrue(out['ok'], out)
        search = out['data']['report']['search']
        self.assertTrue(search['background_plan'])
        self.assertIn(f'Switching search to {MODEL_B}: 5 of {f.expected} notes ready', search['line'])
        self.assertNotIn('Install / update', search['line'])

    def test_settings_are_written_byte_for_byte_like_setup(self):
        # The same edit Setup's pmsetup.search_model.set_project_model makes (golden copy).
        f = self.imported()
        (f.memory / 'config.yaml').write_text('# mine\nembeddings:\n  mode: auto\n\n  endpoint: http://x\n'
                                              'continuity:\n  enabled: true\n')
        plan_module.set_project_model(f.memory, 'qwen3-embedding:4b', 0.381)
        self.assertEqual(self.config(f), '# mine\nembeddings:\n  mode: auto\n\n  endpoint: http://x\n'
                                         '  model: "qwen3-embedding:4b"\n'
                                         f'  vector_min_cos: 0.381  {plan_module.SETUP_MARK} for qwen3-embedding:4b\n'
                                         'continuity:\n  enabled: true\n')
        self.assertIsNone(plan_module.set_project_model(f.memory, 'qwen3-embedding:4b', 0.381))
        (f.memory / 'config.yaml').write_text('continuity:\n  enabled: true')
        plan_module.set_project_model(f.memory, MODEL_B)
        self.assertEqual(self.config(f), f'continuity:\n  enabled: true\nembeddings:\n  mode: auto\n  model: "{MODEL_B}"\n')


class HealTests(fill_cases.VectorFillTests):
    """Notes whose own embedding job gave up (the search model was not running) get a vector
    later from the background chores, while the model is loaded anyway."""
    for _name in [n for n in vars(fill_cases.VectorFillTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def gave_up(self, f, record_id='STEP-03'):
        """A note's vector never came: its own job failed (model down) and it has no vector."""
        import contextlib
        import sqlite3
        f.fill_module.fill(self.setup_core(f))
        with contextlib.closing(sqlite3.connect(f.db)) as c:
            fill_cases.authorize(c)
            job = c.execute('SELECT job_id FROM pm_vectors WHERE record_id=?', (record_id,)).fetchone()[0]
            c.execute('DELETE FROM pm_vectors WHERE record_id=?', (record_id,))
            c.execute("UPDATE pm_jobs SET state='failed' WHERE job_id=?", (job,))
            c.commit()

    def heal(self, f, provider=meaning, **kw):
        return plan_module.heal(self.setup_core(f, provider), f.memory, f.fill_module, **kw)

    def test_a_note_whose_job_gave_up_gets_its_vector_later(self):
        f = self.imported()
        self.gave_up(f)
        self.assertNotIn('STEP-03', {v['record_id'] for v in self.vectors(f)})
        out = self.heal(f)
        self.assertEqual((out['state'], out['published'], out['given_up_jobs']), ('complete', 1, 1), out)
        self.assertIn('STEP-03', {v['record_id'] for v in self.vectors(f)})
        self.assertIn('STEP-03', self.found(f, 'trumpet players'))
        # It looks again only after 30 minutes.
        self.assertIsNone(self.heal(f))
        self.assertIsNone(self.heal(f, now=__import__('time').time() + 60))
        self.assertIsNotNone(self.heal(f, now=__import__('time').time() + plan_module.HEAL_EVERY_SECONDS + 5))

    def test_nothing_to_look_at_without_a_job_that_gave_up(self):
        f = self.imported()
        self.assertIsNone(self.heal(f))
        self.assertEqual(self.vectors(f), [])          # imported notes are Setup's fill, not this

    def test_it_never_starts_a_model_for_this(self):
        f = self.imported()
        self.gave_up(f)
        core = self.setup_core(f, None)
        original = core.L.embedding_model_state
        core.L.embedding_model_state = lambda endpoint, model, **kw: ('cold', {})
        try:
            out = plan_module.heal(core, f.memory, f.fill_module)
        finally:
            core.L.embedding_model_state = original
        self.assertEqual(out['state'], 'model_not_loaded')
        self.assertNotIn('STEP-03', {v['record_id'] for v in self.vectors(f)})
        # Not stamped: the next run looks again (the model may be loaded by then).
        self.assertEqual(self.heal(f)['state'], 'complete')

    def test_a_plan_in_progress_does_this_work_itself(self):
        f = self.imported()
        self.gave_up(f)
        plan_module.leave(f.memory, action='prepare', model=MODEL_A)
        self.assertIsNone(self.heal(f))


class DrainStepTests(fill_cases.VectorFillTests):
    """The background chores run the plan's steps by themselves (memory_v65_background)."""
    for _name in [n for n in vars(fill_cases.VectorFillTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def drain(self, f, provider=meaning):
        import memory_v65_background as background
        from unittest import mock
        with mock.patch.dict(os.environ):
            os.environ.pop('PROJECT_MEMORY_BACKGROUND', None)
            result = background.drain(f.memory, seconds=4.0, reason='test', provider=provider)
        path = f.memory / 'runtime/background/status.json'
        return result, (json.loads(path.read_text()) if path.is_file() else None)

    def test_a_switch_finishes_through_the_background_chores(self):
        f = self.imported()
        f.fill_module.fill(self.setup_core(f))
        plan_module.leave(f.memory, action='switch', model=MODEL_B, previous_model=MODEL_A)
        seen = []
        for _ in range(4):
            result, status = self.drain(f)
            self.assertEqual(result, 'done', status)
            seen.append(status.get('search_vectors', {}).get('state'))
            if plan_module.read(f.memory) is None:
                break
        self.assertIn('switched', seen, seen)
        self.assertEqual(seen[-1], 'done', seen)
        self.assertEqual(plan_module.project_model(f.memory), MODEL_B)
        self.assertEqual(f.fill_module.coverage(self.setup_core(f))['missing'], 0)
        self.assertNotIn('brass', json.dumps(status))
        # With nothing left the chores rest for the long interval again.
        self.assertGreaterEqual(status['next_due_at_ms'] - status['finished_at_ms'], 590000)

    def test_a_plan_left_keeps_the_chores_coming_back_soon(self):
        f = self.imported()
        plan_module.leave(f.memory, action='switch', model=MODEL_B, previous_model=MODEL_A)
        def silent(texts, identity, timeout):
            return None                     # the model does not answer (as embed_texts reports it)
        result, status = self.drain(f, provider=silent)
        self.assertEqual(result, 'done', status)
        self.assertIsNotNone(plan_module.read(f.memory))
        self.assertTrue(status['again_soon'], status)
        self.assertLessEqual(status['next_due_at_ms'] - status['finished_at_ms'], 121000)
