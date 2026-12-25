# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Thirty explicit Windows engine cases, disposable standard-user NTFS only.

Fault hooks and current-input adapters here are labelled test injections. They
do not attest native Codex/Claude callbacks, real power loss, or activation.
No inherited test methods, profile loops, replacement cases or benchmark arms.
"""
import contextlib
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

from test_v620_m1 import M1Fixture, SCRIPTS
from test_v610_core import load
from test_v620_m2_admin import M2AdminTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions import ActionProgressTests


def load_backend():
    spec = importlib.util.spec_from_file_location('windows_native_case', SCRIPTS / 'memory_v62_fs.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WindowsNTFSTests(M1Fixture):
    # Existing packaged fixture helpers only; none of their tests are inherited.
    for _name, _fn in vars(M2AdminTests).items():
        if callable(_fn) and not _name.startswith(('test_', '__')):
            locals()[_name] = _fn

    def setUp(self):
        self.assertEqual(os.name, 'nt', 'Native Windows is mandatory; never skip this gate.')
        self.fs = load_backend()
        self.case_root = self.fs.private_directory(Path(tempfile.mkdtemp(prefix='ntfs-')))
        self.addCleanup(shutil.rmtree, self.case_root)

    def fixture(self, *args, **kwargs):
        f = M1Fixture.fixture(self, *args, **kwargs)
        self.addCleanup(f.core._close_direct_readers)
        return f

    def fresh_captured(self, profile='local-direct'):
        f = ActionProgressTests.fresh_captured(self, profile)
        # Windows cannot unlink an open SQLite handle during fixture cleanup.
        self.addCleanup(f.core._close_direct_readers)
        return f

    def query(self, f, sql, args=(), plane='durable'):
        path = f.db if plane == 'durable' else f.memory / 'runtime/continuity.sqlite'
        with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, args)]

    def sqlstate(self, f):
        result = {}
        for plane, path in [('durable', f.db), ('continuity', f.memory / 'runtime/continuity.sqlite')]:
            with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as conn:
                result[plane] = list(conn.iterdump())
        return result

    def notice_request(self, f):
        return self.notice(f, observation={'task_run_id': f.identity['task_run_id']})

    def notice_count(self, f, request):
        return self.query(f, 'SELECT COUNT(*) n FROM pm_input_events WHERE event_id=?',
                          (request['notice']['event_id'],))[0]['n']

    def normal_policy(self, f):
        CaptureTests().mutate_db(f, "UPDATE meta SET value='NORMAL' WHERE key='pm_durability'")

    def test_01_private_creation_and_checked_flush(self):
        target = self.case_root / 'private' / 'nested' / 'payload'
        events = []
        with self.fs.operation(self.case_root, fault=lambda name, **data: events.append(name)):
            result = self.fs.write_bytes(target, b'private data', exclusive=True)
        self.assertEqual(result['publication'], 'durable')
        self.assertEqual(target.read_bytes(), b'private data')
        self.fs.validate_private(target, directory=False)
        self.assertIn('win_directory_flushed', events)
        self.assertIn('win_file_flushed', events)

    def test_02_permissive_existing_directory_refused(self):
        target = self.fs.private_directory(self.case_root / 'exposed')
        result = subprocess.run(['icacls', str(target), '/grant', '*S-1-1-0:(OI)(CI)R'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with self.assertRaises(self.fs.WindowsStorageError):
            self.fs.write_bytes(target / 'forbidden', b'x')
        self.assertFalse((target / 'forbidden').exists())

    def test_03_junction_traversal_refused(self):
        target = self.fs.private_directory(self.case_root / 'actual')
        junction = self.case_root / 'redirect'
        result = subprocess.run(['cmd', '/d', '/c', 'mklink', '/J', str(junction), str(target)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.addCleanup(os.rmdir, junction)
        with self.assertRaises(self.fs.WindowsStorageError):
            self.fs.write_bytes(junction / 'forbidden', b'x')
        self.assertFalse((target / 'forbidden').exists())

    def test_04_immutable_collision_preserves_original(self):
        target = self.case_root / 'immutable'
        self.fs.write_bytes(target, b'original', exclusive=True)
        with self.assertRaises(FileExistsError):
            self.fs.write_bytes(target, b'replacement', exclusive=True)
        self.assertEqual(target.read_bytes(), b'original')

    def test_05_held_reader_prevents_replacement_until_close(self):
        target, stage = self.case_root / 'current', self.case_root / 'stage'
        self.fs.write_bytes(target, b'old'); self.fs.write_bytes(stage, b'new')
        descriptor = self.fs.open_existing_fd(target)
        try:
            with self.assertRaises(self.fs.WindowsStorageError) as raised:
                self.fs.publish(stage, target)
            self.assertEqual(raised.exception.publication, 'not_published')
            self.assertEqual(target.read_bytes(), b'old'); self.assertEqual(stage.read_bytes(), b'new')
        finally:
            os.close(descriptor)
        self.assertEqual(self.fs.publish(stage, target)['publication'], 'durable')
        self.assertEqual(target.read_bytes(), b'new')

    def test_06_post_namespace_failure_is_unknown_and_recoverable(self):
        target = self.case_root / 'published'
        def fault(name, **details):
            if name == 'win_namespace_published': raise OSError('injected after namespace publication')
        with self.fs.operation(self.case_root, fault=fault):
            with self.assertRaises(self.fs.WindowsStorageError) as raised:
                self.fs.write_bytes(target, b'new')
        self.assertEqual(raised.exception.publication, 'unknown')
        self.assertEqual(target.read_bytes(), b'new')
        self.fs.ensure_durable(target, self.case_root)

    def test_07_pre_namespace_failure_is_not_published(self):
        target = self.case_root / 'current'; self.fs.write_bytes(target, b'old')
        def fault(name, **details):
            if name == 'win_before_publication': raise OSError('injected before namespace publication')
        with self.fs.operation(self.case_root, fault=fault):
            with self.assertRaises(self.fs.WindowsStorageError) as raised:
                self.fs.write_bytes(target, b'new')
        self.assertEqual(raised.exception.publication, 'not_published')
        self.assertEqual(target.read_bytes(), b'old')

    def test_08_immutable_copy_replay_rejects_changed_source(self):
        source, target = self.case_root / 'source', self.case_root / 'preimage'
        self.fs.write_bytes(source, b'original')
        self.fs.immutable_copy(source, target); self.fs.immutable_copy(source, target)
        self.fs.write_bytes(source, b'changed')
        with self.assertRaises(self.fs.WindowsStorageError): self.fs.immutable_copy(source, target)
        self.assertEqual(target.read_bytes(), b'original')

    def test_09_impersonated_caller_refused(self):
        api = self.fs._api(); api.a.ImpersonateSelf.argtypes = [ctypes.c_int]
        api.a.ImpersonateSelf.restype = ctypes.c_int; api.a.RevertToSelf.restype = ctypes.c_int
        api.check(api.a.ImpersonateSelf(2))
        try:
            fresh = load_backend()
            with self.assertRaises(fresh.WindowsStorageError): fresh.validate_private(self.case_root)
        finally:
            api.check(api.a.RevertToSelf())

    def test_10_owned_writer_rechecks_nonce_after_staging(self):
        helper = load('native_owned_writer', SCRIPTS / 'memory_db.py')
        target = self.case_root / 'current'; self.fs.write_bytes(target, b'old'); checked = []
        def lost_owner(path):
            checked.append(list(self.case_root.glob('.current.*.tmp')))
            raise PermissionError('injected lost nonce before publication')
        with mock.patch.object(helper, 'assert_lock_owner', side_effect=lost_owner):
            with self.assertRaises(PermissionError):
                helper.atomic_write_text(str(target), 'new', owner_db_path=str(self.case_root / 'store'))
        self.assertEqual(len(checked), 1); self.assertEqual(len(checked[0]), 1)
        self.assertEqual(target.read_bytes(), b'old')

    def test_11_direct_migration_preserves_normal_policy(self):
        f = self.fixture('local-direct', migrate=False)
        # An existing NORMAL store is the input, not a requested policy upgrade.
        with f.core.connection(write=True, maintenance=True) as conn:
            conn.pm_authorized = True
            conn.execute("UPDATE meta SET value='NORMAL' WHERE key='pm_durability'")
        before = self.query(f, 'SELECT * FROM sessions'); config = (f.memory / 'config.yaml').read_bytes()
        out = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(out['ok'], out); self.assertTrue(out['data']['paired_foundation_complete'])
        self.assertEqual(before, self.query(f, 'SELECT * FROM sessions'))
        self.assertEqual(self.query(f, "SELECT value FROM meta WHERE key='pm_durability'")[0]['value'], 'NORMAL')
        self.assertEqual(config, (f.memory / 'config.yaml').read_bytes())

    def test_12_offline_migration_preserves_original_records(self):
        f = self.fixture('offline-copy', migrate=False)
        before = self.query(f, 'SELECT * FROM sessions'); config = (f.memory / 'config.yaml').read_bytes()
        out = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(out['ok'], out); self.assertTrue(out['data']['paired_foundation_complete'])
        self.assertEqual(before, self.query(f, 'SELECT * FROM sessions'))
        self.assertEqual(config, (f.memory / 'config.yaml').read_bytes())
        self.assertEqual(self.query(f, 'PRAGMA journal_mode')[0]['journal_mode'], 'delete')

    def test_13_notice_full_floor_precedes_transaction_without_policy_change(self):
        f = self.fixture(); self.normal_policy(f); request = self.notice_request(f)
        config = (f.memory / 'config.yaml').read_bytes(); observations = []; original = f.core.connection
        @contextlib.contextmanager
        def connection(**kwargs):
            with original(**kwargs) as conn:
                if kwargs.get('durability_floor') == 'FULL' and not kwargs.get('checkpoint_barrier'):
                    observations.append((conn.execute('PRAGMA synchronous').fetchone()[0], conn.in_transaction))
                yield conn
        with mock.patch.object(f.core, 'connection', connection): out = f.core.execute('request_notice', request)
        self.assertTrue(out['ok'], out); self.assertIn((2, True), observations)
        self.assertEqual(out['data']['notice_archive_state'], 'complete')
        self.assertEqual(config, (f.memory / 'config.yaml').read_bytes())
        self.assertEqual(self.query(f, "SELECT value FROM meta WHERE key='pm_durability'")[0]['value'], 'NORMAL')

    def test_14_busy_checkpoint_retains_notice_until_fresh_replay(self):
        f = self.fixture(); request = self.notice_request(f); request['deadline_ms'] = 1500
        reader = sqlite3.connect(f.db.as_uri() + '?mode=ro', uri=True)
        try:
            reader.execute('BEGIN'); reader.execute('SELECT * FROM meta').fetchall()
            out = f.core.execute('request_notice', request)
            self.assertFalse(out['ok'], out); self.assertIs(out['notice_imported'], True)
            self.assertTrue(self.notice_path(f, request['notice']['event_id'], 'pending').is_file())
        finally:
            reader.close()
        out = f.core.execute('request_notice', dict(request, deadline_ms=30000))
        self.assertTrue(out['ok'], out); self.assertEqual(self.notice_count(f, request), 1)

    def test_15_historical_normal_import_gets_fresh_retirement_barrier(self):
        f = self.fixture(); self.normal_policy(f); request = self.notice_request(f); original = f.core.connection
        # Deliberate legacy-history injection: the initial import used NORMAL.
        @contextlib.contextmanager
        def historical_connection(**kwargs):
            kwargs.pop('durability_floor', None)
            with original(**kwargs) as conn: yield conn
        def stop(name, core, details):
            if name == 'm1_notice_imported': raise OSError('historical imported marker retained')
        f.core.fault_hook = stop
        with mock.patch.object(f.core, 'connection', historical_connection): first = f.core.execute('request_notice', request)
        self.assertFalse(first['ok']); self.assertIs(first['notice_imported'], True)
        events = []; f.core.fault_hook = lambda name, core, data: events.append(name)
        out = f.core.execute('request_notice', request); f.core.fault_hook = None
        self.assertTrue(out['ok'], out); self.assertIn('win_notice_retirement_synchronized', events)
        self.assertEqual(self.notice_count(f, request), 1)

    def test_16_offline_notice_retirement_syncs_authoritative_image(self):
        f = self.fixture('offline-copy'); request = self.notice_request(f); events = []
        f.core.fault_hook = lambda name, core, data: events.append((name, data))
        out = f.core.execute('request_notice', request); f.core.fault_hook = None
        self.assertTrue(out['ok'], out)
        barrier = next(i for i, (name, _) in enumerate(events) if name == 'win_notice_retirement_synchronized')
        self.assertTrue(any(name == 'win_file_flushed' and data['path'] == str(f.db)
                            for name, data in events[:barrier]))
        self.assertEqual(out['data']['notice_archive_state'], 'complete')

    def test_17_offline_unknown_import_reconciles_without_duplicate(self):
        f = self.fixture('offline-copy'); request = self.notice_request(f)
        def fault(name, core, data):
            if name == 'win_namespace_published' and data['path'] == str(f.db):
                raise OSError('injected after offline image replacement')
        f.core.fault_hook = fault; first = f.core.execute('request_notice', request); f.core.fault_hook = None
        self.assertFalse(first['ok'], first); self.assertIsNone(first['notice_imported'])
        self.assertTrue(self.notice_path(f, request['notice']['event_id'], 'pending').exists())
        out = f.core.execute('request_notice', request)
        self.assertTrue(out['ok'], out); self.assertEqual(self.notice_count(f, request), 1)

    def test_18_real_process_exit_before_unlink_recovers_once(self):
        f = self.fixture(); request = self.notice_request(f)
        code = """import json,os,sys
sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V
c=V.Core(L,sys.argv[2],direct_io=True)
def fault(name,core,data):
 if name=='win_before_unlink':os._exit(86)
c.fault_hook=fault
print(json.dumps(c.execute('request_notice',json.loads(sys.argv[3]))),flush=True)
"""
        child = subprocess.run([sys.executable, '-B', '-c', code, str(SCRIPTS), str(f.db), json.dumps(request)],
                               capture_output=True, text=True, timeout=35)
        self.assertEqual(child.returncode, 86, child.stdout + child.stderr)
        out = self.invoke_child(f, 'request_notice', request)
        self.assertTrue(out['ok'], out); self.assertEqual(self.notice_count(f, request), 1)
        self.assertFalse(self.notice_path(f, request['notice']['event_id'], 'pending').exists())

    def test_19_after_unlink_fault_reestablishes_archive_completion(self):
        f = self.fixture(); request = self.notice_request(f)
        def fault(name, core, data):
            if name == 'win_after_unlink': raise OSError('injected before removal directory flush')
        f.core.fault_hook = fault; first = f.core.execute('request_notice', request); f.core.fault_hook = None
        self.assertFalse(first['ok'], first); self.assertIs(first['notice_imported'], True)
        out = f.core.execute('request_notice', request)
        self.assertTrue(out['ok'], out); self.assertEqual(out['data']['notice_archive_state'], 'complete')
        self.assertEqual(self.notice_count(f, request), 1)

    def test_20_capture_retirement_rejects_tampered_import_identity(self):
        f = self.fixture(); request = self.notice_request(f)
        def fault(name, core, data):
            if name == 'm1_notice_imported': raise OSError('retain pending file')
        f.core.fault_hook = fault; first = f.core.execute('request_notice', request); f.core.fault_hook = None
        self.assertIs(first['notice_imported'], True)
        capture = CaptureTests().capture_request(f)
        CaptureTests().mutate_db(f, "UPDATE pm_input_events SET envelope_sha256=? WHERE event_id=?",
                               ('0' * 64, request['notice']['event_id']))
        out = f.core.execute('request_capture', capture)
        self.assertFalse(out['ok'], out)
        self.assertTrue(self.notice_path(f, request['notice']['event_id'], 'pending').exists())

    def test_21_restore_recapture_archives_original_and_new_envelope(self):
        f, request, raw = self.restored_notice('local-direct')
        out = f.core.execute('notice_resolve_epoch', request)
        self.assertTrue(out['ok'], out); self.assertTrue(out['durable_committed'])
        event = out['data']['persisted_operation_result']['recapture_event_id']
        self.assertEqual(raw, self.notice_path(f, request['event_id'], 'processed').read_bytes())
        self.assertTrue(self.notice_path(f, event, 'processed').is_file())
        self.assertEqual(self.query(f, 'SELECT state FROM pm_input_events WHERE event_id=?', (event,))[0]['state'], 'pending')

    def test_22_paired_restore_replay_preserves_first_preimages(self):
        f = self.ready(); request = self.restore_request(f)
        def fault(name, core, data):
            if name == 'm2_restore_stage_1': raise OSError('injected after immutable preservation')
        f.core.fault_hook = fault; first = f.core.execute('restore_project', request); f.core.fault_hook = None
        self.assertFalse(first['ok'], first)
        journal = json.loads((f.memory / 'runtime/restore-v8.json').read_text())
        before = {x['path']: Path(x['path']).read_bytes() for x in journal['preserved_current'].values()}
        out = f.core.execute('restore_project', request)
        self.assertTrue(out['ok'], out); self.assertTrue(out['data']['paired_restore_complete'])
        self.assertEqual(before, {path: Path(path).read_bytes() for path in before})

    def test_23_known_ferry_receipt_repairs_archive_without_reimport(self):
        f = self.ready(); self.saved(f); path, request = self.legacy_ferry(f)
        def fault(name, core, data):
            if name == 'win_before_unlink' and data['path'] == str(path): raise OSError('keep ferry source')
        f.core.fault_hook = fault; first = f.core.execute('import_ferry', request); f.core.fault_hook = None
        self.assertTrue(first['durable_committed'], first); self.assertTrue(path.exists())
        before = self.query(f, 'SELECT * FROM pm_commits')
        out = f.core.execute('import_ferry', dict(request, request_id=str(uuid.uuid4())))
        self.assertTrue(out['ok'], out); self.assertEqual(out['receipt_id'], first['receipt_id'])
        self.assertEqual(out['data']['ferry_archive_state'], 'complete'); self.assertFalse(path.exists())
        self.assertEqual(before, self.query(f, 'SELECT * FROM pm_commits'))

    def test_24_conflicting_ferry_archive_preserves_receipt_and_source(self):
        f = self.ready(); self.saved(f); path, request = self.legacy_ferry(f)
        target = path.parent / 'processed' / (request['operation_id'] + '-' + path.name)
        self.fs.write_bytes(target, b'conflicting original')
        out = f.core.execute('import_ferry', request)
        self.assertTrue(out['durable_committed'], out); self.assertTrue(path.exists())
        self.assertEqual(out['data']['ferry_archive_state'], 'incomplete')
        self.assertEqual(target.read_bytes(), b'conflicting original')
        self.assertEqual(len(self.query(f, 'SELECT * FROM pm_commits WHERE receipt_id=?', (out['receipt_id'],))), 1)

    def test_25_offline_rollback_closes_owned_stage_before_cleanup(self):
        f = self.fixture('offline-copy')
        def fault(name, core, data):
            if name == 'before_commit': raise OSError('injected before stage commit')
        f.core.fault_hook = fault
        with self.assertRaises(OSError):
            CaptureTests().mutate_db(f, "INSERT INTO meta(key,value) VALUES('windows_rollback_case','discard')")
        f.core.fault_hook = None
        self.assertEqual(self.query(f, "SELECT * FROM meta WHERE key='windows_rollback_case'"), [])
        self.assertEqual(list(f.memory.glob('.pm-working-*')), [])

    def test_26_backup_failure_prevents_semantic_save(self):
        f = self.ready(); request = self.source_request(f)
        # 8.0.0: the store's safety copy is made once a day, so the one this store has is dated 30 hours back.
        due = time.time() - 30 * 3600
        if os.path.exists(str(f.db) + '.bak'): os.utime(str(f.db) + '.bak', (due, due))
        def fault(name, core, data):
            if name == 'win_before_publication' and data['destination'] == str(f.db) + '.bak':
                raise OSError('injected semantic preimage failure')
        f.core.fault_hook = fault; out = f.core.execute('commit_memory', request); f.core.fault_hook = None
        self.assertFalse(out['ok'], out); self.assertFalse(out['durable_committed'])
        self.assertEqual(self.query(f, "SELECT * FROM tasks WHERE task_id='WEEK-SOURCE'"), [])

    def test_27_migration_journal_flush_failure_never_claims_completion(self):
        f = self.fixture(migrate=False)
        def fault(name, core, data):
            if name == 'win_namespace_published' and data['path'].endswith('migration-v8.json'):
                raise OSError('injected protected journal publication uncertainty')
        f.core.fault_hook = fault; first = f.core.execute('migrate_project', f.m1_request); f.core.fault_hook = None
        self.assertFalse(first['ok'], first); self.assertFalse(first['data']['paired_foundation_complete'])
        out = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(out['ok'], out); self.assertTrue(out['data']['paired_foundation_complete'])

    def test_28_legacy_ferry_route_cannot_bypass_api2(self):
        f = self.fixture(migrate=False); before = self.sqlstate(f)
        out = f.core.execute('import_ferry', f.req(operation_id=str(uuid.uuid4()), confirmed=True,
                             path=str(f.root / 'absent.json'), legacy_policy='hints'))
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'UNSUPPORTED_VERSION')
        self.assertEqual(before, self.sqlstate(f))

    def test_29_native_guard_contention_obeys_deadline(self):
        f = self.fixture(); marker = f.root / 'guard-held'; release = f.root / 'guard-release'
        code = """import sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1]);import memory_db as L
