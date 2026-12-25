# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Adapter code boundaries; supplied modules are inspected, never executed."""
import copy
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
import memory_v65_adapter_bundle as bundle
import memory_v65_adapter_files as files


class AdapterBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.package=self.root/'package';self.package.mkdir()
        self.project=self.root/'selected';self.project.mkdir()

    def put(self,path,raw):
        path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw);return path

    def package_for(self,target='project',hosts=('codex',),**changes):
        prefix='scripts/' if target=='project' else 'cowork-server/'
        content={prefix+bundle.PRIMARY[host]:b"ADAPTER_VERSION='8.3.1-fixture.2'\nraise RuntimeError('must not execute')\n" for host in hosts}
        value={'format':bundle.FORMAT,'release_version':'8.3.1-fixture.2','engine_version':'8.3.1',
            'target':target,'hosts':sorted(hosts),'adapter_versions':{host:'8.3.1-fixture.2' for host in hosts},
            'files':{name:bundle.digest(raw) for name,raw in content.items()},**changes}
        for name,raw in content.items():self.put(self.package/'payload'/name,raw)
        raw=(json.dumps(value,sort_keys=True)+'\n').encode();self.put(self.package/'ADAPTER-RELEASE.json',raw)
        return value,content,bundle.digest(raw)

    def test_inspection_requires_external_digest_and_never_executes_code_or_opens_sqlite(self):
        expected,raw,sha=self.package_for()
        with mock.patch.object(sqlite3,'connect',side_effect=AssertionError('No store access')):
            metadata,payload=bundle.load(self.package,sha)
        self.assertEqual(metadata,expected);self.assertEqual(payload,raw)
        with self.assertRaisesRegex(ValueError,'checksum'):bundle.load(self.package,'0'*64)

    def test_core_settings_and_store_paths_are_not_adapter_members(self):
        for name in ('../escape.py','scripts/memory_v62.py','scripts/memory_v65_schema.py',
                     'memory.sqlite','runtime/continuity.sqlite','.codex/hooks.json','config.yaml'):
            with self.subTest(name=name):
                value,_,_=self.package_for();value['files'][name]='0'*64
                raw=json.dumps(value).encode();self.put(self.package/'ADAPTER-RELEASE.json',raw)
                with self.assertRaisesRegex(ValueError,'adapter code only'):bundle.load(self.package,bundle.digest(raw))

    def test_shared_helpers_require_all_affected_hosts(self):
        self.assertNotIn('scripts/memory_v65_adapter_base.py',bundle.permitted('project',{'codex'}))
        self.assertIn('scripts/memory_v65_adapter_base.py',bundle.permitted('project',bundle.HOSTS))
        with self.assertRaises(ValueError):bundle.permitted('application',{'codex'})

    def test_duplicate_json_wrong_version_or_changed_member_refuses(self):
        _,content,sha=self.package_for();name=next(iter(content))
        self.put(self.package/'payload'/name,b'changed\n')
        with self.assertRaisesRegex(ValueError,'source checksum'):bundle.load(self.package,sha)
        with self.assertRaises(ValueError):bundle.strict_json(b'{"hosts":[],"hosts":[]}')
        _,_,sha=self.package_for(engine_version='6.4.2')
        with self.assertRaisesRegex(ValueError,'exact 8.3.1'):bundle.load(self.package,sha)
        _,_,sha=self.package_for(adapter_versions={'codex':'8.3.1-wrong'})
        with self.assertRaisesRegex(ValueError,'entry module'):bundle.load(self.package,sha)

    def test_project_file_plan_keeps_two_copies_core_hooks_and_database_bytes(self):
        value,content,sha=self.package_for();name=bundle.PRIMARY['codex']
        for folder in ('scripts','mcp-server'):
            self.put(self.project/'project_memory'/folder/'memory_v62.py',b"VERSION='8.3.1'\n")
            self.put(self.project/'project_memory'/folder/name,b'old adapter\n')
        keep={'project_memory/memory.sqlite':b'fixture store must not open',
              'project_memory/runtime/continuity.sqlite':b'fixture continuity must not open',
              '.codex/hooks.json':b'keep hooks','project_memory/config.yaml':b'keep settings'}
        for path,raw in keep.items():self.put(self.project/path,raw)
        with mock.patch.object(sqlite3,'connect',side_effect=AssertionError('No store access')):
            metadata,payload=bundle.load(self.package,sha);plan=files.prepare(self.project,metadata,payload)
            audit=self.project/'project_memory/adapter-releases/fixture'
            record=plan.backup(audit);plan.install(audit,record)
            for folder in ('scripts','mcp-server'):
                self.assertEqual((self.project/'project_memory'/folder/name).read_bytes(),content['scripts/'+name])
            reverse=files.ProjectAdapterFiles(self.project,plan.rollback_payloads(audit,record),rollback=True)
            reverse_record=reverse.backup(audit/'rollback');reverse.install(audit/'rollback',reverse_record)
        self.assertEqual({path:(self.project/path).read_bytes() for path in keep},keep)
        self.assertEqual((self.project/'project_memory/scripts'/name).read_bytes(),b'old adapter\n')

    def test_missing_integration_old_core_and_signed_app_targets_refuse(self):
        value,payload,_=self.package_for()
        self.put(self.project/'project_memory/scripts/memory_v62.py',b"VERSION='6.4.2'\n")
        with self.assertRaisesRegex(ValueError,'exact 8.3.1'):files.prepare(self.project,value,payload)
        self.put(self.project/'project_memory/scripts/memory_v62.py',b"VERSION='8.3.1'\n")
        with self.assertRaisesRegex(ValueError,'missing integration'):files.prepare(self.project,value,payload)
        app=self.root/'Signed.app';app.mkdir()
        with self.assertRaisesRegex(ValueError,'signed app'):files.validate_root(app,'application')

    def test_application_scope_cannot_target_core_or_project_configuration(self):
        value,payload,sha=self.package_for('application',('cowork',))
        self.put(self.project/'pmsetup/__init__.py',b"ENGINE_VERSION='8.3.1'\n")
        for name in payload:self.put(self.project/name,b'previous host adapter\n')
        plan=files.prepare(self.project,*bundle.load(self.package,sha))
        self.assertIsInstance(plan,files.ApplicationAdapterFiles)
        for path in ('activate.py','pmsetup/__init__.py','.mcp.json','project_memory/scripts/memory_v62.py'):
            with self.assertRaises(ValueError):files.ApplicationAdapterFiles(self.project,{path:(b'forbidden',0o600)})
