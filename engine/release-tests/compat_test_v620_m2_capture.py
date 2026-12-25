# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from test_v620_m2_capture import *
from compat_publication import publication_fault

class CaptureTestsPublicationCompatibility(CaptureTests):
    def test_unknown_copy_publication_landed_or_not_identical_recovery(self):
        for landed in (False, True):
            with self.subTest(landed=landed):
                f = self.fixture('offline-copy')
                self.observe(f)
                req = self.capture_request(f)
                once = []
                with publication_fault(f.core, f.db, landed, lambda: OSError('injected unknown offline replacement'), once):
                    r = f.core.execute('request_capture', req)
                self.assertEqual(len(once), 1)
                self.assertEqual(r['commit_state'], 'unknown', r)
                self.assertIsNone(r['durable_committed'])
                self.assertNotIn('persisted_receipt', r['data'])
                self.assertEqual(len(self.source_rows(f)), 1 if landed else 0)
                again = f.core.execute('request_capture', req)
                self.assertTrue(again['ok'], again)
                self.assertEqual(len(self.source_rows(f)), 1)
                self.assertEqual(len(self.control_rows(f)), 1)
