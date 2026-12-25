# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Release defaults preserve explicit project policy and grant no host proof."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
import memory_db
import memory_v65_features as features
from memory_v65_watch import settings as watch_settings
from memory_v65_consolidation_config import settings as consolidation_settings
from memory_v65_host import enabled as host_enabled


class FeatureDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.directory=Path(self.temp.name).resolve()
        self.config=self.directory/'config.yaml'
        self.config.write_bytes(b'project_name: fixture\r\ncontinuity:\r\n  checkpoint_interval: 20\r\n')
        self.core=SimpleNamespace(L=memory_db,directory=self.directory)
        self.control=SimpleNamespace(c=self.core,need=lambda ok,*args: self.assertTrue(ok,args))

    def test_release_package_enables_full_features_without_writing_config(self):
        before=self.config.read_bytes();stamp=self.config.stat().st_mtime_ns
        with mock.patch.object(features,'RELEASE_DEFAULTS_ENABLED',True):
            self.assertTrue(watch_settings(self.control)['scheduler_enabled'])
            self.assertTrue(consolidation_settings(self.control)['enabled'])
            self.assertTrue(host_enabled(self.core,'claude-code'))
            self.assertTrue(features.default_enabled('v65_recovery_enabled'))
            self.assertFalse(features.default_enabled('v65_m1_enabled'))
            self.assertFalse(host_enabled(self.core,'cowork'))
            self.assertFalse(host_enabled(self.core,'unrecognized-host'))
        self.assertEqual(self.config.read_bytes(),before);self.assertEqual(self.config.stat().st_mtime_ns,stamp)

    def test_explicit_opt_out_remains_off_and_malformed_values_fail_closed(self):
        for value in ('false','off','0','null','invalid'):
            with self.subTest(value=value):
                self.config.write_text('continuity:\n'+''.join('  '+key+': '+value+'\n' for key in features.DEFAULTS))
                before=self.config.read_bytes()
                with mock.patch.object(features,'RELEASE_DEFAULTS_ENABLED',True):
                    self.assertFalse(watch_settings(self.control)['enabled'])
                    self.assertFalse(consolidation_settings(self.control)['enabled'])
                    self.assertFalse(host_enabled(self.core,'claude-code'))
                self.assertEqual(self.config.read_bytes(),before)

    def test_retained_source_opt_in_semantics_remain_available(self):
        with mock.patch.object(features,'RELEASE_DEFAULTS_ENABLED',False):
            self.assertFalse(watch_settings(self.control)['enabled'])
            self.assertFalse(consolidation_settings(self.control)['enabled'])
            self.assertFalse(host_enabled(self.core,'claude-code'))
            self.config.write_text('continuity:\n  v65_scheduler_enabled: true\n  v65_consolidation_enabled: true\n  v65_claude_enabled: true\n')
            self.assertTrue(watch_settings(self.control)['scheduler_enabled'])
            self.assertTrue(consolidation_settings(self.control)['enabled'])
            self.assertTrue(host_enabled(self.core,'claude-code'))

    def test_continuity_wide_opt_out_wins_over_feature_defaults_and_opt_ins(self):
        for profile in (False,True):
            with self.subTest(profile=profile),mock.patch.object(features,'RELEASE_DEFAULTS_ENABLED',profile):
                self.config.write_text('continuity:\n  enabled: false\n  v65_m1_enabled: true\n  v65_scheduler_enabled: true\n  v65_claude_enabled: true\n  v65_consolidation_enabled: true\n')
                self.assertFalse(watch_settings(self.control)['enabled'])
                self.assertFalse(consolidation_settings(self.control)['enabled'])
                self.assertFalse(host_enabled(self.core,'claude-code'))

from test_v620_m1 import M1Fixture


class FeatureAuthorityTests(M1Fixture):
    def test_defaults_alone_cannot_qualify_hooks_or_admit_unobserved_fallback(self):
        import test_v650_capabilities as capabilities
        helper=capabilities.CapabilityTests();self.addCleanup(helper.doCleanups)
        with mock.patch.object(features,'RELEASE_DEFAULTS_ENABLED',True):
            f,watch=helper.setup_passive()
            config=f.memory/'config.yaml'
            config.write_text(''.join(line for line in config.read_text().splitlines(keepends=True)
                if not any(key in line for key in (*features.DEFAULTS,'v65_m1_test_interval_tokens'))))
            before=config.read_bytes()
            for _ in range(6):
                _,result=helper.post(f,watch,command=False)
                self.assertFalse(result['checkpoint_due'])
                self.assertFalse(result['native_host_qualified'])
            self.assertEqual(helper.rows(f),[])
            self.assertEqual(config.read_bytes(),before)


if __name__=='__main__':unittest.main()
