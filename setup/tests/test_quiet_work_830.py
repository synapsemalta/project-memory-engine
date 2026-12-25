# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: the watcher starts the background run of a project nobody is working in, when work was left there.

Disposable folders and a stand-in engine module: no real background run is started here.
"""
import json
import shutil
import sys
import types
from pathlib import Path

import pytest

from pmsetup import VERSION, background_watch, quiet_work, watcher
from pmsetup.system import digest

MIN = 60_000
NOW = 1_798_000_000_000


def report(**fields):
    return dict({'format': 1, 'result': 'done', 'kicked_by': 'Stop', 'left': 0, 'again_soon': False,
                 'started_at_ms': NOW - 3 * watcher.DAY - 4000, 'finished_at_ms': NOW - 3 * watcher.DAY,
                 'next_due_at_ms': NOW - 3 * watcher.DAY + 2 * MIN,
                 'checkpoint_search': {'state': 'ready', 'meaning': 'ready', 'vectors_left': 0, 'vectors_added': 0}}, **fields)


def search(left, added=0, meaning='building'):
    return {'state': 'building', 'meaning': meaning, 'vectors_left': left, 'vectors_added': added}


def test_what_a_report_says_is_left():
    assert quiet_work.left(report()) == 0
    assert quiet_work.left(report(checkpoint_search=search(1638, 138))) == 1638
    assert quiet_work.left(report(left=2)) == 2
    assert quiet_work.left(report(again_soon=True)) == 1
    assert quiet_work.left(report(left=None)) == 0
    # search by meaning is off, or its service is on another computer: a run could do nothing for those texts
    assert quiet_work.left(report(checkpoint_search=search(900, meaning='off'))) == 0
    assert quiet_work.left(report(checkpoint_search=search(900, meaning='not_local'))) == 0
    # switched off, or not a store a run would open
    assert quiet_work.left(report(result='skipped', left=5, again_soon=True)) == 0
    for odd in (None, [], {'result': 'done'}, {'result': 'done', 'checkpoint_search': 4, 'left': 'many'}):
        assert quiet_work.left(odd) == 0


def test_when_the_next_run_may_start():
    # a chat's own run was the last one: past its own due time by ten minutes
    last = report(checkpoint_search=search(1638, 138), finished_at_ms=NOW, next_due_at_ms=NOW + 2 * MIN)
    assert quiet_work.due_ms(last) == NOW + 12 * MIN
    # the watcher's own run got something done: the next one follows; it got nothing done: a rest first
    mine = dict(last, kicked_by=quiet_work.REASON)
    assert quiet_work.due_ms(mine) == NOW
    assert quiet_work.due_ms(dict(mine, checkpoint_search=search(1638, 0, 'model_not_loaded'))) == NOW + 30 * MIN
    assert quiet_work.due_ms(report()) is None
    assert quiet_work.due_ms(report(left=2, finished_at_ms=None)) is None
    assert quiet_work.progressed(report(index={'done': 0, 'retired_covered': 3}))
    assert quiet_work.progressed(report(embeddings={'done': 1}))
    assert not quiet_work.progressed(report(deliveries={'done': 0, 'waiting_for_capture': 2}))


class Engine(types.SimpleNamespace):
    def __init__(self, answer=True):
        super().__init__(calls=[], answer=answer)

    def run_now(self, memory, reason=None, *, tidy_up=False):
        self.calls.append((Path(memory).parent.name, reason, tidy_up))
        return self.answer


@pytest.fixture
def world(tmp_path, monkeypatch):
    engine = Engine()
    monkeypatch.setattr(quiet_work, 'engine', lambda scripts: (engine, 'this release'))
    projects = {}

    def add(name, status, version='this release'):
        root = tmp_path / name
        folder = root / 'project_memory/runtime/background'
        folder.mkdir(parents=True)
        if status is not None:
            (folder / 'status.json').write_text(json.dumps(status), encoding='utf-8')
        projects[str(root)] = {'hosts': ['codex'], 'engine_scripts': {quiet_work.VERSION_FILE: version}}
        return str(root)
    return types.SimpleNamespace(engine=engine, projects=projects, add=add, state={'projects': projects}, data=tmp_path / 'data',
                                 step=lambda now=NOW: quiet_work.step(tmp_path / 'data', {'projects': projects}, now, scripts=tmp_path))


def test_the_project_that_waited_longest_gets_one_run(world):
    world.add('newer', report(checkpoint_search=search(513, 164), finished_at_ms=NOW - watcher.DAY,
                              next_due_at_ms=NOW - watcher.DAY + 2 * MIN))
    older = world.add('older', report(checkpoint_search=search(1638, 138)))
    world.add('done', report())
    world.add('never used', None)
    assert world.step() == older
    assert world.engine.calls == [('older', quiet_work.REASON, False)]


def test_a_project_in_use_is_left_to_its_chats(world):
    world.add('busy', report(checkpoint_search=search(40, 90), finished_at_ms=NOW - 3 * MIN, next_due_at_ms=NOW - MIN))
    assert world.step() is None
    assert world.engine.calls == []
    assert world.step(NOW + 10 * MIN) is not None


def test_a_project_on_another_release_is_passed_over(world):
    world.add('old release', report(checkpoint_search=search(1638, 138)), version='an earlier one')
    here = world.add('here', report(checkpoint_search=search(5, 1), finished_at_ms=NOW - watcher.DAY,
                                    next_due_at_ms=NOW - watcher.DAY + MIN))
    assert world.step() == here
    world.projects[here].pop('engine_scripts')
    assert world.step() is None


def test_a_run_that_cannot_start_lets_the_next_project_have_its_turn(world):
    world.add('a', report(left=1))
    world.add('b', report(left=1, finished_at_ms=NOW - watcher.DAY, next_due_at_ms=NOW - watcher.DAY))
    world.engine.answer = False              # its background work is switched off
    assert world.step() is None
    assert [name for name, *_ in world.engine.calls] == ['a', 'b']


def test_a_clock_that_jumped_back_stops_nothing(world):
    root = world.add('odd clock', report(left=1, finished_at_ms=NOW + 30 * watcher.DAY, next_due_at_ms=NOW + 30 * watcher.DAY))
    assert world.step() == root


def test_the_release_is_found_beside_the_application(tmp_path):
    release = tmp_path / 'releases/9.9.9'
    scripts = release / 'package/ENGINE/codex-skills-folder/project-memory/scripts'
    scripts.mkdir(parents=True)
    (release / 'app/pmsetup').mkdir(parents=True)
    assert quiet_work.scripts_of(release / 'app') is None
    (scripts / 'memory_v65_background.py').write_text('def run_now(memory, reason=None):\n    return False\n', encoding='utf-8')
    (scripts / quiet_work.VERSION_FILE).write_text("VERSION = '9.9.9'\n", encoding='utf-8')
    assert quiet_work.scripts_of(release / 'app') == scripts
    module, version = quiet_work.engine(scripts)
    assert module.run_now('x') is False and version == digest(scripts / quiet_work.VERSION_FILE)
    (release / 'package/ANOTHER').mkdir()
    assert quiet_work.scripts_of(release / 'app') is None          # never a guess between two


def test_the_watcher_asks_it_every_round_and_a_fault_stops_nothing(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    data.mkdir()
    (data / 'installation.json').write_text(json.dumps({'product_version': VERSION, 'projects': {str(tmp_path / 'p'): {'hosts': []}}}),
                                            encoding='utf-8')
    asked, noted = [], []

    def step(where, state):
        asked.append(list(state['projects']))
        raise RuntimeError('no')
    monkeypatch.setattr(quiet_work, 'step', step)
    monkeypatch.setattr(watcher, 'check_all', lambda *_: {})
    monkeypatch.setattr(watcher, 'log', lambda where, entry: noted.append(entry))
    assert background_watch.run(data, rounds=2, sleep=lambda _: None) == 'done'
    assert asked == [[str(tmp_path / 'p')]] * 2
    assert noted == [{'change': 'watcher_error', 'part': 'quiet_work', 'error': 'RuntimeError'}] * 2


@pytest.mark.skipif(sys.platform == 'win32', reason='the stand-in engine is started with a POSIX path here')
def test_the_real_engine_starts_its_own_program(tmp_path, monkeypatch):
    package = Path(__file__).resolve().parents[1] / 'payloads'
    found = sorted(package.glob('*/codex-skills-folder/project-memory/scripts/memory_v65_background.py')) if package.is_dir() else []
    if not found:
        pytest.skip('the engine is not packaged beside these sources')
    release = tmp_path / 'releases/9.9.9'
    shutil.copytree(found[0].parents[3], release / 'package/ENGINE', ignore=shutil.ignore_patterns('*.zip', 'release-tests'))
    (release / 'app').mkdir()
    scripts = quiet_work.scripts_of(release / 'app')
    module, version = quiet_work.engine(scripts)
    started = []
    monkeypatch.setattr(module, '_spawn', lambda memory, reason: started.append((memory, reason)))
    monkeypatch.delenv('PROJECT_MEMORY_BACKGROUND', raising=False)
    root = tmp_path / 'project'
    folder = root / 'project_memory/runtime/background'
    folder.mkdir(parents=True)
    (root / 'project_memory/memory.sqlite').write_bytes(b'')
    (folder / 'status.json').write_text(json.dumps(report(checkpoint_search=search(1638, 138))), encoding='utf-8')
    state = {'projects': {str(root): {'engine_scripts': {quiet_work.VERSION_FILE: version}}}}
    assert quiet_work.step(tmp_path, state, NOW, scripts=scripts) == str(root)
    assert started == [(str(root / 'project_memory'), quiet_work.REASON)]
    (root / 'project_memory/config.yaml').write_text('continuity:\n  background_chores_enabled: false\n', encoding='utf-8')
    assert quiet_work.step(tmp_path, state, NOW, scripts=scripts) is None
