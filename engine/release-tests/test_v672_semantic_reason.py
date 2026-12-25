# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2 (M1): a search that could not use meaning says why, and says when nothing is saved yet.

A first 6.7.1 Cowork search reported search by meaning "unavailable" while
the health report showed the model loaded, and its project had nothing saved. The reason now
tells a slow (still loading or busy) model from one that did not answer or answered with the
wrong vectors, and a saved search says when the project has no saved records yet (a context's
reply keeps its size: recovery budgets are measured against it). Synthetic provider only.
"""
from pathlib import Path
import sys
import unittest
import uuid

from test_v620_m1 import M1Fixture
from test_v620_m2_context_semantic import ContextSemanticTests
import test_v620_m2_source_commit as source_cases

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts'))
from memory_v62_context import semantic_reason  # noqa: E402


class Coded(Exception):
    def __init__(self, code):
        super().__init__(code); self.code = code


class SemanticReasonTests(M1Fixture):
    # The helpers only, not the tests (they run in their own file).
    for _name, _fn in vars(ContextSemanticTests).items():
        if callable(_fn) and not _name.startswith('test_'): locals()[_name] = _fn
    for _name in [n for n in dir(M1Fixture) if n.startswith('test')]:   # only this file's tests run here
        locals()[_name] = None

    def search(self, f, provider):
        f.core.provider = provider
        out = f.core.execute('prepare_context', self.prepare_request(f, query='Weekly', intent='conceptual'))
        self.assertTrue(out['ok'], out)
        return out['data']['retrieval']

    def test_each_failure_names_its_reason_and_keywords_still_run(self):
        f = self.vector_fixture('local-direct')
        cases = [(lambda *a: None, 'search_model_unreachable'),
                 (lambda texts, identity, timeout: [[] for _ in texts], 'search_model_mismatch'),
                 (lambda *a: (_ for _ in ()).throw(Coded('STORAGE_BUSY')), 'search_model_slow'),
                 (lambda *a: (_ for _ in ()).throw(OSError('boom')), 'search_model_error')]
        for provider, reason in cases:
            with self.subTest(reason=reason):
                retrieval = self.search(f, provider)
                self.assertEqual(retrieval['semantic_status'], 'unavailable')
                self.assertTrue(retrieval['degraded'])
                self.assertEqual(retrieval['reason'], reason)
                self.assertNotIn('no_saved_records', retrieval)   # prepare_context keeps its size

    def test_a_working_model_gives_no_reason(self):
        f = self.vector_fixture('local-direct')
        retrieval = self.search(f, lambda texts, identity, timeout: [[1.0, 0.0, 0.5] for _ in texts])
        self.assertEqual(retrieval['semantic_status'], 'available')
        self.assertIsNone(retrieval['reason']); self.assertNotIn('no_saved_records', retrieval)

    def saved_search(self, f, provider):
        f.core.provider = provider
        discovered = f.core.execute('discover', {'api_version': 2, 'request_id': str(uuid.uuid4())})
        tree = next(t for t in discovered['data']['registered_worktrees'] if t['worktree_id'] == 'WT-main')
        identity = {k: f.identity[k] for k in ('project_id', 'store_epoch', 'host_session_key', 'agent_id')}
        out = f.core.execute('search_memory', {'api_version': 2, 'request_id': str(uuid.uuid4()), **identity,
                                               'worktree_id': tree['worktree_id'],
                                               'expected_worktree_sha256': tree['observation_sha256'],
                                               'query': 'weekly batch plan', 'intent': 'conceptual'})
        self.assertTrue(out['ok'], out)
        return out['data']['retrieval']

    def test_a_saved_search_says_when_nothing_is_saved_yet(self):
        f = source_cases.SourceCommitTests.ready(self, 'local-direct', provider=True)   # only the request is captured
        retrieval = self.saved_search(f, lambda *a: None)
        self.assertTrue(retrieval['no_saved_records'])
        self.assertEqual(retrieval['reason'], 'search_model_unreachable')
        f = self.vector_fixture('local-direct')
        self.assertFalse(self.saved_search(f, lambda texts, identity, timeout: [[1.0, 0.0, 0.5] for _ in texts])['no_saved_records'])

    def test_a_slow_model_is_told_apart_by_the_time_it_used(self):
        self.assertEqual(semantic_reason(Coded('PROVIDER_UNAVAILABLE'), 4.6, 5.0), 'search_model_slow')
        self.assertEqual(semantic_reason(Coded('PROVIDER_UNAVAILABLE'), 0.2, 5.0), 'search_model_unreachable')
        self.assertEqual(semantic_reason(Coded('PROVIDER_INVALID'), 0.2, 5.0), 'search_model_mismatch')


del ContextSemanticTests, M1Fixture

if __name__ == '__main__':
    unittest.main()
