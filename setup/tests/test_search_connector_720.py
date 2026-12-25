# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2: Setup adds Project Memory search (read-only) to the other AI apps it finds, and takes it out again.

OpenClaw through its own command (a stand-in `openclaw` here that keeps its servers in a JSON file); Cursor,
GitHub Copilot CLI, Gemini CLI and Factory Droid through their plain JSON settings files: only Setup's one
entry is added or removed, the rest of each file is kept, a file that is not strict JSON or an entry Setup
did not write is left alone. Disposable home folders only.
"""
import json
import os
from pathlib import Path
import stat
import sys

import pytest

from pmsetup import search_connector as sc
from pmsetup.system import read_json, write_json

FAKE_OPENCLAW = r'''#!/usr/bin/env python3
import json, os, sys
store = os.environ['FAKE_OPENCLAW_STORE']
servers = json.load(open(store)) if os.path.exists(store) else {}
with open(store + '.calls', 'a') as log: log.write(' '.join(sys.argv[1:3]) + '\n')
if sys.argv[1:2] != ['mcp']: sys.exit(2)
verb, name = sys.argv[2], sys.argv[3]
if verb == 'show':
    if name not in servers: print('No MCP server named ' + name, file=sys.stderr); sys.exit(1)
    print(json.dumps(servers[name])); sys.exit(0)
if verb == 'set': servers[name] = json.loads(sys.argv[4])
elif verb == 'unset': servers.pop(name, None)
json.dump(servers, open(store, 'w')); sys.exit(0)
'''


@pytest.fixture
def home(loc, monkeypatch, tmp_path):
    bin_dir = tmp_path / 'bin'; bin_dir.mkdir()
    monkeypatch.setenv('PATH', str(bin_dir) + os.pathsep + '/usr/bin' + os.pathsep + '/bin')
    monkeypatch.setenv('FAKE_OPENCLAW_STORE', str(tmp_path / 'openclaw-servers.json'))
    loc.data.mkdir(parents=True, exist_ok=True)
    return loc, bin_dir, tmp_path / 'openclaw-servers.json'


def install_openclaw(bin_dir):
    program = FAKE_OPENCLAW.split('\n', 1)[1]
    if os.name == 'nt':
        # Windows finds and starts a command by its extension, so a script without one is neither (a hosted test run). npm
        # installs OpenClaw as openclaw.cmd, which Setup looks for: the stand-in is a .cmd that runs the same program.
        script = bin_dir / 'openclaw-stand-in.py'
        script.write_text(program, encoding='utf-8')
        path = bin_dir / 'openclaw.cmd'
        path.write_text('@"' + sys.executable + '" "' + str(script) + '" %*\r\n', encoding='utf-8')
        return path
    path = bin_dir / 'openclaw'
    path.write_text('#!' + sys.executable + '\n' + program)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_apps_are_found_by_their_settings_folder_and_openclaw_by_its_command(home):
    loc, bin_dir, _ = home
    assert sc.found_apps(loc) == []
    (loc.home / '.cursor').mkdir(); (loc.home / '.gemini').mkdir()
    assert sc.found_apps(loc) == ['cursor', 'gemini']
    install_openclaw(bin_dir)
    assert sc.found_apps(loc) == ['openclaw', 'cursor', 'gemini']


def test_each_json_app_gets_one_entry_and_keeps_everything_else(home):
    loc, _, _ = home
    for app in ('cursor', 'copilot', 'gemini', 'factory'):
        (loc.home / sc.JSON_APPS[app][1]).mkdir()
    gemini = loc.home / '.gemini/settings.json'
    gemini.write_text(json.dumps({'theme': 'dark', 'mcpServers': {'other': {'command': 'x'}}}))
    results = sc.apply(loc)
    assert results == {a: {'state': 'added'} for a in ('cursor', 'copilot', 'gemini', 'factory')}
    doc = json.loads(gemini.read_text())
    assert doc['theme'] == 'dark' and doc['mcpServers']['other'] == {'command': 'x'}
    ours = doc['mcpServers'][sc.NAME]
    assert ours['args'][-2:] == ['--app', 'gemini']
    copilot = json.loads((loc.home / '.copilot/mcp-config.json').read_text())['mcpServers'][sc.NAME]
    assert copilot['type'] == 'local' and copilot['tools'] == ['*']
    factory = json.loads((loc.home / '.factory/mcp.json').read_text())['mcpServers'][sc.NAME]
    assert factory['type'] == 'stdio'
    # macOS: the apps start Setup's launcher, which names this release (rewritten by every update)
    if loc.system == 'Darwin':
        launcher = sc.launcher_path(loc)
        assert ours['command'] == str(launcher) and os.access(launcher, os.X_OK)
        assert str(sc.server_script(loc)) in launcher.read_text() and str(loc.interpreter) in launcher.read_text()
    assert sc.apply(loc) == {a: {'state': 'kept'} for a in ('cursor', 'copilot', 'gemini', 'factory')}
    st = sc.status(loc, read_json(loc.state_file))
    assert st['added'] == ['cursor', 'copilot', 'gemini', 'factory'] and st['available'] == []


def test_remove_takes_out_only_setups_entry_and_what_setup_created(home):
    loc, _, _ = home
    (loc.home / '.cursor').mkdir(); (loc.home / '.gemini').mkdir()
    gemini = loc.home / '.gemini/settings.json'
    gemini.write_text(json.dumps({'theme': 'dark'}))
    sc.apply(loc)
    assert sc.remove(loc) == []
    assert not (loc.home / '.cursor/mcp.json').exists()               # Setup created it: gone again
    assert json.loads(gemini.read_text()) == {'theme': 'dark'}         # back as it was
    assert sc.has_record(read_json(loc.state_file)) is False
    assert not sc.launcher_path(loc).exists()


def test_a_file_that_is_not_strict_json_or_a_foreign_entry_is_left_alone(home):
    loc, _, _ = home
    (loc.home / '.cursor').mkdir(); (loc.home / '.gemini').mkdir()
    cursor = loc.home / '.cursor/mcp.json'
    cursor.write_text('{"mcpServers": {}, // a comment\n}')
    gemini = loc.home / '.gemini/settings.json'
    gemini.write_text(json.dumps({'mcpServers': {sc.NAME: {'command': 'someone-else'}}}))
    before = (cursor.read_bytes(), gemini.read_bytes())
    results = sc.apply(loc)
    assert results['cursor']['state'] == 'failed' and 'not valid' in results['cursor']['message']
    assert results['gemini']['state'] == 'failed' and 'different' in results['gemini']['message']
    assert (cursor.read_bytes(), gemini.read_bytes()) == before
    assert sc.remove(loc) == [] and (cursor.read_bytes(), gemini.read_bytes()) == before


def test_an_entry_changed_by_the_person_is_kept_on_remove(home):
    loc, _, _ = home
    (loc.home / '.cursor').mkdir()
    sc.apply(loc)
    path = loc.home / '.cursor/mcp.json'
    doc = json.loads(path.read_text()); doc['mcpServers'][sc.NAME]['args'].append('--mine'); path.write_text(json.dumps(doc))
    warnings = sc.remove(loc)
    assert warnings and 'changed since Setup added it' in warnings[0]
    assert '--mine' in path.read_text()


def test_openclaw_goes_through_its_own_command(home):
    loc, bin_dir, store = home
    install_openclaw(bin_dir)
    assert sc.apply(loc) == {'openclaw': {'state': 'added'}}
    servers = json.loads(store.read_text())
    assert servers[sc.NAME]['args'][-2:] == ['--app', 'openclaw']
    assert 'mcp set' in Path(str(store) + '.calls').read_text()
    assert sc.remove(loc) == []
    assert sc.NAME not in json.loads(store.read_text())


def test_openclaw_keeps_a_server_of_that_name_it_did_not_get_from_setup(home):
    loc, bin_dir, store = home
    install_openclaw(bin_dir)
    store.write_text(json.dumps({sc.NAME: {'command': 'someone-else'}}))
    results = sc.apply(loc)
    assert results['openclaw']['state'] == 'failed' and 'different' in results['openclaw']['message']
    assert json.loads(store.read_text())[sc.NAME] == {'command': 'someone-else'}


def test_an_update_rewrites_only_the_apps_setup_added_it_to(home, monkeypatch):
    loc, _, _ = home
    (loc.home / '.cursor').mkdir(); (loc.home / '.gemini').mkdir()
    sc.apply(loc, ['cursor'])
    monkeypatch.setattr(sc, 'entry', lambda loc, app: {'command': 'new-release-python', 'args': ['--app', app]})
    assert sc.refresh(loc) == {'cursor': {'state': 'added'}}
    assert json.loads((loc.home / '.cursor/mcp.json').read_text())['mcpServers'][sc.NAME]['command'] == 'new-release-python'
    assert not (loc.home / '.gemini/settings.json').exists()


def test_the_rows_and_the_note_say_read_only_and_where_text_goes(home):
    loc, _, _ = home
    note = sc.offer_note(['openclaw', 'cursor'])
    assert 'OpenClaw and Cursor' in note and 'never save' in note and 'its AI' in note
    assert 'only the projects you choose' in note and 'none until you do' in note      # 7.2.1
    st = {'found': ['cursor'], 'added': [], 'missing': [], 'available': ['cursor']}
    assert sc.finish_status(st)['buttons'] == ['add', 'copy']
    st = {'found': ['cursor'], 'added': ['cursor'], 'missing': [], 'available': [], 'projects': {'cursor': []}}
    row = sc.finish_status(st)
    assert row['state'] == 'info' and 'Cursor searches no project yet' in row['detail'] and 'never save' in row['detail']
    assert row['buttons'] == ['choose', 'copy', 'remove']
    st['projects'] = {'cursor': ['tide', 'shop']}
    row = sc.finish_status(st)
    assert row['state'] == 'done' and 'Cursor searches tide, shop' in row['detail']
    text = json.loads(sc.snippet(loc))
    assert list(text['mcpServers']) == [sc.NAME] and text['mcpServers'][sc.NAME]['args'][-2:] == ['--app', 'other']


# ---- the Setup window (offscreen) ----------------------------------------------------------------------------

def _window(loc, hosts):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host(k, k, True) for k in hosts], auto_hook_check=False)
    window.project_job.wait(3000); app.processEvents()
    return app, window


def test_the_first_page_offers_it_only_when_an_app_is_found_and_never_on_uninstall(home):
    loc, _, _ = home
    write_json(loc.state_file, {'format': 2, 'projects': {}, 'files': {}, 'hooks': {}, 'integrations': {}})
    app, window = _window(loc, ['codex'])
    window.update_project_count(); app.processEvents()
    assert window.search_apps.isHidden(), 'no other AI app here: nothing to offer'
    (loc.home / '.cursor').mkdir()
    window.search_apps_found = None; window.update_project_count(); app.processEvents()
    # 7.2.1: offered unticked, and it says each app gets only the projects chosen for it
    assert not window.search_apps.isHidden() and not window.search_apps.isChecked()
    assert window.search_apps.text() == 'Let other AI apps search the projects you choose (read-only)'
    assert 'Cursor' in window.search_apps_note.text() and 'never save' in window.search_apps_note.text()
    window.mode = 'uninstall'; window.update_project_count(); app.processEvents()
    assert window.search_apps.isHidden()
    window.mode = 'install'
    sc.apply(loc)                              # added already: nothing more to offer
    window.engine.reload_state(); window.search_apps_found = None; window.update_project_count(); app.processEvents()
    assert window.search_apps.isHidden()
    window.close(); app.processEvents()


def test_whats_left_adds_copies_and_removes(home, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox
    from pmsetup.projects import inspect_project
    loc, _, _ = home
    write_json(loc.state_file, {'format': 2, 'projects': {}, 'files': {}, 'hooks': {}, 'integrations': {}})
    (loc.home / '.cursor').mkdir()
    app, window = _window(loc, ['codex'])
    project = loc.home / 'ready'; project.mkdir(exist_ok=True)
    window.selected_projects = [inspect_project(project)]; window.selected = ['codex']
    state = read_json(loc.state_file)
    state['project_results'] = [{'name': 'ready', 'project': str(project), 'state': 'installed', 'changed': True}]
    window.installed(state); window.show(); app.processEvents()
    assert window.step_search_apps.isVisible() and window.step_search_apps.state == 'info'
    assert window.search_apps_add.isVisible() and window.search_apps_copy.isVisible() and not window.search_apps_remove.isVisible()
    window.add_search_apps(); app.processEvents()
    # 7.2.1: added, but no project chosen yet: the row says so and offers Choose projects
    assert window.step_search_apps.state == 'info' and window.search_apps_remove.isVisible() and window.search_apps_choose.isVisible()
    assert sc.NAME in json.loads((loc.home / '.cursor/mcp.json').read_text())['mcpServers']
    window.copy_search_settings(); app.processEvents()
    assert sc.NAME in json.loads(QApplication.clipboard().text())['mcpServers']
    asked = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: asked.append(a[2]) or QMessageBox.StandardButton.Yes)
    window.remove_search_apps(); app.processEvents()
    assert asked and 'Nothing in the memory changes' in asked[0]
    assert not (loc.home / '.cursor/mcp.json').exists() and window.step_search_apps.state == 'info'
    from pmsetup.gui import OPEN_STATES
    assert window.step_search_apps.state not in OPEN_STATES, 'an optional row never leaves What’s left open'
    window.close(); app.processEvents()


def test_uninstalling_the_last_project_takes_it_out_of_the_apps(home):
    loc, _, _ = home
    (loc.home / '.cursor').mkdir()
    write_json(loc.state_file, {'format': 2, 'projects': {}, 'files': {}, 'hooks': {}, 'integrations': {}})
    sc.apply(loc)
    from pmsetup.engine import Engine
    engine = Engine(loc, lambda *a: None, lambda: False)
    engine.reload_state()
    assert sc.has_record(engine.state)
    engine.uninstall(['codex'])
    assert not (loc.home / '.cursor/mcp.json').exists()
    assert any('search' in line for line in read_json(loc.state_file).get('uninstall_preserved', []))


# ---- 7.2 review fixes (findings 2 to 5) ----------------------------------------------------------------------
def test_an_update_never_puts_back_an_app_or_an_entry_the_person_removed(home):
    loc, _, _ = home
    (loc.home / '.cursor').mkdir(); (loc.home / '.gemini').mkdir(); (loc.home / '.factory').mkdir()
    gemini = loc.home / '.gemini/settings.json'
    gemini.write_text(json.dumps({'theme': 'dark'}))
    sc.apply(loc)
    import shutil
    shutil.rmtree(loc.home / '.cursor')                                   # Cursor uninstalled
    doc = json.loads(gemini.read_text()); del doc['mcpServers'][sc.NAME]; gemini.write_text(json.dumps(doc))   # taken out by hand
    factory = loc.home / '.factory/mcp.json'
    doc = json.loads(factory.read_text()); doc['mcpServers'][sc.NAME]['args'].append('--mine'); factory.write_text(json.dumps(doc))
    assert sc.refresh(loc) == {}
    assert not (loc.home / '.cursor').exists()                             # never an app's folder made by Setup
    assert sc.NAME not in json.loads(gemini.read_text()).get('mcpServers', {})
    assert '--mine' in factory.read_text()                                 # changed by the person: left as it is
    state = read_json(loc.state_file)
    assert sc.has_record(state) is False and not sc.launcher_path(loc).exists()
    assert sc.status(loc, state)['available'] == ['gemini', 'factory']     # offered again, never forced
    assert sc.remove(loc) == [] and '--mine' in factory.read_text()


def test_an_app_without_its_folder_is_never_given_one(home):
    loc, _, _ = home
    results = sc.apply(loc, ['cursor'])
    assert results['cursor']['state'] == 'failed' and 'not on this computer' in results['cursor']['message']
    assert not (loc.home / '.cursor').exists()


def test_a_failed_add_leaves_no_record_and_no_backup_behind(home, monkeypatch):
    loc, _, _ = home
    (loc.home / '.cursor').mkdir()
    cursor = loc.home / '.cursor/mcp.json'
    cursor.write_text(json.dumps({'mcpServers': {}}))
    real = sc._read
    calls = {'n': 0}

    def changed_meanwhile(path):
        calls['n'] += 1
        doc, raw = real(path)
        return (dict(doc, changed=True), raw) if calls['n'] == 2 else (doc, raw)
    monkeypatch.setattr(sc, '_read', changed_meanwhile)
    results = sc.apply(loc)
    assert results['cursor']['state'] == 'failed' and 'changed while Setup' in results['cursor']['message']
    monkeypatch.setattr(sc, '_read', real)
    state = read_json(loc.state_file)
    assert sc.has_record(state) is False and sc.status(loc, state)['available'] == ['cursor']
    assert not list((loc.data / 'backups').glob('search-connector-cursor-*'))
    assert json.loads(cursor.read_text()) == {'mcpServers': {}}
    assert sc.apply(loc) == {'cursor': {'state': 'added'}}                 # and it can be added after all


def test_the_file_keeps_its_form_and_goes_back_exactly(home):
    loc, _, _ = home
    (loc.home / '.cursor').mkdir(); (loc.home / '.gemini').mkdir()
    cursor = loc.home / '.cursor/mcp.json'
    original = b'\xef\xbb\xbf' + json.dumps({'mcpServers': {'mine': {'command': 'x', 'args': ['é']}}}, indent=4, ensure_ascii=True).encode() + b'\n'
    cursor.write_bytes(original)
    if os.name != 'nt':
        cursor.chmod(0o644)
    gemini = loc.home / '.gemini/settings.json'
    gemini.write_bytes(b'{"theme":"dark"}')
    assert sc.apply(loc) == {'cursor': {'state': 'added'}, 'gemini': {'state': 'added'}}
    added = cursor.read_bytes()
    assert added.startswith(b'\xef\xbb\xbf') and b'\n    "mcpServers": {\n        "mine"' in added and added.endswith(b'\n')
    assert b'\n' not in gemini.read_bytes().strip() and b'"theme":"dark"' in gemini.read_bytes()      # one line stays one line
    if os.name != 'nt':
        assert stat.S_IMODE(cursor.stat().st_mode) == 0o644
    assert sc.remove(loc) == []
    assert cursor.read_bytes() == original and gemini.read_bytes() == b'{"theme":"dark"}'
    if os.name != 'nt':
        assert stat.S_IMODE(cursor.stat().st_mode) == 0o644


def test_null_servers_and_an_unexpected_error_never_fail_the_run(home, monkeypatch):
    loc, _, _ = home
    (loc.home / '.cursor').mkdir(); (loc.home / '.gemini').mkdir()
    (loc.home / '.cursor/mcp.json').write_text('{"mcpServers": null}')
    real = sc._install_json

    def boom(loc, state, app):
        if app == 'gemini':
            raise RuntimeError('unexpected')
        return real(loc, state, app)
    monkeypatch.setattr(sc, '_install_json', boom)
    results = sc.apply(loc)
    assert results['cursor'] == {'state': 'added'} and results['gemini']['state'] == 'failed'
    assert json.loads((loc.home / '.cursor/mcp.json').read_text())['mcpServers'][sc.NAME]['args'][-2:] == ['--app', 'cursor']


def test_openclaw_ownership_is_checked_on_update_and_on_remove(home):
    loc, bin_dir, store = home
    install_openclaw(bin_dir)
    assert sc.apply(loc) == {'openclaw': {'state': 'added'}}
    store.write_text(json.dumps({sc.NAME: {'command': 'my-own-server'}}))  # the person's own server, same name
    assert sc.remove(loc, ['openclaw']) and json.loads(store.read_text())[sc.NAME] == {'command': 'my-own-server'}
    store.write_text(json.dumps({}))
    assert sc.apply(loc) == {'openclaw': {'state': 'added'}}
    store.write_text(json.dumps({sc.NAME: {'command': 'my-own-server'}}))
    results = sc.apply(loc, ['openclaw'])                                    # an update: left alone, no longer tracked
    assert results['openclaw']['state'] == 'failed' and json.loads(store.read_text())[sc.NAME] == {'command': 'my-own-server'}
    assert sc.has_record(read_json(loc.state_file)) is False
    assert sc.refresh(loc) == {} and json.loads(store.read_text())[sc.NAME] == {'command': 'my-own-server'}
