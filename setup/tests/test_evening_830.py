# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: evening sorting. A stand-in program plays the chat, the clock is given, and every folder is disposable:
no AI app, no login item and no real project is touched.
"""
import datetime
import json
import os
import types
from pathlib import Path

import pytest

from pmsetup import VERSION, background_watch, catch_up, evening, quiet_work, watcher
from pmsetup.system import write_json

MIN = 60_000


def told_minutes(chat):
    """How long the chat was told it may work: from the time it began to the time it is ended."""
    import re
    begin, end = re.search(r'began at (\d\d:\d\d) and is ended from outside at (\d\d:\d\d)', ' '.join(chat.args)).groups()
    minutes = lambda at: int(at[:2]) * 60 + int(at[3:])  # noqa: E731
    return (minutes(end) - minutes(begin)) % (24 * 60)


def at(hour, minute=0, day=10):
    return datetime.datetime(2026, 11, day, hour, minute).timestamp()


def config(**changes):
    return watcher.evening_settings(dict({'on': True}, **changes))


# ---------------------------------------------------------------- the hours
@pytest.mark.parametrize('hours, now, belongs, left', [
    ((20, 8), at(21), '2026-11-10', 11 * 3600), ((20, 8), at(3, day=11), '2026-11-10', 5 * 3600), ((20, 8), at(19, 59), None, 0),
    ((20, 8), at(8, day=11), None, 0), ((20, 8), at(20), '2026-11-10', 12 * 3600), ((1, 5), at(2), '2026-11-10', 3 * 3600),
    ((1, 5), at(0, 30), None, 0), ((1, 5), at(23), None, 0), ((7, 7), at(12), '2026-11-10', 19 * 3600), ((7, 7), at(6, day=11), '2026-11-10', 3600),
])
def test_an_evening_may_cross_midnight(hours, now, belongs, left):
    assert evening.night(config(**dict(zip(('from', 'to'), hours))), now) == (belongs, left)


def test_it_is_off_until_the_person_turns_it_on_and_only_known_settings_are_kept(tmp_path):
    assert watcher.settings(tmp_path)['evening'] == {'on': False, 'from': 20, 'to': 8, 'minutes': 30, 'app': 'auto'}
    watcher.save_settings(tmp_path, {'evening': {'on': True, 'from': 22, 'minutes': 45}})
    assert watcher.settings(tmp_path)['evening'] == {'on': True, 'from': 22, 'to': 8, 'minutes': 45, 'app': 'auto'}
    watcher.save_settings(tmp_path, {'notifications': False})
    assert watcher.settings(tmp_path)['evening']['on'] is True, 'another switch leaves it as it was'
    for wrong in ({'from': 24}, {'minutes': 5}, {'minutes': 500}, {'app': 'another'}, {'on': 'yes'}, {'extra': 1}, 'on'):
        with pytest.raises(ValueError):
            watcher.save_settings(tmp_path, {'evening': wrong})
    raw = json.loads((tmp_path / 'watch/settings.json').read_text())
    raw['evening'] = {'on': 1, 'from': '20', 'to': -1, 'minutes': True, 'app': None}
    (tmp_path / 'watch/settings.json').write_text(json.dumps(raw))
    assert watcher.settings(tmp_path)['evening'] == watcher.EVENING, 'a damaged value never turns it on'


# ---------------------------------------------------------------- the computer
def test_mains_or_battery_on_linux(tmp_path):
    assert evening.linux_power(tmp_path / 'none') is True, 'a computer without a battery'

    def supply(name, **files):
        (tmp_path / name).mkdir(exist_ok=True)
        for key, value in files.items():
            (tmp_path / name / key).write_text(value + '\n')
    supply('hid-mouse', type='Battery', scope='Device', status='Discharging')
    assert evening.linux_power(tmp_path) is True
    supply('BAT0', type='Battery', status='Discharging')
    assert evening.linux_power(tmp_path) is False
    supply('AC', type='Mains', online='1')
    assert evening.linux_power(tmp_path) is True
    supply('AC', online='0')
    assert evening.linux_power(tmp_path) is False
    supply('BAT0', status='Full')
    assert evening.linux_power(tmp_path) is True


# ---------------------------------------------------------------- a stand-in chat
class Chat:
    """The chat's program: ends with `code` when finish() is called, or when it is stopped."""
    pid = 4711

    def __init__(self, log, args, cwd):
        self.code, self.args, self.cwd = None, args, cwd
        log.append(self)

    def poll(self):
        return self.code

    def finish(self, code=0):
        self.code = code

    def terminate(self):
        self.code = -15
    kill = terminate

    def wait(self, timeout=None):
        return self.code


