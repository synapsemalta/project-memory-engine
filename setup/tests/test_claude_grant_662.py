# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Standing per-project Claude Code grant in Setup's state (6.6.2). Disposable homes only."""
import os
import re
import stat

import pytest

from pmsetup import finish_steps
from pmsetup.claude_grant import apply_defaults, claude_projects, set_grant
from pmsetup.cowork_grant import set_grant as set_cowork_grant
from pmsetup.project_links import remove_project_links
from pmsetup.system import SetupError, read_json, write_json

UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')


def registry(loc, hosts=('claude-code',), name='claude project', **extra):
    project = loc.home / name; project.mkdir()
    state = read_json(loc.state_file) if loc.state_file.exists() else {'format': 2, 'projects': {}}
    state['projects'][str(project)] = {'hosts': list(hosts), 'blocks': {}, **extra}
    write_json(loc.state_file, state)
    return project


def entry(loc, project):
    return read_json(loc.state_file)['projects'][str(project)]


def test_off_until_set_then_on_with_a_fresh_identity_then_off_with_history(loc):
    project = registry(loc)
    assert claude_projects(read_json(loc.state_file)) == [{'project': str(project), 'name': 'claude project',
                                                           'allowed': False, 'granted_ms': None}]
    assert set_grant(loc, project, True, now=1000.5) == {'project': str(project), 'allowed': True, 'changed': True}
    grant = entry(loc, project)['claude_code_grant']
    assert grant['state'] == 'active' and UUID.fullmatch(grant['grant_id']) and grant['granted_ms'] == 1000500
    assert grant['granted_by'] == 'project_memory_setup'
    assert set_grant(loc, project, True)['changed'] is False
    off = set_grant(loc, project, False, now=2000)
    assert off == {'project': str(project), 'allowed': False, 'changed': True}
    saved = entry(loc, project)
    assert 'claude_code_grant' not in saved
    assert saved['claude_code_grant_history'] == [{'grant_id': grant['grant_id'], 'granted_ms': 1000500, 'revoked_ms': 2000000}]
    set_grant(loc, project, True)
    assert entry(loc, project)['claude_code_grant']['grant_id'] != grant['grant_id']


@pytest.mark.parametrize('hosts', [('codex',), ('cowork',)])
def test_only_claude_code_projects_can_be_granted(loc, hosts):
    project = registry(loc, hosts)
    with pytest.raises(SetupError) as error:
        set_grant(loc, project, True)
    assert error.value.code == 'CLAUDE_CODE_NOT_ACTIVATED'
    assert 'claude_code_grant' not in entry(loc, project)


def test_the_two_hosts_keep_separate_grants(loc):
    project = registry(loc, ('claude-code', 'cowork'))
    set_cowork_grant(loc, project, True)
    assert claude_projects(read_json(loc.state_file))[0]['allowed'] is False
    set_grant(loc, project, True)
    saved = entry(loc, project)
    assert saved['claude_code_grant']['grant_id'] != saved['cowork_grant']['grant_id']
    set_cowork_grant(loc, project, False)
    assert 'claude_code_grant' in entry(loc, project)


def test_defaults_turn_on_only_where_no_choice_was_made(loc):
    fresh = registry(loc, name='fresh')
    declined = registry(loc, name='declined')
    other = registry(loc, ('codex',), name='codex only')
    set_grant(loc, declined, True); set_grant(loc, declined, False)
    turned_on = apply_defaults(loc, [fresh, declined, other], now=5)
    assert turned_on == [str(fresh)]
    assert entry(loc, fresh)['claude_code_grant']['granted_by'] == 'setup_default'
    assert 'claude_code_grant' not in entry(loc, declined), "the person's earlier off stands"
    assert 'claude_code_grant' not in entry(loc, other)
    assert apply_defaults(loc, [fresh]) == [], 'never re-issued or turned off'


def test_state_file_stays_private_for_the_memory_server(loc):
    project = registry(loc); set_grant(loc, project, True)
    info = os.stat(loc.state_file)
    assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if os.name != 'nt':
        assert info.st_uid == os.getuid() and not info.st_mode & 0o022


def test_removing_claude_code_ends_its_grant_and_keeps_cowork(loc):
    project = registry(loc, ('claude-code', 'cowork'))
    set_grant(loc, project, True); set_cowork_grant(loc, project, True)
    state = read_json(loc.state_file)
    remove_project_links(state, ['claude-code'])
    saved = state['projects'][str(project)]
    assert 'claude_code_grant' not in saved and saved['cowork_grant']['state'] == 'active'
    assert saved['hosts'] == ['cowork']


def test_saving_column_and_whats_left_text(loc):
    text = finish_steps.claude_saving_text
    assert text({'hosts': ['claude-code'], 'claude_code_grant': {'state': 'active'}},
                claude_selected=False, default_on=False, project_selected=False) == 'On'
    assert text({}, claude_selected=True, default_on=True, project_selected=True) == 'On after setup'
    assert text({}, claude_selected=True, default_on=False, project_selected=True) == '—'
    assert text({'hosts': ['claude-code']}, claude_selected=False, default_on=True, project_selected=False) == 'Off'
    assert text({'hosts': ['claude-code'], 'claude_code_grant_history': [{}]},
                claude_selected=True, default_on=True, project_selected=True) == 'Off'
    assert text({'hosts': ['codex'], 'claude_code_grant_history': [{}]},
                claude_selected=False, default_on=True, project_selected=False) == '—'
    assert finish_steps.claude_saving_status({'projects': {}})['title'] == 'Claude Code saving'
    one = registry(loc, name='one'); two = registry(loc, name='two')
    set_grant(loc, one, True)
    some = finish_steps.claude_saving_status(read_json(loc.state_file))
    assert some['title'] == 'Claude Code saving is on for some projects' and 'two' in some['detail']
    set_grant(loc, two, True)
    on = finish_steps.claude_saving_status(read_json(loc.state_file))
    assert on['title'] == 'Claude Code saving is on' and on['state'] == 'info'
    set_grant(loc, one, False); set_grant(loc, two, False)
    off = finish_steps.claude_saving_status(read_json(loc.state_file))
    assert off['title'] == 'Claude Code saving is off' and 'cannot save records' in off['detail']
