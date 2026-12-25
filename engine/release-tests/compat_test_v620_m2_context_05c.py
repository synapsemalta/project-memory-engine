# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from test_v620_m2_context_05c import *
from compat_publication import publication_fault

class Context05CTestsPublicationCompatibility(Context05CTests):
    def test_reset_unknown_offline_publication_does_not_invent_commitment(self):
        f = self.fresh_captured('offline-copy')
        req = self.reset_request(f)
        fired = []
        with publication_fault(f.core, f.db, True, lambda: f.module.PMError('COMMIT_UNKNOWN', 'synthetic replacement acknowledgement lost', commit_state='unknown'), fired):
            out = f.core.execute('context_reset', req)
        self.assertEqual(len(fired), 1)
        self.assertTrue(fired)
        self.assertEqual(len(fired), 1)
        self.assertFalse(out['ok'], out)
        self.assertEqual(out['commit_state'], 'unknown')
        self.assertIsNone(out['durable_committed'])
        self.assertFalse(out['retry_safe'])
        before = self.sqlstate(f)
        replay = f.core.execute('context_reset', req)
        self.assertTrue(replay['ok'], replay)
        self.assertEqual(self.task(f)['context_generation'], 1)
        self.assertEqual(before, self.sqlstate(f))
    def test_context_unknown_offline_publication_does_not_claim_registered_context(self):
        f = self.fresh_captured('offline-copy')
        self.adapter(f)
        before = self.business(f)
        fired = []
        with publication_fault(f.core, f.db, True, lambda: f.module.PMError('COMMIT_UNKNOWN', 'synthetic context publication uncertain', commit_state='unknown'), fired):
            out = f.core.execute('prepare_context', self.prepare_request(f))
        self.assertEqual(len(fired), 1)
        self.assertTrue(fired)
        self.assertEqual(len(fired), 1)
        self.assertFalse(out['ok'], out)
        self.assertEqual(out['commit_state'], 'unknown')
        self.assertIsNone(out['durable_committed'])
        self.assertIsNot(out['data'].get('context_prepared'), True)
        self.assertIsNone(out['data'].get('context_id'))
        self.assertFalse(out['retry_safe'])
        self.assertFalse(out['data']['mutation_ready'])
        self.assertEqual(before, self.business(f))
        self.assertEqual(len(self.query(f, 'SELECT * FROM pm_contexts')), 1)
