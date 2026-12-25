# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: Setup no longer says the Cowork plugin is current while Claude's own copy is older.

What's left once said "You imported this version" (the person's word, Claude is not asked) while the copy
Claude itself kept was 7.4.0. Now the copies Claude keeps are read (read-only) and an older one is named."""
import json

from pmsetup import VERSION, finish_steps
from pmsetup.system import write_json


def claude_copy(loc, version, name='project-memory-cowork', where='plugin_01ABC'):
    base = ('Library/Application Support/Claude' if loc.system == 'Darwin' else 'AppData/Roaming/Claude')
    folder = loc.home / base / 'local-agent-mode-sessions/org/account/rpm' / where / '.claude-plugin'
    folder.mkdir(parents=True)
    (folder / 'plugin.json').write_text(json.dumps({'name': name, 'version': version}))


def done_state(loc, monkeypatch):
    monkeypatch.setattr(finish_steps, 'plugin_digest', lambda loc: 'abc')
    return {'cowork_plugin_imported': 'abc'}


def test_an_older_copy_in_claude_is_named(loc, monkeypatch):
    state = done_state(loc, monkeypatch)
    assert finish_steps.plugin_status(loc, state)['state'] == 'done', 'no copy found: the person\'s word stands'
    claude_copy(loc, '7.4.0+adapter.abc')
    claude_copy(loc, '1.2.0', name='design', where='plugin_02DEF')
    status = finish_steps.plugin_status(loc, state)
    assert status['state'] == 'todo' and status['title'] == 'Claude still uses an older Cowork plugin'
    assert '7.4.0' in status['detail'] and VERSION in status['detail'] and '—' not in status['detail']


def test_a_current_copy_in_claude_is_fine(loc, monkeypatch):
    state = done_state(loc, monkeypatch)
    claude_copy(loc, VERSION + '+adapter.def')
    claude_copy(loc, '7.4.0', where='plugin_03OLD')
    assert finish_steps.plugin_status(loc, state)['state'] == 'done', 'the newest copy is this version'
