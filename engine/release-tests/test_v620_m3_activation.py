# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""B09 only: disposable activation fixtures, no performance qualification."""
import contextlib
import copy
import json
import os
from pathlib import Path
import shutil
from unittest import mock

from test_v610_core import SCRIPTS, load
from test_v610_migration import StoreFixture
from handoff_experiment import experimental_handoff


class HandoffActivationTests(StoreFixture):
    def setUp(self):
        super().setUp()
        self.migrate()
        self.handoff = load('activation_test_handoff', SCRIPTS / 'memory_v62_handoff.py')
        self.source = self.root / 'source'
        self.source.mkdir()
        for p in SCRIPTS.iterdir():
            if p.is_file() and (p.suffix in {'.py', '.sh', '.ps1'} or p.name.startswith('handoff_')):
                shutil.copy2(p, self.source / p.name)
        self.handoff._DIRECTORY = self.source
        self.manifest = self.source / 'handoff_qualification.json'
        self.core.interface['jobs'] = {'completion_claim_handoff': True, 'embedding_parallelism': 1}

    def entry(self):
        observed = self.handoff._observe(self.core)
        worker = observed.pop('worker_limit')
        return {**observed, 'qualification_id': 'B09-fixture', 'worker_limits': [worker],
                'status': 'qualified', 'valid_from_ms': self.core.now() - 10000,
                'expires_at_ms': self.core.now() + 60000, 'evidence_sha256': 'a' * 64,
                'review': {'disposition': 'approved', 'reference': 'B09 synthetic fixture only'}}

    def publish(self, entries):
        self.manifest.write_text(json.dumps({'manifest_version': 1, 'qualified_profiles': entries}))

    def disabled(self, reason=None):
        result = self.handoff.resolve(self.core)
        self.assertFalse(result['effective'], result)
        if reason is not None:
            self.assertEqual(result['reason'], reason, result)
        return result

    def test_false_default_and_empty_manifest_never_activate(self):
        for value in (None, False):
            if value is None:
                self.core.interface.pop('jobs')
            else:
                self.core.interface['jobs'] = {'completion_claim_handoff': value}
            with mock.patch.object(Path, 'read_bytes', side_effect=AssertionError('file read')):
                with mock.patch.object(self.core, 'connection', side_effect=AssertionError('database read')):
                    self.disabled('not_requested')
        self.core.interface['jobs'] = {'completion_claim_handoff': True}
        self.publish([])
        self.disabled('no_qualified_profiles')
        for value in ('true', 1, [], {}):
            self.core.interface['jobs']['completion_claim_handoff'] = value
            self.disabled('invalid_requested_value')

    def test_matching_tuple_activates_only_requested_profile(self):
        entry = self.entry()
        self.publish([entry])
        result = self.handoff.resolve(self.core)
        self.assertTrue(result['effective'], result)
        self.assertEqual(result['reason'], 'qualified')
        self.assertEqual(result['profile'], 'local-direct')
        self.assertEqual(result['qualification_scope']['resolved']['durability'], 'FULL')
        self.assertFalse(result['qualification_scope']['native_certified'])
        # A read connection's synchronous default and a config override cannot
        # relabel the stored writer policy.
        self.core.interface['durability'] = 'NORMAL'
        self.assertTrue(self.handoff.resolve(self.core)['effective'])
        self.core.interface['jobs']['completion_claim_handoff'] = False
        self.disabled('not_requested')

    def test_wrong_profile_durability_worker_and_environment_fail_closed(self):
        base = self.entry()
        variants = [('storage_profile', 'offline-copy'), ('durability', 'NORMAL'),
                    ('worker_limits', [2]), ('environment', {**base['environment'], 'system': 'OtherOS'})]
        for key, value in variants:
            with self.subTest(dimension=key):
                entry = copy.deepcopy(base)
                entry[key] = value
                self.publish([entry])
                self.disabled('no_matching_qualification')
        self.publish([base])
        self.core.explicit_direct = False
        result = self.disabled('qualification_binding_unavailable')
        self.assertEqual(result['profile'], 'offline-copy')
        self.core.explicit_direct = True
        self.core.interface['jobs']['embedding_parallelism'] = 2
        self.disabled('no_matching_qualification')

    def test_changed_runtime_or_numerical_policy_invalidates_entry(self):
        for name in ('memory_v61.py', 'handoff_numerical_policy.json'):
            with self.subTest(file=name):
                self.publish([self.entry()])
                path = self.source / name
                original = path.read_bytes()
                path.write_bytes(original + b'\n')
                self.disabled('no_matching_qualification')
                path.write_bytes(original)
        self.publish([self.entry()])
        (self.source / 'new_runtime.py').write_text('# new source member\n')
        self.disabled('no_matching_qualification')

    def test_revoked_expired_future_and_unreviewed_entries_fail_closed(self):
        base = self.entry()
        changes = [({'status': 'revoked'}, 'qualification_revoked'),
                   ({'expires_at_ms': self.core.now() - 1}, 'qualification_outside_validity'),
                   ({'valid_from_ms': self.core.now() + 1000}, 'qualification_outside_validity'),
                   ({'review': {'disposition': 'pending', 'reference': 'awaiting review'}}, 'qualification_unreviewed')]
        for changeset, reason in changes:
            with self.subTest(reason=reason):
                self.publish([{**base, **changeset}])
                self.disabled(reason)

    def test_missing_malformed_duplicate_or_broader_manifest_fails_closed(self):
        self.manifest.unlink()
        self.disabled('qualification_missing')
        entry = self.entry()
        malformed = ['{', '{"manifest_version":1,"manifest_version":1,"qualified_profiles":[]}',
                     json.dumps({'manifest_version': 1, 'qualified_profiles': [entry, entry]}),
                     json.dumps({'manifest_version': 1, 'qualified_profiles': [{**entry, 'extra': True}]}),
                     json.dumps({'manifest_version': 1, 'qualified_profiles': [{**entry, 'worker_limits': [1, 2, 3]}]}),
                     json.dumps({'manifest_version': 1, 'qualified_profiles': [{**entry, 'environment': {**entry['environment'], 'system': '*'}}]})]
        for raw in malformed:
            with self.subTest(raw=raw[:100]):
                self.manifest.write_text(raw)
                self.disabled('qualification_malformed')

    def test_disposable_in_process_permit_is_exact_and_revoked(self):
        self.publish([])
        with experimental_handoff(self.handoff, self.core, plan_id='B09-predeclared', plan_sha256='b' * 64) as permit:
            result = self.handoff.resolve(self.core)
            self.assertTrue(result['effective'], result)
            self.assertEqual(result['reason'], 'disposable_experiment')
            fresh = load('activation_reloaded_handoff', SCRIPTS / 'memory_v62_handoff.py')
            fresh._DIRECTORY = self.source
            self.assertTrue(fresh.resolve(self.core)['effective'])
            self.core.interface['jobs']['completion_claim_handoff'] = False
            self.disabled('not_requested')
            self.core.interface['jobs']['completion_claim_handoff'] = True
            self.core.interface['jobs']['embedding_parallelism'] = 2
            self.disabled()
            self.core.interface['jobs']['embedding_parallelism'] = 1
            path = self.source / 'memory_v61.py'
            original = path.read_bytes()
            path.write_bytes(original + b'\n')
            self.disabled()
            path.write_bytes(original)
            permit.expires_at_ms = self.core.now() - 1
            self.disabled()
        self.assertFalse(permit.active)
        self.disabled('no_qualified_profiles')
        self.core._handoff_experiment_permit = permit
        self.disabled()
        real_root = self.core.project_root
        self.core.project_root = Path.home()
        with self.assertRaises(ValueError):
            with experimental_handoff(self.handoff, self.core, plan_id='B09', plan_sha256='b' * 64):
                pass
        self.core.project_root = real_root

    def test_request_json_and_environment_cannot_supply_permit(self):
        self.publish([])
        fake = {'effective': True, 'active': True, 'plan_id': 'fake', 'plan_sha256': 'b' * 64}
        self.core.request = {'completion_claim_handoff': True, 'experimental_handoff': fake}
        self.core._handoff_experiment_permit = fake
        with mock.patch.dict(os.environ, {'MEMORY_COMPLETION_CLAIM_HANDOFF': 'true',
                                         'MEMORY_HANDOFF_EXPERIMENT': json.dumps(fake),
                                         'PROJECT_MEMORY_EXPERIMENTAL_PERMIT': 'true'}):
            self.disabled('no_qualified_profiles')
            for field in ('experimental_handoff', 'handoff_qualification', 'completion_claim_handoff'):
                response = self.core.execute('discover', self.req(**{field: fake}))
                self.assertFalse(response['ok'], response)
                self.assertEqual(response['error']['code'], 'VALIDATION_ERROR')

    def test_file_hashing_and_reads_are_outside_database_guard(self):
        self.publish([self.entry()])
        depth = [0]
        connect = self.core.connection
        read_bytes = Path.read_bytes
        @contextlib.contextmanager
        def guarded(*args, **kwargs):
            with connect(*args, **kwargs) as conn:
                depth[0] += 1
                try:
                    yield conn
                finally:
                    depth[0] -= 1
        def checked_read(path):
            self.assertEqual(depth[0], 0, str(path))
            return read_bytes(path)
        with mock.patch.object(self.core, 'connection', guarded):
            with mock.patch.object(Path, 'read_bytes', checked_read):
                self.assertTrue(self.handoff.resolve(self.core)['effective'])
        self.assertEqual(depth[0], 0)
