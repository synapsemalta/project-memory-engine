# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: Codex's trust entry for a moved project goes to the new place, only after a confirm.

After a move Codex's settings kept a [projects."<old folder>"] entry for each old place and none
for the new ones. Setup changes only the entries of projects it moved in, keeps a backup, and checks the edit."""
import json
import os
import stat
import sys
import tomllib

import pytest

from pmsetup import app_links
from pmsetup.system import SetupError


def moved_project(tmp_path, name='Personal Papers'):
    old = tmp_path.resolve() / 'Downloads' / name                       # gone after the move
    new = tmp_path.resolve() / 'Moved' / name
    (new / 'project_memory' / 'runtime').mkdir(parents=True)
    (new / 'project_memory' / 'runtime' / 'move-in.json').write_text(json.dumps(
        {'state': 'complete', 'origin': {'from_root': str(old), 'from_system': 'Darwin'}}))
    return old, new


def write_settings(loc, text):
    path = app_links.codex_settings(loc)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    os.chmod(path, 0o600)
    return path


def q(path):
    return json.dumps(str(path))


def settings_text(old, other, new=None):
    own = f'\n[projects.{q(new)}]\ntrust_level = "untrusted"\n' if new else ''
    return (f'model = "gpt-5"\n# Codex\'s own note\n\n[projects.{q(old)}]\ntrust_level = "trusted"\n\n'
            f'# about the next one\n[projects.{q(other)}]\ntrust_level = "untrusted"\n{own}\n'
            '[mcp_servers.thing]\ncommand = "x"\n')


def state(*roots):
    return {'projects': {str(r): {'hosts': ['codex'], 'name': r.name} for r in roots}}


def test_only_moved_in_projects_whose_old_folder_is_gone_are_listed(tmp_path, loc):
    old, new = moved_project(tmp_path)
    other = tmp_path / 'Never moved'
    other.mkdir()
    write_settings(loc, settings_text(old, other))
    found = app_links.old_places(loc, state(new, other))
    assert found == [{'project': str(new), 'name': 'Personal Papers', 'old': str(old), 'carry': True}]
    write_settings(loc, settings_text(old, other, new=new))
    assert app_links.old_places(loc, state(new))[0]['carry'] is False, 'the new place has its own entry'
    (old / 'project_memory').mkdir(parents=True)
    assert app_links.old_places(loc, state(new)) == [], 'the old folder still holds a memory'
    app_links.codex_settings(loc).unlink()
    assert app_links.old_places(loc, state(new)) == []


def test_the_entry_moves_to_the_new_place_and_nothing_else_changes(tmp_path, loc):
    old, new = moved_project(tmp_path)
    other = tmp_path / 'Other'
    path = write_settings(loc, settings_text(old, other))
    before = path.read_text(encoding='utf-8')
    backup = app_links.update_old_places(loc, app_links.old_places(loc, state(new)))
    after = path.read_text(encoding='utf-8')
    assert backup.read_text(encoding='utf-8') == before
    assert after == before.replace(f'[projects.{q(old)}]', f'[projects.{q(new)}]')
    doc = tomllib.loads(after)
    assert doc['projects'][str(new)] == {'trust_level': 'trusted'} and str(old) not in doc['projects']
    if sys.platform != 'win32':
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert app_links.old_places(loc, state(new)) == []


def test_the_old_entry_is_removed_when_the_new_place_has_one_and_the_next_comment_stays(tmp_path, loc):
    old, new = moved_project(tmp_path)
    other = tmp_path / 'Other'
    path = write_settings(loc, settings_text(old, other, new=new))
    app_links.update_old_places(loc, app_links.old_places(loc, state(new)))
    after = path.read_text(encoding='utf-8')
    assert str(old) not in tomllib.loads(after)['projects'] and q(old) not in after
    assert '# about the next one\n[projects.' in after
    assert tomllib.loads(after)['projects'][str(new)] == {'trust_level': 'untrusted'}, 'the new place keeps its own'


@pytest.mark.parametrize('layout', ['dotted', 'sub_table'])
def test_entries_written_another_way_are_refused_and_nothing_is_written(tmp_path, loc, layout):
    old, new = moved_project(tmp_path)
    if layout == 'dotted':
        text = f'projects.{q(old)}.trust_level = "trusted"\n'
    else:
        text = f'[projects.{q(old)}]\ntrust_level = "trusted"\n\n[projects.{q(old)}.extra]\nnote = "kept"\n'
    path = write_settings(loc, text)
    with pytest.raises(SetupError) as raised:
        app_links.update_old_places(loc, [{'project': str(new), 'name': 'x', 'old': str(old), 'carry': True}])
    assert raised.value.code == 'CODEX_SETTINGS_FORMAT'
    assert path.read_text(encoding='utf-8') == text
    assert not (loc.data / 'backups' / 'codex-old-places').exists()


def test_whats_left_offers_it_and_changes_only_after_a_confirm(tmp_path, loc, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    old, new = moved_project(tmp_path)
    path = write_settings(loc, settings_text(old, tmp_path / 'Other'))
    before = path.read_text(encoding='utf-8')
    loc.data.mkdir(parents=True, exist_ok=True)
    loc.state_file.write_text(json.dumps({'format': 2, **state(new)}))
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    try:
        window.project_job.wait(5000)
        window.refresh_places_step()
        assert not window.step_places.isHidden() and 'Personal Papers' in window.step_places.detail.text()
        monkeypatch.setattr(window, 'confirm_update_places', lambda found: False)
        window.update_old_places()
        assert path.read_text(encoding='utf-8') == before, '"Not now" changes nothing'
        monkeypatch.setattr(window, 'confirm_update_places', lambda found: True)
        window.update_old_places()
        assert str(new) in tomllib.loads(path.read_text(encoding='utf-8'))['projects'] and window.places_done
        assert 'now name the new places' in window.step_places.detail.text()
        assert window.places_button.isHidden()
    finally:
        window.close(); app.processEvents()