class World:
    def __init__(self, tmp_path):
        self.data, self.tmp, self.started, self.power, self.slept = tmp_path / 'data', tmp_path, [], True, []
        self.state = {'product_version': VERSION, 'projects': {}, 'integrations': {'codex': {'hook_trust': {'status': 'trusted'}}}}
        self.clock = [0.0]
        self.data.mkdir()
        watcher.save_settings(self.data, {'evening': {'on': True}})
        self.runs = catch_up.Runs(popen=lambda args, cwd, env: Chat(self.started, args, cwd), clock=lambda: self.clock[0], poll=0.005, grace=0.05,
                                  hold=lambda: catch_up.only_one(self.data))
        awake = types.SimpleNamespace(start=lambda pid: self.slept.append(pid), stop=lambda: self.slept.append('may sleep'))
        self.evening = evening.Evening(runs=self.runs, power=lambda: self.power, awake=awake, version='this release',
                                       find=lambda host, **_: '/bin/' + host if host in self.programs else None)
        self.programs = {'claude-code', 'codex'}

    def project(self, name, waiting=100, *, hosts=('codex', 'claude-code'), version='this release', proposals=(0, 20), seen=0):
        root = self.tmp / name
        (root / 'project_memory/runtime/background').mkdir(parents=True, exist_ok=True)
        write_json(root / 'project_memory/runtime/background/status.json', {
            'format': 1, 'result': 'done', 'earlier_notes': {'state': 'ready', 'notes_waiting': waiting},
            'proposals': {'waiting': proposals[0], 'max': proposals[1]}})
        self.state['projects'][str(root)] = {'hosts': list(hosts), 'claude_code_grant': {'state': 'active'}, 'engine_scripts': {quiet_work.VERSION_FILE: version}}
        if seen:
            self.chat(root, 'the person', seen)
        return str(root)

    def chat(self, root, name, when, app='codex'):
        path = Path(root) / 'project_memory/runtime/watch-facts.json'
        known = json.loads(path.read_text())['chats'] if path.is_file() else []
        known = [c for c in known if c['chat'] != name] + [{'chat': name, 'app': app, 'last_hook_ms': int(when * 1000)}]
        write_json(path, {'format': 1, 'chats': known})

    def step(self, now):
        return self.evening.step(self.data, self.state, now)

    def end(self, code=0):
        run = self.runs.current
        self.started[-1].finish(code)
        run.thread.join(5)

    def saved(self):
        return evening.read(self.data)


@pytest.fixture
def world(tmp_path):
    made = World(tmp_path)
    yield made
    made.runs.close(wait=5)          # no stand-in is left running for the next test


def test_a_whole_evening(world):
    root = world.project('one', 120)
    assert world.step(at(19)) is None, 'before its hours'
    assert world.step(at(20, 5)) == 'started'
    chat = world.started[0]
    assert chat.cwd == root and world.slept[-1] == 4711, 'in the project, the computer stays awake'
    assert 'started by evening sorting' in ' '.join(chat.args) and told_minutes(chat) == 30
    assert world.saved()['running'] == {'project': evening.name_of(root), 'app': 'claude-code', 'started_ms': int(at(20, 5) * 1000), 'minutes': 30}
    world.chat(root, 'its own chat', at(20, 6), app='claude-code')
    assert world.step(at(20, 7)) == 'running'
    world.chat(root, 'its own chat', at(20, 20), app='claude-code')
    assert world.step(at(20, 21)) == 'running', 'what its own chat does is not a person at work'
    world.end()
    assert world.step(at(20, 22)) == 'done'
    assert world.slept[-1] == 'may sleep'
    run = world.saved()['runs'][-1]
    assert (run['night'], run['project'], run['app'], run['state'], run['waiting_before']) == ('2026-11-10', evening.name_of(root), 'claude-code', 'done', 120)
    assert 'running' not in world.saved()


