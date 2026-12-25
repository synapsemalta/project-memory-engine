# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: the daily backups in Setup and in the watcher: the folder, whose turn it is, the notice, the card."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from pmsetup import backups, move_steps, watcher
from pmsetup.system import read_json
from test_move_page_675 import app, project, settle, window  # noqa: F401 - app is a fixture

NOW = int(time.mktime((2026, 12, 23, 12, 0, 0, 0, 0, -1)) * 1000)
HOUR, DAY = 3600 * 1000, 86400 * 1000


class Program:
    """Stands in for the engine's program: runs until told, then prints its line."""
    def __init__(self, answer):
        self.answer, self.over, self.ended = answer, False, []

    def poll(self):
        return 0 if self.over else None

    def communicate(self, timeout=None):
        return (json.dumps(self.answer).encode() + b'\n', None)

    def kill(self):
        self.over = True; self.ended.append('kill'); self.answer = {}

    def terminate(self):
        self.over = True; self.ended.append('terminate')


@pytest.fixture
def place(tmp_path):
    data, disk = tmp_path / 'data', tmp_path / 'Disk'
    data.mkdir(); disk.mkdir()
    state = {'projects': {}}
    for name in ('Alpha', 'Beta'):
        memory = tmp_path / name / 'project_memory/runtime'
        memory.mkdir(parents=True)
        (memory.parent / 'memory.sqlite').write_bytes(b'one')
        state['projects'][str(tmp_path / name)] = {'hosts': ['codex'], 'engine_scripts': {backups.VERSION_FILE: 'this release'}}
    state['projects'][str(tmp_path / 'Old')] = {'hosts': ['codex'], 'engine_scripts': {backups.VERSION_FILE: 'another release'}}
    started = []

    def starter(command, **options):
        root, folder = command[command.index('--project') + 1], command[command.index('--folder') + 1]
        assert options['env']['MEMORY_DIRECT_IO'] == '1'
        file = Path(folder) / (Path(root).name + '.pmbackup'); file.write_bytes(b'backup')
        started.append(Program({'ok': True, 'state': 'made', 'at_ms': NOW, 'bytes': 6, 'file': str(file), 'name': Path(root).name}))
        started[-1].root = root
        return started[-1]
    daily = backups.Backups(starter=starter, scripts=tmp_path / 'scripts', version='this release')
    return data, disk, state, daily, started


def test_off_until_a_folder_is_chosen(place):
    data, disk, state, daily, started = place
    assert backups.chosen(data) is None and daily.step(data, state, NOW) is None and not started
    assert backups.view(data, state)['folder'] is None and move_steps.backup_words(backups.view(data, state)) == []
    backups.choose(data, disk, NOW)
    assert backups.chosen(data) == str(disk)
    backups.choose(data, None, NOW)
    assert backups.chosen(data) is None and daily.step(data, state, NOW) is None


def test_every_project_of_this_release_once_a_day_and_only_when_it_changed(place):
    data, disk, state, daily, started = place
    backups.choose(data, disk, NOW)
    for number in (1, 2):
        assert daily.step(data, state, NOW) == 'started' and len(started) == number
        assert daily.step(data, state, NOW) == 'running' and len(started) == number      # one at a time
        started[-1].over = True
        assert daily.step(data, state, NOW) == 'made'
    assert daily.step(data, state, NOW + HOUR) is None and len(started) == 2              # done for today, the old release left alone
    assert sorted(Path(p.root).name for p in started) == ['Alpha', 'Beta']
    # The next day only the project whose memory changed.
    changed = Path(next(root for root in state['projects'] if root.endswith('Beta')))
    (changed / 'project_memory/memory.sqlite').write_bytes(b'one more')
    assert daily.step(data, state, NOW + DAY) == 'started' and Path(started[-1].root).name == 'Beta'
    started[-1].over = True
    assert daily.step(data, state, NOW + DAY) == 'made' and daily.step(data, state, NOW + DAY) is None
    # A file somebody took away is made again although nothing changed.
    (disk / 'Alpha.pmbackup').unlink()
    assert daily.step(data, state, NOW + 2 * DAY) == 'started' and Path(started[-1].root).name == 'Alpha'
    shown = backups.view(data, state, NOW + 2 * DAY, version='this release')
    assert (shown['projects'], shown['done'], shown['bytes'], shown['problems']) == (2, 2, 12, [])


