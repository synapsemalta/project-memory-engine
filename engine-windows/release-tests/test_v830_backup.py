# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: a daily backup of a project's memory, and the way back through Move in. Disposable stores only."""
import contextlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
import zipfile

import test_v800_move_chats as chat_cases
from test_v620_m1 import SCRIPTS
from test_v675_move import MOVE, MoveFixture, load

BACKUP = load('pm830_backup_under_test', 'memory_v830_backup.py')
Refused = MOVE.MoveError


class BackupTests(MoveFixture):
    with_chats = chat_cases.MoveChatsTests.with_chats
    back_home = chat_cases.MoveChatsTests.back_home
    found = chat_cases.MoveChatsTests.found

    def backed_up(self, f=None, **options):
        f = f or self.seeded()
        disk = self.folder('Disk')
        out = BACKUP.write(f.root, disk, **options)
        self.assertEqual((out['ok'], out['state']), (True, 'made'), out)
        return f, disk, out

    def leftovers(self, f, disk):
        return ([p.name for p in (f.memory / 'runtime').iterdir() if p.name.startswith('.move-out-')] +
                [p.name for p in (disk / BACKUP.FOLDER).iterdir() if p.name.startswith('.')])

    def refusal(self, call, code):
        with self.assertRaises(ValueError) as caught:
            call()
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        self.assertNotIn('\u2014', str(caught.exception) + caught.exception.remedy)
        return caught.exception

    def test_a_backup_is_one_checked_file_and_the_memory_is_only_read(self):
        f = self.with_chats()
        before = self.sqlstate(f)
        f, disk, out = self.backed_up(f, name='Website [new]: Redesign')
        self.assertEqual(before, self.sqlstate(f))
        self.assertEqual(self.leftovers(f, disk), [])
        file = Path(out['file'])
        self.assertEqual(file.name, f'Website new Redesign {out["day"]} [{self.project_id[:8]}].pmbackup')
        self.assertEqual((file.parent, out['removed']), (disk / BACKUP.FOLDER, 0))
        with zipfile.ZipFile(file) as archive:
            self.assertEqual(set(archive.namelist()), {'BACKUP-MANIFEST.json', 'README.txt', *MOVE.MEMBERS, MOVE.CHAT_MEMBER})
            self.assertNotIn('\u2014', archive.read('README.txt').decode())
        summary = MOVE.inspect_file(file)
        self.assertEqual((summary['kind'], summary['backed_up_at_ms'], summary['counts']['records'], summary['chat_copy']['exchanges']),
                         ('backup', out['at_ms'], 4, 2))
        place = self.discovered(f.core)['memory_location']
        self.assertEqual((place['state'], place['saving']), ('here', True))          # saving goes on as before

    def test_a_backup_comes_back_and_the_memory_that_was_there_goes_aside(self):
        f, disk, out = self.backed_up(self.with_chats())
        later = chat_cases.chat.add(f.memory, project_id=self.project_id, chat_key=chat_cases.CHAT, who='person',
                                    text='Something said after the backup was made', redact=chat_cases.memory_db.redact_text)
        self.assertEqual(later['state'], 'kept')
        home = self.back_home(f)
        self.refusal(lambda: MOVE.move_in(home, out['file']), 'MEMORY_EXISTS')
        first = MOVE.move_in(home, out['file'], existing='set_aside')
        self.assertEqual(first['state'], 'moved_in')
        self.assertTrue(first['set_aside'].startswith(('project_memory-before-restore-', 'project_memory-copied-') if os.name == 'nt' else 'project_memory-before-restore-'), first['set_aside'])
        self.assertTrue((home / first['set_aside'] / 'memory.sqlite').is_file())     # nothing is deleted
        self.assertEqual(MOVE.chat_copy_numbers(home / 'project_memory/runtime/chat-copy.sqlite', self.project_id)['exchanges'], 2)
        core = self.core_at(f, home)
        found = self.search_at(f, core, self.identity_at(f, core))
        self.assertTrue(found['ok'], found)
        self.assertIn('KNOWLEDGE-A', {item['id'] for item in found['data']['relevant']})
        if os.name != 'nt':                       # the core above holds the store open there
            time.sleep(1.1)                       # the name of what goes aside counts seconds
            again = MOVE.move_in(home, out['file'], existing='set_aside')            # the same day once more
            self.assertEqual(again['state'], 'moved_in')
            self.assertNotEqual(again['set_aside'], first['set_aside'])

    def test_a_memory_that_is_gone_comes_back(self):
        f, disk, out = self.backed_up()
        home = self.folder('Website Redesign')
        back = MOVE.move_in(home, out['file'])
        self.assertEqual((back['state'], back['set_aside'], back['origin']['kind']), ('moved_in', None, 'backup'))
        self.assertEqual(back['counts']['records'], 4)

    def test_a_changed_or_half_file_is_never_used(self):
        f, disk, out = self.backed_up()
        raw = bytearray(Path(out['file']).read_bytes())
        changed = disk / 'changed.pmbackup'
        for spoil in (lambda b: b[:len(b) // 2], lambda b: b[:len(b) // 2] + bytes([b[len(b) // 2] ^ 1]) + b[len(b) // 2 + 1:]):
            changed.write_bytes(spoil(bytes(raw)))
            error = self.refusal(lambda: MOVE.move_in(self.folder('Empty'), changed), 'BACKUP_DAMAGED')
            self.assertIn('another day', error.remedy)
        self.refusal(lambda: MOVE.inspect_file(disk / 'not there.pmbackup'), 'NO_FILE')

    def test_another_projects_memory_is_never_replaced(self):
        f, disk, out = self.backed_up()
        other = self.seeded()
        if self.meta(other.root)['pm_project_id'] == self.meta(f.root)['pm_project_id']:
            self.skipTest('the fixture gives both projects one identity')
        self.refusal(lambda: MOVE.move_in(other.root, out['file'], existing='set_aside'), 'OTHER_PROJECT')

    def test_a_memory_that_is_not_at_home_here_is_left_out(self):
        f, _ = self.moved_out()
        disk = self.folder('Disk')
        out = BACKUP.write(f.root, disk)
        self.assertEqual((out['ok'], out['state'], out['why']), (True, 'skipped', 'moved_out'))
        self.assertFalse((disk / BACKUP.FOLDER).exists())

    def test_a_second_backup_on_one_day_takes_the_firsts_place(self):
        f, disk, first = self.backed_up()
        second = BACKUP.write(f.root, disk / BACKUP.FOLDER)          # the folder itself chosen: no folder inside a folder
        self.assertEqual(first['file'], second['file'])
        self.assertEqual(len(list((disk / BACKUP.FOLDER).iterdir())), 1)

    def test_a_chat_that_is_saving_neither_waits_nor_breaks_it(self):
        f = self.seeded()
        with contextlib.closing(sqlite3.connect(str(f.memory / 'memory.sqlite'), isolation_level=None, timeout=1)) as conn:
            if conn.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
                self.skipTest('this store is not in the mode a live one uses')
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('CREATE TABLE half_way(x)')
            f, disk, out = self.backed_up(f)
            conn.execute('ROLLBACK')
        with zipfile.ZipFile(out['file']) as archive:
            image = self.folder('Look') / 'memory.sqlite'
            image.write_bytes(archive.read('memory/memory.sqlite'))
        with contextlib.closing(sqlite3.connect(str(image))) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='half_way'").fetchone()[0], 0)

    def test_the_folder_has_to_be_there_and_open(self):
        f = self.seeded()
        self.refusal(lambda: BACKUP.write(f.root, self.folder('Disk') / 'not there'), 'NO_FOLDER')
        self.refusal(lambda: BACKUP.write(f.root, f.memory / 'runtime'), 'BAD_FOLDER')
        if os.name != 'nt' and os.geteuid() != 0:
            shut = self.folder('Shut')
            os.chmod(shut, 0o500)
            self.addCleanup(os.chmod, shut, 0o700)
            self.refusal(lambda: BACKUP.write(f.root, shut), 'BACKUP_NO_ACCESS')

    def test_the_last_seven_days_and_four_weeks_stay(self):
        day = lambda back: time.strftime('%Y-%m-%d', time.localtime(1766491200 - back * 86400))
        every = [day(n) for n in range(60)]
        stay = BACKUP.keep(every)
        self.assertEqual(len(stay), 11)
        self.assertTrue(set(every[:7]) <= stay)
        weeks = {time.strftime('%G-%V', time.strptime(d, '%Y-%m-%d')) for d in stay - set(every[:7])}
        self.assertEqual(len(weeks), 4)
        rare = [day(n) for n in (0, 9, 40, 90)]
        self.assertEqual(BACKUP.keep(rare), set(rare))               # a project that seldom changes keeps what it has

    def test_only_this_projects_own_old_files_are_removed(self):
        f, disk, out = self.backed_up()
        folder, today = disk / BACKUP.FOLDER, out['day']
        project_id = out['project_id']
        old = [time.strftime('%Y-%m-%d', time.localtime(out['at_ms'] / 1000 - n * 86400)) for n in range(1, 50)]
        for d in old:
            shutil.copyfile(out['file'], folder / BACKUP.file_name('Website', project_id, d))
        oldest = folder / BACKUP.file_name('Website', project_id, old[-1])
        oldest.write_bytes(b'not a backup at all')                   # our name, but not our file
        foreign = folder / f'Other project {old[-2]} [00000000].pmbackup'
        shutil.copyfile(out['file'], foreign)
        (folder / 'holiday.pmbackup').write_bytes(b'x')
        removed = BACKUP.rotate(folder, project_id)
        left = sorted(folder.iterdir())
        self.assertEqual(removed, 50 - 11 - 1)
        for path in (oldest, foreign, folder / 'holiday.pmbackup', Path(out['file'])):
            self.assertIn(path, left)

    def test_the_program_says_how_it_went_in_one_line(self):
        f, disk = self.seeded(), self.folder('Disk')
        def run(*args):
            done = subprocess.run([sys.executable, '-B', str(SCRIPTS / 'memory_v830_backup.py'), *args], capture_output=True, text=True,
                                  timeout=120, env=dict(os.environ, MEMORY_DIRECT_IO='1'))
            self.assertEqual(len(done.stdout.strip().splitlines()), 1, done.stdout + done.stderr)
            return done.returncode, json.loads(done.stdout)
        code, made = run('write', '--project', str(f.root), '--folder', str(disk))
        self.assertEqual((code, made['ok'], made['state']), (0, True, 'made'), made)
        code, listed = run('list', '--project', str(f.root), '--folder', str(disk))
        self.assertEqual([item['file'] for item in listed['backups']], [made['file']])
        code, refused = run('write', '--project', str(f.root), '--folder', str(disk / 'gone'))
        self.assertEqual((code, refused['ok'], refused['code']), (1, False, 'NO_FOLDER'))


if __name__ == '__main__':
    unittest.main()