def test_it_never_starts_beside_a_chat_that_works(world):
    root = world.project('one', seen=at(20, 0))
    assert world.step(at(20, 10)) == 'chat_working'
    assert evening.view(world.data, at(20, 10))['waits'] == 'chat_working', 'and the panel can say why it waits'
    world.chat(root, 'the person', at(20, 15))
    assert world.step(at(20, 30)) == 'chat_working'
    assert world.step(at(20, 36)) == 'started'


def test_a_chat_that_starts_to_work_ends_it(world):
    root, other = world.project('one'), world.project('two', 0, seen=at(18))
    assert world.step(at(21)) == 'started'
    world.chat(root, 'its own chat', at(21, 1), app='claude-code')
    assert world.step(at(21, 2)) == 'running'
    world.chat(other, 'the person', at(21, 9))
    assert world.step(at(21, 10)) == 'chat_working'
    assert world.started[0].code is not None, 'its program is gone'
    assert world.saved()['runs'][-1]['state'] == 'chat_working'
    assert world.step(at(21, 20)) == 'chat_working', 'it waits for quiet again'
    assert world.step(at(21, 40)) == 'started'
    assert world.saved()['tonight']['used_s'] >= 0 and world.saved()['tonight']['runs'] == 2


def test_power_and_hours_end_it_and_the_switch_too(world):
    world.project('one')
    world.power = False
    assert world.step(at(21)) == 'on_battery'
    world.power = True
    assert world.step(at(21, 1)) == 'started'
    world.power = False
    assert world.step(at(21, 2)) == 'on_battery'
    world.power = None
    assert world.step(at(21, 30)) == 'started', 'a computer that cannot say is taken for one on mains'
    assert world.step(at(8, 1, day=11)) == 'hours_over'
    assert world.step(at(20, 0, day=11)) == 'started'
    watcher.save_settings(world.data, {'evening': {'on': False}})
    assert world.step(at(20, 1, day=11)) == 'switched_off'
    assert world.step(at(20, 2, day=11)) is None


def test_the_minutes_of_one_night(world, monkeypatch):
    root = world.project('one')
    assert world.step(at(21)) == 'started'
    run = world.runs.current
    run.started_ms = int(at(21) * 1000)
    monkeypatch.setattr(catch_up.time, 'time', lambda: at(21, 26))
    world.end()
    assert world.step(at(21, 26)) == 'done'
    assert world.saved()['tonight']['used_s'] == 26 * 60
    assert world.step(at(22)) == 'minutes_used', 'four minutes are not worth a start'
    assert world.step(at(20, day=11)) == 'started', 'the next evening begins anew'
    assert evening.name_of(root) in world.saved()['turns']


def test_the_time_limit_is_the_chats_own(world):
    world.project('one')
    watcher.save_settings(world.data, {'evening': {'minutes': 45}})
    assert world.step(at(21)) == 'started'
    assert told_minutes(world.started[0]) == 45
    run = world.runs.current
    world.clock[0] = 45 * 60 - 1
    assert run.limit == 45 * 60
    world.clock[0] = 45 * 60 + 1
    run.thread.join(5)
    assert run.state == 'timed_out' and world.started[0].code is not None


def test_projects_take_turns(world):
    a, b = world.project('a', 5000, seen=at(9)), world.project('b', 10, seen=at(12))
    world.project('nothing waits', 0)
    world.project('other release', 900, version='an earlier one')
    world.project('review is full', 900, proposals=(20, 20))
    world.project('cowork only', 900, hosts=('cowork',))
    order = []
    for day in (10, 11, 12):
        assert world.step(at(21, day=day)) == 'started'
        order.append(world.started[-1].cwd)
        world.end()
        assert world.step(at(21, 1, day=day)) == 'done'
    assert order[:2] == [b, a], 'the one used last comes first, then the other'
    assert order[2] == b


