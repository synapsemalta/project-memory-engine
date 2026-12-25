# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Real-interpreter configuration parity, not native host qualification."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS=Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'


class TomlRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'project';self.home=Path(self.tmp.name)/'home'
        for path in (self.root,self.home):(path/'.codex').mkdir(parents=True)
        (self.home/'.codex/config.toml').write_text('model_context_window=500000\nmodel_auto_compact_token_limit=450000\n')
        self.config=self.root/'.codex/config.toml'
        self.config.write_text('model_auto_compact_token_limit=256000\nmodel_auto_compact_token_limit_scope="total"\n[mcp_servers.project-memory]\ncommand="python3"\nargs=["/a/project_memory/server.py"]\n[mcp_servers.project-memory.env]\nMEMORY_DIRECT_IO="1"\nIGNORED_SECRET="do-not-emit"\n')
        hooks={'hooks':{event:[{'hooks':[{'type':'command','command':'/usr/bin/python3 /a/project_memory/continuity_hook.py','timeout':20}]}] for event in ('UserPromptSubmit','PostToolUse')}}
        (self.root/'.codex/hooks.json').write_text(json.dumps(hooks))

    def observe(self,python):
        code='''import json,sys
sys.path.insert(0,sys.argv[1])
from memory_v65_capacity import read_codex_config,resolve_codex_capacity
from memory_v65_fingerprint import integration_config
from pathlib import Path
root,home=map(Path,sys.argv[2:4])
configs=[read_codex_config(home/'.codex/config.toml'),read_codex_config(root/'.codex/config.toml')]
print(json.dumps({'configs':configs,'capacity':resolve_codex_capacity(475000,configs),'integration':integration_config(root,home)},sort_keys=True))
'''
        result=subprocess.run([python,'-B','-c',code,str(SCRIPTS),str(self.root),str(self.home)],capture_output=True,text=True,timeout=15,env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'})
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertNotIn('do-not-emit',result.stdout)
        return json.loads(result.stdout)

    def test_system_hook_and_private_mcp_parse_the_same_configuration(self):
        legacy='/usr/bin/python3'
        if sys.platform!='darwin' or not Path(legacy).is_file():self.skipTest('Actual macOS system interpreter required')
        hook=self.observe(legacy);mcp=self.observe(sys.executable)
        self.assertEqual(hook,mcp)
        self.assertTrue(hook['integration']['integration_observation_complete'])
        self.assertEqual(hook['capacity']['effective_capacity_tokens'],256000)
        self.assertEqual(hook['capacity']['interval_tokens'],51200)

    def test_duplicate_keys_fail_closed_in_both_runtimes(self):
        self.config.write_text('model_auto_compact_token_limit=256000\nmodel_auto_compact_token_limit=450000\n')
        for python in dict.fromkeys([sys.executable,*(['/usr/bin/python3'] if sys.platform=='darwin' else [])]):
            value=self.observe(python)
            self.assertFalse(value['configs'][1]['available'])
            self.assertFalse(value['integration']['integration_observation_complete'])

    def test_vendored_parser_rejects_malformed_toml_and_handles_quoted_tables(self):
        sys.path.insert(0,str(SCRIPTS));self.addCleanup(lambda:sys.path.remove(str(SCRIPTS)))
        from memory_v65_toml_vendor_parser import loads,TOMLDecodeError
        data=loads('[mcp_servers."project-memory"]\nargs=["a", "b"]\nenabled=true\n')
        self.assertEqual(data['mcp_servers']['project-memory']['args'],['a','b'])
        for value in ('x=1\nx=2\n','[broken','x="unterminated'):
            with self.assertRaises(TOMLDecodeError):loads(value)


if __name__=='__main__':unittest.main()
