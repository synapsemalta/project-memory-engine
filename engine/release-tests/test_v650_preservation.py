# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""S8 preservation primitives on disposable WAL pairs, never live memory."""
import copy
import contextlib
import json
import os
import re
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
from memory_v65_preservation import capture_pair,compare_pairs,digest
from test_v620_m1 import M1Fixture


class PreservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.pair={}
        for plane,meta,version in [('durable','meta','8'),('continuity','continuity_meta','3')]:
            conn=sqlite3.connect(str(Path(self.tmp.name)/(plane+'.sqlite')),isolation_level=None)
            self.addCleanup(conn.close);self.pair[plane]=conn
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('CREATE TABLE '+meta+'(key TEXT PRIMARY KEY,value TEXT)')
            conn.executemany('INSERT INTO '+meta+' VALUES(?,?)',[('schema_version',version),('pm_project_id','fixture-project'),('pm_store_epoch','fixture-epoch')])
            conn.execute('CREATE TABLE records(id INTEGER PRIMARY KEY AUTOINCREMENT,body TEXT,vector BLOB,model TEXT,input_hash TEXT)')
            conn.execute('INSERT INTO records(body,vector,model,input_hash) VALUES(?,?,?,?)',('PRIVATE 東京',b'\0\xff\1','fixture-embed','input-a'))
            conn.execute('BEGIN IMMEDIATE')
        self.env=mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1'});self.env.start();self.addCleanup(self.env.stop)

    def capture(self):return capture_pair(self.pair)

    def test_inventory_is_read_only_and_does_not_emit_content_or_vectors(self):
        before={k:c.total_changes for k,c in self.pair.items()}
        first=self.capture();second=self.capture()
        self.assertEqual(first,second);self.assertTrue(compare_pairs(first,second)['preserved'])
        self.assertEqual(before,{k:c.total_changes for k,c in self.pair.items()})
        self.assertNotIn('PRIVATE',json.dumps(first));self.assertNotIn('fixture-embed',json.dumps(first))
        self.assertNotIn('00ff01',json.dumps(first))

    def test_exact_additive_tables_preserve_every_prior_row_and_schema(self):
        before=self.capture();c=self.pair['continuity']
        c.execute('CREATE TABLE pm65_new(id TEXT PRIMARY KEY,body TEXT)')
        c.execute('CREATE INDEX pm65_lookup ON pm65_new(body)')
        after=self.capture()
        self.assertFalse(compare_pairs(before,after)['preserved'])
        result=compare_pairs(before,after,allowed_new_tables={'continuity':['pm65_new']})
        self.assertTrue(result['preserved']);self.assertFalse(result['upgrade_authorized'])
        self.assertEqual(result['added_tables']['continuity'],['pm65_new'])

    def test_new_rows_are_preserved_during_code_only_rollback(self):
        c=self.pair['continuity'];c.execute('CREATE TABLE pm65_pending(id TEXT PRIMARY KEY,body TEXT)')
        c.execute("INSERT INTO pm65_pending VALUES('op-new','pending newer effect')")
        before=self.capture()
        self.assertTrue(compare_pairs(before,self.capture())['preserved'])
        c.execute('DELETE FROM pm65_pending')
        self.assertFalse(compare_pairs(before,self.capture())['preserved'])

    def test_same_row_count_cannot_hide_vector_history_or_metadata_changes(self):
        c=self.pair['durable']
        for sql in ("UPDATE records SET vector=x'00ff02'","UPDATE records SET body='changed'",
                    "UPDATE records SET model='other'","UPDATE records SET input_hash='other'",
                    "UPDATE sqlite_sequence SET seq=90 WHERE name='records'",
                    'CREATE INDEX changed_schema ON records(body)'):
            with self.subTest(sql=sql):
                before=self.capture();c.execute('SAVEPOINT fixture')
                try:
                    c.execute(sql);self.assertFalse(compare_pairs(before,self.capture())['preserved'])
                finally:c.execute('ROLLBACK TO fixture');c.execute('RELEASE fixture')

    def test_pair_identity_and_transaction_guards_refuse_partial_observations(self):
        c=self.pair['continuity'];c.execute("UPDATE continuity_meta SET value='foreign' WHERE key='pm_store_epoch'")
        with self.assertRaisesRegex(ValueError,'identity'):self.capture()
        c.rollback()
        with self.assertRaisesRegex(ValueError,'both stores'):self.capture()
        c.execute('BEGIN IMMEDIATE')
        with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'0'}):
            with self.assertRaisesRegex(ValueError,'MEMORY_DIRECT_IO'):self.capture()

    def test_changed_or_incomplete_inventory_cannot_claim_preservation(self):
        before=self.capture();changed=copy.deepcopy(before);changed['stores']['durable']['tables']['records']['row_count']=0
        with self.assertRaisesRegex(ValueError,'changed'):compare_pairs(before,changed)
        changed=copy.deepcopy(before);changed['stores'].pop('continuity')
        changed['sha256']=digest({k:v for k,v in changed.items() if k!='sha256'})
        with self.assertRaisesRegex(ValueError,'pair'):compare_pairs(before,changed)
        changed=copy.deepcopy(before);changed['stores']['durable'].pop('journal_mode')
        changed['sha256']=digest({k:v for k,v in changed.items() if k!='sha256'})
        with self.assertRaisesRegex(ValueError,'Incomplete'):compare_pairs(before,changed)

    def test_row_order_and_quoted_names_are_stable(self):
        c=self.pair['durable'];c.execute('CREATE TABLE "odd""table"(id TEXT PRIMARY KEY,value COLLATE NOCASE) WITHOUT ROWID')
        rows=[(str(i),v) for i,v in enumerate(['a','A',1,1.0,None,b'\x01'])]
        c.executemany('INSERT INTO "odd""table" VALUES(?,?)',rows)
        before=self.capture();c.execute('DELETE FROM "odd""table"')
        c.executemany('INSERT INTO "odd""table" VALUES(?,?)',list(reversed(rows)))
        self.assertTrue(compare_pairs(before,self.capture())['preserved'])

    def test_implicit_row_identity_is_preserved_even_when_visible_values_match(self):
        c=self.pair['continuity'];c.execute('CREATE TABLE implicit_order(body TEXT)')
        c.executemany('INSERT INTO implicit_order VALUES(?)',[('first',),('second',)])
        before=self.capture();c.execute('UPDATE implicit_order SET rowid=rowid+10')
        self.assertFalse(compare_pairs(before,self.capture())['preserved'])


