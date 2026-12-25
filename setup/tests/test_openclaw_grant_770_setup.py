# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The standing per-project grant "OpenClaw may save without asking", kept in Setup's state. Disposable homes only.

It follows the Claude Code and Cowork switches exactly, with a field of its own: no app's grant covers another's chats.
"""
import re

import pytest

from pmsetup import openclaw_grant as og
from pmsetup.claude_grant import set_grant as set_claude_grant
from pmsetup.cowork_grant import set_grant as set_cowork_grant
from pmsetup.system import SetupError, read_json, write_json

UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')


def registry(loc, hosts=('openclaw',), name='Garden Planner'):
    project = loc.home / name
    project.mkdir()
    state = read_json(loc.state_file) if loc.state_file.exists() else {'format': 2, 'projects': {}}
    state['projects'][str(project)] = {'hosts': list(hosts), 'blocks': {}}
    write_json(loc.state_file, state)
    return project


def entry(loc, project):
    return read_json(loc.state_file)['projects'][str(project)]


def test_off_until_set_then_on_with_a_fresh_identity_then_off_with_history(loc):
    project = registry(loc)
    assert og.openclaw_projects(read_json(loc.state_file)) == [{'project': str(project), 'name': 'Garden Planner',
                                                                'allowed': False, 'granted_ms': None}]
    assert og.set_grant(loc, project, True, now=1000.5) == {'project': str(project), 'allowed': True, 'changed': True}
    grant = entry(loc, project)['openclaw_grant']
    assert grant['state'] == 'active' and UUID.fullmatch(grant['grant_id']) and grant['granted_ms'] == 1000500
    assert og.set_grant(loc, project, True)['changed'] is False
    assert og.set_grant(loc, project, False, now=2000)['changed'] is True
    saved = entry(loc, project)
    assert 'openclaw_grant' not in saved
    assert saved['openclaw_grant_history'] == [{'grant_id': grant['grant_id'], 'granted_ms': 1000500, 'revoked_ms': 2000000}]
    og.set_grant(loc, project, True)
    assert entry(loc, project)['openclaw_grant']['grant_id'] != grant['grant_id'], 'a new identity each time'


@pytest.mark.parametrize('hosts', [('codex',), ('claude-code',), ('cowork',)])
def test_only_openclaw_projects_can_be_granted(loc, hosts):
    project = registry(loc, hosts)
    with pytest.raises(SetupError) as error:
        og.set_grant(loc, project, True)
    assert error.value.code == 'OPENCLAW_NOT_ACTIVATED' and 'openclaw_grant' not in entry(loc, project)


def test_each_app_keeps_its_own_grant(loc):
    project = registry(loc, ('openclaw', 'claude-code', 'cowork'))
    set_claude_grant(loc, project, True)
    set_cowork_grant(loc, project, True)
    assert og.openclaw_projects(read_json(loc.state_file))[0]['allowed'] is False
    og.set_grant(loc, project, True)
    saved = entry(loc, project)
    assert len({saved[f]['grant_id'] for f in ('openclaw_grant', 'claude_code_grant', 'cowork_grant')}) == 3
    og.set_grant(loc, project, False)
    saved = entry(loc, project)
    assert 'claude_code_grant' in saved and 'cowork_grant' in saved and 'openclaw_grant' not in saved
    assert og.CHAT_PREFIX == 'openclaw:'


def test_defaults_turn_on_only_where_no_choice_was_made(loc):
    fresh = registry(loc, name='fresh')
    declined = registry(loc, name='declined')
    other = registry(loc, ('claude-code',), name='claude only')
    og.set_grant(loc, declined, True)
    og.set_grant(loc, declined, False)
    assert og.apply_defaults(loc, [fresh, declined, other], now=5) == [str(fresh)]
    assert entry(loc, fresh)['openclaw_grant']['granted_by'] == 'setup_default'
    assert 'openclaw_grant' not in entry(loc, declined), "the person's earlier off stands"
    assert 'openclaw_grant' not in entry(loc, other)
    assert og.apply_defaults(loc, [fresh]) == [], 'never re-issued or turned off'
