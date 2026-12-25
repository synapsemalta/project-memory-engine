# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.5: move a project's memory to another computer: Move out, Move in, Undo the move.

Real disposable stores with saved knowledge, a task run and a captured request; the engine module
Project Memory Setup runs (memory_v67_move) and the engine's own API for every save and read.
Mac and Windows paths are checked for the worktree that follows the project; the Windows file
layer itself is covered by the Windows run.
"""
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
import uuid
import zipfile
from unittest import mock

import test_saved_search as saved_cases
from test_v620_m1 import SCRIPTS


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MOVE = load('pm675_move_under_test', 'memory_v67_move.py')
LOCATION = load('pm675_location_under_test', 'memory_v67_location.py')


class MoveFixture(saved_cases.SavedSearchTests):
    for _name in [n for n in dir(saved_cases.SavedSearchTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {'MEMORY_DIRECT_IO': '1'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def folder(self, name):
        base = Path(tempfile.mkdtemp(prefix='pm675-')).resolve()
        self.addCleanup(shutil.rmtree, base, True)
        path = base / name
        path.mkdir()
        return path

    def moved_out(self, f=None):
        f = f or self.seeded()
        out = MOVE.move_out(f.root, self.folder('usb-stick') / 'Website Redesign', name='Website Redesign')
        return f, out

    def core_at(self, f, root):
        return f.module.Core(f.legacy, str(Path(root) / 'project_memory' / 'memory.sqlite'), direct_io=True)

    def discovered(self, core):
        out = core.execute('discover', {'api_version': 2, 'request_id': str(uuid.uuid4())})
        self.assertTrue(out['ok'], out)
        return out['data']

    def identity_at(self, f, core):
        epoch = self.discovered(core)['stores']['durable']['pm_store_epoch']
        return dict(f.identity2, store_epoch=epoch)

    def notice_at(self, core, identity):
        return core.execute('request_notice', {'api_version': 2, 'request_id': str(uuid.uuid4()), **identity,
                                               'notice': {'event_id': 'EVT-' + str(uuid.uuid4()), 'observation': {}}})

    def meta(self, root, plane='durable'):
        memory = Path(root) / 'project_memory'
        path = memory / 'memory.sqlite' if plane == 'durable' else memory / 'runtime' / 'continuity.sqlite'
        table = 'meta' if plane == 'durable' else 'continuity_meta'
        with contextlib.closing(sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True)) as conn:
            return dict(conn.execute('SELECT key,value FROM ' + table))

    def rows(self, root, sql, plane='durable'):
        memory = Path(root) / 'project_memory'
        path = memory / 'memory.sqlite' if plane == 'durable' else memory / 'runtime' / 'continuity.sqlite'
        with contextlib.closing(sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(sql)]

    def write_meta(self, root, key, value):
        for plane, table in (('durable', 'meta'), ('continuity', 'continuity_meta')):
            memory = Path(root) / 'project_memory'
            path = memory / 'memory.sqlite' if plane == 'durable' else memory / 'runtime' / 'continuity.sqlite'
            with contextlib.closing(MOVE.connect(path, write=True)) as conn:
                conn.execute('INSERT INTO ' + table + '(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                             (key, value))

    def search_at(self, f, core, identity):
        data = self.discovered(core)
        tree = next(t for t in data['registered_worktrees'] if t['worktree_id'] == 'WT-main')
        return core.execute('search_memory', {'api_version': 2, 'request_id': str(uuid.uuid4()), **identity,
                                              'worktree_id': 'WT-main', 'expected_worktree_sha256': tree['observation_sha256'],
                                              'query': 'Optional exact source used by this workflow', 'intent': 'conceptual'})


class MoveOutTests(MoveFixture):
    def test_move_out_makes_one_checked_file_and_the_memory_here_read_only(self):
        f, out = self.moved_out()
        self.assertEqual(out['state'], 'moved_out')
        self.assertTrue(out['file'].endswith('Website Redesign.pmmove'))
        self.assertEqual(out['counts']['records'], 4)   # three saved items and the captured request
        for plane in ('durable', 'continuity'):
            marker = json.loads(self.meta(f.root, plane)['pm_moved_out'])
            self.assertEqual(marker['operation_id'], out['operation_id'])
        self.assertEqual([r['n'] for r in self.rows(f.root, 'SELECT COUNT(*) AS n FROM pm_contexts WHERE revoked_at_ms IS NULL')], [0])
        note = json.loads((f.memory / 'runtime' / 'moved-out.json').read_text())
        self.assertEqual(note['moved_out_at_ms'], out['moved_out_at_ms'])
        journal = json.loads((f.memory / 'runtime' / 'move-out.json').read_text())
        self.assertEqual((journal['state'], journal['files'][0]['sha256']), ('complete', out['sha256']))
        with zipfile.ZipFile(out['file']) as archive:
            self.assertEqual(sorted(archive.namelist()), sorted(['MOVE-MANIFEST.json', 'README.txt', 'memory/memory.sqlite',
                                                                 'memory/runtime/continuity.sqlite',
                                                                 'memory/runtime/migration-v8.json', 'memory/config.yaml']))
            readme = archive.read('README.txt').decode()
        self.assertIn('Website Redesign', readme)
        self.assertNotIn('\u2014', readme)

    def test_nothing_saves_after_move_out_and_the_agent_is_told_why(self):
        f, out = self.moved_out()
        before = self.sqlstate(f)
        refused = self.notice_at(f.core, f.identity2)
        self.assertFalse(refused['ok'])
        self.assertEqual(refused['error']['code'], 'MOVED_OUT')
        self.assertIn('was moved to another computer on', refused['error']['message'])
        self.assertIn('Undo the move', refused['error']['message'])
        self.assertEqual(refused['error']['details']['reason'], 'moved_out')
        self.assertEqual(before, self.sqlstate(f))

    def test_every_write_path_of_both_stores_is_refused_after_move_out(self):
        f, out = self.moved_out()
        f.core._supported_durable_schema = 8; f.core._supported_continuity_schema = 3; f.core._writer_protocol = 2
        # Ordinary API writes are refused above (test_nothing_saves...); maintenance writes too.
        for plane in ('durable', 'continuity'):
            with self.subTest(plane=plane):
                with self.assertRaises(f.module.PMError) as caught:
                    with f.core.connection(write=True, plane=plane, maintenance=True) as conn:
                        conn.pm_authorized = True
                self.assertEqual(caught.exception.code, 'MOVED_OUT')
        with f.core.connection(plane='continuity', maintenance=True) as conn:
            self.assertIsNotNone(conn.execute('SELECT 1').fetchone(), 'reading is never refused')

    def test_reading_still_works_after_move_out(self):
        f, out = self.moved_out()
        place = self.discovered(f.core)['memory_location']
        self.assertEqual((place['state'], place['saving'], place['moved_out_at_ms']), ('moved_out', False, out['moved_out_at_ms']))
        before = self.sqlstate(f)
        found = self.search_at(f, f.core, f.identity2)
        self.assertTrue(found['ok'], found)
        self.assertIn('KNOWLEDGE-A', {item['id'] for item in found['data']['relevant']})
        self.assertEqual(before, self.sqlstate(f))

    def test_make_the_file_again_writes_the_same_memory_again(self):
        f, out = self.moved_out()
        again = MOVE.move_out(f.root, self.folder('second-stick') / 'Website Redesign', again=True, name='Website Redesign')
        self.assertTrue(again['again'])
        self.assertEqual(again['operation_id'], out['operation_id'])
        first, second = MOVE.inspect_file(out['file']), MOVE.inspect_file(again['file'])
        self.assertEqual((first['project_id'], first['store_epoch']), (second['project_id'], second['store_epoch']))
        journal = json.loads((f.memory / 'runtime' / 'move-out.json').read_text())
        self.assertEqual(len(journal['files']), 2)

    def test_move_out_refusals_change_nothing(self):
        f = self.seeded()
        stick = self.folder('stick')
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.move_out(f.root, stick / 'X', again=True)
        self.assertEqual(caught.exception.code, 'NOT_MOVED_OUT')
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.move_out(f.root, f.memory / 'inside')
        self.assertEqual(caught.exception.code, 'INSIDE_PROJECT')
        (stick / 'Taken.pmmove').write_bytes(b'keep me')
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.move_out(f.root, stick / 'Taken.pmmove')
        self.assertEqual(caught.exception.code, 'FILE_EXISTS')
        self.assertEqual((stick / 'Taken.pmmove').read_bytes(), b'keep me')
        self.assertNotIn('pm_moved_out', self.meta(f.root))
        self.assertTrue(self.notice_at(f.core, f.identity2)['ok'])
        MOVE.move_out(f.root, stick / 'Done')
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.move_out(f.root, stick / 'Twice')
        self.assertEqual(caught.exception.code, 'ALREADY_MOVED_OUT')

    def test_move_out_needs_direct_storage(self):
        f = self.seeded()
        with mock.patch.dict(os.environ, {'MEMORY_DIRECT_IO': '0'}):
            with self.assertRaises(MOVE.MoveError) as caught:
                MOVE.move_out(f.root, self.folder('x') / 'X')
        self.assertEqual(caught.exception.code, 'DIRECT_IO_REQUIRED')

    def test_undo_the_move_makes_the_memory_here_save_again(self):
        f, out = self.moved_out()
        undone = MOVE.cancel_move_out(f.root)
        self.assertEqual(undone['state'], 'here')
        self.assertNotIn('pm_moved_out', self.meta(f.root))
        self.assertNotIn('pm_moved_out', self.meta(f.root, 'continuity'))
        self.assertTrue(self.notice_at(f.core, f.identity2)['ok'])
        self.assertFalse((f.memory / 'runtime' / 'moved-out.json').exists())
        self.assertTrue(list((f.memory / 'runtime').glob('moved-out-cancelled-*.json')))
        events = [e['event'] for e in json.loads(self.meta(f.root)['pm_move_history'])]
        self.assertEqual(events, ['moved_out', 'move_cancelled'])
        self.assertEqual(json.loads((f.memory / 'runtime' / 'move-out.json').read_text())['state'], 'cancelled')
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.cancel_move_out(f.root)
        self.assertEqual(caught.exception.code, 'NOT_MOVED_OUT')


class MoveFileTests(MoveFixture):
    def rewrite(self, source, target, change):
        with zipfile.ZipFile(source) as old, zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as new:
            for info in old.infolist():
                data = change(info.filename, old.read(info.filename))
                if data is not None:
                    new.writestr(info.filename, data)
        return target

    def test_the_seal_and_every_part_are_checked(self):
        f, out = self.moved_out()
        summary = MOVE.inspect_file(out['file'])
        self.assertEqual((summary['name'], summary['counts']['records']), ('Website Redesign', 4))
        folder = Path(out['file']).parent
        cases = {
            'changed store': lambda name, data: data[:-1] + bytes([data[-1] ^ 1]) if name == 'memory/memory.sqlite' else data,
            'changed manifest': lambda name, data: data.replace(b'Website Redesign', b'Website Redesigm') if name == 'MOVE-MANIFEST.json' else data,
            'missing part': lambda name, data: None if name == 'memory/config.yaml' else data,
        }
        for label, change in cases.items():
            with self.subTest(label):
                bad = self.rewrite(out['file'], folder / (label.replace(' ', '-') + '.pmmove'), change)
                with self.assertRaises(MOVE.MoveError) as caught:
                    MOVE.inspect_file(bad)
                self.assertEqual(caught.exception.code, 'MOVE_FILE_DAMAGED')
        cut = folder / 'cut.pmmove'
        cut.write_bytes(Path(out['file']).read_bytes()[:4000])
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.inspect_file(cut)
        self.assertEqual(caught.exception.code, 'MOVE_FILE_DAMAGED')

    def test_a_damaged_file_leaves_the_new_folder_untouched(self):
        f, out = self.moved_out()
        bad = self.rewrite(out['file'], Path(out['file']).with_name('bad.pmmove'),
                           lambda name, data: data + b'x' if name == 'memory/runtime/continuity.sqlite' else data)
        target = self.folder('Website Redesign')
        with self.assertRaises(MOVE.MoveError):
            MOVE.move_in(target, bad)
        self.assertEqual(list(target.iterdir()), [])


class MoveInTests(MoveFixture):
    def test_move_in_gives_the_memory_its_new_folder_computer_and_epoch(self):
        f, out = self.moved_out()
        old_meta = self.meta(f.root)
        target = self.folder('Website Redesign')
        result = MOVE.move_in(target, out['file'])
        self.assertEqual((result['state'], result['set_aside']), ('moved_in', None))
        self.assertEqual(result['worktrees'], {'followed': 1, 'retired': 0})
        new_meta, new_cont = self.meta(target), self.meta(target, 'continuity')
        self.assertEqual(new_meta['pm_store_path'], str(target / 'project_memory' / 'memory.sqlite'))
        self.assertEqual(new_meta['pm_store_epoch'], result['new_epoch'])
        self.assertEqual(new_cont['pm_store_epoch'], result['new_epoch'])
        self.assertNotEqual(new_meta['pm_store_epoch'], old_meta['pm_store_epoch'])
        self.assertNotEqual(new_meta['pm_cursor_secret'], old_meta['pm_cursor_secret'])
        self.assertEqual(new_meta['pm_store_host'], LOCATION.computer_id())
        self.assertNotIn('pm_moved_out', new_meta)
        self.assertNotIn('pm_moved_out', new_cont)
        self.assertEqual(new_meta['pm_project_id'], old_meta['pm_project_id'])
        self.assertEqual(self.rows(target, "SELECT canonical_root FROM pm_worktrees WHERE worktree_id='WT-main'"),
                         [{'canonical_root': str(target)}])
        self.assertEqual(self.rows(target, 'SELECT COUNT(*) AS n FROM pm_contexts WHERE revoked_at_ms IS NULL'), [{'n': 0}])
        self.assertEqual({r['request_mode'] for r in self.rows(target, 'SELECT request_mode FROM pm_task_runs')}, {'restored_unbound'})
        self.assertEqual(self.rows(target, 'SELECT COUNT(*) AS n FROM pm_request_bindings'), [{'n': 0}])
        self.assertIn('pm67_moved_bindings_' + result['operation_id'], new_meta)
        self.assertEqual({r['store_epoch'] for r in self.rows(target, 'SELECT store_epoch FROM pm_task_state', 'continuity')},
                         {result['new_epoch']})
        self.assertEqual(self.rows(target, "SELECT COUNT(*) AS n FROM pm_jobs WHERE state IN ('queued','running','retry_wait','blocked')"),
                         [{'n': 0}])
        migration = json.loads((target / 'project_memory' / 'runtime' / 'migration-v8.json').read_text())
        self.assertEqual((migration['store_epoch'], migration['store_path']), (result['new_epoch'], new_meta['pm_store_path']))
        body = {k: v for k, v in migration.items() if k != 'integrity_sha256'}
        self.assertEqual(migration['integrity_sha256'], MOVE.digest(body))
        for name in ('memory.sqlite', 'runtime/continuity.sqlite'):
            with contextlib.closing(sqlite3.connect(target / 'project_memory' / name)) as conn:
                self.assertEqual(conn.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
        self.assertEqual(json.loads((target / 'project_memory' / 'runtime' / 'move-in.json').read_text())['state'], 'complete')
        self.assertEqual([p.name for p in target.iterdir()], ['project_memory'])
        self.assertEqual(json.loads(self.meta(f.root)['pm_moved_out'])['operation_id'], out['operation_id'],
                         'the old computer stays moved out')

    def test_the_moved_memory_saves_and_finds_what_it_knew(self):
        f, out = self.moved_out()
        target = self.folder('Website Redesign')
        MOVE.move_in(target, out['file'])
        core = self.core_at(f, target)
        self.assertEqual(self.discovered(core)['memory_location']['state'], 'here')
        identity = self.identity_at(f, core)
        saved = self.notice_at(core, identity)
        self.assertTrue(saved['ok'], saved)
        found = self.search_at(f, core, identity)
        self.assertTrue(found['ok'], found)
        self.assertIn('KNOWLEDGE-A', {item['id'] for item in found['data']['relevant']})
        old = self.notice_at(core, f.identity2)
        self.assertEqual(old['error']['code'], 'EPOCH_CHANGED', 'the old epoch authorizes nothing here')

    def test_moving_in_the_same_file_twice_changes_nothing_the_second_time(self):
        f, out = self.moved_out()
        target = self.folder('Website Redesign')
        first = MOVE.move_in(target, out['file'])
        before = self.meta(target)
        again = MOVE.move_in(target, out['file'])
        self.assertEqual(again['state'], 'already_moved_in')
        self.assertEqual(self.meta(target)['pm_store_epoch'], first['new_epoch'])
        self.assertEqual(before, self.meta(target))

    def test_a_copy_already_in_the_folder_is_put_aside_never_deleted(self):
        f, out = self.moved_out()
        target = self.folder('Website Redesign')
        shutil.copytree(f.memory, target / 'project_memory')
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.move_in(target, out['file'])
        self.assertEqual(caught.exception.code, 'MEMORY_EXISTS')
        self.assertEqual(sorted(p.name for p in target.iterdir()), ['project_memory'])
        copied = (target / 'project_memory' / 'memory.sqlite').read_bytes()
        result = MOVE.move_in(target, out['file'], existing='set_aside')
        self.assertTrue(result['set_aside'].startswith('project_memory-copied-'))
        self.assertEqual((target / result['set_aside'] / 'memory.sqlite').read_bytes(), copied)
        self.assertEqual(self.meta(target)['pm_store_epoch'], result['new_epoch'])

    def test_another_projects_memory_is_never_replaced(self):
        f, out = self.moved_out()
        other = self.seeded()
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.move_in(other.root, out['file'], existing='set_aside')
        self.assertEqual(caught.exception.code, 'OTHER_PROJECT')
        self.assertTrue(self.notice_at(other.core, other.identity2)['ok'])

    def test_an_interrupted_move_in_finishes_on_the_next_try(self):
        f, out = self.moved_out()
        target = self.folder('Website Redesign')
        with mock.patch.object(MOVE, 'publish', side_effect=OSError('stopped')):
            with self.assertRaises(OSError):
                MOVE.move_in(target, out['file'])
        staged = list(target.glob(MOVE.STAGING_PREFIX + '*'))
        self.assertEqual(len(staged), 1)
        self.assertFalse((target / 'project_memory').exists())
        finished = MOVE.move_in(target, out['file'])
        self.assertTrue(finished['finished_after_interruption'])
        self.assertEqual(list(target.glob(MOVE.STAGING_PREFIX + '*')), [])
        core = self.core_at(f, target)
        self.assertTrue(self.notice_at(core, self.identity_at(f, core))['ok'])

    def test_worktrees_follow_the_project_between_mac_and_windows_paths(self):
        mac, windows = '/Users/alex/Projects/Site', 'C:\\Users\\alex\\Projects\\Site'
        here = Path('/srv/new/Site')
        self.assertEqual(MOVE.translate(mac, mac, here), str(here))
        self.assertEqual(MOVE.translate(mac, mac + '/web', here), str(here / 'web'))
        self.assertEqual(MOVE.translate(windows, windows + '\\web\\app', here), str(here / 'web' / 'app'))
        self.assertEqual(MOVE.translate(windows, 'c:\\users\\ALEX\\projects\\site', here), str(here))
        self.assertIsNone(MOVE.translate(mac, '/Users/alex/Other', here))
        self.assertIsNone(MOVE.translate(windows, 'D:\\Elsewhere', here))
        self.assertEqual(MOVE.recorded_root(windows + '\\project_memory\\memory.sqlite'), windows)
        self.assertEqual(MOVE.recorded_root(mac + '/project_memory/memory.sqlite'), mac)
        self.assertEqual((MOVE.guess_system(windows), MOVE.guess_system(mac)), ('Windows', 'Mac'))

    def test_a_memory_moved_out_of_windows_is_rebound_here(self):
        f, out = self.moved_out()
        # The same file as a Windows PC would make it: the stores recorded Windows paths.
        windows = 'C:\\Users\\alex\\Projects\\Website Redesign'
        staged = self.folder('staged')
        with zipfile.ZipFile(out['file']) as archive:
            archive.extractall(staged)
        with contextlib.closing(MOVE.connect(staged / 'memory' / 'memory.sqlite', write=True)) as conn:
            conn.execute('UPDATE pm_worktrees SET canonical_root=? WHERE worktree_id=?', (windows, 'WT-main'))
            conn.execute("INSERT INTO pm_worktrees(worktree_id,project_id,canonical_root,registration_json,active) "
                         "SELECT 'WT-sub',project_id,?,registration_json,1 FROM pm_worktrees WHERE worktree_id='WT-main'",
                         (windows + '\\site',))
            conn.execute("INSERT INTO pm_worktrees(worktree_id,project_id,canonical_root,registration_json,active) "
                         "SELECT 'WT-away',project_id,'D:\\Elsewhere',registration_json,1 FROM pm_worktrees WHERE worktree_id='WT-main'")
        target = self.folder('Website Redesign')
        result = MOVE.reidentify(staged / 'memory', str(target / 'project_memory' / 'memory.sqlite'), target, windows,
                                 str(uuid.uuid4()), 1793170000000, {'kind': 'move_file', 'from_system': 'Windows'})
        self.assertEqual(result['worktrees'], {'followed': 2, 'retired': 1})
        with contextlib.closing(sqlite3.connect(staged / 'memory' / 'memory.sqlite')) as conn:
            trees = dict(conn.execute('SELECT worktree_id,canonical_root||"|"||active FROM pm_worktrees'))
        self.assertEqual(trees['WT-main'], str(target) + '|1')
        self.assertEqual(trees['WT-sub'], str(target / 'site') + '|1')
        self.assertEqual(trees['WT-away'], 'D:\\Elsewhere|0')


class CopiedMemoryTests(MoveFixture):
    def test_a_copied_folder_does_not_save_and_says_what_fixes_it(self):
        f = self.seeded()
        copy_root = self.folder('Website Redesign copy')
        shutil.copytree(f.memory, copy_root / 'project_memory')
        core = self.core_at(f, copy_root)
        self.assertEqual(self.discovered(core)['memory_location']['state'], 'copied')
        refused = self.notice_at(core, f.identity2)
        self.assertEqual(refused['error']['code'], 'SCOPE_MISMATCH')
        self.assertEqual(refused['error']['message'], LOCATION.COPIED_TEXT)
        self.assertEqual(refused['error']['details']['reason'], 'memory_copied')
        self.assertTrue(self.notice_at(f.core, f.identity2)['ok'], 'the original keeps saving')

    def test_a_memory_from_another_computer_at_the_same_path_does_not_save(self):
        f = self.seeded()
        self.assertTrue(MOVE.record_computer(f.root)['recorded'])
        self.write_meta(f.root, 'pm_store_host', 'f' * 32)      # as a cloned disk would bring it
        self.assertEqual(self.discovered(f.core)['memory_location']['state'], 'other_computer')
        before = self.sqlstate(f)
        refused = self.notice_at(f.core, f.identity2)
        self.assertEqual(refused['error']['code'], 'SCOPE_MISMATCH')
        self.assertEqual(refused['error']['message'], LOCATION.OTHER_COMPUTER_TEXT)
        self.assertEqual(refused['error']['details']['reason'], 'memory_from_another_computer')
        self.assertEqual(before, self.sqlstate(f))
        self.assertFalse(MOVE.record_computer(f.root)['recorded'], 'Setup never overwrites another computer')

    def test_use_this_copy_here_makes_the_copy_this_folders_memory(self):
        f = self.seeded()
        copy_root = self.folder('Website Redesign')
        shutil.copytree(f.memory, copy_root / 'project_memory')
        result = MOVE.move_in(copy_root, None)
        self.assertEqual(result['origin']['kind'], 'copy_here')
        self.assertTrue(result['set_aside'].startswith('project_memory-copied-'))
        core = self.core_at(f, copy_root)
        self.assertEqual(self.discovered(core)['memory_location']['state'], 'here')
        self.assertTrue(self.notice_at(core, self.identity_at(f, core))['ok'])
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.move_in(copy_root, None)
        self.assertEqual(caught.exception.code, 'NOTHING_TO_USE')

    def test_a_memory_without_a_recorded_computer_keeps_saving_and_is_recorded_once(self):
        f = self.seeded()
        self.assertNotIn('pm_store_host', self.meta(f.root))
        self.assertTrue(self.notice_at(f.core, f.identity2)['ok'])
        first = MOVE.record_computer(f.root)
        self.assertEqual(first, {'recorded': True, 'reason': 'recorded'})
        self.assertEqual(self.meta(f.root)['pm_store_host'], LOCATION.computer_id())
        self.assertEqual(self.meta(f.root, 'continuity')['pm_store_host'], LOCATION.computer_id())
        self.assertEqual(MOVE.record_computer(f.root), {'recorded': False, 'reason': 'already_recorded'})
        self.assertTrue(self.notice_at(f.core, f.identity2)['ok'])

    def test_setup_reads_where_each_memory_is(self):
        f = self.seeded()
        self.assertEqual(MOVE.inspect_project(f.root)['state'], 'here')
        copy_root = self.folder('copy')
        shutil.copytree(f.memory, copy_root / 'project_memory')
        seen = MOVE.inspect_project(copy_root)
        self.assertEqual(seen['state'], 'copied')
        self.assertEqual(seen['came_from']['folder'], str(f.root))
        self.assertTrue(seen['original_still_there'])
        empty = self.folder('empty')
        self.assertEqual(MOVE.inspect_project(empty)['state'], 'none')
        MOVE.move_out(f.root, self.folder('stick') / 'X')
        self.assertEqual(MOVE.inspect_project(f.root)['state'], 'moved_out')


class WhereItIsTests(MoveFixture):
    """The folder and the computer decide before Move out's note: a moved-out memory is only "moved
    out" where it was moved out from; a copy of it on the new computer needs Move in, not Undo."""

    def test_a_copy_of_a_moved_out_memory_in_another_folder_needs_move_in(self):
        f, _ = self.moved_out()
        copy_root = self.folder('Website Redesign')
        shutil.copytree(f.memory, copy_root / 'project_memory')       # the whole folder copied over afterwards
        core = self.core_at(f, copy_root)
        self.assertEqual(self.discovered(core)['memory_location']['state'], 'copied')
        self.assertEqual(MOVE.inspect_project(copy_root)['state'], 'copied')
        self.assertEqual(LOCATION.file_location(copy_root / 'project_memory')[0], 'copied')
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.cancel_move_out(copy_root)
        self.assertEqual(caught.exception.code, 'NOT_HERE')
        self.assertEqual(MOVE.inspect_project(f.root)['state'], 'moved_out', 'the original is still moved out')

    def test_a_cloned_disk_of_a_moved_out_memory_says_move_in_not_undo(self):
        f, _ = self.moved_out()
        self.write_meta(f.root, 'pm_store_host', 'f' * 32)              # the same folder, recorded on another computer
        MOVE.write_json_file(f.memory / 'runtime' / 'computer.json', {'format': 1, 'computer': 'f' * 32})
        self.assertEqual(self.discovered(f.core)['memory_location']['state'], 'other_computer')
        self.assertEqual(LOCATION.file_location(f.memory)[0], 'other_computer')
        before = self.sqlstate(f)
        refused = self.notice_at(f.core, f.identity2)
        self.assertEqual(refused['error']['code'], 'SCOPE_MISMATCH')
        self.assertEqual(refused['error']['message'], LOCATION.OTHER_COMPUTER_TEXT)
        self.assertEqual(before, self.sqlstate(f))
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.cancel_move_out(f.root)
        self.assertEqual(caught.exception.code, 'NOT_HERE')

    def test_the_computer_is_noted_for_hooks_and_setup(self):
        f = self.seeded()
        self.assertEqual(LOCATION.file_location(f.memory), (None, None))
        MOVE.record_computer(f.root)
        noted = json.loads((f.memory / 'runtime' / 'computer.json').read_text())
        self.assertEqual(noted['computer'], LOCATION.computer_id())
        self.assertEqual(LOCATION.file_location(f.memory), (None, None))
        out = MOVE.move_out(f.root, self.folder('stick') / 'Website Redesign')
        state, note = LOCATION.file_location(f.memory)
        self.assertEqual((state, note['computer']), ('moved_out', LOCATION.computer_id()))
        target = self.folder('Website Redesign')
        MOVE.move_in(target, out['file'])
        moved = json.loads((target / 'project_memory' / 'runtime' / 'computer.json').read_text())
        self.assertEqual(moved['computer'], LOCATION.computer_id())
        self.assertEqual(LOCATION.file_location(target / 'project_memory'), (None, None))


