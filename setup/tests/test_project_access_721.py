# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2.1: each project's memory stays with its project by default.

Search for other apps reads only the projects the person ticked for that app (none until then) and never a
private project; Cowork never gets a private project; both are refused in the server and again in the worker,
from Setup's private state on every call. Setup's own functions and dialogs make the choices. Fake disposable
projects only (the shared Cowork transport runs on a native Mac or Windows host).
"""
import asyncio
import json
import os
import sys
import uuid

import pytest

from pmsetup import project_access as access
from pmsetup import search_connector as sc
from pmsetup.system import SetupError, read_json, write_json

from fixture_paths import APPLICATION_ROOT
for folder in (APPLICATION_ROOT / 'cowork-server', APPLICATION_ROOT / 'search-server'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
import project_memory_search_server as server  # noqa: E402
import project_memory_search_worker as worker  # noqa: E402
from project_memory_cowork_dispatch import Dispatcher  # noqa: E402
from project_memory_cowork_roots import RootRegistry  # noqa: E402
from project_memory_search_roots import AnyHostRegistry  # noqa: E402
import test_search_server_720 as search_cases  # noqa: E402

native = search_cases.native


def project(loc, name, hosts=('codex',)):
    """A fake set-up project with nothing ticked for any app (the 7.2.1 default)."""
    root = search_cases.fake_project(loc, name, host=hosts[0])
    state = read_json(loc.state_file)
    state['projects'][str(root)]['hosts'] = list(hosts)
    state.pop('search_access', None)
    write_json(loc.state_file, state)
    os.chmod(loc.state_file, 0o600)
    return root


def search(loc, root, app, query='what did we decide'):
    request = server.search_request(app, str(uuid.uuid4()), query, 'auto', 16000)
    router = server.ReadOnlyDispatcher(loc.state_file, app=app)
    return server.plain(asyncio.run(router.call(str(root), 'search_memory', request)))


def listed(loc, app):
    return [p['name'] for p in server.projects(AnyHostRegistry(loc.state_file, app=app))['projects']]


@native
def test_an_app_searches_nothing_until_the_person_ticks_a_project(loc):
    root = project(loc, 'shop')
    shown = server.projects(AnyHostRegistry(loc.state_file, app='cursor'))
    assert shown['projects'] == [] and 'No project is allowed for this app yet' in shown['note']
    out = search(loc, root, 'cursor')
    assert out['ok'] is False and out['error']['code'] == 'NOT_ALLOWED_FOR_APP'
    assert 'has not allowed this app' in out['error']['message'] and 'Project Memory Setup' in out['error']['message']
    assert search_cases.ran(root) == [], 'no engine ran for a project the app may not search'
    access.set_allowed(loc, 'cursor', [root])
    assert listed(loc, 'cursor') == ['shop']
    assert search(loc, root, 'cursor')['ok'] is True
    assert search_cases.ran(root) == ['discover', 'search_memory']


@native
def test_each_app_has_its_own_list(loc):
    shop, tide = project(loc, 'shop'), project(loc, 'tide')
    access.set_allowed(loc, 'cursor', [shop])
    access.set_allowed(loc, 'gemini', [tide])
    assert listed(loc, 'cursor') == ['shop'] and listed(loc, 'gemini') == ['tide'] and listed(loc, 'other') == []
    assert search(loc, tide, 'cursor')['error']['code'] == 'NOT_ALLOWED_FOR_APP'
    assert search(loc, shop, 'cursor')['ok'] is True and search_cases.ran(tide) == []


@native
def test_a_private_project_is_never_searched_and_never_cowork(loc):
    root = project(loc, 'clients', hosts=('codex', 'cowork'))
    access.set_allowed(loc, 'cursor', [root])
    assert RootRegistry(loc.state_file).roots() == [str(root)]
    done = access.set_private(loc, root, True)
    assert done['changed'] and access.allowed(read_json(loc.state_file), 'cursor') == [], 'private takes it off every list'
    assert RootRegistry(loc.state_file).roots() == [] and listed(loc, 'cursor') == []
    out = search(loc, root, 'cursor')
    assert out['error']['code'] == 'ROOT_PRIVATE' and 'private' in out['error']['message']
    cowork = asyncio.run(Dispatcher(loc.state_file).call(str(root), 'discover', {'api_version': 2, 'request_id': str(uuid.uuid4())}))
    assert cowork['ok'] is False and cowork['error']['code'] == 'ROOT_PRIVATE'
    # A list edited by hand cannot reach it either: private is checked on every call.
    state = read_json(loc.state_file); state['search_access'] = {'cursor': [str(root)]}
    write_json(loc.state_file, state); os.chmod(loc.state_file, 0o600)
    assert search(loc, root, 'cursor')['error']['code'] == 'ROOT_PRIVATE'
    assert search_cases.ran(root) == []
    access.set_private(loc, root, False)
    assert RootRegistry(loc.state_file).roots() == [str(root)]


@native
def test_the_worker_checks_the_app_again(loc):
    root = project(loc, 'shop')
    access.set_allowed(loc, 'cursor', [root])
    registry = AnyHostRegistry(loc.state_file, app='cursor')
    with registry.snapshot(str(root)) as snapshot:
        envelope = {'format': 1, 'registry': str(registry.path), 'project_root': str(snapshot.root),
                    'snapshot': str(snapshot.scripts), 'version': snapshot.version, 'registry_sha256': snapshot.registry_sha256,
                    'files_sha256': snapshot.files_sha256, 'operation': 'discover',
                    'request': {'api_version': 2, 'request_id': str(uuid.uuid4())}, 'app': 'gemini'}
        assert json.loads(worker.execute(envelope))['error']['code'] == 'NOT_ALLOWED_FOR_APP'
        for bad in ('Gemini', '', 7):
            assert json.loads(worker.execute(dict(envelope, app=bad)))['error']['code'] == 'REQUEST_INVALID'
        del envelope['app']
        assert json.loads(worker.execute(envelope))['error']['code'] == 'REQUEST_INVALID'
    assert search_cases.ran(root) == []


def test_the_choices_are_checked(loc):
    root = project(loc, 'shop')
    with pytest.raises(SetupError) as caught:
        access.set_allowed(loc, 'cursor', [loc.home / 'elsewhere'])
    assert caught.value.code == 'PROJECT_NOT_SET_UP'
    with pytest.raises(SetupError) as caught:
        access.set_allowed(loc, 'not-an-app', [root])
    assert caught.value.code == 'SEARCH_APP_UNKNOWN'
    assert access.set_allowed(loc, 'cursor', [root, root])['projects'] == [str(root)]
    assert access.set_allowed(loc, 'cursor', [root])['changed'] is False
    access.set_private(loc, root, True)
    with pytest.raises(SetupError) as caught:
        access.set_allowed(loc, 'cursor', [root])
    assert caught.value.code == 'PROJECT_PRIVATE'
    assert access.set_private(loc, root, True)['changed'] is False
    access.set_private(loc, root, False)
    access.set_allowed(loc, 'cursor', [root])
    assert access.set_allowed(loc, 'cursor', [])['projects'] == [] and 'search_access' not in read_json(loc.state_file)


def test_removing_an_apps_connector_forgets_its_projects(loc, monkeypatch, tmp_path):
    monkeypatch.setenv('PATH', '/usr/bin' + os.pathsep + '/bin')
    root = project(loc, 'shop')
    (loc.home / '.cursor').mkdir()
    assert sc.apply(loc, ['cursor'])['cursor']['state'] == 'added'
    assert access.allowed(read_json(loc.state_file), 'cursor') == [], 'added with no project'
    access.set_allowed(loc, 'cursor', [root]); access.set_allowed(loc, 'other', [root])
    assert sc.status(loc, read_json(loc.state_file))['projects']['cursor'] == ['shop']
    sc.remove(loc)
    state = read_json(loc.state_file)
    assert access.allowed(state, 'cursor') == [] and access.allowed(state, 'other') == [str(root)]
    sc.apply(loc, ['cursor'])
    assert access.allowed(read_json(loc.state_file), 'cursor') == [], 'added again: no projects until ticked again'


def test_setup_says_who_can_read_each_project(loc):
    root = project(loc, 'tide', hosts=('codex', 'claude-code', 'cowork'))
    access.set_allowed(loc, 'cursor', [root])
    seen = access.who_can_read(read_json(loc.state_file), root)
    assert seen['own_chats'] == ['Codex', 'Claude Code'] and seen['cowork'] and seen['search_apps'] == ['Cursor']
    assert seen['line'].startswith('Read by: Codex and Claude Code chats in this folder; every Cowork chat')
    assert 'search in Cursor' in seen['line']
    access.set_private(loc, root, True)
    seen = access.who_can_read(read_json(loc.state_file), root)
    assert not seen['cowork'] and seen['search_apps'] == []
    assert seen['line'].endswith('Private: other apps and Cowork never get it.')


def test_the_two_dialogs_save_the_choices(loc):
    from PySide6.QtWidgets import QApplication
    from pmsetup.project_access_dialog import PrivateProjectsDialog, SearchProjectsDialog
    app = QApplication.instance() or QApplication([])
    shop, tide = project(loc, 'shop'), project(loc, 'tide')
    dialog = PrivateProjectsDialog(loc)
    assert 'not a lock' in ' '.join(w.text() for w in dialog.findChildren(type(dialog.status)))
    dialog.boxes[str(tide)].setChecked(True); dialog.save()
    assert access.is_private(read_json(loc.state_file)['projects'][str(tide)]) and dialog.status.text().startswith('Saved')
    dialog.close()
    dialog = SearchProjectsDialog(loc, ['cursor', 'other'])
    assert not dialog.boxes[str(tide)].isEnabled() and '(private)' in dialog.boxes[str(tide)].text()
    assert not dialog.boxes[str(shop)].isChecked() and not dialog.save_button.isEnabled()
    dialog.boxes[str(shop)].setChecked(True); dialog.save()
    assert access.allowed(read_json(loc.state_file), 'cursor') == [str(shop)]
    dialog.app_choice.setCurrentIndex(1); app.processEvents()      # Other apps: their own list, still empty
    assert dialog.app() == 'other' and not dialog.boxes[str(shop)].isChecked()
    dialog.close(); app.processEvents()


@native
def test_reads_through_cowork_and_other_apps_are_logged_without_what_was_asked(loc):
    import project_memory_cowork_dispatch as dispatch
    root = project(loc, 'shop', hosts=('codex', 'cowork'))
    access.set_allowed(loc, 'cursor', [root])
    assert search(loc, root, 'cursor', query='the secret logo colour')['ok'] is True
    request = {'api_version': 2, 'request_id': str(uuid.uuid4()), 'host_session_key': 'cowork:chat-1', 'agent_id': 'root',
               'query': 'the secret logo colour'}
    assert asyncio.run(Dispatcher(loc.state_file).call(str(root), 'search_memory', request))['ok'] is True
    raw = dispatch.read_log_path(loc.data, root).read_text()
    assert 'secret' not in raw and 'chat-1' not in raw, 'never what was asked, never a chat name'
    assert access.read_log_path(loc.data, root) == dispatch.read_log_path(loc.data, root)
    seen = access.read_log_summary(loc.data, root)
    assert {r['by']: (r['label'], r['calls'], r['chats']) for r in seen['readers']} == {
        'cursor': ('Cursor', 1, 1), 'cowork': ('Cowork', 1, 1)}, 'one search each; their discover is not counted'
    if os.name == 'nt':      # Windows has no POSIX mode bits: the read-log folder is the account's own (its ACL)
        from pm_cowork_windows_fs import validate_private
        validate_private(dispatch.read_log_path(loc.data, root).parent, directory=True)
    else:
        assert (dispatch.read_log_path(loc.data, root).stat().st_mode & 0o777) == 0o600


def test_the_read_log_keeps_90_days_and_200_calls(loc):
    import project_memory_cowork_dispatch as dispatch
    root = loc.home / 'shop'
    loc.data.mkdir(parents=True, exist_ok=True)                  # Setup's data folder (its registry lives there)
    day = 86400
    for i in range(205):
        dispatch.record_read(loc.data, root, 'cursor', 'search:cursor:x', 'search_memory', True, now=1793500000 + i)
    entries = json.loads(dispatch.read_log_path(loc.data, root).read_text())['reads']
    assert len(entries) == 200 and entries[-1]['at_ms'] == (1793500000 + 204) * 1000
    dispatch.record_read(loc.data, root, 'cowork', 'cowork:y', 'commit_memory', False, now=1793500000 + 91 * day)
    entries = json.loads(dispatch.read_log_path(loc.data, root).read_text())['reads']
    assert [e['by'] for e in entries] == ['cowork'], 'older than 90 days: gone'
    seen = access.read_log_summary(loc.data, root, now=1793500000 + 91 * day)
    assert seen['calls'] == 1 and seen['readers'][0]['label'] == 'Cowork'
    # 7.3.0: family reads (another project's chat, through the family search) are kept apart from other readers
    assert access.read_log_summary(loc.data, loc.home / 'never-read') == {'days': 90, 'readers': [], 'calls': 0, 'family': []}


def test_the_setup_window_offers_private_projects(loc, monkeypatch):
    import test_search_connector_720 as connector_cases
    write_json(loc.state_file, {'format': 2, 'projects': {}, 'files': {}, 'hooks': {}, 'integrations': {}})
    app, window = connector_cases._window(loc, ['codex'])
    assert window.private_button.text() == 'Private projects…'
    assert window.search_apps_choose.text() == 'Choose projects…'
    window.close(); app.processEvents()
