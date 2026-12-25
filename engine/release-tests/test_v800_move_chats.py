# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: a move takes the project's own copy of its chats along, unless the person unticks it.

Real disposable stores and a real chat copy; the engine module Project Memory Setup runs (memory_v67_move). A move
file without the chats must stay exactly an earlier version's file; one with them is checked like every other part,
and the other computer never gets a chat copy of another project. The hand-over pack never reads the copy.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
import unittest
import zipfile
from unittest import mock

from test_v620_m1 import SCRIPTS
from test_v675_move import LOCATION, MOVE, MoveFixture
from test_v800_chat_copy import as_the_person

sys.path.insert(0, str(SCRIPTS))
import memory_db  # noqa: E402
import memory_v61_hook as hook_adapter  # noqa: E402
import memory_v80_chat_copy as chat  # noqa: E402

CHAT = 'codex:11111111-2222-4333-8444-555555555555'
SAID = ('Please keep the harbour ledger in guilders', 'The harbour ledger stays in guilders from now on')
OLD_PARTS = {'MOVE-MANIFEST.json', 'README.txt', 'memory/memory.sqlite', 'memory/runtime/continuity.sqlite',
             'memory/runtime/migration-v8.json', 'memory/config.yaml'}


class MoveChatsTests(MoveFixture):
    def with_chats(self, f=None):
        f = f or self.seeded()
        self.project_id = self.meta(f.root)['pm_project_id']
        for who, text in zip(('person', 'ai'), SAID):
            out = chat.add(f.memory, project_id=self.project_id, chat_key=CHAT, who=who, text=text, redact=memory_db.redact_text)
            self.assertEqual(out['state'], 'kept')
        return f

    def back_home(self, f):
        """The folder a memory is moved back into: the project's own folder. On Windows the test's own engine
        keeps the store in that folder open, and Windows refuses to rename a folder that holds an open file, so
        there it is a copy of the folder (as the older Move tests use for a memory that is put aside)."""
        if os.name != 'nt':
            return Path(f.root)
        home = self.folder('Website Redesign')
        shutil.copytree(f.memory, home / 'project_memory')
        return home

    def found(self, root, word='guilders'):
        return chat.search(Path(root) / 'project_memory', [word], 5, project_id=self.project_id)

    def parts(self, file):
        with zipfile.ZipFile(file) as archive:
            return set(archive.namelist()), json.loads(archive.read('MOVE-MANIFEST.json')), archive.read('README.txt').decode()

    def resealed(self, source, target, *, manifest=None, members=None, drop=()):
        """The file rewritten with its seal and its list of parts made right again: what is tested is the check
        after the seal (a careless or hostile file can carry a right seal: it is not a signature)."""
        with zipfile.ZipFile(source) as old:
            data = {name: old.read(name) for name in old.namelist() if name not in drop}
        data.update(members or {})
        body = {k: v for k, v in json.loads(data['MOVE-MANIFEST.json']).items() if k != 'seal_sha256'}
        body['members'] = {name: {'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}
                           for name, raw in data.items() if name.startswith('memory/')}
        (manifest or (lambda b: None))(body)
        data['MOVE-MANIFEST.json'] = json.dumps(dict(body, seal_sha256=MOVE.digest(body))).encode()
        with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as new:
            for name, raw in data.items():
                new.writestr(name, raw)
        return target

    def test_a_move_takes_the_chats_along_and_they_are_found_on_the_other_computer(self):
        f = self.with_chats()
        self.assertEqual(MOVE.inspect_project(f.root)['chat_copy']['exchanges'], 2)
        out = MOVE.move_out(f.root, self.folder('usb-stick') / 'Website Redesign', name='Website Redesign')
        self.assertEqual((out['chat_copy']['chats'], out['chat_copy']['exchanges']), (1, 2))
        names, manifest, readme = self.parts(out['file'])
        self.assertEqual(names, OLD_PARTS | {MOVE.CHAT_MEMBER})
        self.assertEqual(manifest['format_version'], 2)
        self.assertEqual(set(manifest['chat_copy']), {'chats', 'exchanges', 'from_ms', 'to_ms'})
        self.assertNotIn('guilders', json.dumps(manifest))                     # numbers, never what was said
        self.assertIn('copy of its chats', readme)
        summary = MOVE.inspect_file(out['file'])
        self.assertEqual(summary['chat_copy']['exchanges'], 2)
        target = self.folder('Website Redesign')
        result = MOVE.move_in(target, out['file'])
        self.assertEqual((result['chat_copy']['exchanges'], result['chat_copy']['source']), (2, 'move_file'))
        self.assertEqual(sorted(item['who'] for item in self.found(target)), ['ai', 'person'])
        kept = target / 'project_memory' / 'runtime' / chat.NAME
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(kept.stat().st_mode), 0o600)
        self.assertIn(chat.NAME, (kept.parent / '.gitignore').read_text().splitlines())
        self.assertEqual(len(self.found(f.root)), 2)                           # still readable where it came from
        # the copy that arrived takes new exchanges like one made here
        more = chat.add(target / 'project_memory', project_id=self.project_id, chat_key=CHAT, who='person',
                        text='And the tide tables go in guilders too', redact=memory_db.redact_text)
        self.assertEqual(more['state'], 'kept')
        self.assertEqual(len(self.found(target)), 3)

    def test_unticked_the_file_is_exactly_an_earlier_versions_file(self):
        f = self.with_chats()
        stick = self.folder('usb-stick')
        out = MOVE.move_out(f.root, stick / 'Website Redesign', name='Website Redesign', chats=False)
        self.assertIsNone(out['chat_copy'])
        names, manifest, readme = self.parts(out['file'])
        self.assertEqual(names, OLD_PARTS)
        self.assertEqual(manifest['format_version'], 1)
        self.assertNotIn('chat_copy', manifest)
        self.assertNotIn('chats', readme)
        self.assertIsNone(MOVE.inspect_file(out['file'])['chat_copy'])
        target = self.folder('Website Redesign')
        result = MOVE.move_in(target, out['file'])
        self.assertIsNone(result['chat_copy'])
        self.assertFalse((target / 'project_memory' / 'runtime' / chat.NAME).exists())
        self.assertEqual(len(self.found(f.root)), 2)                           # nothing was taken away here
        # Make the file again keeps the choice; said otherwise, the chats go in
        again = MOVE.move_out(f.root, stick / 'again', again=True)
        self.assertEqual(self.parts(again['file'])[0], OLD_PARTS)
        after_all = MOVE.move_out(f.root, stick / 'after-all', again=True, chats=True)
        self.assertEqual(after_all['chat_copy']['exchanges'], 2)
        self.assertEqual(self.parts(MOVE.move_out(f.root, stick / 'once-more', again=True)['file'])[0],
                         OLD_PARTS | {MOVE.CHAT_MEMBER})

    def test_the_choice_is_kept_even_when_the_first_file_could_not_be_written(self):
        # Unticked, then the file fails after the memory was marked moved out: Make the file again must not put the
        # chats in after all.
        f = self.with_chats()
        stick = self.folder('usb-stick')
        with mock.patch.object(MOVE, 'write_package', side_effect=MOVE.MoveError('DISK_FULL', 'No room.')):
            with self.assertRaises(MOVE.MoveError):
                MOVE.move_out(f.root, stick / 'Website Redesign', name='Website Redesign', chats=False)
        self.assertEqual(MOVE.inspect_project(f.root)['state'], 'moved_out')
        again = MOVE.move_out(f.root, stick / 'again', again=True)
        self.assertEqual((self.parts(again['file'])[0], again['chat_copy']), (OLD_PARTS, None))

    def test_a_project_that_keeps_no_chats_moves_exactly_as_before(self):
        f, out = self.moved_out()
        names, manifest, _ = self.parts(out['file'])
        self.assertEqual((names, manifest['format_version'], out['chat_copy']), (OLD_PARTS, 1, None))
        self.assertNotIn('chat_copy', MOVE.inspect_project(f.root))
        result = MOVE.move_in(self.folder('Website Redesign'), out['file'])
        self.assertIsNone(result['chat_copy'])

    def test_the_chats_part_is_checked_like_every_other_part(self):
        f = self.with_chats()
        out = MOVE.move_out(f.root, self.folder('usb-stick') / 'Website Redesign', name='Website Redesign')
        folder = Path(out['file']).parent
        with zipfile.ZipFile(out['file']) as archive:
            image = archive.read(MOVE.CHAT_MEMBER)
        other = self.folder('another-project') / 'project_memory'
        (other / 'runtime').mkdir(parents=True)
        chat.add(other, project_id='another-project', chat_key=CHAT, who='person', text='Somebody else said this',
                 redact=memory_db.redact_text)
        with contextlib.closing(sqlite3.connect(chat.path(other))) as conn:
            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        swapped = Path(chat.path(other)).read_bytes()
        refused_on_reading = {
            'changed after the seal': lambda: self.rewritten(out['file'], folder / 'changed.pmmove', image[:-1] + bytes([image[-1] ^ 1])),
            'chats in a version 1 file': lambda: self.resealed(out['file'], folder / 'v1.pmmove', manifest=lambda b: b.update(format_version=1)),
            'version 2 without chats': lambda: self.resealed(out['file'], folder / 'v2.pmmove', drop={MOVE.CHAT_MEMBER}),
            'chats not described': lambda: self.resealed(out['file'], folder / 'bare.pmmove', manifest=lambda b: b.pop('chat_copy')),
            'a newer format': lambda: self.resealed(out['file'], folder / 'v3.pmmove', manifest=lambda b: b.update(format_version=3)),
        }
        for label, make in refused_on_reading.items():
            with self.subTest(label):
                with self.assertRaises(MOVE.MoveError) as caught:
                    MOVE.inspect_file(make())
                self.assertEqual(caught.exception.code, 'MOVE_FILE_VERSION' if label == 'a newer format' else 'MOVE_FILE_DAMAGED')
        refused_on_moving_in = {
            "another project's chats": swapped,
            'not a chat copy': b'not a database at all',
        }
        for label, raw in refused_on_moving_in.items():
            with self.subTest(label):
                bad = self.resealed(out['file'], folder / (label.replace(' ', '-').replace("'", '') + '.pmmove'),
                                    members={MOVE.CHAT_MEMBER: raw})
                target = self.folder('Website Redesign')
                with self.assertRaises(MOVE.MoveError) as caught:
                    MOVE.move_in(target, bad)
                self.assertEqual(caught.exception.code, 'MOVE_FILE_DAMAGED')
                self.assertEqual(list(target.iterdir()), [])                   # nothing of it reached the folder

    def rewritten(self, source, target, image):
        with zipfile.ZipFile(source) as old, zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as new:
            for info in old.infolist():
                new.writestr(info.filename, image if info.filename == MOVE.CHAT_MEMBER else old.read(info.filename))
        return target

    def test_use_this_copy_here_takes_the_chat_copy_in_the_folder_along(self):
        f = self.with_chats()
        copy_root = self.folder('Website Redesign')
        shutil.copytree(f.memory, copy_root / 'project_memory')
        result = MOVE.move_in(copy_root, None)
        self.assertEqual((result['chat_copy']['exchanges'], result['chat_copy']['source']), (2, 'this_folder'))
        self.assertEqual(len(self.found(copy_root)), 2)
        self.assertTrue((copy_root / result['set_aside'] / 'runtime' / chat.NAME).is_file())     # put aside, never deleted

    def test_moving_back_in_without_chats_keeps_the_chats_this_computer_already_had(self):
        f = self.with_chats()
        out = MOVE.move_out(f.root, self.folder('usb-stick') / 'Website Redesign', name='Website Redesign', chats=False)
        home = self.back_home(f)
        result = MOVE.move_in(home, out['file'], existing='set_aside')
        self.assertEqual(result['state'], 'moved_in')
        self.assertEqual((result['chat_copy']['exchanges'], result['chat_copy']['source']), (2, 'this_folder'))
        self.assertEqual(len(self.found(home)), 2)

    def test_a_chat_copy_of_another_project_in_the_folder_is_left_where_it_is(self):
        f = self.seeded()
        self.project_id = self.meta(f.root)['pm_project_id']
        chat.add(f.memory, project_id='another-project', chat_key=CHAT, who='person', text='Somebody else said this',
                 redact=memory_db.redact_text)
        self.assertNotIn('chat_copy', MOVE.inspect_project(f.root))
        stick = self.folder('usb-stick')
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.move_out(f.root, stick / 'Website Redesign', name='Website Redesign')
        self.assertEqual(caught.exception.code, 'CHATS_UNREADABLE')
        self.assertEqual(MOVE.inspect_project(f.root)['state'], 'here')        # refused before anything was marked
        self.assertEqual(list(stick.iterdir()), [])
        out = MOVE.move_out(f.root, stick / 'Website Redesign', name='Website Redesign', chats=False)
        self.assertEqual(self.parts(out['file'])[0], OLD_PARTS)
        home = self.back_home(f)
        result = MOVE.move_in(home, out['file'], existing='set_aside')
        self.assertIsNone(result['chat_copy'])
        self.assertFalse((home / 'project_memory' / 'runtime' / chat.NAME).exists())

    def test_a_damaged_chat_copy_stops_the_move_before_anything_changes(self):
        f = self.with_chats()
        with contextlib.closing(sqlite3.connect(chat.path(f.memory))) as conn:
            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        Path(chat.path(f.memory)).write_bytes(b'not a database at all')
        with self.assertRaises(MOVE.MoveError) as caught:
            MOVE.move_out(f.root, self.folder('usb-stick') / 'Website Redesign', name='Website Redesign')
        self.assertEqual(caught.exception.code, 'CHATS_UNREADABLE')
        self.assertIn('Untick', caught.exception.remedy)
        self.assertEqual(MOVE.inspect_project(f.root)['state'], 'here')
        self.assertNotIn('pm_moved_out', self.meta(f.root))

    def test_the_hook_keeps_nothing_where_the_memory_does_not_save(self):
        f = self.with_chats()
        f.core = self.core_at(f, f.root)
        as_the_person(self, f, chat_copy_enabled=True, chat_copy_asked=True)
        db = str(f.memory / 'memory.sqlite')

        def keep(root, text):
            store = str(Path(root) / 'project_memory' / 'memory.sqlite')
            event = {'hook_event_name': 'UserPromptSubmit', 'session_id': '11111111-2222-4333-8444-555555555555', 'prompt': text}
            hook_adapter._keep_chat((True, None), f.core.L, f.module, store, event, 'codex', self.meta(root))

        keep(f.root, 'The quay wall needs a guilders estimate')
        self.assertEqual(len(self.found(f.root)), 3)                           # here it saves, so it keeps
        copy_root = self.folder('Website Redesign')
        shutil.copytree(f.memory, copy_root / 'project_memory')
        keep(copy_root, 'A copied folder said guilders')
        self.assertEqual(len(self.found(copy_root)), 3)                        # a copy of a memory: nothing added
        MOVE.move_out(f.root, self.folder('usb-stick') / 'Website Redesign', name='Website Redesign')
        self.assertEqual(LOCATION.location(self.meta(f.root), db)['state'], 'moved_out')
        keep(f.root, 'After the move somebody said guilders')
        self.assertEqual(len(self.found(f.root)), 3)                           # moved out: read-only, and so is its chat copy


class HandOverPackTests(unittest.TestCase):
    def test_the_hand_over_pack_never_reads_the_chat_copy(self):
        # The pack is built from saved memories only. Its builders must not name the chat copy at all.
        names = [path.name for path in SCRIPTS.glob('*.py') if 'handover' in path.name or 'hand_over' in path.name]
        self.assertTrue(names)
        for name in names:
            text = (SCRIPTS / name).read_text(encoding='utf-8')
            self.assertNotIn('chat-copy', text, name)
            self.assertNotIn('chat_copy', text, name)


if __name__ == '__main__':
    unittest.main()
