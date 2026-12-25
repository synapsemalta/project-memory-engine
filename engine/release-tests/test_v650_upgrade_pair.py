# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Interrupted S8 paired phases on real disposable stores; no live upgrade."""
import copy
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
from test_v620_m1 import M1Fixture
from memory_v65_upgrade_pair import UpgradePair,validate_feature_schema


class UpgradePairTests(M1Fixture):
    def ready(self):
        f=self.fixture('local-direct');f.core._close_direct_readers()
        audit=f.memory/'upgrade-audits'/'fixture-650';audit.mkdir(parents=True,mode=0o700)
        return f,audit

    def journal(self,audit):
        path=audit/'phase.json'
        def write(value):path.write_text(json.dumps(value,sort_keys=True))
        return path,write

    def test_paired_online_backups_and_additive_commit_preserve_original_rows(self):
        f,audit=self.ready();path,write=self.journal(audit);journal={}
        with UpgradePair(f.memory,quiesced=True) as pair:
            before=copy.deepcopy(pair.before);pair.backup(audit,journal,write)
            self.assertEqual(set(journal['pair_preservation']['backups']),{'durable','continuity'})
            proof=pair.stage_schema(journal,write);self.assertTrue(proof['preserved'])
            self.assertIn('pm65_meta',proof['added_tables']['continuity'])
            pair.commit_schema(journal,write)
        saved=json.loads(path.read_text());self.assertTrue(saved['pair_preservation']['schema_committed'])
        for plane in ('durable','continuity'):
            backup=audit/(plane+'.sqlite')
            self.assertFalse(Path(str(backup)+'-wal').exists())
            self.assertFalse(Path(str(backup)+'-shm').exists())
            with sqlite3.connect(backup.as_uri()+'?mode=ro',uri=True) as conn:
                self.assertEqual(conn.execute('PRAGMA journal_mode').fetchone()[0],'delete')
        with UpgradePair(f.memory,quiesced=True) as resumed:
            self.assertTrue(resumed.resume(audit,saved)['schema_already_committed'])
            self.assertEqual(resumed.before,before)

    def test_precommit_interruption_rolls_back_schema_and_resumes_original_backups(self):
        f,audit=self.ready();path,write=self.journal(audit);journal={}
        with self.assertRaisesRegex(RuntimeError,'fixture'):
            with UpgradePair(f.memory,quiesced=True) as pair:
                pair.backup(audit,journal,write);pair.stage_schema(journal,write)
                raise RuntimeError('fixture interrupted file copy')
        saved=json.loads(path.read_text());backups=copy.deepcopy(saved['pair_preservation']['backups'])
        with UpgradePair(f.memory,quiesced=True) as resumed:
            self.assertFalse(resumed.resume(audit,saved)['schema_already_committed'])
            resumed.stage_schema(saved,write);resumed.commit_schema(saved,write)
        self.assertEqual(json.loads(path.read_text())['pair_preservation']['backups'],backups)

    def test_commit_before_receipt_loss_is_recognized_without_restoring_memory(self):
        f,audit=self.ready();path,write=self.journal(audit);journal={}
        def fail(value):
            if value['pair_preservation']['schema_committed']:raise RuntimeError('fixture lost final receipt')
            write(value)
        with self.assertRaisesRegex(RuntimeError,'final receipt'):
            with UpgradePair(f.memory,quiesced=True) as pair:
                pair.backup(audit,journal,write);pair.stage_schema(journal,write);pair.commit_schema(journal,fail)
        saved=json.loads(path.read_text());self.assertFalse(saved['pair_preservation']['schema_committed'])
        with UpgradePair(f.memory,quiesced=True) as resumed:
            self.assertTrue(resumed.resume(audit,saved)['schema_already_committed'])
            resumed.stage_schema(saved,write);resumed.commit_schema(saved,write)

    def test_newer_writes_refuse_automatic_resume_without_removing_them(self):
        f,audit=self.ready();path,write=self.journal(audit);journal={}
        with UpgradePair(f.memory,quiesced=True) as pair:
            pair.backup(audit,journal,write);pair.stage_schema(journal,write);pair.commit_schema(journal,write)
        with sqlite3.connect(f.memory/'runtime/continuity.sqlite') as conn:
            conn.execute("INSERT INTO pm65_meta VALUES('newer_fixture','keep-me')")
        saved=json.loads(path.read_text())
        with UpgradePair(f.memory,quiesced=True) as resumed:
            with self.assertRaisesRegex(ValueError,'newer writes'):resumed.resume(audit,saved)
        with sqlite3.connect(f.memory/'runtime/continuity.sqlite') as conn:
            self.assertEqual(conn.execute("SELECT value FROM pm65_meta WHERE key='newer_fixture'").fetchone()[0],'keep-me')

    def test_changed_backup_is_refused_and_original_pair_is_not_replaced(self):
        f,audit=self.ready();path,write=self.journal(audit);journal={}
        with UpgradePair(f.memory,quiesced=True) as pair:pair.backup(audit,journal,write)
        target=audit/'durable.sqlite'
        with target.open('ab') as stream:stream.write(b'fixture corruption')
        with UpgradePair(f.memory,quiesced=True) as resumed:
            before=copy.deepcopy(resumed.before)
            with self.assertRaisesRegex(ValueError,'backup changed'):resumed.resume(audit,journal)
            self.assertEqual(resumed.before,before);self.assertTrue(resumed.unchanged()['preserved'])

    def test_missing_quiescence_and_shared_storage_refuse_before_opening_sqlite(self):
        f,_=self.ready()
        with self.assertRaisesRegex(ValueError,'quiesced'):UpgradePair(f.memory)
        with mock.patch('memory_v65_upgrade_pair.assert_local_storage',side_effect=OSError('fixture FUSE')):
            with mock.patch('memory_v65_upgrade_pair.sqlite3.connect',side_effect=AssertionError('no SQLite before admission')):
                with self.assertRaisesRegex(OSError,'FUSE'):
                    with UpgradePair(f.memory,quiesced=True):pass

    def test_malformed_existing_feature_table_is_refused_without_changing_rows(self):
        f,audit=self.ready();_,write=self.journal(audit);journal={}
        with sqlite3.connect(f.memory/'runtime/continuity.sqlite') as conn:
            conn.execute('CREATE TABLE pm65_meta(key TEXT,value TEXT)')
            conn.execute("INSERT INTO pm65_meta VALUES('feature_version','1')")
        with UpgradePair(f.memory,quiesced=True) as pair:
            pair.backup(audit,journal,write)
            with self.assertRaisesRegex(ValueError,'incompatible'):pair.stage_schema(journal,write)
            self.assertTrue(pair.unchanged()['preserved'])

    def test_unknown_trigger_on_feature_table_is_refused_before_ensure(self):
        f,audit=self.ready();_,write=self.journal(audit);journal={}
        from memory_v65_schema import ensure
        with sqlite3.connect(f.memory/'runtime/continuity.sqlite') as conn:
            conn.execute('BEGIN IMMEDIATE');ensure(conn)
            conn.execute("CREATE TRIGGER alien AFTER INSERT ON pm65_meta BEGIN DELETE FROM pm65_meta; END")
        with UpgradePair(f.memory,quiesced=True) as pair:
            pair.backup(audit,journal,write)
            with self.assertRaisesRegex(ValueError,'incompatible'):pair.stage_schema(journal,write)
            self.assertTrue(pair.unchanged()['preserved'])

    def test_already_committed_resume_rechecks_feature_guard(self):
        f,audit=self.ready();_,write=self.journal(audit);journal={}
        with UpgradePair(f.memory,quiesced=True) as pair:
            pair.backup(audit,journal,write);pair.stage_schema(journal,write);pair.commit_schema(journal,write)
        with UpgradePair(f.memory,quiesced=True) as pair:
            pair.resume(audit,journal)
            with mock.patch('memory_v65_upgrade_pair.ensure',side_effect=ValueError('fixture version guard')) as guard:
                with self.assertRaisesRegex(ValueError,'version guard'):pair.stage_schema(journal,write)
                guard.assert_called_once()

    def test_resume_admits_local_audit_before_reading_backup(self):
        f,audit=self.ready();_,write=self.journal(audit);journal={}
        with UpgradePair(f.memory,quiesced=True) as pair:pair.backup(audit,journal,write)
        with UpgradePair(f.memory,quiesced=True) as pair:
            with mock.patch('memory_v65_upgrade_pair.assert_local_storage',side_effect=OSError('fixture NFS')):
                with mock.patch('memory_v65_upgrade_pair.sqlite3.connect',side_effect=AssertionError('no backup read')):
                    with self.assertRaisesRegex(OSError,'NFS'):pair.resume(audit,journal)