def test_a_new_day_begins_at_three_in_the_morning():
    night = int(time.mktime((2026, 12, 24, 1, 30, 0, 0, 0, -1)) * 1000)
    assert backups.day_of(night) == '2026-12-23' and backups.day_of(night + 2 * HOUR) == '2026-12-24'


def test_a_backup_that_failed_is_tried_again_after_an_hour_and_a_closed_folder_the_next_day(place):
    data, disk, state, daily, started = place
    roots = backups.here(state, 'this release')
    for code, rest in (('BACKUP_FAILED', HOUR), ('BACKUP_NO_ACCESS', DAY)):
        saved = {'projects': {}}
        backups.note(saved, roots[1], {'ok': True, 'state': 'made'}, 'x', NOW)
        backups.note(saved, roots[0], {'ok': False, 'code': code, 'message': 'm', 'remedy': 'r'}, 'x', NOW)
        assert backups.due(saved, roots, NOW + rest - 1) in (None, roots[1])
        saved['projects'][backups.name_of(roots[1])]['day'] = backups.day_of(NOW + rest)
        assert backups.due(saved, roots, NOW + rest) == roots[0]


def test_a_disk_that_is_away_is_waited_for_and_named_after_a_week(place):
    data, disk, state, daily, started = place
    backups.choose(data, disk, NOW)
    root = backups.here(state, 'this release')[0]
    disk.rmdir()
    assert daily.step(data, state, NOW) == 'folder_missing' and backups.flags(data, root, NOW + 6 * DAY) == []
    [flag] = backups.flags(data, root, NOW + 7 * DAY)
    assert (flag['rule'], flag['level'], flag['evidence']) == ('W25', 'amber', {'kind': 'folder_missing'})
    assert watcher.words('W25', flag['evidence']) == 'There is none yet.'
    assert watcher.words('W25', {'age_ms': 9 * DAY}) == 'The last one is 9 days old.'
    seen = watcher.evaluate(NOW, 'codex', {}, {}, {'extra_flags': [flag]})
    assert [(f['rule'], f['level'], f['chat']) for f in seen] == [('W25', 'amber', None)]
    disk.mkdir()
    assert daily.step(data, state, NOW + 7 * DAY) == 'started' and backups.flags(data, root, NOW + 8 * DAY) == []


def test_a_backup_that_never_ends_is_stopped_and_the_watcher_takes_it_along_when_it_stops(place):
    data, disk, state, daily, started = place
    backups.choose(data, disk, NOW)
    daily.step(data, state, NOW)
    assert daily.step(data, state, NOW + backups.LONGEST_S * 1000) == 'failed' and started[0].ended == ['kill']
    root = started[0].root
    assert backups.read(data)['projects'][backups.name_of(root)]['code'] == 'BACKUP_FAILED'
    assert daily.step(data, state, NOW + backups.LONGEST_S * 1000) == 'started'
    daily.close()
    assert started[1].ended == ['terminate'] and daily.run is None


@pytest.mark.parametrize('folder,cloud', [
    ('/Users/a/Library/Mobile Documents/com~apple~CloudDocs/Backups', True), ('/Users/a/Library/CloudStorage/GoogleDrive-a/My Drive', True),
    ('C:/Users/a/OneDrive - Company/Backups', True), ('/Volumes/Disk/Backups', False), ('/Users/a/Dropbox', True), ('/Users/a/Documents', False)])
def test_a_cloud_folder_is_recognised(folder, cloud):
    assert backups.synced(folder) is cloud


