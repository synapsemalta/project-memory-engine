# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0: families found from the folders, and which project may read which.

A disposable layout: Codex holds Projects (its child), Projects holds a project of its
own (Codex's grandchild), a 6.0.2 memory Setup does not know and a backup copy of it; MUSIC_APP sits in
Codex, never set up; Greenery stands apart. Only folders and small files: no memory store is opened.
"""
import json
import os
from pathlib import Path

import pytest

from pmsetup import families as fam

NOW = 1793650000000


def memory(folder, *, version_file=True, copied_from=None):
    path = Path(folder) / 'project_memory'
    path.mkdir(parents=True, exist_ok=True)
    (path / 'memory.sqlite').write_bytes(b'')
    if copied_from:
        (path / 'copied-from.txt').write_text(copied_from)
    return path


@pytest.fixture
def layout(tmp_path):
    root = tmp_path.resolve()
    codex = root / 'Codex'
    projects = codex / 'Packages' / 'Projects'
    inner = projects / 'Tools' / 'Inner'
    greenery = root / 'Greenery'
    for folder in (codex, projects, inner, greenery):
        memory(folder)
    memory(codex / 'MUSIC_APP')
    memory(projects / 'ProjectMemory')
    memory(projects / 'Backups' / 'ProjectMemory')
    memory(projects / '.project-memory-backups' / '2026-10-01')
    memory(codex / 'rehearsal-7.1' / 'Codex')
    memory(codex / 'Moved here')                      # a memory whose own record names another folder
    (codex / 'node_modules' / 'pkg').mkdir(parents=True)
    memory(codex / 'node_modules' / 'pkg' / 'x')      # never walked
    state = {'projects': {str(codex): {'hosts': ['codex'], 'name': 'Codex'},
                          str(projects): {'hosts': ['codex', 'claude-code'], 'name': 'Project Memory'},
                          str(inner): {'hosts': ['claude-code'], 'name': 'Inner'},
                          str(greenery): {'hosts': ['codex'], 'name': 'Greenery Entertainment'}}}
    return {'root': root, 'codex': str(codex), 'projects': str(projects), 'inner': str(inner), 'greenery': str(greenery),
            'state': state}


def names(rows):
    return [(row['name'], row['relation']) for row in rows]


def test_a_project_inside_another_is_its_child_with_no_question(layout):
    nodes = fam.tree(layout['state'])
    assert nodes[layout['projects']]['parent'] == layout['codex']
    assert nodes[layout['inner']]['parent'] == layout['projects']      # the nearest project that holds it
    assert nodes[layout['codex']]['children'] == [layout['projects']]
    assert nodes[layout['greenery']]['parent'] is None


def test_family_reads_both_ways_nearest_first(layout):
    state = layout['state']
    assert names(fam.family(state, layout['projects'])) == [('Codex', 'parent'), ('Inner', 'child')]
    assert names(fam.family(state, layout['codex'])) == [('Project Memory', 'child'), ('Inner', 'grandchild')]
    assert names(fam.family(state, layout['inner'])) == [('Project Memory', 'parent'), ('Codex', 'grandparent')]
    assert fam.family(state, layout['greenery']) == []
    assert [f['name'] for f in fam.families(state)] == ['Codex']


def test_a_child_switched_to_separate_and_a_private_project_never_share(layout):
    state = layout['state']
    assert fam.set_separate(state, layout['projects'], True)
    assert not fam.set_separate(state, layout['projects'], True)   # no change the second time
    assert names(fam.family(state, layout['codex'])) == []
    assert names(fam.family(state, layout['projects'])) == [('Inner', 'child')]
    assert fam.decision(state, layout['codex'], layout['projects']) == 'ask'
    assert fam.set_separate(state, layout['projects'], False)
    state['projects'][layout['inner']]['private'] = True
    assert names(fam.family(state, layout['projects'])) == [('Codex', 'parent')]
    assert fam.family(state, layout['inner']) == []                # a private project neither shares nor reads family
    assert fam.decision(state, layout['codex'], layout['inner']) == 'private'
    with pytest.raises(ValueError):
        fam.allow(state, layout['codex'], layout['inner'], 'always')


def test_outside_the_family_ask_first_then_once_or_always(layout, tmp_path):
    state, data = layout['state'], tmp_path / 'data'
    reader, target = layout['projects'], layout['greenery']
    assert fam.decision(state, reader, target, now_ms=NOW) == 'ask'
    assert fam.record_ask(data, reader, target, chat='chat-1', now_ms=NOW)
    assert not fam.record_ask(data, reader, target, chat='chat-1', now_ms=NOW + 60000)   # the same ask
    asks = fam.open_asks(state, data, now_ms=NOW)
    assert [(a['from_name'], a['to_name']) for a in asks] == [('Project Memory', 'Greenery Entertainment')]
    assert 'chat-1' not in json.dumps(fam.read_asks(data))            # only a digest is kept
    fam.allow(state, reader, target, 'once', now_ms=NOW)
    assert fam.decision(state, reader, target, now_ms=NOW + 1000) == 'once'
    assert fam.open_asks(state, data, now_ms=NOW + 1000) == []
    assert fam.decision(state, reader, target, now_ms=NOW + fam.ONCE_MS + 1) == 'ask'   # a day later it has lapsed
    assert fam.use_once(state, reader, target)
    assert fam.decision(state, reader, target, now_ms=NOW + 1000) == 'ask'
    fam.allow(state, reader, target, 'always', now_ms=NOW)
    assert fam.decision(state, reader, target, now_ms=NOW) == 'always'
    assert fam.decision(state, target, reader, now_ms=NOW) == 'ask'                     # one way only
    assert [r['mode'] for r in fam.allowances(state, now_ms=NOW)] == ['always']
    assert [r['how'] for r in fam.readable(state, reader, now_ms=NOW)] == ['family', 'family', 'always']
    assert fam.revoke(state, reader, target)
    assert fam.decision(state, reader, target, now_ms=NOW) == 'ask'
    assert 'families' not in state                                                    # nothing left behind


def test_copies_and_memories_setup_does_not_know(layout):
    moved = os.path.normcase(str(Path(layout['codex']) / 'Moved here' / 'project_memory'))
    found = fam.scan(layout['state'], locate=lambda m: 'copied' if os.path.normcase(str(m)) == moved else None)
    rows = {(Path(r['path']).relative_to(layout['root']).as_posix(), r['kind']) for r in found}
    assert rows == {('Codex/MUSIC_APP', 'not_set_up'), ('Codex/Moved here', 'copy'),
                    ('Codex/rehearsal-7.1/Codex', 'copy'),
                    ('Codex/Packages/Projects/ProjectMemory', 'not_set_up'),
                    ('Codex/Packages/Projects/Backups/ProjectMemory', 'copy'),
                    ('Codex/Packages/Projects/.project-memory-backups/2026-10-01', 'copy')}
    inside = {Path(r['path']).name: r['inside'] for r in found}
    assert inside['ProjectMemory'] == layout['projects'] and inside['MUSIC_APP'] == layout['codex']
    assert all(type(r['last_used_ms']) is int for r in found)


def test_the_walk_is_bounded(layout):
    assert len(fam.scan(layout['state'], budget=3)) < 6


def test_overview_and_the_line_a_chat_gets(layout, tmp_path):
    state = layout['state']
    view = fam.overview(state, tmp_path / 'data', scanned=fam.scan(state))
    projects = view['projects'][layout['projects']]
    assert projects['parent_name'] == 'Codex' and projects['sharing'] == 'family'
    assert [Path(c['path']).name for c in projects['copies']] == ['2026-10-01', 'ProjectMemory']
    assert [Path(c['path']).name for c in projects['not_set_up']] == ['ProjectMemory']
    assert view['projects'][layout['greenery']]['sharing'] == 'none'
    assert fam.place_line(state, layout['projects']) == ('Memory: Project Memory, inside Codex. Also reads its family, '
                                                         'read-only: Codex (parent), Inner (child).')
    assert fam.place_line(state, layout['greenery']) == 'Memory: Greenery Entertainment.'
    fam.set_separate(state, layout['inner'], True)
    assert fam.place_line(state, layout['inner']).endswith('(separate: it does not share with its family).')


def test_a_new_chat_is_told_its_memory_and_family(layout):
    import importlib.util
    from fixture_paths import APPLICATION_ROOT
    spec = importlib.util.spec_from_file_location('pm_hook_730', APPLICATION_ROOT / 'hook.py')
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    state = layout['state']
    engine = json.dumps({'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': 'ENGINE NOTICE'}}).encode()
    told = json.loads(hook.with_place_line(engine, state, layout['projects']))['hookSpecificOutput']['additionalContext']
    assert told.startswith('Project Memory for this chat. Memory: Project Memory, inside Codex. Also reads its family')
    assert 'memory_family_search' in told and told.endswith('\nENGINE NOTICE')
    alone = json.loads(hook.with_place_line(b'', state, layout['greenery']))['hookSpecificOutput']
    assert alone == {'hookEventName': 'SessionStart', 'additionalContext': 'Project Memory for this chat. Memory: Greenery Entertainment.'}
    assert hook.with_place_line(b'not json', state, layout['projects']) == b'not json'      # never in the way
    other = json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': 'x'}}).encode()
    assert hook.with_place_line(other, state, layout['projects']) == other


def test_setups_list_puts_each_child_under_its_parent():
    from types import SimpleNamespace as Row
    from pmsetup.gui import family_order
    rows = [Row(path='/u/Greenery', name='Greenery'), Row(path='/u/Codex', name='Codex'),
            Row(path='/u/Codex/Packages/Projects', name='Project Memory'), Row(path='/u/Aardvark', name='Aardvark'),
            Row(path='/u/Codex/Packages/Projects/Tools/Inner', name='Inner'), Row(path='/u/Codex/Zed', name='Zed')]
    assert [r.name for r in family_order(rows)] == ['Greenery', 'Codex', 'Project Memory', 'Inner', 'Zed', 'Aardvark']
