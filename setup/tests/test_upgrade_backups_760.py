# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: old upgrade backups, the last 3 per project kept, the rest to the Trash after a confirm.

One Mac held about 11 GB of upgrade backups, 40 per project, never removed. They go to the Trash.
"""
import json
import os
import time
from pathlib import Path

from pmsetup import upgrade_backups as backups

VERSIONS = ['7.0.0', '7.1.0', '7.2.1', '7.3.0', '7.4.0', '7.4.1', '7.5.0']


def _project(tmp_path, *, installed='7.5.0'):
    project = tmp_path / 'Project'
    memory = project / 'project_memory'
    (memory / 'scripts').mkdir(parents=True)
    (memory / 'runtime').mkdir()
    (memory / 'scripts' / 'memory_v62.py').write_text(f"VERSION = '{installed}'\n", encoding='utf-8')
    audits = memory / 'upgrade-audits'
    audits.mkdir()
    now = time.time()
    for age, version in enumerate(reversed(VERSIONS)):      # 7.5.0 newest
        folder = audits / f'{version}-upgrade-2026110{age}-000000-abcd1234'
        (folder / 'prior-files').mkdir(parents=True)
        (folder / 'durable.sqlite').write_bytes(b'x' * 1000)
        os.utime(folder, (now - age * 86400, now - age * 86400))
        (memory / 'runtime' / f'upgrade-{version}.json').write_text(json.dumps(
            {'state': 'complete', 'audit': str(folder), 'version': version}), encoding='utf-8')
    search = audits / '7.2.1-search-model-20261020-000000'
    search.mkdir()
    (search / 'note.txt').write_bytes(b'y' * 500)
    os.utime(search, (now - 40 * 86400, now - 40 * 86400))
    (audits / '.DS_Store').write_bytes(b'')
    return project


def test_the_newest_three_and_what_the_engine_still_reads_stay(tmp_path):
    project = _project(tmp_path)
    plan = backups.survey(project)
    kept = set(plan['keep'])
    # The newest three (7.5.0, 7.4.1, 7.4.0) and the journals of the installed version and the one before it.
    assert {name.split('-')[0] for name in kept} == {'7.5.0', '7.4.1', '7.4.0'}
    removed = sorted(item['name'].split('-upgrade-')[0].split('-search-')[0] for item in plan['remove'])
    assert removed == ['7.0.0', '7.1.0', '7.2.1', '7.2.1', '7.3.0'] and len(plan['remove']) == 5
    assert plan['free_bytes'] == 4 * 1000 + 500
    assert not any(item['name'].startswith('.') for item in plan['remove'])


def test_after_go_back_the_versions_it_needs_stay_even_when_older(tmp_path):
    project = _project(tmp_path, installed='7.3.0')
    must = backups.needed(project / 'project_memory')
    assert {name.split('-')[0] for name in must} == {'7.3.0', '7.2.1'}
    kept = {name.split('-')[0] for name in backups.survey(project)['keep']}
    assert {'7.3.0', '7.2.1'} <= kept


def test_unfinished_runs_and_the_legacy_bridge_keep_their_backups(tmp_path):
    project = _project(tmp_path)
    memory = project / 'project_memory'
    old = next((memory / 'upgrade-audits').glob('7.0.0-*'))
    (memory / 'runtime' / 'upgrade-7.0.0.json').write_text(json.dumps(
        {'state': 'installing', 'audit': str(old)}), encoding='utf-8')
    legacy = memory / 'upgrade-audits' / 'legacy-1234'
    legacy.mkdir()
    os.utime(legacy, (0, 0))
    (memory / 'runtime' / 'setup-legacy-schema.json').write_text(json.dumps({'audit': str(legacy)}), encoding='utf-8')
    kept = set(backups.survey(project)['keep'])
    assert old.name in kept and 'legacy-1234' in kept


def test_moving_to_the_trash_touches_only_upgrade_backup_folders(tmp_path):
    project = _project(tmp_path)
    plan = backups.survey(project)
    trashed = []
    moved, problems = backups.move_to_trash(plan['remove'], trash=lambda path: trashed.append(path) or True)
    assert len(moved) == 5 and not problems and len(trashed) == 5   # 4 old upgrades and an old search-model one
    stray = {'name': 'x', 'path': str(tmp_path / 'Project' / 'notes'), 'bytes': 1}
    moved, problems = backups.move_to_trash([stray], trash=lambda path: pytest_fail())
    assert moved == [] and problems == ['notes: not an upgrade backup folder']
    refused = backups.move_to_trash(plan['remove'][:1], trash=lambda path: False)
    assert refused[0] == [] and 'could not be moved' in refused[1][0]


def pytest_fail():
    raise AssertionError('a folder outside upgrade-audits was offered to the Trash')


def test_sizes_read_as_people_read_them():
    assert backups.gigabytes(11 * 1024 ** 3) == '11.0 GB'
    assert backups.gigabytes(250 * 1024 ** 2) == '250 MB'


def test_whats_left_offers_the_step_and_moves_only_after_a_confirm(tmp_path, loc, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    project = _project(tmp_path)
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    window.project_job.wait(5000)
    try:
        monkeypatch.setattr(backups, 'SHOW_FROM_BYTES', 1000)
        window.engine.state.setdefault('projects', {})[str(project)] = {'name': 'Greenery Entertainment', 'hosts': ['codex']}
        window.backups_survey = {str(project): backups.survey(project)}
        window.refresh_backups_step()
        assert not window.step_backups.isHidden() and 'Greenery Entertainment' in window.step_backups.detail.text()
        monkeypatch.setattr(window, 'confirm_trash_backups', lambda found: False)
        window.trash_old_backups()
        assert len(list((project / 'project_memory' / 'upgrade-audits').iterdir())) == 9, '"Not now" changes nothing'
        trashed = []
        monkeypatch.setattr(backups, 'move_to_trash',
                            lambda items, trash=None: ([dict(i) for i in items if not trashed.append(i)], []))
        monkeypatch.setattr(window, 'confirm_trash_backups', lambda found: True)
        monkeypatch.setattr(window, 'survey_old_backups', lambda: None)
        window.trash_old_backups()
        assert len(trashed) == 5 and window.backups_moved == (5, 4500)
    finally:
        window.close(); app.processEvents()
