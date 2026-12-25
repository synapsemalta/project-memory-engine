# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.4: the search for other apps reads Project Memory Setup's own project list.

Until 7.3 its launcher started the server without --registry-file, so the server found the list through $HOME,
which the app that starts the connection sets: an app started with another HOME got no projects, or a list Setup
never wrote. The launcher (macOS) and the apps' entries (Windows) now name Setup's own state file, an installed
server uses that file when none is named, and it refuses one outside Setup's data folder.
"""
import sys

from fixture_paths import APPLICATION_ROOT
from pmsetup import search_connector as sc

for folder in (APPLICATION_ROOT / 'search-server', APPLICATION_ROOT / 'cowork-server'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
import project_memory_search_server as server  # noqa: E402


class Started:
    def __init__(self):
        self.calls = []

    def build(self, registry, app):
        self.calls.append((registry, app))
        return self

    def run(self, transport):
        self.calls.append(transport)


def test_an_installed_server_names_setups_own_list_never_home(tmp_path):
    script = tmp_path / 'data/releases/7.4.0/app/search-server/project_memory_search_server.py'
    assert server.setup_registry(script) == (tmp_path / 'data/installation.json', True)


def test_outside_an_installed_release_the_usual_place_as_before(tmp_path):
    own, installed = server.setup_registry(tmp_path / 'source/search-server/project_memory_search_server.py')
    assert (own, installed) == (server.default_registry(), False)


def test_a_list_outside_setups_folder_is_refused_and_nothing_starts(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('MEMORY_DIRECT_IO', '1')
    monkeypatch.setenv('PYTHONDONTWRITEBYTECODE', '1')
    own = tmp_path / 'data/installation.json'
    monkeypatch.setattr(server, 'setup_registry', lambda here=None: (own, True))
    started = Started()
    monkeypatch.setattr(server, 'build_server', started.build)
    assert server.main(['--registry-file', str(tmp_path / 'other-home/installation.json'), '--app', 'openclaw']) == 2
    assert started.calls == []
    assert "Project Memory Setup's own" in capsys.readouterr().err
    assert server.main(['--app', 'openclaw']) == 0                                  # none named: Setup's own
    assert server.main(['--registry-file', str(own), '--app', 'openclaw']) == 0     # Setup's own, named
    assert started.calls == [(own, 'openclaw'), 'stdio', (own, 'openclaw'), 'stdio']


def test_the_mac_launcher_and_the_windows_entries_name_setups_list(loc):
    text = sc.launcher_script(loc).decode()
    assert f"--registry-file '{loc.state_file}'" in text or f'--registry-file {loc.state_file}' in text
    assert text.rstrip().endswith('"$@"')
    loc.system = 'Windows'
    command, args = sc.launch(loc, 'cursor')
    assert args[args.index('--registry-file') + 1] == str(loc.state_file)
    assert args[-2:] == ['--app', 'cursor']
