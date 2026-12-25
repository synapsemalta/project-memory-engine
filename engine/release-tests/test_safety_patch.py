# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""PM604: executable safety regressions, always using disposable databases.

PM604_HELPER can select an unmodified baseline helper for reproduction.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HELPER = Path(os.environ.get('PM604_HELPER', str(
    ROOT / 'codex-skills-folder/project-memory/scripts/memory_db.py')))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PM604Safety(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pm604-safety-')
        self.root = Path(self.temp.name).resolve()
        self.m = load('pm604_case', HELPER)

    def tearDown(self):
        self.temp.cleanup()

    def wal_fixture(self, operation='update', live=False):
        db = self.root / ('continuity.sqlite' if operation == 'checkpoint' else 'memory.sqlite')
        script = '''
import sqlite3,sys,os
c=sqlite3.connect(sys.argv[1]); c.execute('PRAGMA journal_mode=WAL')
c.execute('PRAGMA synchronous=FULL'); c.execute('PRAGMA wal_autocheckpoint=0')
op=sys.argv[2]
if op=='checkpoint':
 c.execute('CREATE TABLE checkpoints(checkpoint_id TEXT PRIMARY KEY,payload_json TEXT)')
else:
 c.execute('CREATE TABLE decisions(decision_id TEXT PRIMARY KEY,status TEXT,summary TEXT,rationale TEXT,last_step_id TEXT,updated_ts TEXT,tags TEXT)')
 c.execute("INSERT INTO decisions(decision_id,summary) VALUES('DEC-1','old')")
c.commit(); c.execute('PRAGMA wal_checkpoint(TRUNCATE)')
if op=='update': c.execute("UPDATE decisions SET summary='committed-new'")
elif op=='delete': c.execute('DELETE FROM decisions')
else: c.execute("INSERT INTO checkpoints VALUES('CP-1','important unfinished work')")
c.commit()
if sys.argv[3]=='live': print('ready',flush=True); sys.stdin.readline()
os._exit(0)
'''
        child = subprocess.Popen([sys.executable, '-B', '-c', script, str(db), operation,
                                  'live' if live else 'crash'], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if live:
            self.assertEqual(child.stdout.readline().strip(), 'ready')
            self.addCleanup(self.stop_child, child)
        else:
            out, err = child.communicate(timeout=15)
            self.assertEqual(child.returncode, 0, out + err)
        return db, child

    @staticmethod
    def stop_child(child):
        if child.poll() is None:
            child.communicate('\n', timeout=15)

    def test_073_R01_committed_update_survives_journal_handling(self):
        db, _ = self.wal_fixture()
        self.m.resolve_stray_journals(str(db))
        with contextlib.closing(sqlite3.connect(db)) as c:
            self.assertEqual(c.execute('SELECT summary FROM decisions').fetchone()[0], 'committed-new')

    def test_074_R02_committed_deletion_stays_deleted(self):
        db, _ = self.wal_fixture('delete')
        self.m.resolve_stray_journals(str(db))
        with contextlib.closing(sqlite3.connect(db)) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM decisions').fetchone()[0], 0)

    def test_075_R03_continuity_wal_is_preserved(self):
        db, _ = self.wal_fixture('checkpoint')
        self.m.resolve_stray_journals(str(db))
        with contextlib.closing(sqlite3.connect(db)) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM checkpoints').fetchone()[0], 1)

    def test_076_R04_copy_reader_refuses_live_wal(self):
        db, _ = self.wal_fixture(live=True)
        # Reproduce the historical custom-lock bypass as well as WAL presence.
        with mock.patch.object(self.m, 'lock_held_by_other', return_value=True):
            try:
                c = self.m.get_conn(str(db), direct_io=False)
            except sqlite3.OperationalError as error:
                self.assertIn('UNSAFE_COPY_MODE', str(error))
                return
            try:
                self.fail('copy mode accepted a WAL database instead of refusing unsafe mixed I/O')
            finally:
                self.m.finish_conn(c, wrote_data=False)

    def test_077_R05_backup_contains_committed_wal(self):
        db, _ = self.wal_fixture(live=True)
        self.assertTrue(self.m.backup_before_write(str(db)))
        with contextlib.closing(sqlite3.connect(str(db) + '.bak')) as c:
            self.assertEqual(c.execute('SELECT summary FROM decisions').fetchone()[0], 'committed-new')

    def server(self):
        # The helper under test determines its matching baseline/package facade.
        release = HELPER.parents[3]
        server_path = release / 'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'
        with mock.patch.dict(sys.modules, {'memory_db': self.m}):
            server = load('pm604_server', server_path)
        server.ALLOWED_ROOTS[:] = [str(self.root)]
        server.DIRECT_IO = True
        d = self.root / 'project_memory'
        d.mkdir(exist_ok=True)
        (d / 'config.yaml').write_text('embeddings:\n  mode: off\ncontinuity:\n  enabled: false\n')
        return server

    def test_078_R06_fts_failure_rolls_back_and_reports_state(self):
        server = self.server()
        with mock.patch.object(self.m, '_fts_upsert', side_effect=RuntimeError('injected FTS failure')):
            result = server.invoke(str(self.root), 'upsert_decision', id='DEC-1', status='proposed', summary='atomic source')
        with contextlib.closing(sqlite3.connect(self.root / 'project_memory/memory.sqlite')) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM decisions').fetchone()[0], 0, result)
        self.assertIs(result.get('durable_committed'), False, result)
        self.assertEqual(result.get('commit_state'), 'not_committed', result)

    def test_079_backup_failure_preserves_previous_backup(self):
        db, _ = self.wal_fixture(live=True)
        backup = Path(str(db) + '.bak')
        backup.write_bytes(b'previous-known-good')
        if not hasattr(self.m, '_sqlite_snapshot'):
            self.fail('coherent backup implementation is absent')
        with mock.patch.object(self.m, '_sqlite_snapshot', side_effect=OSError('disk full')):
            self.assertFalse(self.m.backup_before_write(str(db)))
        self.assertEqual(backup.read_bytes(), b'previous-known-good')

    def test_080_failure_after_commit_reports_do_not_retry(self):
        server = self.server()
        with mock.patch.object(self.m, '_continuity_after_durable_save', side_effect=RuntimeError('post-commit failure')):
            result = server.invoke(str(self.root), 'upsert_decision', id='DEC-1', status='proposed', summary='already saved')
        self.assertIs(result.get('durable_committed'), True, result)
        self.assertIs(result.get('retry_safe'), False, result)
        self.assertEqual(result.get('commit_state'), 'committed', result)

    def test_081_false_direct_flag_overrides_environment(self):
        server = self.server()
        server.DIRECT_IO = False
        seen = []
        real = self.m.get_conn
        def observe(path, direct_io=False):
            seen.append(direct_io)
            return real(path, direct_io=direct_io)
        with mock.patch.dict(os.environ, {'MEMORY_DIRECT_IO': '1'}), mock.patch.object(self.m, 'get_conn', side_effect=observe):
            result = server.invoke(str(self.root), 'version')
        self.assertTrue(result['ok'], result)
        self.assertEqual(seen, [False])

    def test_082_live_sidecars_are_never_removed_by_cleanup(self):
        db, _ = self.wal_fixture(live=True)
        before = Path(str(db) + '-wal').read_bytes()
        self.m.clear_stray_journals(str(db))
        self.assertEqual(Path(str(db) + '-wal').read_bytes(), before)


    def test_083_process_ownership_releases_after_process_death(self):
        db = self.root / 'owned.sqlite'
        script = '''
import importlib.util,sys,os
s=importlib.util.spec_from_file_location('owned',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
c=m.get_conn(sys.argv[2],direct_io=True)
print('owned',flush=True);sys.stdin.readline();os._exit(0)
'''
        child = subprocess.Popen([sys.executable, '-B', '-c', script, str(HELPER), str(db)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop_child, child)
        while True:
            line = child.stdout.readline().strip()
            if line == 'owned': break
            if child.poll() is not None: self.fail('owner failed: ' + child.stderr.read())
        with mock.patch.object(self.m, 'STORAGE_LOCK_TIMEOUT', 0.15):
            for direct in (False, True):
                with self.assertRaisesRegex(sqlite3.OperationalError, 'STORAGE_BUSY'):
                    self.m.get_conn(str(db), direct_io=direct)
        self.stop_child(child)
        c = self.m.get_conn(str(db), direct_io=True)
        self.m.finish_conn(c)
        self.assertTrue(Path(str(db) + '.io.lock').exists(), 'stable lock inode must remain')

    def test_084_copy_failure_does_not_publish_partial_transaction(self):
        server = self.server(); server.DIRECT_IO = False
        first = server.invoke(str(self.root), 'upsert_decision', id='DEC-0', status='proposed', summary='keep')
        self.assertTrue(first['ok'], first)
        with mock.patch.object(self.m, '_fts_upsert', side_effect=RuntimeError('failed index')):
            result = server.invoke(str(self.root), 'upsert_decision', id='DEC-1', status='proposed', summary='rollback')
        self.assertIs(result['durable_committed'], False, result)
        with contextlib.closing(sqlite3.connect(self.root / 'project_memory/memory.sqlite')) as c:
            self.assertEqual(c.execute('SELECT decision_id FROM decisions').fetchall(), [('DEC-0',)])

    def test_085_existing_broken_fts_is_not_silently_skipped(self):
        with contextlib.closing(sqlite3.connect(':memory:')) as c:
            c.execute('CREATE TABLE mem_fts(broken TEXT)')
            with self.assertRaises(sqlite3.DatabaseError):
                self.m._fts_upsert(c, 'decisions', 'DEC-1', 'source', '', '', '')

    def test_086_uncertain_publication_forbids_blind_retry(self):
        server = self.server(); server.DIRECT_IO = False
        def uncertain(conn):
            self.m._conn_meta[id(conn)]['publish_attempted'] = True
            raise OSError('injected publication boundary failure')
        with mock.patch.object(self.m, '_checkpoint', side_effect=uncertain):
            result = server.invoke(str(self.root), 'upsert_decision', id='DEC-1', status='proposed', summary='uncertain')
        self.assertEqual(result['commit_state'], 'unknown', result)
        self.assertIs(result['retry_safe'], False, result)


    def test_087_direct_upgrade_uses_selected_mode_for_verification(self):
        d = self.root / 'project_memory'; d.mkdir()
        (d / 'config.yaml').write_text('embeddings:\n  mode: off\n')
        for attempt in range(2):
            result = subprocess.run([sys.executable, '-B', str(HELPER), '--direct-io',
                                     str(d / 'memory.sqlite'), 'upgrade'],
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            if attempt:
                self.assertIn('already current', result.stdout)
        with contextlib.closing(sqlite3.connect(d / 'memory.sqlite')) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM steps').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
