# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""LIVE-TEST-2 regression: health must see Setup's global Codex dispatcher."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
from memory_v65_fingerprint import integration_config

DISPATCHER=("'/Users/x/Library/Application Support/Project Memory/releases/6.5.2/python/bin/python3' "
            "'/Users/x/Library/Application Support/Project Memory/releases/6.5.2/app/hook.py' --host codex")
EVENTS=('SessionStart','UserPromptSubmit','PostToolUse','PreCompact','PostCompact','Stop')


class GlobalHookTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/'project';self.home=Path(tmp.name)/'home'
        (self.root/'.codex').mkdir(parents=True);(self.home/'.codex').mkdir(parents=True)

    def write(self,where,events=EVENTS,command=DISPATCHER):
        body={'hooks':{name:[{'hooks':[{'type':'command','command':command,'timeout':20}]}] for name in events}}
        (where/'.codex/hooks.json').write_text(json.dumps(body))

    def inspect(self):return integration_config(self.root,self.home)

    def test_global_dispatcher_alone_counts_as_configured(self):
        self.write(self.home)
        out=self.inspect()
        self.assertTrue(out['hook_entries_present'])
        self.assertIsNone(out['hook_config_reason'])
        self.assertTrue(out['integration_observation_complete'])
        self.assertEqual(out['hook_sources']['project'],[])
        self.assertIn('PostToolUse',out['hook_sources']['global'])
        self.assertIn('global_project_memory_hooks',out['hashes'])

    def test_nothing_configured_is_still_missing(self):
        out=self.inspect()
        self.assertFalse(out['hook_entries_present']);self.assertEqual(out['hook_config_reason'],'missing')

    def test_global_without_required_events_is_not_enough(self):
        self.write(self.home,events=('Stop','PreCompact'))
        self.assertFalse(self.inspect()['hook_entries_present'])

    def test_other_tools_global_hooks_are_ignored(self):
        self.write(self.home,command='/usr/bin/python3 /opt/other/hook.py')
        out=self.inspect()
        self.assertFalse(out['hook_entries_present'])
        self.assertNotIn('global_project_memory_hooks',out['hashes'])

    def test_project_only_fingerprint_is_unchanged_without_global_entries(self):
        self.write(self.root,command="'/usr/bin/python3' '/a/project_memory/scripts/continuity_hook.py' --host codex")
        before=self.inspect()
        self.write(self.home,command='/usr/bin/python3 /opt/other/hook.py')
        after=self.inspect()
        self.assertTrue(before['hook_entries_present']);self.assertEqual(before['hashes'],after['hashes'])

    def test_disabling_the_global_dispatcher_is_seen(self):
        self.write(self.home);first=self.inspect()
        body=json.loads((self.home/'.codex/hooks.json').read_text())
        body['hooks']['PostToolUse'][0]['hooks'][0]['enabled']=False
        (self.home/'.codex/hooks.json').write_text(json.dumps(body))
        second=self.inspect()
        self.assertFalse(second['hook_entries_present']);self.assertNotEqual(first['hashes'],second['hashes'])


if __name__=='__main__':
    unittest.main()
