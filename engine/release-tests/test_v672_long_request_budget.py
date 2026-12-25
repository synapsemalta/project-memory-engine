# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2 (F67): a long request that outgrows the budget says which budget fits.

Once prepare_context for a request with 7 actions and 12 outputs was refused at the
documented 65,536 bytes ("Complete request inventory exceeds the inspection budget") and worked
at 131,072. The refusal now carries error.details.retry_with with a budget that fits (and the
size it needed), so the same call can simply be sent again. Synthetic provider only.

6.7.4: below the 262,144-byte ceiling the context now comes in full past the budget sent,
and data.budget_note names the budget that fits; the refusal with retry_with remains past the
ceiling (test_v674_smart_budget).
"""
import unittest

from test_v620_m1 import M1Fixture
from test_v620_m2_context_semantic import ContextSemanticTests
import test_v620_m2_source_commit as source_cases


class LongRequestBudgetTests(M1Fixture):
    for _name, _fn in vars(ContextSemanticTests).items():
        if callable(_fn) and not _name.startswith('test_'): locals()[_name] = _fn
    for _name in [n for n in dir(M1Fixture) if n.startswith('test')]:   # only this file's tests run here
        locals()[_name] = None

    def test_the_refusal_names_a_budget_that_fits_and_the_retry_works(self):
        f = source_cases.SourceCommitTests.ready(self, 'local-direct')
        out = f.core.execute('prepare_context', self.prepare_request(f, query='Weekly', budget={'max_bytes': 2048}))
        self.assertTrue(out['ok'], out)   # 6.7.4: past the budget, with a note, instead of a refusal
        note = out['data']['budget_note']
        fits = note['suggested_max_bytes']
        self.assertGreaterEqual(fits, note['granted_max_bytes']); self.assertEqual(fits % 16384, 0)
        self.assertIn(f'Next time send a budget of {fits:,}.', note['message'])
        out = f.core.execute('prepare_context', self.prepare_request(f, query='Weekly', budget={'max_bytes': fits}))
        self.assertTrue(out['ok'], out)
        self.assertNotIn('budget_note', out['data'])

    def test_a_token_budget_is_raised_too(self):
        f = source_cases.SourceCommitTests.ready(self, 'local-direct')
        out = f.core.execute('prepare_context', self.prepare_request(
            f, query='Weekly', budget={'max_bytes': 2048, 'max_tokens': 2048}))
        note = out['data']['budget_note']
        self.assertEqual((note['requested_max_bytes'], note['requested_max_tokens']), (2048, 2048))
        fits = note['suggested_max_bytes']
        out = f.core.execute('prepare_context', self.prepare_request(
            f, query='Weekly', budget={'max_bytes': fits, 'max_tokens': fits}))
        self.assertTrue(out['ok'], out)
        self.assertNotIn('budget_note', out['data'])


del ContextSemanticTests, M1Fixture

if __name__ == '__main__':
    unittest.main()
