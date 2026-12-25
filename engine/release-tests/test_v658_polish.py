# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""LIVE-TEST-8 polish (6.5.8). Disposable stores only.

Codex attached the current active_request_ref to resume_task and
consolidation_status, which find the selected request themselves, and was
refused each time (one retry each). A reference naming the task's own selected
request is now set aside; any other reference is still refused. In Cowork the
"automatic checkpointing unavailable" warning came back on every call.
"""
import json
import uuid

from test_v620_m1 import M1Fixture
import test_v620_m2_full_recovery as recovery
from memory_v65_mcp_health import attach_report

COWORK_SCOPE = 'Cowork activity for this project; exact chat identity is unavailable'


class RequestRefOnReadsTests(M1Fixture):
    for _name, _fn in vars(recovery.FullRecoveryTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def recovery_on(self, f):
        with (f.memory/'config.yaml').open('a') as stream:stream.write('\ncontinuity:\n  v65_recovery_enabled: true\n')

    def read(self, f, operation, **extra):
        return f.core.execute(operation, {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2,
            'task_run_id': f.identity['task_run_id'], 'context_generation': f.identity['context_generation'], **extra})

    def test_a_reference_to_the_selected_request_is_set_aside_on_both_reads(self):
        for packaged in (False, True):
            with self.subTest(recovery_accounting=packaged):
                f = self.fresh_captured('local-direct')
                if packaged:self.recovery_on(f)
                ref = self.current(f)['ref']
                before = self.sqlstate(f)
                for operation in ('resume_task', 'consolidation_status'):
                    plain = self.read(f, operation)
                    with_ref = self.read(f, operation, active_request_ref=ref)
                    older = self.read(f, operation, active_request_ref=dict(ref, record_version=ref['record_version'] + 3))
                    for out in (with_ref, older):
                        self.assertEqual(out['ok'], plain['ok'], (operation, out.get('error')))
                        self.assertEqual((out.get('error') or {}).get('code'), (plain.get('error') or {}).get('code'))
                        if operation == 'resume_task':
                            self.assertEqual(out['data'].get('selected_request_id'), plain['data'].get('selected_request_id'))
                self.assertEqual(before, self.sqlstate(f), 'Reads stay read-only')

    def refused(self, out, packaged):
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'], 'VALIDATION_ERROR')
        self.assertEqual(out['error']['details'].get('fields'), ['active_request_ref'])
        if packaged:self.assertIn('does not accept active_request_ref', out['error']['message'])

    def test_a_reference_to_another_request_is_still_refused(self):
        for packaged in (False, True):
            f = self.fresh_captured('local-direct')
            if packaged:self.recovery_on(f)
            ref = dict(self.current(f)['ref'], id='REQ-' + str(uuid.uuid4()))
            for operation in ('resume_task', 'consolidation_status'):
                with self.subTest(operation=operation, recovery_accounting=packaged):
                    self.refused(self.read(f, operation, active_request_ref=ref), packaged)

    def test_malformed_or_unbound_references_are_refused_not_looked_up(self):
        f = self.fresh_captured('local-direct')
        for value in ('REQ-x', None, {'id': 7}):
            with self.subTest(value=value):
                self.refused(self.read(f, 'resume_task', active_request_ref=value), False)
        out = f.core.execute('resume_task', {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2,
            'context_generation': f.identity['context_generation'], 'active_request_ref': self.current(f)['ref']})
        self.assertFalse(out['ok'], 'Without its task binding nothing is looked up or set aside')


class CoworkWarningTests(M1Fixture):
    report = {'state': 'unavailable', 'reason': 'hooks_not_observed_unconfirmed', 'observation_scope': COWORK_SCOPE}

    def warnings(self, report):
        out = attach_report({'ok': True, 'data': {}, 'warnings': []}, report, 'request_status', {})
        return out['warnings']

    def test_cowork_says_why_and_what_to_do(self):
        (warning,) = self.warnings(dict(self.report))
        self.assertIn('the Cowork connector has no hooks', warning)
        self.assertIn('save checkpoints yourself', warning)

    def test_a_repeat_marked_by_the_dispatcher_adds_no_warning(self):
        self.assertEqual(self.warnings(dict(self.report, warning_already_shown=True)), [])

    def test_codex_keeps_its_reason_on_every_call(self):
        (warning,) = self.warnings({'state': 'unavailable', 'reason': 'hooks_not_observed'})
        self.assertEqual(warning, 'Project Memory automatic checkpointing unavailable: hooks_not_observed. '
                                  'Call memory_health_status; recall remains available.')


if __name__ == '__main__':
    import unittest;unittest.main()
