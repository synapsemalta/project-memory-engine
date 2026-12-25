# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the control panel's search by meaning in every project, one project at a time.

Fake engines that answer like the real one (test_search_server_720's projects); a real search is checked by the
panel's browser test. Read-only; the person's own searches leave no read log entry; never a private project."""
import json
import sys

from test_search_server_720 import MARK, fake_project, native  # noqa: F401
from pmsetup.system import read_json, write_json

from fixture_paths import APPLICATION_ROOT
for folder in (APPLICATION_ROOT / 'cowork-server', APPLICATION_ROOT / 'search-server'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
import project_memory_panel_search as panel_search  # noqa: E402


@native
def test_every_set_up_project_answers_and_nothing_is_logged(loc):
    root = fake_project(loc, 'Tide Notes')
    state = read_json(loc.state_file)
    state.pop('search_access', None)               # the panel's search needs no app allowance: it is the person's
    write_json(loc.state_file, state)
    out = panel_search.search_project(loc.state_file, root, 'how do we merge changes')
    assert out['ok'], json.dumps(out)[:800]
    assert out['data']['operation'] == 'search_memory' and out['data']['asked']['host_session_key'].startswith('search:panel:')
    assert (root / 'project_memory' / MARK).read_text().split() == ['discover', 'search_memory']
    assert not list(loc.data.glob('**/read-log*')), "the person's own search is not an AI read"


@native
def test_a_private_project_is_never_searched(loc):
    root = fake_project(loc, 'Secret')
    state = read_json(loc.state_file)
    state['projects'][str(root)]['private'] = True
    write_json(loc.state_file, state)
    out = panel_search.search_project(loc.state_file, root, 'anything')
    assert not out['ok'] and out['error']['code'] == 'ROOT_PRIVATE'
    assert not (root / 'project_memory' / MARK).exists()


def test_the_name_is_kept_for_the_panel(monkeypatch):
    import project_memory_search_server as search
    seen = []
    monkeypatch.setattr(search, 'build_server', lambda registry, app: seen.append(app) or type('S', (), {'run': lambda self, how: None})())
    monkeypatch.setattr(sys, 'argv', ['server', '--app', 'panel'])
    search.main()
    assert seen == ['other'], 'no app connection can call itself the panel'