class RealPairPreservationTests(M1Fixture):
    def test_actual_additive_schema_preserves_the_real_schema8_3_pair(self):
        from memory_v65_schema import ensure,DDL
        f=self.fixture('local-direct');f.core._close_direct_readers()
        with contextlib.ExitStack() as stack:
            pair={plane:stack.enter_context(contextlib.closing(sqlite3.connect(str(path),isolation_level=None)))
                for plane,path in [('durable',f.memory/'memory.sqlite'),('continuity',f.memory/'runtime/continuity.sqlite')]}
            for conn in pair.values():conn.execute('BEGIN IMMEDIATE')
            before=capture_pair(pair)
            self.assertNotIn('pm65_meta',before['stores']['continuity']['tables'])
            ensure(pair['continuity']);after=capture_pair(pair)
            allowed=[re.match(r'CREATE TABLE IF NOT EXISTS ([A-Za-z0-9_]+)',statement.strip()).group(1)
                for statement in DDL if statement.strip().startswith('CREATE TABLE IF NOT EXISTS')]
            result=compare_pairs(before,after,allowed_new_tables={'continuity':allowed})
            self.assertTrue(result['preserved'],result)
            self.assertIn('pm65_meta',result['added_tables']['continuity'])
            # A rollback must retain later request/watch/history rows too;
            # after extending, every new table joins the protected baseline.
            pair['continuity'].execute("UPDATE pm65_meta SET value='newer-write-fixture' WHERE key='feature_version'")
            later=capture_pair(pair)
            self.assertFalse(compare_pairs(after,later)['preserved'])
            for conn in pair.values():conn.rollback()


if __name__=='__main__':unittest.main()
