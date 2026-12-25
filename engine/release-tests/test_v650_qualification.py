# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Synthetic evidence contracts only; these tests do not qualify any host."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
from memory_v65_qualification import FORMAT,digest,meter_dependencies,reader_digest,reference_for_meter


def fixture_fingerprint():
    c={'contract_version':1,'host':'codex','adapter_version':'test-adapter','engine_version':'test-engine',
       'active_versions':{'available':True,'app_version':'test-app','cli_version':'test-cli'},
       'platform':{'system':'test-os','release':'test-os-version','machine':'test-machine'},
       'interpreter':{'path':'/fixture/python','version':'test-python'},'meter_reader_sha256':'a'*64,
       'integration_config_hashes':{'project_hooks':'fixture-project-a'}}
    return {'components':c,'sha256':digest(c)}


class QualificationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'COMPATIBILITY-EVIDENCE.json';self.fp=fixture_fingerprint()
        self.value={'format':FORMAT,'entries':[{'capability':'meter','coverage':'native_disposable_single_cycle',
            'dependencies':meter_dependencies(self.fp),'proof':{'audit_sha256':'b'*64,'trace_sha256':'c'*64,'candidate_manifest_sha256':'d'*64}}]}
        self.write()

    def write(self):
        self.value.pop('sha256',None);self.value['sha256']=digest(self.value)
        self.path.write_text(json.dumps(self.value))

    def lookup(self,fp=None):return reference_for_meter(fp or self.fp,self.path)

    def test_matching_interface_returns_reference_not_host_or_write_authority(self):
        found,error=self.lookup();self.assertIsNone(error);self.assertIsNotNone(found)
        self.assertFalse(found['native_host_qualified']);self.assertNotIn('mutation_ready',found)

    def test_project_paths_do_not_transfer_hook_delivery_or_identity_passes(self):
        changed=copy.deepcopy(self.fp);changed['components']['integration_config_hashes']={'project_hooks':'different-project-b'}
        changed['sha256']=digest(changed['components'])
        self.assertIsNotNone(self.lookup(changed)[0])
        self.value['entries'][0]['capability']='native_identity';self.write()
        self.assertIsNone(self.lookup(changed)[0])

    def test_version_parser_platform_and_python_changes_invalidate_reference(self):
        changes=[('adapter_version','changed'),('engine_version','changed'),('meter_reader_sha256','e'*64)]
        for key,value in changes:
            changed=copy.deepcopy(self.fp);changed['components'][key]=value;changed['sha256']=digest(changed['components'])
            self.assertIsNone(self.lookup(changed)[0])
        for parent,key in [('active_versions','cli_version'),('active_versions','app_version'),('platform','machine'),('interpreter','version')]:
            changed=copy.deepcopy(self.fp);changed['components'][parent][key]='changed';changed['sha256']=digest(changed['components'])
            self.assertIsNone(self.lookup(changed)[0])

    def test_unknown_or_corrupt_current_fingerprint_cannot_match(self):
        changed=copy.deepcopy(self.fp);changed['components']['active_versions']['available']=False
        changed['sha256']=digest(changed['components']);self.assertIsNone(self.lookup(changed)[0])
        changed=copy.deepcopy(self.fp);changed['sha256']='f'*64;self.assertIsNone(self.lookup(changed)[0])

    def test_fixture_coverage_and_missing_proof_do_not_qualify(self):
        self.value['entries'][0]['coverage']='synthetic_fixture';self.write();self.assertIsNone(self.lookup()[0])
        self.value['entries'][0]['coverage']='native_disposable_single_cycle'
        del self.value['entries'][0]['proof']['trace_sha256'];self.write();self.assertIsNone(self.lookup()[0])

    def test_unknown_extra_fields_do_not_change_named_dependency_semantics(self):
        self.value['future_field']={'ignored':True};self.write();self.assertIsNotNone(self.lookup()[0])

    def test_missing_oversized_and_corrupt_reference_are_explicitly_unavailable(self):
        self.path.unlink();self.assertEqual(self.lookup()[1],'reference_not_installed')
        self.path.write_text(' '*32769);self.assertEqual(self.lookup()[1],'reference_oversized')
        self.write();value=json.loads(self.path.read_text());value['sha256']='0'*64;self.path.write_text(json.dumps(value))
        self.assertEqual(self.lookup()[1],'reference_integrity_mismatch')

    def test_reader_source_identity_is_bounded_and_missing_source_stays_unknown(self):
        self.assertIsInstance(reader_digest(),str)
        self.assertIsNone(reader_digest(self.path.parent))

    def test_malformed_dependencies_and_proof_fail_closed(self):
        for value in (None,[],7,'text',{'components':[]}):
            self.assertIsNone(meter_dependencies(value))
        for field in ('active_versions','platform','interpreter'):
            bad=copy.deepcopy(self.fp);bad['components'][field]='wrong type'
            bad['sha256']=digest(bad['components']);self.assertIsNone(meter_dependencies(bad))
        for value in (True,7,['not a proof']):
            self.value['entries'][0]['proof']=value;self.write();self.assertIsNone(self.lookup()[0])

    def test_overdeep_reference_is_unavailable_without_crashing(self):
        self.path.write_text('['*1100+'0'+']'*1100)
        self.assertIsNone(self.lookup()[0])


if __name__=='__main__':unittest.main()
