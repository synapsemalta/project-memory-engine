# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Exercise the verified S8 package front door in disposable projects only."""
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import ModuleType
from unittest import mock
from test_v620_m1 import M1Fixture

ROOT=Path(__file__).resolve().parents[1]


class PackagedUpgradeTests(M1Fixture):
    def ready(self):
        if not (ROOT/'S8-CANDIDATE.json').exists():self.skipTest('Run against a sealed S8 candidate; never bypass package verification.')
        spec=importlib.util.spec_from_file_location('pm650_packaged_upgrader',ROOT/'UPGRADE.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        f=self.fixture('local-direct');f.core._close_direct_readers()
        (f.root/'.codex').mkdir(exist_ok=True)
        prefix=b'model="existing-choice"\r\n\r\n'
        (f.root/'.codex/config.toml').write_bytes(prefix+b'# BEGIN PROJECT MEMORY 6.4.2\r\n# old managed block\r\n# END PROJECT MEMORY 6.4.2\r\n# retain suffix \xe2\x82\xac\r\n')
        (f.root/'AGENTS.md').write_bytes(b'# Existing rules\r\nPreserve me.\r\n')
        (f.root/'.codex/hooks.json').write_bytes(b'{"hooks": {"UserPromptSubmit": []}}\r\n')
        (f.root/'.mcp.json').write_bytes(b'{"mcpServers":{"old-claude":{"command":"/retained/6.4.0/python"}}}\r\n')
        (f.memory/'scripts').mkdir(exist_ok=True)
        (f.memory/'scripts/memory_v62.py').write_bytes(b"VERSION = '6.4.2'\n# retained fixture code\n")
        (f.memory/'scripts/helper.pre-v642.bak').write_bytes(b'old backup bytes\x00')
        return f,module

    def pair_state(self,f,m):
        with m.helpers()[2].UpgradePair(f.memory,quiesced=True) as pair:return pair.before

    def test_packaged_defaults_are_active_without_project_opt_in(self):
        f,m=self.ready()
        import memory_v65_features as features
        self.assertTrue(features.RELEASE_DEFAULTS_ENABLED)
        before=(f.memory/'config.yaml').read_bytes()
        for key in ('v65_scheduler_enabled','v65_recovery_enabled','v65_consolidation_enabled','v65_claude_enabled'):
            self.assertTrue(features.feature_enabled(f.core,key))
        self.assertFalse(features.feature_enabled(f.core,'v65_m1_enabled'))
        self.assertEqual((f.memory/'config.yaml').read_bytes(),before)
        scope=json.loads((ROOT/'RELEASE-SCOPE.json').read_bytes())
        self.assertTrue(scope['automatic_defaults_enabled']);self.assertFalse(scope['native_host_qualified'])

    def test_unrelated_mcp_cache_does_not_block_but_foreign_updater_dependency_does(self):
        f,m=self.ready()
        foreign=ModuleType('fixture');foreign.__file__=str(f.root/'foreign/helper.py')
        with mock.patch.dict(sys.modules,{'memory_v65_meta_probe':foreign,'memory_v65_response_accounting':foreign}):
            m.helpers()
        for name in ('memory_v65_schema','memory_v65_storage','memory_db'):
            with self.subTest(name=name),mock.patch.dict(sys.modules,{name:foreign}):
                with self.assertRaisesRegex(ValueError,'cached dependency '+name):m.helpers()
        self.assertFalse((f.memory/'runtime/upgrade-8.3.1.json').exists())

    def test_read_only_plan_and_missing_quiescence_leave_project_files_unchanged(self):
        f,m=self.ready();before=self.sqlstate(f)
        def tree():return {p.relative_to(f.root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
            for p in f.root.rglob('*') if p.is_file() and not p.name.endswith(('.sqlite','.sqlite-wal','.sqlite-shm'))}
        files=tree();result=m.upgrade(ROOT,f.root,install_mcp=False)
        self.assertEqual(result['state'],'plan');self.assertEqual(result['version'],'8.3.1')
        with self.assertRaisesRegex(ValueError,'quiesced'):m.upgrade(ROOT,f.root,apply=True,install_mcp=False)
        self.assertEqual(tree(),files);self.assertEqual(self.sqlstate(f),before)

    def test_verified_package_preserves_all_old_rows_and_exact_settings(self):
        f,m=self.ready();before=self.pair_state(f,m)
        keep=['project_memory/config.yaml','.codex/hooks.json','.mcp.json','project_memory/scripts/helper.pre-v642.bak']
        protected={p:(f.root/p).read_bytes() for p in keep};config=(f.root/'.codex/config.toml').read_bytes()
        result=m.upgrade(ROOT,f.root,apply=True,quiesced=True,mcp_python=sys.executable)
        after=self.pair_state(f,m)
        from memory_v65_preservation import compare_pairs
        self.assertTrue(compare_pairs(before,after,allowed_new_tables={'continuity':m.helpers()[2].additive_tables()})['preserved'])
        self.assertEqual(protected,{p:(f.root/p).read_bytes() for p in keep})
        self.assertTrue(m.helpers()[1].outside_preserved(config,(f.root/'.codex/config.toml').read_bytes()))
        self.assertIn(b'references/API-8.3.1.md',(f.root/'AGENTS.md').read_bytes())
        self.assertIn(b"VERSION = '8.3.1'",(f.memory/'scripts/memory_v62.py').read_bytes())
        self.assertFalse(result['native_host_qualified'])
        again=m.upgrade(ROOT,f.root,apply=True,quiesced=True,mcp_python=sys.executable)
        self.assertTrue(again['already_current']);self.assertEqual(again['audit'],result['audit'])

    def test_code_only_rollback_front_door_retains_newer_memory_and_unmanaged_config(self):
        f,m=self.ready();old=(f.memory/'scripts/memory_v62.py').read_bytes()
        m.upgrade(ROOT,f.root,apply=True,quiesced=True,mcp_python=sys.executable)
        result=f.core.execute('request_notice',self.notice(f,observation={'task_run_id':f.identity['task_run_id']}))
        self.assertTrue(result['ok'],result);f.core._close_direct_readers()
        before=self.pair_state(f,m)
        p=f.root/'.codex/config.toml';p.write_bytes(p.read_bytes()+b'# user added later\r\n')
        result=m.upgrade(ROOT,f.root,apply=True,quiesced=True,rollback=True)
        self.assertEqual(self.pair_state(f,m),before)
        self.assertEqual((f.memory/'scripts/memory_v62.py').read_bytes(),old)
        self.assertIn(b'# user added later\r\n',p.read_bytes());self.assertIn(b'# old managed block',p.read_bytes())
        self.assertTrue(result['code_only_rollback']);self.assertFalse(result['memory_restored'])

    def test_server_upgrade_is_separate_from_connection_changes_and_is_rolled_back(self):
        f,m=self.ready();server=f.memory/'mcp-server/project_memory_server.py'
        server.parent.mkdir();server.write_bytes(b"__version__ = '6.4.2'\n# prior server fixture\n")
        prior=server.read_bytes();codex=(f.root/'.codex/config.toml').read_bytes();claude=(f.root/'.mcp.json').read_bytes()
        out=m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False,install_server=True)
        self.assertFalse(out['mcp_enabled']);self.assertTrue(out['server_files_enabled'])
        self.assertEqual(server.read_bytes(),(ROOT/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py').read_bytes())
        self.assertEqual((f.root/'.codex/config.toml').read_bytes(),codex)
        self.assertEqual((f.root/'.mcp.json').read_bytes(),claude)
        m.upgrade(ROOT,f.root,apply=True,quiesced=True,rollback=True)
        self.assertEqual(server.read_bytes(),prior)
        self.assertEqual((f.root/'.mcp.json').read_bytes(),claude)

    def test_normal_process_death_during_copy_resumes_verified_original_package(self):
        f,m=self.ready()
        code='''import importlib.util,os,sys
from pathlib import Path
p=Path(sys.argv[1]);root=Path(sys.argv[2])
spec=importlib.util.spec_from_file_location('upgrade650_child',p/'UPGRADE.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
files=m.helpers()[1];original=files.atomic_write
def stop(path,raw,mode=0o600):
    original(path,raw,mode)
    if Path(path)==root/'project_memory/scripts/memory_v62.py':os._exit(77)
files.atomic_write=stop
m.upgrade(p,root,apply=True,quiesced=True,install_mcp=False)
'''
        process=subprocess.run([sys.executable,'-B','-c',code,str(ROOT),str(f.root)],capture_output=True,timeout=90)
        self.assertEqual(process.returncode,77,process.stderr.decode())
        before=json.loads((f.memory/'runtime/upgrade-8.3.1.json').read_bytes())
        result=m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False,resume=True)
        self.assertEqual(result['audit'],before['audit'])
        current=json.loads((f.memory/'runtime/upgrade-8.3.1.json').read_bytes())
        self.assertEqual(current['pair_preservation']['backups'],before['pair_preservation']['backups'])

    def test_shared_storage_is_refused_before_sqlite_open(self):
        f,m=self.ready()
        with mock.patch.object(m.helpers()[3],'assert_local_storage',side_effect=ValueError('fixture unsupported FUSE')):
            with mock.patch.object(m.sqlite3,'connect',side_effect=AssertionError('unexpected SQLite open')):
                with self.assertRaisesRegex(ValueError,'FUSE'):m.read_pair(f.root)

    def test_already_current_cannot_hide_a_legacy_final_publication_gap(self):
        f,m=self.ready();coordinator=m.helpers()[0];original=coordinator.atomic_write
        pending=f.memory/'runtime/upgrade-8.3.1.json'
        def fail(path,raw,mode=0o600):
            if Path(path).name=='OPERATION-REPORT.json' and json.loads(raw)['state']=='complete':
                original(pending,raw,mode)
                raise OSError('fixture legacy final publication')
            return original(path,raw,mode)
        with mock.patch.object(coordinator,'atomic_write',fail),self.assertRaisesRegex(OSError,'legacy final'):
            m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False)
        previous=json.loads(pending.read_bytes());audit=Path(previous['audit'])/'OPERATION-REPORT.json'
        with self.assertRaisesRegex(ValueError,'resume'):
            m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False)
        with mock.patch.object(coordinator.FileBundle,'install',side_effect=AssertionError('source replay')):
            result=m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False,resume=True)
        self.assertTrue(result['completion_publication_repaired'])
        self.assertEqual(pending.read_bytes(),audit.read_bytes())

    def test_tampered_package_is_rejected_before_upgrade_files_or_schema(self):
        f,m=self.ready();before=self.sqlstate(f)
        # Keep the sealed candidate immutable. The verifier process failure is
        # injected here; separate package tests exercise its digest comparison.
        with mock.patch.object(m.subprocess,'run',side_effect=subprocess.CalledProcessError(1,['VERIFY-PACKAGE.py'])):
            with self.assertRaises(subprocess.CalledProcessError):m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False)
        self.assertEqual(self.sqlstate(f),before);self.assertFalse((f.memory/'runtime/upgrade-8.3.1.json').exists())
