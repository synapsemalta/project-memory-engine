# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: rules that accept only the versions they know must know the version this Setup installs.

The Cowork connector serves a project only when its engine version matches a pattern. The pattern stopped at 7.x,
so Cowork would have refused every project updated to 8.0.0, and no test said so. The connector travels inside the
Cowork plugin, so a plugin from before this release's first number keeps refusing such a project until the plugin
is imported again: What's left says that in the plugin step.
"""
from pathlib import Path
import sys

from pmsetup import ENGINE_VERSION, VERSION, finish_steps
from test_plugin_copy_760 import claude_copy

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'cowork-server'))
import project_memory_cowork_roots as roots  # noqa: E402


def test_the_cowork_connector_serves_the_version_this_setup_installs():
    assert roots.SUPPORTED_PATCH.fullmatch(ENGINE_VERSION), ENGINE_VERSION
    for earlier in ('6.5.9', '6.7.5', '7.0.0', '7.8.0'):
        assert roots.SUPPORTED_PATCH.fullmatch(earlier), earlier


def test_a_version_the_connector_does_not_know_is_still_refused():
    first = int(ENGINE_VERSION.split('.')[0])
    for unknown in (f'{first + 1}.0.0', '6.4.9', ENGINE_VERSION + '-x', 'v' + ENGINE_VERSION):
        assert not roots.SUPPORTED_PATCH.fullmatch(unknown), unknown


def test_an_older_plugin_in_claude_is_said_to_refuse_updated_projects(loc, monkeypatch):
    monkeypatch.setattr(finish_steps, 'plugin_digest', lambda loc: 'abc')
    earlier = f'{int(VERSION.split(".")[0]) - 1}.8.0'
    # no copy Setup can read: nothing is claimed
    status = finish_steps.plugin_status(loc, {'cowork_plugin_imported': 'old'})
    assert status['state'] == 'todo' and finish_steps.OLDER_PLUGIN_REFUSES not in status['detail']
    assert finish_steps.older_plugin_refuses(loc) is False
    # Claude's own copy is from before this release's first number
    claude_copy(loc, earlier + '+adapter.abc')
    assert finish_steps.older_plugin_refuses(loc) is True
    for state in ({'cowork_plugin_imported': 'old'}, {'cowork_plugin_imported': 'abc'}):
        status = finish_steps.plugin_status(loc, state)
        assert status['state'] == 'todo', state
        assert status['detail'].endswith(finish_steps.OLDER_PLUGIN_REFUSES), status['detail']
        assert '—' not in status['detail']


def test_a_plugin_of_this_release_is_not_said_to_refuse(loc, monkeypatch):
    monkeypatch.setattr(finish_steps, 'plugin_digest', lambda loc: 'abc')
    claude_copy(loc, VERSION + '+adapter.def')
    assert finish_steps.older_plugin_refuses(loc) is False
    assert finish_steps.plugin_status(loc, {'cowork_plugin_imported': 'abc'})['state'] == 'done'
    status = finish_steps.plugin_status(loc, {'cowork_plugin_imported': 'old'})
    assert status['state'] == 'todo' and finish_steps.OLDER_PLUGIN_REFUSES not in status['detail']
