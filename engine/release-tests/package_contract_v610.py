# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Documented 040/064 replacement assertions, including negative certification gates."""
import importlib.util,io,json,os,stat,sys,warnings,zipfile
from pathlib import Path

def verifier(root):
 spec=importlib.util.spec_from_file_location('verify_contract_v610',root/'release/verify_v610.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

def verify_release_contract(test,root):
 platform='mac-linux' if (root/'project-memory-mac-linux.skill').exists() else 'windows';v=verifier(root);result=v.verify_structural(root,platform);test.assertTrue(result['structural_pass'])
 # Missing cases, a passing Python boolean, or a non-native platform never certify a release.
 from check_v610_gates import evaluate
 policy=json.loads((root/'release-tests/v610-gates.json').read_text());incomplete=evaluate({'successful':True,'matrix':{},'native':{}},{},policy)
 test.assertFalse(incomplete['certified']);test.assertIn('T54',incomplete['failed']);test.assertIn('native_windows',incomplete['pending'])
 # Malformed archives must fail before an extractor sees paths, links or special files.
 for label,name,mode,stamp,duplicate in [('escape','../escape',stat.S_IFREG|0o644,v.FIXED,False),('metadata','__MACOSX/file',stat.S_IFREG|0o644,v.FIXED,False),('symlink','link',stat.S_IFLNK|0o644,v.FIXED,False),('device','file',stat.S_IFCHR|0o644,v.FIXED,False),('mode','file',stat.S_IFREG|0o777,v.FIXED,False),('timestamp','file',stat.S_IFREG|0o644,(2020,1,1,0,0,0),False),('duplicate','file',stat.S_IFREG|0o644,v.FIXED,True)]:
  stream=io.BytesIO()
  with warnings.catch_warnings():
   warnings.simplefilter('ignore',UserWarning)
   with zipfile.ZipFile(stream,'w') as archive:
    entry=zipfile.ZipInfo(name,stamp);entry.external_attr=mode<<16;entry.create_system=3;archive.writestr(entry,b'fixture')
    if duplicate:archive.writestr(entry,b'duplicate')
  with test.assertRaises(ValueError,msg=label):v.archive_check(stream.getvalue())


def verify_peer_contract(test,root):
 platform='mac-linux' if (root/'project-memory-mac-linux.skill').exists() else 'windows';key='PROJECT_MEMORY_WINDOWS_RELEASE_ROOT' if platform=='mac-linux' else 'PROJECT_MEMORY_MAC_LINUX_RELEASE_ROOT';value=os.environ.get(key)
 test.assertTrue(value,'Missing peer source: set '+key);peer=Path(value).resolve();v=verifier(root);test.assertTrue(v.verify_structural(root,platform,peer)['structural_pass'])
 test.assertTrue(v.verify_structural(peer,'windows' if platform=='mac-linux' else 'mac-linux',root)['structural_pass'])
