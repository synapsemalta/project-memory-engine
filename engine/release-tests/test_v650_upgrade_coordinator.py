# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Integrated S8 coordination on real disposable pairs and explicit fixture files.

These are not package-verification or native-host qualification tests.
"""
import copy
import json
from pathlib import Path
import sqlite3
import sys
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
from test_v620_m1 import M1Fixture
import memory_v65_upgrade as upgrade
import memory_v65_upgrade_files as files
from memory_v65_upgrade_pair import UpgradePair
from memory_v65_preservation import compare_pairs

PACKAGE='a'*64


class UpgradeCoordinatorTests(M1Fixture):
    def ready(self):
        f=self.fixture('local-direct');f.core._close_direct_readers()
        target=f.memory/'scripts/fixture.py';target.parent.mkdir(exist_ok=True)
        target.write_bytes(b'old code\n');target.chmod(0o700)
        config=f.root/'.codex/config.toml';config.parent.mkdir(exist_ok=True)
        before=b'model="existing"\r\n# BEGIN PROJECT MEMORY 6.4.2\r\nold\r\n# END PROJECT MEMORY 6.4.2\r\n'
        config.write_bytes(before);config.chmod(0o600)
        payloads={'project_memory/scripts/fixture.py':(b'new code\n',0o700),
                  'project_memory/scripts/new.py':(b'added\n',0o600),
                  '.codex/config.toml':(files.replace_managed(before,b'new'),0o600)}
        return f,payloads

    def record(self,f,kind='upgrade'):
        return json.loads((f.memory/('runtime/'+kind+'-8.3.1.json')).read_bytes())

    def apply(self,f,payloads,**options):
        return upgrade.apply_verified_plan(f.root,payloads,PACKAGE,quiesced=True,**options)

    def newer_notice(self,f):
        # Exercise the real writer guards; do not bypass metadata triggers to
        # fabricate a newer durable row for the preservation test.
        result=f.core.execute('request_notice',self.notice(f,observation={'task_run_id':f.identity['task_run_id']}))
        self.assertTrue(result['ok'],result);f.core._close_direct_readers()

    def interrupt_copy(self,path,raw,mode=0o600):
        if Path(path).name=='new.py' and Path(path).parent.name=='scripts' and 'upgrade-audits' not in Path(path).parts:
            raise OSError('fixture copy interruption')
        self.original_write(path,raw,mode)

    def test_upgrade_then_code_rollback_keeps_new_rows_and_newer_settings(self):
        f,payloads=self.ready();result=self.apply(f,payloads)
        self.assertIn('pm65_meta',result['added_tables']['continuity'])
        self.assertFalse(result['memory_restored']);self.assertFalse(result['native_host_qualified'])
        self.newer_notice(f)
        with sqlite3.connect(f.memory/'runtime/continuity.sqlite') as conn:conn.execute("INSERT INTO pm65_meta VALUES('after_upgrade_fixture','keep working')")
        config=f.root/'.codex/config.toml';config.write_bytes(config.read_bytes()+b'# later preference\r\n')
        yaml=f.memory/'config.yaml';yaml.write_bytes(yaml.read_bytes()+b'\r\n# later setting\r\n');yaml_before=yaml.read_bytes()
        with UpgradePair(f.memory,quiesced=True) as pair:before=copy.deepcopy(pair.before)
        result=upgrade.rollback_verified_install(f.root,PACKAGE,quiesced=True)
        with UpgradePair(f.memory,quiesced=True) as pair:self.assertTrue(compare_pairs(before,pair.before)['preserved'])
        self.assertEqual((f.memory/'scripts/fixture.py').read_bytes(),b'old code\n')
        self.assertFalse((f.memory/'scripts/new.py').exists())
        self.assertEqual(yaml.read_bytes(),yaml_before)
        self.assertIn(b'# later preference\r\n',config.read_bytes());self.assertIn(b'6.4.2',config.read_bytes())
        self.assertTrue(result['code_only_rollback']);self.assertEqual(result['added_tables'],{'durable':[],'continuity':[]})

    def test_copy_interruption_resumes_same_backup_pair_and_exact_file_plan(self):
        f,payloads=self.ready();self.original_write=files.atomic_write
        with mock.patch.object(files,'atomic_write',self.interrupt_copy),self.assertRaisesRegex(OSError,'copy interruption'):
            self.apply(f,payloads)
        record=self.record(f);self.assertEqual(record['state'],'installing')
        with UpgradePair(f.memory,quiesced=True) as pair:self.assertNotIn('pm65_meta',pair.before['stores']['continuity']['tables'])
        with self.assertRaisesRegex(ValueError,'Interrupted'):self.apply(f,payloads)
        result=self.apply(f,payloads,resume=True)
        self.assertEqual(result['audit'],record['audit'])
        self.assertEqual(self.record(f)['pair_preservation']['backups'],record['pair_preservation']['backups'])

    def test_committed_schema_with_lost_receipt_resumes_without_replaying_memory(self):
        f,payloads=self.ready();original=upgrade.atomic_write
        def fail(path,raw,mode=0o600):
            if Path(path).name=='upgrade-8.3.1.json':
                value=json.loads(raw)
                if (value.get('pair_preservation') or {}).get('schema_committed'):
                    raise OSError('fixture final receipt loss')
            original(path,raw,mode)
        with mock.patch.object(upgrade,'atomic_write',fail),self.assertRaisesRegex(OSError,'receipt loss'):
            self.apply(f,payloads)
        record=self.record(f);self.assertFalse(record['pair_preservation']['schema_committed'])
        with UpgradePair(f.memory,quiesced=True) as pair:before=copy.deepcopy(pair.before)
        result=self.apply(f,payloads,resume=True)
        with UpgradePair(f.memory,quiesced=True) as pair:self.assertEqual(pair.before,before)
        self.assertEqual(result['audit'],record['audit'])

    def test_partial_prior_file_backup_is_reused_after_interruption(self):
        f,payloads=self.ready();original=files.atomic_write
        def fail(path,raw,mode=0o600):
            if 'prior-files' in Path(path).parts and Path(path).name=='config.toml':raise OSError('fixture prior-file interruption')
            original(path,raw,mode)
        with mock.patch.object(files,'atomic_write',fail),self.assertRaisesRegex(OSError,'prior-file'):
            self.apply(f,payloads)
        record=self.record(f);self.assertIsNone(record['file_plan']);backups=record['pair_preservation']['backups']
        result=self.apply(f,payloads,resume=True)
        self.assertEqual(result['audit'],record['audit']);self.assertEqual(self.record(f)['pair_preservation']['backups'],backups)

    def test_newer_memory_after_interruption_is_retained_and_resume_refused(self):
        f,payloads=self.ready();self.original_write=files.atomic_write
        with mock.patch.object(files,'atomic_write',self.interrupt_copy),self.assertRaises(OSError):self.apply(f,payloads)
        self.newer_notice(f)
        with UpgradePair(f.memory,quiesced=True) as pair:before=copy.deepcopy(pair.before)
        with self.assertRaisesRegex(ValueError,'newer writes'):self.apply(f,payloads,resume=True)
        with UpgradePair(f.memory,quiesced=True) as pair:self.assertEqual(pair.before,before)

    def test_partial_rollback_resumes_its_own_record_and_current_store_backups(self):
        f,payloads=self.ready();self.apply(f,payloads);original=files.atomic_write
        def fail(path,raw,mode=0o600):
            if Path(path)==f.root/'.codex/config.toml':raise OSError('fixture rollback interruption')
            original(path,raw,mode)
        with mock.patch.object(files,'atomic_write',fail),self.assertRaisesRegex(OSError,'rollback interruption'):
            upgrade.rollback_verified_install(f.root,PACKAGE,quiesced=True)
        record=self.record(f,'rollback');self.assertEqual(record['state'],'installing')
        with self.assertRaisesRegex(ValueError,'opposite operation'):self.apply(f,payloads)
        result=upgrade.rollback_verified_install(f.root,PACKAGE,quiesced=True,resume=True)
        self.assertEqual(result['audit'],record['audit'])
        self.assertEqual((f.memory/'scripts/fixture.py').read_bytes(),b'old code\n')

    def test_changed_package_and_audit_payload_refuse_rollback(self):
        f,payloads=self.ready();result=self.apply(f,payloads)
        with self.assertRaisesRegex(ValueError,'exact package'):
            upgrade.rollback_verified_install(f.root,'b'*64,quiesced=True)
        audit=Path(result['audit']);(audit/'installed-files/project_memory/scripts/fixture.py').write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError,'audit changed'):
            upgrade.rollback_verified_install(f.root,PACKAGE,quiesced=True)
        self.assertEqual((f.memory/'scripts/fixture.py').read_bytes(),b'new code\n')

    def test_no_quiescence_means_no_upgrade_journal_or_new_audit(self):
        f,payloads=self.ready()
        with self.assertRaisesRegex(ValueError,'quiesced'):upgrade.apply_verified_plan(f.root,payloads,PACKAGE)
        self.assertFalse((f.memory/'runtime/upgrade-8.3.1.json').exists())
        self.assertFalse((f.memory/'upgrade-audits').exists())

    def test_incomplete_backup_pair_is_retained_and_retried_in_fresh_audit(self):
        f,payloads=self.ready()
        import memory_db
        original=memory_db._sqlite_snapshot
        def fail(source,destination):
            if Path(destination).name=='continuity.sqlite':raise OSError('fixture second backup failure')
            original(source,destination)
        with mock.patch.object(memory_db,'_sqlite_snapshot',fail),self.assertRaisesRegex(OSError,'second backup'):
            self.apply(f,payloads)
        previous=self.record(f);old=Path(previous['audit']);raw=(old/'durable.sqlite').read_bytes()
        self.assertIsNone(previous['pair_preservation']);self.assertEqual(previous['state'],'backing_up')
        result=self.apply(f,payloads,resume=True)
        self.assertNotEqual(result['audit'],str(old));self.assertEqual((old/'durable.sqlite').read_bytes(),raw)
        self.assertEqual(self.record(f)['retained_incomplete_audits'],[str(old)])
