# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Final publication crashes on disposable paired stores, never live projects."""
import copy
import json
from pathlib import Path
from unittest import mock

from test_v620_m1 import M1Fixture
import test_v650_upgrade_coordinator as fixtures
import memory_v65_upgrade as upgrade
from memory_v65_upgrade_pair import UpgradePair


class UpgradeCompletionTests(M1Fixture):
    ready = fixtures.UpgradeCoordinatorTests.ready
    record = fixtures.UpgradeCoordinatorTests.record
    apply = fixtures.UpgradeCoordinatorTests.apply
    newer_notice = fixtures.UpgradeCoordinatorTests.newer_notice

    def interrupted_final(self, phase, ordering):
        f, payloads = self.ready()
        if phase == 'rollback':
            self.apply(f, payloads)
        pending = f.memory / ('runtime/' + phase + '-8.3.1.json')
        original = upgrade.atomic_write
        def fault(path, raw, mode=0o600):
            if json.loads(raw)['state'] == 'complete':
                if ordering == 'audit_first' and Path(path) == pending:
                    raise OSError('fixture final publication interruption')
                if ordering == 'legacy_current_first' and Path(path).name == 'OPERATION-REPORT.json':
                    original(pending, raw, mode)
                    raise OSError('fixture final publication interruption')
            return original(path, raw, mode)
        with mock.patch.object(upgrade, 'atomic_write', fault), self.assertRaisesRegex(OSError, 'final publication'):
            self.run_phase(f, payloads, phase)
        current = self.record(f, phase)
        audit = Path(current['audit']) / 'OPERATION-REPORT.json'
        retained = json.loads(audit.read_bytes())
        self.assertEqual({current['state'], retained['state']}, {'complete', 'installing'})
        self.assertFalse(upgrade.publication_complete(f.memory, current))
        return f, payloads, pending, audit

    def run_phase(self, f, payloads, phase, **options):
        if phase == 'rollback':
            return upgrade.rollback_verified_install(f.root, fixtures.PACKAGE, quiesced=True, **options)
        return self.apply(f, payloads, **options)

    def pair_state(self, f):
        with UpgradePair(f.memory, quiesced=True) as pair:
            return copy.deepcopy(pair.before)

    def test_both_publication_orders_resume_both_phases_without_replaying_effects(self):
        for phase in ('upgrade', 'rollback'):
            for ordering in ('audit_first', 'legacy_current_first'):
                with self.subTest(phase=phase, ordering=ordering):
                    f, payloads, pending, audit = self.interrupted_final(phase, ordering)
                    before = self.pair_state(f); current = self.record(f, phase)
                    with self.assertRaisesRegex(ValueError, 'resume'):
                        self.run_phase(f, payloads, phase)
                    with mock.patch.object(upgrade.FileBundle, 'install', side_effect=AssertionError('file replay')), \
                         mock.patch.object(UpgradePair, 'backup', side_effect=AssertionError('backup replay')), \
                         mock.patch.object(UpgradePair, 'stage_schema', side_effect=AssertionError('schema replay')), \
                         mock.patch.object(UpgradePair, 'commit_schema', side_effect=AssertionError('commit replay')):
                        result = self.run_phase(f, payloads, phase, resume=True)
                    self.assertTrue(result['completion_publication_repaired'])
                    self.assertEqual(result['audit'], current['audit'])
                    self.assertEqual(pending.read_bytes(), audit.read_bytes())
                    self.assertEqual(self.pair_state(f), before)
                    self.assertTrue(upgrade.publication_complete(f.memory, self.record(f, phase)))
                    self.assertEqual(self.record(f, phase)['pair_preservation']['backups'], current['pair_preservation']['backups'])

    def test_newer_writes_are_preserved_and_neither_record_is_republished(self):
        for phase in ('upgrade', 'rollback'):
            for ordering in ('audit_first', 'legacy_current_first'):
                with self.subTest(phase=phase, ordering=ordering):
                    f, payloads, pending, audit = self.interrupted_final(phase, ordering)
                    self.newer_notice(f); before = self.pair_state(f)
                    records = pending.read_bytes(), audit.read_bytes()
                    with self.assertRaisesRegex(ValueError, 'newer writes'):
                        self.run_phase(f, payloads, phase, resume=True)
                    self.assertEqual(self.pair_state(f), before)
                    self.assertEqual((pending.read_bytes(), audit.read_bytes()), records)

    def test_changed_code_refuses_publication_repair(self):
        f, payloads, pending, audit = self.interrupted_final('upgrade', 'legacy_current_first')
        code = f.memory / 'scripts/fixture.py'; code.write_bytes(b'newer code\n')
        records = pending.read_bytes(), audit.read_bytes()
        with self.assertRaisesRegex(ValueError, 'Installed-file verification'):
            self.apply(f, payloads, resume=True)
        self.assertEqual(code.read_bytes(), b'newer code\n')
        self.assertEqual((pending.read_bytes(), audit.read_bytes()), records)

    def test_disagreeing_final_records_cannot_be_reconciled(self):
        f, payloads, pending, audit = self.interrupted_final('upgrade', 'audit_first')
        value = json.loads(audit.read_bytes()); value['package_manifest_sha256'] = 'b' * 64
        audit.write_text(json.dumps(value)); records = pending.read_bytes(), audit.read_bytes()
        with self.assertRaisesRegex(ValueError, 'records disagree'):
            self.apply(f, payloads, resume=True)
        self.assertEqual((pending.read_bytes(), audit.read_bytes()), records)

    def test_opposite_operation_waits_for_completion_publication(self):
        f, payloads, _, _ = self.interrupted_final('upgrade', 'legacy_current_first')
        with self.assertRaisesRegex(ValueError, 'opposite operation'):
            self.run_phase(f, payloads, 'rollback')
        self.assertFalse((f.memory / 'runtime/rollback-8.3.1.json').exists())

    def test_interruption_during_repair_can_retry_the_same_audit(self):
        f, payloads, pending, audit = self.interrupted_final('upgrade', 'audit_first')
        original = upgrade.atomic_write; records = pending.read_bytes(), audit.read_bytes()
        def fault(path, raw, mode=0o600):
            if Path(path) == pending:
                raise OSError('fixture repair interruption')
            return original(path, raw, mode)
        with mock.patch.object(upgrade, 'atomic_write', fault), self.assertRaisesRegex(OSError, 'repair interruption'):
            self.apply(f, payloads, resume=True)
        self.assertEqual((pending.read_bytes(), audit.read_bytes()), records)
        result = self.apply(f, payloads, resume=True)
        self.assertEqual(result['audit'], str(audit.parent))
        self.assertEqual(pending.read_bytes(), audit.read_bytes())
