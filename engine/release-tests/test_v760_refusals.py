# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: refusals name what to fix (details.field, details.path) and the next step.

A Claude Code chat once sent no_request_change with an active_request_ref and got "This mode does not accept
an existing target reference." with empty details; missing fields named no field; a refused checkpoint path did not
say which path. Disposable stores only.
"""
import uuid

import test_v620_m2_capture as capture_module
from test_v620_m1 import M1Fixture

PMError = None


def module():
    from test_v620_m1 import SCRIPTS
    import importlib.util
    spec = importlib.util.spec_from_file_location('pm760_v61', SCRIPTS / 'memory_v61.py')
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


class FieldDetailsTests(M1Fixture):
    def test_missing_or_invalid_fields_are_named(self):
        v61 = module()
        for call, field in ((lambda: v61.identifier(None, 'task_id'), 'task_id'),
                            (lambda: v61.identifier('x' * 300, 'task_id'), 'task_id'),
                            (lambda: v61.uuid_field(None, 'operation_id'), 'operation_id'),
                            (lambda: v61.uuid_field('not-a-uuid', 'operation_id'), 'operation_id'),
                            (lambda: v61.integer(None, 0, 9, 'context_generation'), 'context_generation')):
            with self.assertRaises(v61.PMError) as caught:
                call()
            self.assertEqual(caught.exception.code, 'VALIDATION_ERROR')
            self.assertEqual(caught.exception.details.get('field'), field)
        with self.assertRaises(v61.PMError) as caught:
            v61.integer(12, 0, 9, 'max_jobs')
        self.assertEqual(caught.exception.details, {'field': 'max_jobs', 'minimum': 0, 'maximum': 9})
        self.assertIn('from 0 to 9', str(caught.exception))


class CaptureRefusalTests(M1Fixture):
    req = capture_module.CaptureTests.req
    status = capture_module.CaptureTests.status
    observe = capture_module.CaptureTests.observe
    body = capture_module.CaptureTests.body
    capture_request = capture_module.CaptureTests.capture_request
    capture = capture_module.CaptureTests.capture

    def test_no_request_change_with_a_request_reference_says_to_drop_it(self):
        f = self.fixture()
        self.capture(f)
        self.observe(f)
        r = self.capture_request(f, mode='no_request_change')
        r['classify_subset'] = True
        r['active_request_ref'] = {'id': 'REQ-' + str(uuid.uuid4()), 'intent_revision': 1, 'record_version': 1,
                                   'binding_revision': 1, 'input_revision': 1}
        out = f.core.execute('request_capture', r)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'], 'VALIDATION_ERROR')
        self.assertEqual(out['error']['details'].get('field'), 'active_request_ref')
        self.assertEqual(out['error']['details'].get('mode'), 'no_request_change')
        self.assertIn('without it', out['error']['message'])
        del r['active_request_ref']
        r['operation_id'] = str(uuid.uuid4())
        self.assertTrue(f.core.execute('request_capture', r)['ok'], 'the same call without it goes through')


class PathDetailsTests(M1Fixture):
    def test_a_refused_path_is_named(self):
        f = self.fixture()
        v61 = module()
        for bad in ('/Users/someone/elsewhere/app.py', '../outside.txt'):
            with self.assertRaises(f.module.PMError if hasattr(f.module, 'PMError') else v61.PMError) as caught:
                f.core._relative_path(bad)
            self.assertEqual(caught.exception.code, 'SCOPE_MISMATCH')
            self.assertEqual(caught.exception.details.get('path'), bad)


if __name__ == '__main__':
    import unittest
    unittest.main()
