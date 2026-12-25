# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: a folder moved in Finder with the memories inside it moves in together, from the Move tab.

A person moved a project with another project inside it, and a Codex chat wrote its own script around
Move out and Move in; Setup showed nothing. Now the Move tab finds every memory inside the chosen folder, and one
confirm moves them all in, one after the other, with the progress on the button. Setup never moves a folder itself
and nothing is deleted (each copy is renamed aside by the engine, as for one project)."""
from pathlib import Path

from pmsetup import move_steps
from pmsetup.system import SetupError

from test_move_page_675 import app, settle, window  # noqa: F401 - app is a fixture


def memory(folder):
    (folder / 'project_memory').mkdir(parents=True)
    return folder


def test_memories_inside_a_folder_nearest_first_without_copies_or_backups(tmp_path):
    top = memory(tmp_path / 'Personal Papers')
    memory(top / 'AI WORKSHOP')
    memory(top / 'Clients' / 'Arcadia' / 'Website')
    memory(top / 'Backups' / 'Personal Papers')                       # a backup copy, not a project
    (top / 'project_memory-copied-2026-11-04-123526').mkdir()        # a copy set aside by a move
    memory(top / 'node_modules' / 'pkg')
    memory(top / '.git' / 'x')
    assert move_steps.memories_inside(top) == [str(top / 'AI WORKSHOP'), str(top / 'Clients' / 'Arcadia' / 'Website')]
    assert move_steps.memories_inside(tmp_path / 'missing') == []


def answers_for(states, moved_in=None, fail_at=None):
    """The move helper's answers by folder: inspect gives `states[folder]`, move in records the order."""
    done = [] if moved_in is None else moved_in

    def inspect(args):
        folder = args[1]
        return {'ok': True, 'project': folder, 'name': Path(folder).name, 'project_id': 'P-' + Path(folder).name,
                'state': states.get(folder, 'none')}

    def move_in(args):
        if fail_at is not None and len(done) == fail_at:
            raise SetupError('PROJECT_IN_USE', 'Project Memory is still running for this project.', 'Quit Codex.')
        done.append(args[1])
        return {'ok': True, 'project': args[1], 'name': Path(args[1]).name}
    return {'--inspect-project': inspect, '--move-in': move_in}


def test_a_parent_and_its_child_move_in_together_after_one_confirm(loc, app, monkeypatch):
    top = memory(loc.home / 'Personal Papers'); child = memory(top / 'AI WORKSHOP')
    order = []
    win = window(loc, app, monkeypatch, [], answers_for({str(top): 'copied', str(child): 'copied'}, order))
    started = []
    monkeypatch.setattr(win, 'start_install', lambda: started.append([p.name for p in win.selected_projects]))
    monkeypatch.setattr(win, 'pick_folder', lambda: str(top))
    win.choose_mode('move'); win.choose_move_folder(); settle(win, app)
    assert win.copy_row.isVisible() and '2 memories here are copies' in win.copy_text.text()
    assert 'AI WORKSHOP' in win.copy_text.text() and win.copy_button.text() == 'Use these copies here…'
    win.use_copy_here(); settle(win, app)
    (title, text, info, action), options = win.asked[-1]
    assert title == 'Use these copies here' and options.get('warning') is True
    assert 'nothing is deleted' in info and '• Personal Papers' in info and '• AI WORKSHOP' in info
    assert order == [str(top), str(child)], 'the parent first, then the folder inside it'
    assert [c for c in win.calls if c[0] == '--move-in'] == [['--move-in', str(top), '--use-copy'],
                                                             ['--move-in', str(child), '--use-copy']]
    assert started == [['Personal Papers', 'AI WORKSHOP']], 'both are set up together'
    assert win.move_copies is None and not win.copy_row.isVisible()
    win.close(); app.processEvents()


def test_only_the_child_is_a_copy_so_only_the_child_moves_in(loc, app, monkeypatch):
    top = memory(loc.home / 'Personal Papers'); child = memory(top / 'AI WORKSHOP')
    win = window(loc, app, monkeypatch, [], answers_for({str(top): 'here', str(child): 'copied'}))
    monkeypatch.setattr(win, 'start_install', lambda: None)
    monkeypatch.setattr(win, 'pick_folder', lambda: str(top))
    win.choose_mode('move'); win.choose_move_folder(); settle(win, app)
    assert 'AI WORKSHOP (a folder inside this one)' in win.copy_text.text()
    assert win.copy_button.text() == 'Use this copy here…'
    win.use_copy_here(); settle(win, app)
    assert win.calls[-1] == ['--move-in', str(child), '--use-copy']
    win.close(); app.processEvents()


def test_a_stop_half_way_says_how_many_moved_in(loc, app, monkeypatch):
    top = memory(loc.home / 'Personal Papers'); child = memory(top / 'AI WORKSHOP')
    win = window(loc, app, monkeypatch, [], answers_for({str(top): 'copied', str(child): 'copied'}, fail_at=1))
    failed = []
    monkeypatch.setattr(win, 'move_failed', lambda code, message, remedy, action='retry': failed.append((code, message, remedy)))
    monkeypatch.setattr(win, 'pick_folder', lambda: str(top))
    win.choose_mode('move'); win.choose_move_folder(); settle(win, app)
    win.use_copy_here(); settle(win, app); app.processEvents()
    assert failed and failed[0][0] == 'PROJECT_IN_USE'
    assert '1 of 2 were moved in before this' in failed[0][1] and 'Setup offers the rest' in failed[0][2]
    win.close(); app.processEvents()
