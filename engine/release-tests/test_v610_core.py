# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.1 shared-core contracts exercised against temporary stores only."""
import contextlib
import copy
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import uuid
from unittest import mock
ROOT=Path(__file__).resolve().parents[1]
SCRIPTS=ROOT/'codex-skills-folder/project-memory/scripts'
def load(name,path):
 s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m

class CoreFixture(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory(prefix='pm610-test-');self.addCleanup(self.temp.cleanup)
  self.root=Path(self.temp.name).resolve();self.memory=self.root/'project_memory';self.memory.mkdir()
  self.db=self.memory/'memory.sqlite';(self.memory/'config.yaml').write_text('embeddings:\n  mode: off\n')
  self.legacy=load('legacy',SCRIPTS/'memory_db.py');self.module=load('core',SCRIPTS/'memory_v61.py')
  self.core=self.module.Core(self.legacy,str(self.db),direct_io=True)
 def request(self,**kwargs):return {'api_version':1,'request_id':str(uuid.uuid4()),**kwargs}
 def legacy_db(self):
  with contextlib.closing(sqlite3.connect(self.db)) as c:
   c.executescript(self.legacy.DEFAULT_SCHEMA);c.execute("INSERT INTO meta(key,value) VALUES('schema_version','6')");c.commit()

class CoreTests(CoreFixture):
 def test_phase1_observer_never_creates_or_bootstraps(self):
  r=self.core.execute('discover',self.request());self.assertEqual(r['status'],'not_initialized');self.assertFalse(self.db.exists())
  self.legacy_db();before=self.db.read_bytes()
  with mock.patch.object(self.legacy,'_bootstrap_tables',side_effect=AssertionError('DDL')):
   r=self.core.execute('discover',self.request())
  self.assertTrue(r['ok'],r);self.assertEqual(r['data']['durable_schema'],'6');self.assertEqual(self.db.read_bytes(),before)
  self.assertEqual(r['data']['runtime']['journal_mode'],'delete')
 def test_phase1_unknown_future_schema_is_not_mutated(self):
  self.legacy_db()
  with contextlib.closing(sqlite3.connect(self.db)) as c:c.execute("UPDATE meta SET value='99' WHERE key='schema_version'");c.commit()
  before=self.db.read_bytes();r=self.core.execute('discover',self.request());self.assertEqual(r['error']['code'],'UNSUPPORTED_VERSION');self.assertEqual(self.db.read_bytes(),before)
 def test_phase1_strict_json_and_unknown_fields(self):
  for text in ['{"api_version":1,"api_version":1}','{"x":NaN}','[]']:
   with self.assertRaises(self.module.PMError):self.module.strict_loads(text)
  r=self.core.execute('discover',self.request(override_authority=True));self.assertEqual(r['error']['code'],'VALIDATION_ERROR');self.assertFalse(self.db.exists())
 def test_phase1_false_profile_refuses_wal(self):
  self.legacy_db()
  with contextlib.closing(sqlite3.connect(self.db)) as c:c.execute('PRAGMA journal_mode=WAL')
  self.core.explicit_direct=False;r=self.core.execute('discover',self.request());self.assertEqual(r['error']['code'],'UNSAFE_COPY_MODE')
 def test_phase1_exact_token_claim_rejected(self):
  r=self.core.execute('prepare_context',self.request(budget={'max_bytes':512,'require_exact_tokens':True}));self.assertEqual(r['error']['code'],'TOKENIZER_UNAVAILABLE');self.assertLessEqual(len(self.module.canonical(r).encode()),512)

if __name__=='__main__':unittest.main(verbosity=2)
