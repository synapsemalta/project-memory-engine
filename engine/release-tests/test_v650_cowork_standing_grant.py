# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Cowork saving under a standing per-project grant (6.5.1). Disposable stores only.

The grant observer is registered here the way the trusted Cowork connector does it;
this is fixture wiring, not proof of a live Cowork host.
"""
import copy
import json
import uuid

import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_capture as capture_cases
from test_v620_m1 import M1Fixture
import test_routine_save_641 as routine

GRANT_MS = 1791900000000


class GrantHelpers(M1Fixture):
    for _name, _fn in vars(routine.RoutineSaveTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    SESSION, HOST = 'codex:native-test-chat', 'codex'

    def fresh_captured(self, profile='local-direct'):
        # As the native-input fixture, but for this class's host chat.
        b = bootstrap_cases.BootstrapTests();self.addCleanup(b.doCleanups);f = b.fresh(profile)
        f.identity['host_session_key'] = f.identity2['host_session_key'] = self.SESSION
        nr = f.core.execute('request_notice', self.notice(f));self.assertTrue(nr['ok'], nr)
        b.opened(f, identity_binding={'mode': 'host_explicit', 'host': self.HOST, 'source_ref': 'test:host-metadata'})
        bound = f.core.execute('notice_bind', {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
            **f.identity2, 'event_id': nr['data']['event_id'], 'expected_envelope_sha256': nr['data']['envelope_sha256'],
            'task_run_id': f.identity['task_run_id'], 'confirmed': True})
        self.assertTrue(bound['ok'], bound)
        capture = capture_cases.CaptureTests().capture_request(f)
        out = f.core.execute('request_capture', capture);self.assertTrue(out['ok'], out)
        f.active_request_id = capture['structured_request']['active_request_id']
        return f

    def grant(self, f, grant_id=None):
        grants = f.module.load_module('pm651_test_grant', 'memory_v651_standing_grant.py')
        value = {'grant_id': grant_id or str(uuid.uuid4()), 'granted_ms': GRANT_MS}
        f.core.standing_grant = dict(value)
        f.core.current_request_observer = grants.registration(value)
        return value

    def revoke(self, f):
        for name in ('standing_grant', 'current_request_observer'):
            f.core.__dict__.pop(name, None)

    def capture_current(self, f):
        self.observe(f)
        result = f.core.execute('request_capture', self.capture_request(f, mode='no_request_change'))
        self.assertTrue(result['ok'], result)

    def prepare_granted(self, f, **changes):
        return f.core.execute('prepare_context', self.prepare_request(f, input_mode='current_request', **changes))


class CoworkStandingGrantTests(GrantHelpers):
    SESSION, HOST = 'cowork:chat-A', 'cowork'

    def granted_context(self):
        f = self.ready();self.capture_current(f);grant = self.grant(f)
        prepared = self.prepare_granted(f)
        self.assertTrue(prepared['ok'], prepared.get('error'))
        f.source_context = prepared['data']['context_id']
        return f, grant, prepared

    def test_granted_cowork_chat_saves_without_a_form_or_a_human_claim(self):
        f, grant, prepared = self.granted_context()
        data = prepared['data']
        self.assertFalse(data['current_input_confirmed'])
        self.assertTrue(data['current_request_bound'])
        self.assertFalse(data['unseen_host_queue_verified'])
        self.assertEqual(data['input_basis'], 'standing_project_grant')
        self.assertIn(grant['grant_id'], json.dumps(data))
        saved = f.core.execute('commit_memory', self.source_request(f))
        self.assertTrue(saved['ok'], saved.get('error'))
        self.assertTrue(saved['durable_committed'])
        receipt = self.query(f, 'SELECT validation_manifest_json FROM pm_commits WHERE receipt_id=?', (saved['receipt_id'],))[0]
        self.assertIn(grant['grant_id'], receipt['validation_manifest_json'])

    def test_without_a_grant_cowork_cannot_save(self):
        f = self.ready();self.capture_current(f)
        out = self.prepare_granted(f)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'], 'CURRENT_REQUEST_CAPTURE_REQUIRED')
        self.assertFalse(out['data']['mutation_ready'])

    def test_revoking_or_replacing_the_grant_stops_the_next_save(self):
        for change in ('revoke', 'new_grant'):
            with self.subTest(change=change):
                f, _, _ = self.granted_context()
                if change == 'revoke':self.revoke(f)
                else:self.grant(f)
                before = self.sqlstate(f)['durable']
                out = f.core.execute('commit_memory', self.source_request(f))
                self.assertFalse(out['ok'])
                self.assertEqual(out['error']['code'], 'REBASE_REQUIRED')
                self.assertIn('Project Memory Setup', out['error']['message'])
                self.assertFalse(out['durable_committed'])
                self.assertEqual(before, self.sqlstate(f)['durable'])

    def test_the_grant_never_approves_operative_knowledge(self):
        f, _, _ = self.granted_context()
        request = self.source_request(f, mutations=[{'action': 'create', 'kind': 'decision', 'id': 'DEC-GRANT',
            'expected_version': 0, 'status': 'accepted',
            'content': {'summary': 'Unattended acceptance attempt', 'body': 'Must need approval.'}}],
            output_records={'batch-manifest': [{'kind': 'decision', 'id': 'DEC-GRANT'}]})
        out = f.core.execute('commit_memory', request)
        self.assertFalse(out['ok'])
        self.assertIn('approval', out['error']['message'])
        self.assertFalse(out['durable_committed'])

    def test_model_json_cannot_supply_or_widen_a_grant(self):
        f = self.ready();self.capture_current(f)
        out = f.core.execute('prepare_context', self.prepare_request(f, input_mode='current_request',
            standing_grant={'grant_id': str(uuid.uuid4()), 'granted_ms': GRANT_MS}))
        self.assertFalse(out['ok']);self.assertFalse(out['data']['mutation_ready'])
        module = f.module.load_module('pm651_test_adapter', 'memory_v61_adapter.py')
        with self.assertRaises(Exception):
            module.invoke(f.legacy, str(f.db), 'discover', {'api_version': 2},
                          adapter_capabilities={'standing_grant': {'grant_id': 'not-a-uuid', 'granted_ms': GRANT_MS}})

    def test_discovery_reports_an_active_grant(self):
        f = self.ready();grant = self.grant(f)
        out = f.core.execute('discover', {'api_version': 2, 'request_id': str(uuid.uuid4())})
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['cowork_standing_grant']['granted_ms'], grant['granted_ms'])


class NonCoworkSessionTests(GrantHelpers):
    def test_a_grant_never_covers_another_host_chat(self):
        f = self.ready();self.capture_current(f);self.grant(f)
        out = self.prepare_granted(f)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'], 'CURRENT_REQUEST_CAPTURE_REQUIRED')
        self.assertIn('Cowork', out['error']['message'])
