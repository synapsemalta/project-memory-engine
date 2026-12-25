# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Exact file-plan recovery/rollback on disposable local folders."""
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
import memory_v65_upgrade_files as files


class UpgradeFilesTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.audit=self.root/'project_memory/upgrade-audits/650'
        self.audit.mkdir(parents=True,mode=0o700)
        self.code='project_memory/scripts/example.py'
        self.settings='.codex/config.toml'
        self.put(self.code,b'old code\n',0o700)
        self.put(self.settings,b'model="existing"\r\n# BEGIN PROJECT MEMORY 6.4.2\r\nold\r\n# END PROJECT MEMORY 6.4.2\r\n# retain \xe2\x82\xac\r\n')
        for path in files.PROTECTED:self.put(path,b'keep exact\r\n')

    def put(self,path,raw,mode=0o600):
        target=self.root/path;target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(raw);target.chmod(mode)

    def bundle(self):
        before=(self.root/self.settings).read_bytes()
        return files.FileBundle(self.root,{self.code:(b'new code\n',0o700),
            'project_memory/scripts/new.py':(b'new helper\n',0o600),
            self.settings:(files.replace_managed(before,b'new configuration'),0o600)})

    def test_managed_replacement_keeps_all_outside_bytes_and_is_idempotent(self):
        before=(self.root/self.settings).read_bytes();after=files.replace_managed(before,b'new')
        self.assertTrue(files.outside_preserved(before,after))
        self.assertTrue(after.startswith(b'model="existing"\r\n'))
        self.assertTrue(after.endswith(b'\r\n# retain \xe2\x82\xac\r\n'))
        self.assertEqual(files.replace_managed(after,b'new'),after)

    def test_new_managed_block_does_not_strip_existing_whitespace(self):
        for before in (b'',b'raw  ',b'raw\r\n\r\n',b'raw\n'):
            with self.subTest(before=before):
                after=files.replace_managed(before,b'new')
                self.assertTrue(after.startswith(before));self.assertTrue(files.outside_preserved(before,after))

    def test_malformed_duplicate_or_newer_managed_block_refuses(self):
        original=(self.root/self.settings).read_bytes()
        for before in (original+original,original.replace(b'END',b'BEGIN'),
                       original.replace(b'6.4.2',b'9.0.0'),b'# BEGIN PROJECT MEMORY unknown\n'):
            with self.subTest(before=before),self.assertRaises(ValueError):files.replace_managed(before,b'new')

    def test_unmanaged_edits_and_memory_hook_backup_targets_refuse(self):
        with self.assertRaisesRegex(ValueError,'Unmanaged'):
            files.FileBundle(self.root,{self.settings:(files.replace_managed(b'other',b'new'),0o600)})
        for path in ('project_memory/memory.sqlite','project_memory/runtime/continuity.sqlite',
                     '.codex/hooks.json','project_memory/upgrade-audits/a.py','child/project_memory/scripts/a.py',
                     '../escape.py','project_memory/scripts/../config.yaml','project_memory/scripts/a.pre-v642.bak'):
            with self.subTest(path=path),self.assertRaisesRegex(ValueError,'owned'):
                files.FileBundle(self.root,{path:(b'forbidden',0o600)})

    def test_install_preserves_settings_backups_modes_and_resumes_partial_copy(self):
        bundle=self.bundle();record=bundle.backup(self.audit);before=bundle.protected()
        original=files.atomic_write
        def interrupt(path,raw,mode=0o600):
            if Path(path).name=='new.py':raise OSError('fixture interruption')
            original(path,raw,mode)
        with mock.patch.object(files,'atomic_write',interrupt),self.assertRaisesRegex(OSError,'interruption'):
            bundle.install(self.audit,record)
        self.assertEqual((self.root/self.code).read_bytes(),b'new code\n')
        bundle.install(self.audit,record);bundle.install(self.audit,record)
        self.assertEqual(bundle.protected(),before)
        self.assertEqual((self.audit/'prior-files'/self.code).read_bytes(),b'old code\n')
        self.assertEqual(files.state(self.root/self.code),record['files'][self.code]['after'])

    def test_changed_owned_file_or_protected_settings_refuses_before_any_write(self):
        for target in (self.code,'project_memory/config.yaml'):
            with self.subTest(target=target):
                bundle=self.bundle();audit=self.audit/Path(target).name;audit.mkdir()
                record=bundle.backup(audit);self.put(target,b'newer user content')
                with self.assertRaises(ValueError):bundle.install(audit,record)
                self.assertEqual((self.root/target).read_bytes(),b'newer user content')
                self.assertFalse((self.root/'project_memory/scripts/new.py').exists())

    def test_corrupted_backup_or_file_record_refuses(self):
        bundle=self.bundle();record=bundle.backup(self.audit)
        changed=copy.deepcopy(record);changed['files'][self.code]['before']['sha256']='0'*64
        with self.assertRaisesRegex(ValueError,'exact file-plan'):bundle.install(self.audit,changed)
        (self.audit/'prior-files'/self.code).write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError,'backup changed'):bundle.install(self.audit,record)
        self.assertEqual((self.root/self.code).read_bytes(),b'old code\n')

    def test_rollback_restores_code_and_keeps_newer_unmanaged_settings(self):
        bundle=self.bundle();record=bundle.backup(self.audit);bundle.install(self.audit,record)
        self.put('project_memory/config.yaml',b'newer configuration\r\n')
        newer=(self.root/self.settings).read_bytes()+b'# later user preference\r\n'
        self.put(self.settings,newer)
        payloads=bundle.rollback_payloads(self.audit,record)
        rollback=files.FileBundle(self.root,payloads,rollback=True)
        audit=self.audit/'rollback';audit.mkdir(mode=0o700)
        reverse=rollback.backup(audit);rollback.install(audit,reverse);rollback.install(audit,reverse)
        self.assertEqual((self.root/self.code).read_bytes(),b'old code\n')
        self.assertFalse((self.root/'project_memory/scripts/new.py').exists())
        self.assertEqual((self.root/'project_memory/config.yaml').read_bytes(),b'newer configuration\r\n')
        self.assertEqual((self.root/self.settings).read_bytes(),
            (self.audit/'prior-files'/self.settings).read_bytes()+b'# later user preference\r\n')

    def test_changed_managed_block_or_installed_code_refuses_rollback(self):
        bundle=self.bundle();record=bundle.backup(self.audit);bundle.install(self.audit,record)
        original=(self.root/self.settings).read_bytes()
        self.put(self.settings,original.replace(b'new configuration',b'custom configuration'))
        with self.assertRaisesRegex(ValueError,'Managed instructions changed'):bundle.rollback_payloads(self.audit,record)
        self.put(self.settings,original);self.put(self.code,b'newer developer code')
        with self.assertRaisesRegex(ValueError,'Installed code changed'):bundle.rollback_payloads(self.audit,record)

    @unittest.skipIf(os.name=='nt','Symlink creation requires an actual Windows privilege fixture.')
    def test_symbolic_and_hard_link_targets_refuse(self):
        target=self.root/self.code;target.unlink();target.symlink_to(self.root/'CLAUDE.md')
        with self.assertRaises(ValueError):self.bundle()
        target.unlink();os.link(self.root/'CLAUDE.md',target)
        with self.assertRaisesRegex(ValueError,'hard-link'):self.bundle()

    @unittest.skipIf(os.name=='nt','POSIX FIFO check; Windows uses native file admission.')
    def test_fifo_audit_and_journal_refuse_without_blocking(self):
        bundle=self.bundle();record=bundle.backup(self.audit)
        path=self.audit/'installed-files'/self.code;path.unlink();os.mkfifo(path)
        with self.assertRaisesRegex(ValueError,'regular'):files.FileBundle.from_record(self.root,self.audit,record)
        from memory_v65_upgrade import read_record
        journal=self.audit/'fixture-journal.json';os.mkfifo(journal)
        with self.assertRaisesRegex(ValueError,'regular'):read_record(journal)


if __name__=='__main__':unittest.main()
