# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Quiesced installer tests on disposable real schema-8/3 memory pairs."""
import hashlib
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest import mock
from test_v620_m1 import M1Fixture

ROOT=Path(__file__).resolve().parents[1]


class UpgradeTests(M1Fixture):
    def pair_state(self,f,m):
        with m.helpers()[2].UpgradePair(f.memory,quiesced=True) as pair:return pair.before

    def assert_prior_rows_preserved(self,f,m,before):
        from memory_v65_preservation import compare_pairs
        after=self.pair_state(f,m)
        proof=compare_pairs(before,after,allowed_new_tables={'continuity':m.helpers()[2].additive_tables()})
        self.assertTrue(proof['preserved'],proof)

    def setup_upgrade(self):
        spec=importlib.util.spec_from_file_location('upgrade621_test',ROOT/'UPGRADE.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        f=self.fixture('local-direct')
        (f.root/'AGENTS.md').write_text('# Business rules\nPreserve this instruction.\n')
        (f.root/'.codex').mkdir(exist_ok=True)
        (f.root/'.codex/config.toml').write_text('model = "existing-choice"\n[features]\nexample = true\n')
        f.core._close_direct_readers()
        return f,module

    def test_plan_and_missing_quiescence_do_not_change_any_files(self):
        f,m=self.setup_upgrade()
        logical=self.sqlstate(f)
        before={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in f.root.rglob('*') if p.is_file() and not p.name.endswith(('.sqlite','.sqlite-wal','.sqlite-shm'))}
        plan=m.upgrade(ROOT,f.root,install_mcp=False)
        self.assertEqual(plan['state'],'plan')
        with self.assertRaises(ValueError):m.upgrade(ROOT,f.root,apply=True,install_mcp=False)
        after={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in f.root.rglob('*') if p.is_file() and not p.name.endswith(('.sqlite','.sqlite-wal','.sqlite-shm'))}
        self.assertEqual(self.sqlstate(f),logical)
        self.assertEqual(before,after)

    def test_paired_online_backups_preserve_all_rows_vectors_ids_and_configuration(self):
        f,m=self.setup_upgrade();before=self.pair_state(f,m);config=(f.memory/'config.yaml').read_bytes()
        result=m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False)
        self.assertEqual(result['state'],'complete');self.assert_prior_rows_preserved(f,m,before)
        self.assertEqual((f.memory/'config.yaml').read_bytes(),config)
        report=json.loads((Path(result['audit'])/'OPERATION-REPORT.json').read_text())
        self.assertEqual(len(report['pair_preservation']['backups']),2)
        self.assertEqual(report['pair_preservation']['before'],before)
        with m.helpers()[2].UpgradePair(f.memory,quiesced=True) as pair:
            self.assertTrue(pair.resume(Path(result['audit']),report)['schema_already_committed'])
        self.assertIn('Preserve this instruction.',(f.root/'AGENTS.md').read_text())
        instructions=(f.root/'AGENTS.md').read_text()
        self.assertIn('references/API-'+m.VERSION+'.md',instructions)
        self.assertIn('CURRENT_REQUEST_CAPTURE_REQUIRED',instructions)
        self.assertIn('current_request_bound=true',instructions)
        self.assertIn('current_input_confirmed=false',instructions)
        again=m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False)
        self.assertTrue(again['already_current'])

    def test_mcp_install_is_project_scoped_and_preserves_other_policy(self):
        f,m=self.setup_upgrade();before=self.pair_state(f,m)
        result=m.upgrade(ROOT,f.root,apply=True,quiesced=True,mcp_python=sys.executable)
        self.assertEqual(result['state'],'complete');self.assert_prior_rows_preserved(f,m,before)
        config=(f.root/'.codex/config.toml').read_text()
        self.assertIn('model = "existing-choice"',config)
        self.assertIn('example = true',config)
        self.assertEqual(config.count('[mcp_servers.project-memory]'),1)
        self.assertNotIn('project-memory-621',config)   # 6.6.7 (F17)
        self.assertIn('default_tools_approval_mode = "approve"',config)
        self.assertIn('tool_timeout_sec = 360',config)
        self.assertIn('MEMORY_DIRECT_IO = "1"',config)
        self.assertNotIn('approval_policy',config)

    def test_duplicate_old_mcp_registration_refuses_before_install(self):
        f,m=self.setup_upgrade();p=f.root/'.codex/config.toml'
        p.write_text('[mcp_servers.project-memory]\ncommand="old"\n')
        with self.assertRaisesRegex(ValueError,'existing Project Memory MCP'):m.upgrade(ROOT,f.root,apply=True,quiesced=True)
        self.assertFalse((f.memory/('runtime/upgrade-'+m.VERSION+'.json')).exists())

    def test_interrupted_helper_install_resumes_same_archive_without_replacing_databases(self):
        f,m=self.setup_upgrade();before=self.sqlstate(f);prior=self.pair_state(f,m);files=m.helpers()[1];original=files.atomic_write
        target=f.memory/'BOOT.md'
        def fail(path,raw,mode=0o600):
            if Path(path)==target:raise OSError('Injected final file verification interruption')
            return original(path,raw,mode)
        with mock.patch.object(files,'atomic_write',fail):
            with self.assertRaises(OSError):m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False)
        self.assertEqual(self.sqlstate(f),before)
        journal=json.loads((f.memory/('runtime/upgrade-'+m.VERSION+'.json')).read_text())
        self.assertEqual(journal['state'],'installing')
        with self.assertRaisesRegex(ValueError,'Interrupted operation'):m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False)
        result=m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False,resume=True)
        self.assertEqual(result['audit'],journal['audit']);self.assert_prior_rows_preserved(f,m,prior)

    def test_changed_memory_after_interruption_refuses_automatic_resume(self):
        f,m=self.setup_upgrade();files=m.helpers()[1];original=files.atomic_write
        def fail(path,raw,mode=0o600):
            if Path(path)==f.memory/'BOOT.md':raise OSError('Injected interruption')
            return original(path,raw,mode)
        with mock.patch.object(files,'atomic_write',fail):
            with self.assertRaises(OSError):m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False)
        notice=f.core.execute('request_notice',self.notice(f,observation={'task_run_id':f.identity['task_run_id']}))
        self.assertTrue(notice['ok'],notice);before=self.sqlstate(f)
        with self.assertRaisesRegex(ValueError,'newer writes'):m.upgrade(ROOT,f.root,apply=True,quiesced=True,install_mcp=False,resume=True)
        self.assertEqual(self.sqlstate(f),before)

    def test_fresh_private_mcp_environment_has_its_required_runtime(self):
        f,m=self.setup_upgrade()
        result=m.upgrade(ROOT,f.root,apply=True,quiesced=True)
        self.assertEqual(result['state'],'complete')
        python=f.memory/'runtime/mcp-venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
        check='import importlib.metadata; assert importlib.metadata.version("mcp")=="1.30.0"'
        if os.name=='nt':check+='; assert importlib.metadata.version("tzdata")=="2026.5"; from zoneinfo import ZoneInfo; ZoneInfo("Europe/Malta")'
        m.subprocess.run([str(python),'-c',check],check=True)

    def test_native_protocol_startup_survives_missing_or_ascii_stderr(self):
        import asyncio, subprocess
        server=ROOT/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'
        code='import sys,io,runpy; mode=sys.argv[1]; target=sys.argv[2]; sys.argv=sys.argv[2:]; sys.stderr=None if mode=="none" else io.TextIOWrapper(sys.stderr.buffer,encoding="ascii",errors="strict"); runpy.run_path(target,run_name="__main__")'
        async def probe(mode):
            p=await asyncio.create_subprocess_exec(sys.executable,'-c',code,mode,str(server),'--root',str(self.root),
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
            try:
                msg={'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-11-25','capabilities':{},'clientInfo':{'name':'headless-fixture','version':'1'}}}
                p.stdin.write((json.dumps(msg)+'\n').encode());await p.stdin.drain()
                line=await asyncio.wait_for(p.stdout.readline(),30)
                response=json.loads(line)
                self.assertEqual(response['id'],1);self.assertIn('serverInfo',response['result'])
            finally:
                if p.returncode is None:p.terminate()
                await asyncio.wait_for(p.wait(),10)
        for mode in ('none','ascii'):
            with self.subTest(mode=mode):asyncio.run(probe(mode))
