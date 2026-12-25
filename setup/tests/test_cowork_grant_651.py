# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Standing per-project Cowork grant in Setup's registry (6.5.1)."""
import json
import re
import pytest

from pmsetup.cowork_grant import cowork_projects, set_grant
from pmsetup.project_links import remove_project_links
from pmsetup.system import SetupError, read_json, write_json

UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')


def registry(loc, hosts=('cowork',)):
    project = loc.home / 'cowork project'; project.mkdir()
    write_json(loc.state_file, {'format': 2, 'projects': {str(project): {'hosts': list(hosts), 'blocks': {},
        'engine_scripts': {'memory_v62.py': 'a' * 64}}}})
    return project


def test_grant_is_off_by_default_then_on_with_a_fresh_identity_then_off_with_history(loc):
    project = registry(loc)
    assert cowork_projects(read_json(loc.state_file)) == [{'project': str(project), 'name': 'cowork project',
                                                           'allowed': False, 'granted_ms': None}]
    first = set_grant(loc, project, True, now=1000.5)
    assert first == {'project': str(project), 'allowed': True, 'changed': True}
    grant = read_json(loc.state_file)['projects'][str(project)]['cowork_grant']
    assert grant['state'] == 'active' and UUID.fullmatch(grant['grant_id']) and grant['granted_ms'] == 1000500
    assert set_grant(loc, project, True)['changed'] is False
    assert read_json(loc.state_file)['projects'][str(project)]['cowork_grant'] == grant
    off = set_grant(loc, project, False, now=2000)
    assert off['changed'] and off['allowed'] is False
    entry = read_json(loc.state_file)['projects'][str(project)]
    assert 'cowork_grant' not in entry
    assert entry['cowork_grant_history'] == [{'grant_id': grant['grant_id'], 'granted_ms': 1000500, 'revoked_ms': 2000000}]
    again = set_grant(loc, project, True)
    assert read_json(loc.state_file)['projects'][str(project)]['cowork_grant']['grant_id'] != grant['grant_id']
    assert again['changed']


@pytest.mark.parametrize('hosts', [('codex',), ('claude-code',)])
def test_only_cowork_activated_projects_can_be_granted(loc, hosts):
    project = registry(loc, hosts)
    before = loc.state_file.read_bytes()
    with pytest.raises(SetupError, match='Cowork'):
        set_grant(loc, project, True)
    assert loc.state_file.read_bytes() == before
    assert cowork_projects(read_json(loc.state_file)) == []


def test_unknown_project_is_refused(loc):
    registry(loc)
    other = loc.home / 'other'; other.mkdir()
    with pytest.raises(SetupError):
        set_grant(loc, other, True)


def test_removing_cowork_from_a_project_ends_its_grant(loc):
    project = registry(loc, ('cowork', 'codex'))
    set_grant(loc, project, True)
    state = read_json(loc.state_file)
    remove_project_links(state, ['cowork'])
    assert 'cowork_grant' not in state['projects'][str(project)]
    assert state['projects'][str(project)]['hosts'] == ['codex']


def test_registry_file_stays_private(loc):
    import os, stat, sys
    project = registry(loc)
    set_grant(loc, project, True)
    if sys.platform != 'win32':
        mode = stat.S_IMODE(os.stat(loc.state_file).st_mode)
        assert mode & 0o077 == 0