def test_when_nothing_can_be_done_it_says_why(world):
    assert world.step(at(21)) == 'nothing_waiting'
    world.project('full', 50, proposals=(20, 20))
    assert world.step(at(21, 1)) == 'review_full'
    world.project('one')
    world.programs = set()
    assert world.step(at(21, 2)) == 'no_app'
    world.programs = {'codex'}
    watcher.save_settings(world.data, {'evening': {'app': 'claude-code'}})
    assert world.step(at(21, 3)) == 'no_app', 'never with another app than the one picked'
    watcher.save_settings(world.data, {'evening': {'app': 'auto'}})
    world.state['operation'] = {'state': 'running'}
    assert world.step(at(21, 4)) == 'setup_busy'
    del world.state['operation']
    assert world.step(at(21, 5)) == 'started' and world.started[-1].args[0] == '/bin/codex'


def test_an_app_that_cannot_work_is_left_for_tonight(world):
    world.project('one')
    assert world.step(at(21)) == 'started' and world.started[-1].args[0] == '/bin/claude-code'
    world.end(code=1)
    assert world.step(at(21, 1)) == 'failed'
    assert world.step(at(21, 2)) == 'started' and world.started[-1].args[0] == '/bin/codex', 'the other app of the project'
    world.end(code=1)
    assert world.step(at(21, 3)) == 'failed'
    assert world.step(at(21, 4)) == 'app_failed'
    shown = evening.view(world.data, at(21, 5))
    assert shown['failed'] == ['claude-code', 'codex'] and [r['state'] for r in shown['last']] == ['failed', 'failed']
    assert world.step(at(21, day=11)) == 'started', 'tried again the next evening'


def test_the_panels_own_chat_and_the_evening_never_run_together(world, tmp_path):
    root = world.project('one')
    panel = catch_up.Runs(popen=lambda args, cwd, env: Chat([], args, cwd), poll=0.005, hold=lambda: catch_up.only_one(world.data))
    panel.start('p', root, 'codex', '/bin/codex')
    assert world.step(at(21)) == 'panel_sorting' and not world.started
    assert catch_up.runs_elsewhere(world.data) is True
    panel.close()
    assert catch_up.runs_elsewhere(world.data) is False
    assert world.step(at(21, 1)) == 'started'
    with pytest.raises(catch_up.Busy):
        panel.start('p', root, 'codex', '/bin/codex')
    assert panel.running() is None
    world.evening.close(world.data)
    assert world.saved()['runs'][-1]['state'] == 'watcher_stopped' and catch_up.runs_elsewhere(world.data) is False


def test_a_program_that_cannot_start_frees_the_hold(world):
    world.project('one', hosts=('codex',))

    def broken(args, cwd, env):
        raise OSError('gone')
    world.runs.popen = broken
    assert world.step(at(21)) == 'app_failed'
    assert catch_up.runs_elsewhere(world.data) is False
    assert world.step(at(21, 1)) == 'app_failed'


def test_what_is_kept_names_no_folder_and_what_the_panel_gets(world):
    root = world.project('one')
    world.step(at(21)); world.end(); world.step(at(21, 9))
    text = (world.data / 'watch/evening.json').read_text()
    assert root not in text and 'one' not in json.loads(text)['turns']
    shown = evening.view(world.data, at(9, day=11))
    assert [r['project'] for r in shown['last']] == [evening.name_of(root)] and shown['settings']['on'] is True and shown['running'] is None
    assert evening.view(world.data, at(22, day=11))['last'] == [], 'a day later it is no news any more'
    if os.name != 'nt':
        assert (world.data / 'watch/evening.json').stat().st_mode & 0o077 == 0


def test_the_watcher_runs_it_and_ends_it(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    data.mkdir()
    write_json(data / 'installation.json', {'product_version': VERSION, 'projects': {str(tmp_path / 'p'): {'hosts': []}}})
    seen = []

    class Played:
        def step(self, where, state):
            seen.append('step')
            if len(seen) == 2:
                raise RuntimeError('no')

        def close(self, where):
            seen.append('close')
    monkeypatch.setattr(evening, 'Evening', Played)
    monkeypatch.setattr(watcher, 'check_all', lambda *_: {})
    noted = []
    monkeypatch.setattr(watcher, 'log', lambda where, entry: noted.append(entry))
    assert background_watch.run(data, rounds=3, sleep=lambda _: None) == 'done'
    assert seen == ['step', 'step', 'step', 'close']
    assert noted == [{'change': 'watcher_error', 'part': 'evening', 'error': 'RuntimeError'}]
