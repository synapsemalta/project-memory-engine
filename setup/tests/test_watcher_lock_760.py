# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the watcher's own files get one writer at a time.

Each hook, Setup and the control panel read a watcher file (flags, the chats seen, transcripts, notifications), change
it and write it back, with no lock: two at once could lose a change, and the background watcher coming in 7.6 adds a
second writer. Now a short lock covers each update; a busy lock makes an update give up after a moment (a hook is
never held up), and nothing is half written.
"""
import json
import threading
import time

from pmsetup import watcher

NOW = 1793700000000


def red(rule='W5'):
    return {'rule': rule, 'level': 'red', 'chat': None, 'evidence': {}}


def test_two_writers_at_once_lose_nothing(tmp_path):
    data = tmp_path / 'data'
    errors = []

    def chats(prefix):
        try:
            for number in range(40):
                watcher._sessions(data, 'codex', '/p/' + prefix, f'{prefix}-{number}', NOW + number)
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    workers = [threading.Thread(target=chats, args=(name,)) for name in ('a', 'b', 'c')]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    seen = json.loads((data / 'watch' / 'sessions.json').read_text())['chats']
    assert not errors and len(seen) == 120, 'every chat recorded: no update overwrote another'


def test_a_busy_lock_makes_an_update_give_up_quickly_and_change_nothing(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    key = 'a1' * 32   # a ring key (itself a SHA-256 of the folder)
    assert [f['rule'] for f in watcher.apply(data, 'codex', key, [red()], NOW)] == ['W5']
    monkeypatch.setattr(watcher, 'LOCK_WAIT_S', 0.3)
    holding, release = threading.Event(), threading.Event()

    def hold():
        with watcher._locked(data) as held:
            assert held
            holding.set()
            release.wait(10)

    other = threading.Thread(target=hold)
    other.start()
    try:
        assert holding.wait(5)
        started = time.monotonic()
        kept = watcher.apply(data, 'codex', key, [red('W7')], NOW + 1000, config=watcher.settings(data))
        assert time.monotonic() - started < 2, 'a busy lock never holds a hook up for long'
        assert [f['rule'] for f in kept] == ['W5'], 'what is there is shown, unchanged'
        assert watcher._sessions(data, 'codex', key, 'chat-1', NOW) == []
        assert not (data / 'watch' / 'sessions.json').exists()
    finally:
        release.set()
        other.join(10)
    assert [f['rule'] for f in watcher.apply(data, 'codex', key, [red('W7')], NOW + 2000)] == ['W7']
    assert watcher.mark_false_alarm(data, 'codex', key, 'W7', now_ms=NOW + 3000) is True


def test_the_same_thread_can_take_it_again(tmp_path):
    data = tmp_path / 'data'
    with watcher._locked(data) as outer:
        with watcher._locked(data) as inner:
            assert outer and inner
        # Still held here: another thread cannot take it.
        result = []

        def try_take():
            with watcher._locked(data, wait=0.1) as held:
                result.append(held)

        other = threading.Thread(target=try_take)
        other.start(); other.join(5)
        assert result == [False]
    with watcher._locked(data, wait=0.1) as again:
        assert again, 'released at the end'


def test_a_hook_update_takes_the_lock_once(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    project = tmp_path / 'Project'
    (project / 'project_memory' / 'runtime').mkdir(parents=True)
    taken = []
    real = watcher._locked

    def counting(folder, wait=watcher.LOCK_WAIT_S):
        taken.append(getattr(watcher._held, 'depth', 0))
        return real(folder, wait)

    monkeypatch.setattr(watcher, '_locked', counting)
    watcher.after_hook(data, 'codex', project, str(project), str(project), 'UserPromptSubmit',
                       {'session_id': 's-1'}, {'projects': {}}, now_ms=NOW)
    assert taken and taken[0] == 0 and all(depth >= 1 for depth in taken[1:]), 'one lock for the whole update'


def test_the_panels_false_alarm_click_waits_for_the_lock(tmp_path):
    data = tmp_path / 'data'
    key = 'a1' * 32   # a ring key (itself a SHA-256 of the folder)
    watcher.apply(data, 'codex', key, [red()], NOW)
    holding, release = threading.Event(), threading.Event()

    def hold():
        with watcher._locked(data):
            holding.set()
            release.wait(10)

    other = threading.Thread(target=hold)
    other.start()
    assert holding.wait(5)
    threading.Timer(0.3, release.set).start()
    assert watcher.mark_false_alarm(data, 'codex', key, 'W5', now_ms=NOW + 1) is True
    other.join(10)
    assert watcher.current_flags(data, 'codex', key)[0]['false_alarm'] is True
