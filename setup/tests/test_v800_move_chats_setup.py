# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: Setup's side of the project's own copy of its chats.

The Move tab offers to take the chats along (ticked) only for a project that keeps a copy, passes the person's
choice to the move helper, and says what came along. What's left points at the control panel's question, which is
asked there once per project. The helper's answers are given by the test, as in test_move_page_675.
"""
import json
from pathlib import Path

from pmsetup import finish_steps, move_steps
from test_move_page_675 import app, project, settle, window  # noqa: F401 - app is a fixture

KEPT = {'chats': 2, 'exchanges': 14, 'from_ms': 1793000000000, 'to_ms': 1793170000000}


def keeps(folder):
    file = folder.joinpath(*move_steps.CHAT_COPY)
    file.write_bytes(b'kept')
    return file


def test_the_words_for_what_came_along():
    assert move_steps.chat_words(KEPT) == '14 messages and replies from 2 chats'
    assert move_steps.chat_words({'chats': 1, 'exchanges': 1}) == '1 message and replies from 1 chat'
    for nothing in (None, {}, {'exchanges': 0}, {'exchanges': '14'}, 'x'):
        assert move_steps.chat_words(nothing) == ''
    rows = move_steps.check_rows({'chat_copy': KEPT, 'counts': {'records': 3}}, '/tmp/x', ['Codex'])
    assert ('Chats', '14 messages and replies from 2 chats, word for word', False) in rows
    assert [row[0] for row in rows].index('Chats') == 2
    assert 'Chats' not in [row[0] for row in move_steps.check_rows({'counts': {'records': 3}}, '/tmp/x', ['Codex'])]
    assert '—' not in ' '.join(str(cell) for row in rows for cell in row)


def test_a_project_keeps_chats_only_when_the_file_is_there_and_not_empty(tmp_path):
    folder = tmp_path / 'Website Redesign'
    (folder / 'project_memory' / 'runtime').mkdir(parents=True)
    assert move_steps.keeps_chats(folder) is False
    file = folder.joinpath(*move_steps.CHAT_COPY); file.write_bytes(b'')
    assert move_steps.keeps_chats(folder) is False
    file.write_bytes(b'kept')
    assert move_steps.keeps_chats(folder) is True
    file.unlink(); file.symlink_to(tmp_path / 'elsewhere')          # never through a link
    (tmp_path / 'elsewhere').write_bytes(b'kept')
    assert move_steps.keeps_chats(folder) is False
    assert move_steps.keeps_chats(None) is False


def moved_out(loc, app, monkeypatch, folder, reply=None):
    target = loc.home / 'Desktop'; target.mkdir(exist_ok=True)
    win = window(loc, app, monkeypatch, [folder], {'--move-out': dict(
        {'ok': True, 'name': 'Website Redesign', 'file': str(target / 'W.pmmove'), 'bytes': 3355443}, **(reply or {}))})
    monkeypatch.setattr(win, 'pick_save_file', lambda title, suggested: str(target / 'W.pmmove'))
    win.choose_mode('move'); app.processEvents()
    return win


def test_no_tick_box_for_a_project_that_keeps_no_chats(loc, app, monkeypatch):
    win = moved_out(loc, app, monkeypatch, project(loc, 'Website Redesign'))
    assert win.move_out_chats.isHidden() and win.move_out_chats_note.isHidden()
    win.move_out(); settle(win, app)
    assert '--no-chats' not in win.calls[0]
    assert 'chats' not in win.asked[0][0][2]
    assert 'chats' not in win.told[0][0][2]
    win.close(); app.processEvents()


def test_the_chats_go_along_unless_the_box_is_unticked(loc, app, monkeypatch):
    folder = project(loc, 'Website Redesign'); keeps(folder)
    win = moved_out(loc, app, monkeypatch, folder, {'chat_copy': KEPT})
    assert not win.move_out_chats.isHidden() and win.move_out_chats.isChecked()
    assert '8.0 or newer' in win.move_out_chats_note.text()
    win.move_out(); settle(win, app)
    assert '--no-chats' not in win.calls[0]
    assert "The copy of this project's chats goes into the file too." in win.asked[0][0][2]
    info = win.told[0][0][2]
    assert 'It holds the chats too: 14 messages and replies from 2 chats.' in info and 'click Move in' in info
    win.close(); app.processEvents()


def test_unticked_the_helper_is_told_and_the_question_says_they_stay(loc, app, monkeypatch):
    folder = project(loc, 'Website Redesign'); keeps(folder)
    win = moved_out(loc, app, monkeypatch, folder)
    win.move_out_chats.setChecked(False)
    win.refresh_move(); app.processEvents()                          # the lists read again: the choice stays
    assert win.move_out_chats.isChecked() is False
    win.move_out(); settle(win, app)
    assert win.calls[0][-1] == '--no-chats'
    assert 'stays on this computer: it is not in the file' in win.asked[0][0][2]
    assert 'chats' not in win.told[0][0][2]
    win.close(); app.processEvents()


def test_each_project_starts_ticked(loc, app, monkeypatch):
    first, second = project(loc, 'Tide Notes'), project(loc, 'Website Redesign')
    keeps(first); keeps(second)
    win = window(loc, app, monkeypatch, [first, second], {})
    win.choose_mode('move'); app.processEvents()
    win.move_out_chats.setChecked(False)
    other = 1 - win.move_out_choice.currentIndex()
    win.move_out_choice.setCurrentIndex(other); app.processEvents()
    assert win.move_out_chats.isChecked() is True                     # a choice for one project is not another's
    win.close(); app.processEvents()


def answers(loc, values):
    file = Path(loc.state_file).with_name('settings.json')
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps({'format': 1, 'projects': {
        str(folder): {'revision': 1, 'values': entry} for folder, entry in values.items()}}))


def test_whats_left_points_at_the_control_panels_question(loc):
    first, second = project(loc, 'Tide Notes'), project(loc, 'Website Redesign')
    assert finish_steps.chat_copy_status(loc, []) is None                      # no project here: no row
    row = finish_steps.chat_copy_status(loc, [first, second])
    assert (row['state'], row['waiting'], row['button']) == ('info', 2, 'Answer in the control panel')
    assert '2 projects wait for your answer' in row['detail'] and 'Nothing is kept until you say yes' in row['detail']
    answers(loc, {first: {finish_steps.CHAT_COPY_ASKED: True, 'continuity.chat_copy_enabled': False}})
    row = finish_steps.chat_copy_status(loc, [first, second])
    assert (row['waiting'], '1 project waits for your answer' in row['detail']) == (1, True)
    answers(loc, {first: {finish_steps.CHAT_COPY_ASKED: True}, second: {finish_steps.CHAT_COPY_ASKED: True}})
    row = finish_steps.chat_copy_status(loc, [first, second])
    assert (row['state'], row['waiting'], row['button']) == ('done', 0, 'Open the control panel')
    assert 'forget what was kept' in row['detail']
    # a settings file that cannot be read answers for nobody
    Path(loc.state_file).with_name('settings.json').write_text('{not json')
    assert finish_steps.chat_copy_status(loc, [first])['waiting'] == 1
    for text in (row['detail'], row['title']):
        assert '—' not in text


def test_the_row_shows_with_the_control_panel_and_a_current_project(loc, app, monkeypatch):
    from pmsetup import control_panel
    folder = project(loc, 'Website Redesign')
    win = window(loc, app, monkeypatch, [folder], {})
    monkeypatch.setattr(control_panel, 'command', lambda loc_: ['panel'])
    win.refresh_chat_copy()
    assert not win.step_chat_copy.isHidden() and win.step_chat_copy.state == 'info'
    assert win.chat_copy_open.text() == 'Answer in the control panel'
    assert win.step_chat_copy not in win.finish_steps                           # optional: never a step left to do
    answers(loc, {folder: {finish_steps.CHAT_COPY_ASKED: True}})
    win.refresh_chat_copy()
    assert win.step_chat_copy.state == 'done' and win.chat_copy_open.text() == 'Open the control panel'

    def missing(loc_):
        raise control_panel.SetupError('NO_PANEL', 'The control panel is not installed.', '')
    monkeypatch.setattr(control_panel, 'command', missing)
    win.refresh_chat_copy()
    assert win.step_chat_copy.isHidden()
    win.close(); app.processEvents()
