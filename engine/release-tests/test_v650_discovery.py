# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Discovery never returns private metadata or grows with hook history."""
import contextlib
import json
import sqlite3
import sys
from test_v610_core import SCRIPTS
from test_v620_m1 import M1Fixture
sys.path.insert(0, str(SCRIPTS))
from memory_v65_discovery import PUBLIC_KEYS


class DiscoveryTests(M1Fixture):
    def seed_private(self, f):
        for path, table in ((f.db, 'meta'), (f.memory/'runtime/continuity.sqlite', 'continuity_meta')):
            with contextlib.closing(sqlite3.connect(path)) as conn:
                # Fixture-only metadata; never point this setup at a live store.
                conn.create_function('pm_writer_api_version', 0, lambda: 2)
                conn.create_function('pm_write_authorized', 0, lambda: 1)
                conn.create_function('pm_maintenance_authorized', 0, lambda: 1)
                rows = [('pm_cursor_secret', 'fixture-private-signing-value'),
                        ('future_private_key', 'fixture-private-token')]
                rows += [('pm_fixture_event_'+str(i), 'private-transcript-fixture'*100) for i in range(600)]
                conn.executemany('INSERT OR REPLACE INTO '+table+'(key,value) VALUES(?,?)', rows)
                conn.commit()

    def test_discover_and_status_remain_small_and_preserve_both_stores(self):
        f = self.fixture('local-direct'); self.seed_private(f)
        before = self.sqlstate(f)
        for operation in ('discover', 'status'):
            result = self.api(f, operation)
            self.assertTrue(result['ok'], result)
            raw = json.dumps(result)
            self.assertLess(len(raw.encode()), 16000)
            for forbidden in ('pm_cursor_secret', 'private-signing', 'private-token', 'private-transcript', 'pm_fixture_event'):
                self.assertNotIn(forbidden, raw)
            self.assertEqual(result['data']['store_metadata_scope'], 'public_discovery_fields')
            for plane, schema in (('durable', '8'), ('continuity', '3')):
                meta = result['data']['stores'][plane]
                self.assertLessEqual(set(meta), PUBLIC_KEYS)
                self.assertEqual(meta['pm_project_id'], f.identity2['project_id'])
                self.assertEqual(meta['pm_store_epoch'], f.identity2['store_epoch'])
                self.assertEqual(meta['schema_version'], schema)
        self.assertEqual(before, self.sqlstate(f))

    def test_oversized_required_public_value_refuses_without_echoing_or_mutating(self):
        f = self.fixture('local-direct')
        with contextlib.closing(sqlite3.connect(f.db)) as conn:
            conn.create_function('pm_writer_api_version', 0, lambda: 2)
            conn.create_function('pm_write_authorized', 0, lambda: 1)
            conn.create_function('pm_maintenance_authorized', 0, lambda: 1)
            conn.execute("INSERT OR REPLACE INTO meta VALUES('pm_min_writer_version',?)", ('oversized-marker'*200,))
            conn.commit()
        before = self.sqlstate(f); result = self.api(f, 'discover')
        self.assertFalse(result['ok'])
        self.assertEqual(result['error']['code'], 'CONTEXT_INCOMPLETE')
        self.assertNotIn('oversized-marker', json.dumps(result))
        self.assertEqual(before, self.sqlstate(f))

    def test_pre_migration_identity_is_still_available(self):
        f = self.fixture('local-direct', migrate=False)
        with (f.memory/'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  v65_recovery_enabled: true\n')
        before=self.sqlstate(f)
        result = self.api(f, 'discover')
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['status'], 'migration_required')
        self.assertEqual(result['data']['stores']['durable']['schema_version'], '7')
        self.assertEqual(result['data']['stores']['durable']['pm_project_id'], f.identity2['project_id'])
        self.assertEqual(result['data']['recovery_accounting']['state'], 'recovery_schema_unavailable')
        self.assertEqual(before,self.sqlstate(f))
