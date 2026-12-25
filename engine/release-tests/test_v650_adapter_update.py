# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Offline adapter repair across interruption, rollback and later memory writes."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import uuid
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
import memory_v65_adapter_bundle as bundle
import memory_v65_adapter_update as update
import memory_v65_adapter_state as activation
import memory_v65_upgrade_files as file_ops


class AdapterUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.project=self.root/'project';self.package=self.root/'release'
        self.project.mkdir();self.package.mkdir();self.op=str(uuid.uuid4())
        self.old=b"ADAPTER_VERSION='8.3.1-fixture.1'\n"
        self.new=b"ADAPTER_VERSION='8.3.1-fixture.2'\n"
        self.primary=bundle.PRIMARY['codex']
        for folder in ('scripts','mcp-server'):
            self.put(self.project/f'project_memory/{folder}/memory_v62.py',b"VERSION='8.3.1'\n")
            self.put(self.project/f'project_memory/{folder}/{self.primary}',self.old)
        self.kept={'project_memory/memory.sqlite':b'opaque durable original',
            'project_memory/runtime/continuity.sqlite':b'opaque continuity with pending effects',
            'project_memory/memory.sqlite-wal':b'opaque durable wal',
            'project_memory/runtime/continuity.sqlite-wal':b'opaque continuity wal',
            '.codex/hooks.json':b'opaque user hooks','project_memory/config.yaml':b'opaque config'}
        for name,raw in self.kept.items():self.put(self.project/name,raw)
        self.sha=self.package_for('project',{'scripts/'+self.primary:self.new},['codex'])

    def put(self,path,raw):path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw)

    def package_for(self,kind,payload,hosts):
        prefix='scripts/' if kind=='project' else 'cowork-server/'
        metadata={'format':bundle.FORMAT,'release_version':'8.3.1-fixture.2','engine_version':'8.3.1',
            'target':kind,'hosts':sorted(hosts),'files':{p:bundle.digest(b) for p,b in payload.items()},
            'adapter_versions':{h:bundle.version(payload[prefix+bundle.PRIMARY[h]]) for h in hosts}}
        for name,raw in payload.items():self.put(self.package/'payload'/name,raw)
        raw=(json.dumps(metadata)+'\n').encode();self.put(self.package/'ADAPTER-RELEASE.json',raw)
        return bundle.digest(raw)

    def run_update(self,**kwargs):return update.update(self.project,self.package,self.sha,self.op,quiesced=True,**kwargs)

    def snapshot(self):return {name:(self.project/name).read_bytes() for name in self.kept}

    def test_update_then_rollback_preserves_newer_stores_and_settings_without_sqlite(self):
        with mock.patch.object(sqlite3,'connect',side_effect=AssertionError('Store opened')):
            a=self.run_update();self.assertFalse(a['stores_opened'])
            first=activation.observe(self.project,'codex');self.assertTrue(first['available'])
            self.assertEqual(first['generation'],self.op)
            for path in self.kept:self.put(self.project/path,self.kept[path]+b' newer user data')
            before=self.snapshot();op=str(uuid.uuid4())
            b=update.rollback(self.project,'project',self.op,op,quiesced=True)
            second=activation.observe(self.project,'codex')
            self.assertEqual(second['adapter_version'],'8.3.1-fixture.1');self.assertNotEqual(first['generation'],second['generation'])
            self.assertEqual(second['generation'],op);self.assertEqual(self.snapshot(),before)
            self.assertEqual((self.project/'project_memory/scripts'/self.primary).read_bytes(),self.old)
            self.assertEqual(b['capabilities'],'reverification_required')
            self.assertTrue(update.status(self.project,'project',op)['committed'])

    def test_interrupted_stages_resume_original_operation_and_refuse_parallel_new_work(self):
        for stop in ('backed_up','marked_updating','files_installed','activation_ready','receipt_committed'):
            with self.subTest(stop=stop),tempfile.TemporaryDirectory() as tmp:
                # Each failure is a distinct disposable target, with the same
                # input package. A committed retry must never apply code again.
                import shutil
                target=Path(tmp).resolve()/'project';shutil.copytree(self.project,target)
                def fault(stage):
                    if stage==stop:raise RuntimeError('simulated process interruption')
                with self.assertRaises(RuntimeError):update.update(target,self.package,self.sha,self.op,quiesced=True,step=fault)
                observed=activation.observe(target,'codex')
                if stop in ('backed_up','marked_updating','files_installed'):self.assertFalse(observed['available'])
                if stop!='receipt_committed':
                    with self.assertRaises(ValueError):update.update(target,self.package,self.sha,str(uuid.uuid4()),quiesced=True)
                with mock.patch.object(sqlite3,'connect',side_effect=AssertionError('Store opened')):
                    result=update.update(target,self.package,self.sha,self.op,quiesced=True)
                self.assertEqual(result['replayed'],stop=='receipt_committed')
                self.assertTrue(activation.observe(target,'codex')['available'])

    def test_crash_after_one_file_replaces_only_remaining_files_on_retry(self):
        original=file_ops.atomic_write;count=0
        def write(path,raw,mode=0o600):
            nonlocal count
            original(path,raw,mode)
            if Path(path)==self.project/'project_memory/scripts'/self.primary:
                count+=1
                if count==1:raise RuntimeError('lost after rename')
        with mock.patch.object(file_ops,'atomic_write',side_effect=write):
            with self.assertRaises(RuntimeError):self.run_update()
        self.assertFalse(activation.observe(self.project,'codex')['available'])
        result=self.run_update();self.assertFalse(result['replayed']);self.assertEqual(self.snapshot(),self.kept)

    def test_committed_retry_returns_historical_receipt_even_after_rollback(self):
        a=self.run_update();op=str(uuid.uuid4());update.rollback(self.project,'project',self.op,op,quiesced=True)
        with mock.patch.object(file_ops.FileBundle,'install',side_effect=AssertionError('Reapplied committed code')):
            retry=self.run_update()
        self.assertTrue(retry['replayed']);self.assertEqual(retry['activation_generation'],a['activation_generation'])
        self.assertEqual(activation.observe(self.project,'codex')['generation'],op)

    def test_changed_input_or_changed_user_code_after_interruption_refuses(self):
        def fault(stage):
            if stage=='marked_updating':raise RuntimeError('interrupt')
        with self.assertRaises(RuntimeError):self.run_update(step=fault)
        self.put(self.project/'project_memory/scripts'/self.primary,b'user repair')
        with self.assertRaisesRegex(ValueError,'owned file changed'):self.run_update()
        self.assertFalse(activation.observe(self.project,'codex')['available'])
        self.assertEqual(self.snapshot(),self.kept)

    def test_new_operation_cannot_reuse_an_id_with_different_pinned_input(self):
        self.run_update();sha=self.package_for('project',{'scripts/'+self.primary:self.new+b'# revision\n'},['codex'])
        with self.assertRaisesRegex(ValueError,'different adapter work'):
            update.update(self.project,self.package,sha,self.op,quiesced=True)

    def test_core_setting_or_backup_change_during_interruption_refuses(self):
        def fault(stage):
            if stage=='backed_up':raise RuntimeError('interrupt')
        with self.assertRaises(RuntimeError):self.run_update(step=fault)
        self.put(self.project/'.codex/hooks.json',b'new hooks')
        with self.assertRaisesRegex(ValueError,'Protected project settings'):self.run_update()
        self.assertEqual((self.project/'project_memory/scripts'/self.primary).read_bytes(),self.old)

    def test_activation_missing_corrupt_or_code_changed_never_matches_prior_pass(self):
        self.assertFalse(activation.observe(self.project,'codex')['managed'])
        self.run_update();good=activation.observe(self.project,'codex')
        marker=activation.control(self.project,'project')/'STATE.json';raw=marker.read_bytes()
        marker.unlink();self.assertFalse(activation.observe(self.project,'codex')['available'])
        marker.write_bytes(raw);self.put(self.project/'project_memory/scripts'/self.primary,b'changed')
        bad=activation.observe(self.project,'codex');self.assertFalse(bad['available'])
        profile={'fingerprint':{'components':{},'sha256':'old'},'active_versions':{'available':True},
                 'integration':{'integration_observation_complete':True}}
        out=activation.attach(profile,bad)
        self.assertFalse(out['active_versions']['available']);self.assertFalse(out['integration']['integration_observation_complete'])
        self.assertNotEqual(out['fingerprint']['components']['adapter_activation'],good)

    def test_quiescence_lock_alias_and_signed_application_refusals(self):
        with self.assertRaisesRegex(ValueError,'quiescence'):update.update(self.project,self.package,self.sha,self.op)
        with update.maintenance_lock(self.project,'project'):
            with self.assertRaisesRegex(ValueError,'maintenance operation'):self.run_update()
        alias=self.root/'alias';alias.symlink_to(self.project,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,'canonical'):update.update(alias,self.package,self.sha,self.op,quiesced=True)

    def test_rollback_can_recover_after_its_own_partial_install(self):
        self.run_update();op=str(uuid.uuid4())
        def fault(stage):
            if stage=='files_installed':raise RuntimeError('rollback interrupted')
        with self.assertRaises(RuntimeError):update.rollback(self.project,'project',self.op,op,quiesced=True,step=fault)
        update.rollback(self.project,'project',self.op,op,quiesced=True)
        self.assertEqual(activation.observe(self.project,'codex')['generation'],op)
        self.assertEqual((self.project/'project_memory/scripts'/self.primary).read_bytes(),self.old)

    def test_stale_rollback_does_not_overwrite_newer_adapter(self):
        self.run_update();new_op=str(uuid.uuid4())
        update.update(self.project,self.package,self.sha,new_op,quiesced=True)
        with self.assertRaisesRegex(ValueError,'newer adapter activation'):
            update.rollback(self.project,'project',self.op,str(uuid.uuid4()),quiesced=True)

    def test_application_export_carries_generation_but_grants_no_plugin_approval(self):
        self.put(self.project/'pmsetup/__init__.py',b"ENGINE_VERSION='8.3.1'\n")
        name=bundle.PRIMARY['cowork'];self.put(self.project/'cowork-server'/name,self.old)
        sha=self.package_for('application',{'cowork-server/'+name:self.new},['cowork'])
        with mock.patch.object(sqlite3,'connect',side_effect=AssertionError('Store opened')):
            result=update.update(self.project,self.package,sha,self.op,quiesced=True)
            marker=activation.plugin_marker(self.project)
        self.assertTrue(result['cowork_plugin_reimport_required']);self.assertFalse(result['host_permissions_approved'])
        plugin=self.root/'mcp-host';plugin.mkdir();self.put(plugin/name,self.new)
        self.put(plugin/'ADAPTER-ACTIVATION.json',json.dumps(marker).encode())
        observed=activation.observe(plugin,'cowork','plugin')
        self.assertTrue(observed['available']);self.assertEqual(observed['generation'],self.op)

    def test_real_codex_fingerprint_never_reuses_pre_update_or_pre_rollback_evidence(self):
        from memory_v65_fingerprint import current
        from memory_v65_health_control import evidence_states
        observer=lambda:{'available':True,'app_version':'fixture','cli_version':'fixture','reason':None}
        def profile():return current(self.project,'fixture',home=self.root,active_observer=observer)
        first=profile()['fingerprint']['sha256'];self.run_update();second=profile()['fingerprint']['sha256']
        update.rollback(self.project,'project',self.op,str(uuid.uuid4()),quiesced=True)
        third=profile()['fingerprint']['sha256'];self.assertEqual(len({first,second,third}),3)
        rows=[{'capability':'meter','fingerprint_sha256':fingerprint,'state':'verified_in_use',
               'evidence_key':'fixture','observed_ms':1} for fingerprint in (first,second)]
        self.assertEqual(evidence_states(rows,third)['meter']['state'],'reverify_required')
        self.put(activation.control(self.project,'project')/'STATE.json',b'broken')
        unavailable=profile();self.assertFalse(unavailable['active_versions']['available'])
        self.assertFalse(unavailable['fingerprint']['components']['active_versions']['available'])

    def test_cli_plan_is_read_only_and_apply_needs_explicit_quiescence(self):
        script=Path(file_ops.__file__).parent/'pm_adapter_setup.py'
        args=[sys.executable,'-B',str(script),'update','--target',str(self.project),'--kind','project',
            '--release',str(self.package),'--manifest-sha256',self.sha,'--operation-id',self.op]
        before=self.snapshot();result=subprocess.run(args,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)
        self.assertEqual(json.loads(result.stdout)['state'],'plan')
        self.assertFalse(activation.control(self.project,'project').exists())
        denied=subprocess.run(args+['--apply'],capture_output=True,text=True)
        self.assertEqual(denied.returncode,1);self.assertFalse(json.loads(denied.stdout)['ok'])
        committed=subprocess.run(args+['--apply','--quiesced'],capture_output=True,text=True)
        self.assertEqual(committed.returncode,0,committed.stdout+'\n'+committed.stderr)
        self.assertTrue(json.loads(committed.stdout)['ok']);self.assertEqual(self.snapshot(),before)

    def test_incomplete_backup_resumes_without_replacing_prior_files(self):
        original=file_ops.atomic_write;hit=False
        def fail(path,raw,mode=0o600):
            nonlocal hit
            original(path,raw,mode)
            if 'prior-files' in Path(path).parts and not hit:
                hit=True;raise RuntimeError('power loss during prior file backup')
        with mock.patch.object(file_ops,'atomic_write',side_effect=fail):
            with self.assertRaises(RuntimeError):self.run_update()
        self.assertEqual((self.project/'project_memory/scripts'/self.primary).read_bytes(),self.old)
        self.run_update();self.assertTrue(activation.observe(self.project,'codex')['available'])

    def test_repaired_plugin_missing_its_marker_is_unavailable(self):
        plugin=self.root/'plugin/mcp-host';plugin.mkdir(parents=True)
        self.put(plugin.parent/'.claude-plugin/plugin.json',b'{"version":"8.3.1+adapter.fixture"}')
        self.assertFalse(activation.observe(plugin,'cowork','plugin')['available'])