g=L._acquire_io_guard(sys.argv[2],timeout=5)
try:
 Path(sys.argv[3]).write_text('held')
 end=time.monotonic()+12
 while not Path(sys.argv[4]).exists() and time.monotonic()<end:time.sleep(.02)
finally:L._release_io_guard(g)
"""
        child = subprocess.Popen([sys.executable, '-B', '-c', code, str(SCRIPTS), str(f.db), str(marker), str(release)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            end = time.monotonic() + 8
            while not marker.exists() and child.poll() is None and time.monotonic() < end: time.sleep(.02)
            self.assertTrue(marker.exists(), 'The child never acquired the native lock.')
            started = time.monotonic()
            out = self.api(f, 'discover', deadline_ms=200)
            elapsed = time.monotonic() - started
            self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'STORAGE_BUSY')
            self.assertLess(elapsed, 2)
        finally:
            release.write_text('release'); stdout, stderr = child.communicate(timeout=15)
        self.assertEqual(child.returncode, 0, stdout + stderr)

    def test_30_frozen_sources_and_disabled_activation(self):
        root = SCRIPTS.parents[2]
        plan = json.loads((root / 'WINDOWS-NATIVE-PLAN.json').read_text())
        self.assertEqual(len(plan['methods']), 30)
        # 6.6.5: the plan is the frozen record of native attempt 11 (Windows 6.5.x). Its
        # runtime hashes describe that attempt's files, not this release's, so they stay
        # as history and qualify nothing here; scope and handoff are checked below.
        self.assertEqual(len(plan['runtime_sha256']), 161)
        self.assertTrue(all(type(value) is str and len(value) == 64 for value in plan['runtime_sha256'].values()))
        scope = json.loads((root / 'RELEASE-SCOPE.json').read_text())
        self.assertIs(scope['certified'], False); self.assertIs(scope['handoff_enabled'], False)
        self.assertEqual(scope['qualified_profiles'], [])
        self.assertEqual(json.loads((SCRIPTS / 'handoff_qualification.json').read_text())['qualified_profiles'], [])


if __name__ == '__main__':
    raise SystemExit('Use the frozen single-batch native runner; do not discover or expand tests.')