class MoveTextTests(unittest.TestCase):
    def test_the_texts_agents_see_are_kept_whole(self):
        accounting = load('pm675_accounting_under_test', 'memory_v65_response_accounting.py')
        self.assertEqual([text for text, _ in accounting.MOVE_TEXTS],
                         [LOCATION.MOVED_OUT_TEXT, LOCATION.COPIED_TEXT, LOCATION.OTHER_COMPUTER_TEXT])
        for text in (LOCATION.MOVED_OUT_TEXT.format(date='28 Oct 2026'), LOCATION.MOVED_OUT_TEXT.format(date='an earlier date'),
                     LOCATION.COPIED_TEXT, LOCATION.OTHER_COMPUTER_TEXT):
            self.assertLessEqual(len(text), 300)
            self.assertNotIn('\u2014', text)
            self.assertTrue(any(pattern.fullmatch(text) for pattern, _ in accounting.GUIDANCE), text)
        self.assertIn('MOVED_OUT', accounting.GUIDANCE_CODES)

    def test_the_computer_id_is_hashed_and_stable(self):
        value = LOCATION.computer_id()
        if value is None:
            self.skipTest('this computer has no readable ID')
        self.assertRegex(value, r'^[0-9a-f]{32}$')
        self.assertEqual(value, load('pm675_location_again', 'memory_v67_location.py').computer_id())


if __name__ == '__main__':
    unittest.main()
