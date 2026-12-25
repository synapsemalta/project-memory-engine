# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Actual isolated path-based engine imports, with no PYTHONPATH repair by tests."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from test_v610_core import SCRIPTS


class RuntimeLoadingTests(unittest.TestCase):
    def run_child(self,body,*args):
        return subprocess.run([sys.executable,'-I','-B','-c',body,str(SCRIPTS),*args],
            capture_output=True,text=True,timeout=20)

    def test_absolute_foundation_import_resolves_sibling_defaults_and_discovery(self):
        body='''import importlib.util,json,sys
from pathlib import Path
scripts=Path(sys.argv[1])
assert str(scripts) not in sys.path
spec=importlib.util.spec_from_file_location('absolute_foundation',scripts/'memory_v62.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
import memory_v65_features,memory_v65_discovery
assert Path(memory_v65_features.__file__).parent==scripts
assert Path(memory_v65_discovery.__file__).parent==scripts
print(json.dumps({'loaded':True,'defaults':memory_v65_features.RELEASE_DEFAULTS_ENABLED}))
'''
        result=self.run_child(body)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue(json.loads(result.stdout)['loaded'])

    def test_foreign_loaded_defaults_refuse_before_any_store_access(self):
        body='''import importlib.util,sys
from pathlib import Path
from types import ModuleType
scripts=Path(sys.argv[1]);foreign=Path(sys.argv[2])
fake=ModuleType('memory_v65_features');fake.__file__=str(foreign)
sys.modules['memory_v65_features']=fake
spec=importlib.util.spec_from_file_location('absolute_foundation',scripts/'memory_v62.py')
module=importlib.util.module_from_spec(spec)
try:spec.loader.exec_module(module)
except RuntimeError as error:
 assert 'another release' in str(error)
 print('refused')
else:raise AssertionError('Foreign feature defaults were accepted')
'''
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'foreign.py';path.write_text('RELEASE_DEFAULTS_ENABLED=False\n')
            result=self.run_child(body,str(path))
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(result.stdout.strip(),'refused')