def test_back_up_now_takes_every_project_and_says_what_did_not_work(place):
    data, disk, state, daily, started = place
    backups.choose(data, disk, NOW)

    def runner(command, timeout, **options):
        root = Path(command[command.index('--project') + 1])
        value = ({'ok': False, 'code': 'BACKUP_NO_ROOM', 'message': 'The backup folder has no room left.', 'remedy': 'Make room there.'}
                 if root.name == 'Beta' else {'ok': True, 'state': 'made', 'at_ms': NOW, 'bytes': 2048 * 1024, 'file': 'x', 'name': root.name})
        return type('Done', (), {'stdout': json.dumps(value).encode()})()
    seen = []
    out = backups.back_up_now(data, state, 'scripts', emit=lambda kind, text, extra: seen.append(text), runner=runner, version='this release')
    assert out == {'made': 1, 'skipped': 0, 'bytes': 2048 * 1024, 'failed': [
        {'name': 'Beta', 'message': 'The backup folder has no room left.', 'remedy': 'Make room there.'}]}
    assert seen == ['Backing up Alpha (1 of 2)…', 'Backing up Beta (2 of 2)…']
    lines = move_steps.backup_words(backups.view(data, state, version='this release'), out)
    assert lines[0] == f'Last backup: {move_steps.moment(NOW)}, 1 project, 2.0 MB together.'
    assert lines[1] == 'Beta: The backup folder has no room left. Make room there.'
    assert not any('—' in line for line in lines)


def test_the_card_on_the_move_page(loc, app, monkeypatch, tmp_path):
    win = window(loc, app, monkeypatch, [project(loc, 'Brass')])
    win.show_move(); app.processEvents()
    assert win.backup_folder_label.text() == 'Off: no folder chosen' and not win.backup_off_button.isVisible() and not win.backup_now_button.isVisible()
    made = []
    monkeypatch.setattr(backups, 'scripts_of', lambda release: tmp_path)
    monkeypatch.setattr(backups, 'back_up_now', lambda *a, **k: made.append(a) or {'made': 1, 'skipped': 0, 'failed': [], 'bytes': 5})
    disk, cloud = tmp_path / 'Disk', tmp_path / 'Dropbox'
    disk.mkdir(); cloud.mkdir()
    monkeypatch.setattr(win, 'pick_backup_folder', lambda: None)
    win.choose_backup_folder(); assert backups.chosen(loc.data) is None and not made
    monkeypatch.setattr(win, 'pick_backup_folder', lambda: str(disk))
    win.choose_backup_folder(); settle(win, app)
    assert backups.chosen(loc.data) == str(disk) and len(made) == 1 and not win.asked        # the first one at once, nothing to ask
    assert win.backup_folder_label.text() == str(disk) and win.backup_off_button.isVisible() and win.backup_now_button.isEnabled()
    monkeypatch.setattr(win, 'pick_backup_folder', lambda: str(cloud))
    win.choose_backup_folder(); settle(win, app)
    assert 'leave this computer' in win.asked[-1][0][2] and 'This is a cloud folder' in win.backup_note.text()
    win.turn_backups_off()
    assert backups.chosen(loc.data) is None and win.backup_folder_label.text() == 'Off: no folder chosen'
    win.close()


def test_a_backup_is_named_as_one_on_the_ready_page(loc, app, monkeypatch, tmp_path):
    folder = project(loc, 'Brass')
    summary = {'ok': True, 'kind': 'backup', 'name': 'Brass', 'project_id': 'p', 'backed_up_at_ms': NOW, 'from_system': 'Mac', 'counts': {'records': 3}, 'bytes': 10}
    win = window(loc, app, monkeypatch, [folder], {'--inspect-file': summary, '--inspect-project': {'ok': True, 'state': 'here', 'project_id': 'p', 'name': 'Brass'},
                                                   '--move-in': SystemExit})
    win.show_move(); win.move_file, win.move_folder = str(tmp_path / 'a.pmbackup'), str(folder)
    win.check_move_in(); settle(win, app)
    assert win.confirm_move_button.text() == 'Bring it back' and win.confirm_move_button.isEnabled() and win.move_aside
    assert 'project_memory-before-restore-' in win.move_note_text.text() and move_steps.moment(NOW) in win.move_note_text.text()
    assert ('Backed up', f'{move_steps.moment(NOW)}, on a Mac', False) in move_steps.check_rows(summary, folder, [])
    win.close()
