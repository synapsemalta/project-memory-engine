# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.1: Claude Code gets the rules through CLAUDE.md, and an older release's
private Python in .mcp.json moves to the current release (LIVE-TEST-10)."""
import json
from pathlib import Path

from pmsetup.claude_connection import prepare, NAME
from pmsetup.project_links import remember_project
import activate


def release_python(root, version):
    path = root / 'data/releases' / version / 'python/bin/python3'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#!python\n')
    return path


def write_entry(project, command, **extra):
    entry = {'type': 'stdio', 'command': str(command),
             'args': [str(project / 'project_memory/mcp-server/project_memory_server.py'), '--root', str(project)],
             'env': {'MEMORY_DIRECT_IO': '1'}, **extra}
    (project / '.mcp.json').write_text(json.dumps({'mcpServers': {NAME: entry, 'other': {'command': 'keep-me'}},
                                                   'note': 17}))
    return entry


def test_older_release_runtime_moves_to_this_release_and_keeps_everything_else(tmp_path):
    root = tmp_path.resolve()
    old, new = release_python(root, '6.4.0'), release_python(root, '6.6.1')
    write_entry(root, old, timeout=321)
    plan = prepare(root, new)
    assert plan.action == 'update_runtime' and plan.runtime == str(new)
    plan.apply()
    value = json.loads((root / '.mcp.json').read_text())
    entry = value['mcpServers'][NAME]
    assert entry['command'] == str(new) and entry['timeout'] == 321
    assert entry['env'] == {'MEMORY_DIRECT_IO': '1'}
    assert value['mcpServers']['other'] == {'command': 'keep-me'} and value['note'] == 17


def test_current_runtime_and_non_release_pythons_are_preserved_byte_for_byte(tmp_path):
    root = tmp_path.resolve()
    new = release_python(root, '6.6.1')
    for command in (new, root / 'my/own/python3', root / 'data/releases/6.6.0-first-try/python/bin/python3'):
        write_entry(root, command)
        raw = (root / '.mcp.json').read_bytes()
        plan = prepare(root, new)
        assert plan.action == 'preserve', command
        plan.apply()
        assert (root / '.mcp.json').read_bytes() == raw


LEGACY = ('<!-- Project Memory Setup 6.3 -->\nRead project_memory/BOOT.md and use the project-local API 2 helper '
          'with MEMORY_DIRECT_IO=1. Keep handoff disabled and preserve both stores.\n<!-- /Project Memory Setup -->')


def test_unchanged_legacy_block_is_replaced_in_place_and_user_text_kept(tmp_path):
    project = tmp_path.resolve()
    (project / 'CLAUDE.md').write_text('# My notes\nKeep this line.\n\n' + LEGACY + '\n\nAfter the block.\n')
    assert activate.write_claude_instructions(project) == 'replaced_legacy'
    text = (project / 'CLAUDE.md').read_text()
    assert '# My notes\nKeep this line.' in text and 'After the block.' in text
    assert '<!-- Project Memory Setup 6.3 -->' not in text
    assert '<!-- Project Memory Setup 6.6 -->' in text and '\n@AGENTS.md\n' in text
    assert activate.write_claude_instructions(project) == 'kept'
    assert (project / 'CLAUDE.md').read_text() == text


def test_edited_legacy_block_is_kept_and_the_new_block_is_added(tmp_path):
    project = tmp_path.resolve()
    edited = LEGACY.replace('Keep handoff disabled', 'Keep handoff disabled (my wording)')
    (project / 'CLAUDE.md').write_text(edited + '\n')
    assert activate.write_claude_instructions(project) == 'appended'
    text = (project / 'CLAUDE.md').read_text()
    assert edited in text and '<!-- Project Memory Setup 6.6 -->' in text


def test_missing_file_gets_only_the_managed_block(tmp_path):
    project = tmp_path.resolve()
    assert activate.write_claude_instructions(project) == 'appended'
    text = (project / 'CLAUDE.md').read_text()
    assert text.strip().startswith('<!-- Project Memory Setup 6.6 -->') and '@AGENTS.md' in text


def test_uninstall_records_whichever_block_the_project_has(tmp_path):
    project = tmp_path.resolve()
    (project / 'project_memory/scripts').mkdir(parents=True)
    (project / '.mcp.json').write_text('{"mcpServers":{}}')
    for text, marker in ((LEGACY + '\n', '6.3'), (None, '6.6')):
        if text is None:
            activate.write_claude_instructions(project)
        else:
            (project / 'CLAUDE.md').write_text(text)
        state = {}
        remember_project(state, project, 'claude-code')
        block = state['projects'][str(project)]['blocks']['CLAUDE.md']['text']
        assert ('Project Memory Setup ' + marker) in block
