# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: the light search model beside the usual one. Disposable stores only.

Each family of search models wants a question written in its own way, while a saved note is read as it is; and a
likeness of 0.8 says something else with every model, so a model's profile can carry its own limits.
"""
import importlib.util
import sys

import test_v610_migration as migration_cases
import test_v620_m1 as m1_cases

LIGHT = 'embeddinggemma:300m-qat-q8_0'
USUAL = 'qwen3-embedding:0.6b'


def script(name):
    path = m1_cases.SCRIPTS / (name + '.py') if hasattr(m1_cases, 'SCRIPTS') else None
    if path is None:
        import pathlib
        path = pathlib.Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts' / (name + '.py')
    spec = importlib.util.spec_from_file_location('pm830_light_' + name, path)
    module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; spec.loader.exec_module(module)
    return module


class LightModel(migration_cases.unittest.TestCase):
    def store(self):
        f = migration_cases.StoreFixture(); f.setUp(); self.addCleanup(f.doCleanups)
        return f, f.legacy

    def config(self, f, body):
        (f.memory / 'config.yaml').write_text('embeddings:\n' + body)
        return f.legacy.embed_config(str(f.memory))

    def test_its_profile_brings_its_own_cut_off_and_way_of_asking(self):
        f, L = self.store()
        cfg = self.config(f, f'  model: "{LIGHT}"\n')
        self.assertTrue(cfg['query_instruction'])
        self.assertEqual(cfg['vector_min_cos'], L.MODEL_PROFILES[LIGHT]['vector_min_cos'])
        self.assertLess(cfg['vector_min_cos'], L.MODEL_PROFILES[USUAL]['vector_min_cos'])
        self.assertEqual(L.query_input('brass rota', cfg), 'task: search result | query: brass rota')
        off = self.config(f, f'  model: "{LIGHT}"\n  query_instruction: off\n')
        self.assertEqual(L.query_input('brass rota', off), 'brass rota')
        usual = self.config(f, f'  model: "{USUAL}"\n')
        self.assertTrue(L.query_input('brass rota', usual).startswith('Instruct: '))

    def test_a_question_is_written_its_way_and_a_note_is_read_as_it_is(self):
        f = m1_cases.M1Fixture.fixture(self, 'local-direct')
        seen = []
        f.core.provider = lambda texts, identity, timeout: seen.extend(texts) or [[1.0, 0.0, 0.5] for _ in texts]
        (f.memory / 'config.yaml').write_text(f'embeddings:\n  mode: auto\n  model: "{LIGHT}"\n')
        f.core.embedding_config = f.legacy.embed_config(str(f.memory))
        self.assertEqual(f.legacy.query_input('where is the rota', f.core.embedding_config),
                         'task: search result | query: where is the rota')
        f.core._call_provider(['The rota is on the wall.'], {}) if hasattr(f.core, '_call_provider') else \
            f.core.provider(['The rota is on the wall.'], {}, 5)
        self.assertEqual(seen[-1], 'The rota is on the wall.')

    def test_every_model_has_a_known_way_of_asking_and_sensible_limits(self):
        _f, L = self.store()
        for model, profile in L.MODEL_PROFILES.items():
            self.assertIn(profile['family'], L.QUERY_FORMS, model)
            self.assertLessEqual(set(profile.get('alike') or {}), set(L.ALIKE), model)
            for use in L.ALIKE:
                self.assertTrue(0 < L.alike(model, use) < 1, (model, use))
            self.assertLess(L.alike(model, 'near'), L.alike(model, 'clash'), model)
            self.assertLessEqual(L.alike(model, 'clash'), L.alike(model, 'duplicate'), model)
        for use, standard in L.ALIKE.items():
            self.assertEqual(L.alike('some-other-model', use), standard)
            self.assertEqual(L.alike(None, use), standard)

    def test_the_panel_uses_the_limits_of_the_model_that_made_the_fingerprints(self):
        _f, L = self.store()
        data = script('memory_v70_panel_data')
        own = dict(L.MODEL_PROFILES[LIGHT], alike={'clash': 0.71, 'duplicate': 0.83})
        L.MODEL_PROFILES[LIGHT] = own
        self.assertEqual(data.alike_limits(L, LIGHT), (0.71, 0.83))
        self.assertEqual(data.alike_limits(L, USUAL), (L.ALIKE['clash'], L.ALIKE['duplicate']))
        self.assertEqual(data.alike_limits(object(), LIGHT), (data.CLASH_AT, data.DUPLICATE_AT))   # an older engine


if __name__ == '__main__':
    migration_cases.unittest.main()
