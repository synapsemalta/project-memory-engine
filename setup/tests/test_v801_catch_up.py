# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.1: the Catch up button's runner (pmsetup/catch_up.py).

One chat of an app the project already uses, through the app's own command line, without a window, with one fixed
instruction: never a bypass option, never a small model, never an app the project is not set up for, one chat at a
time, a time limit, and Stop. No test starts a real AI app: the chat's program is a stand-in (as check_all's run=),
and where a real program is needed it is this Python sleeping.
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pmsetup import catch_up  # noqa: E402
from pmsetup.system import setup_lock  # noqa: E402

TRUSTED = {'integrations': {'codex': {'hook_trust': {'status': 'trusted'}}}}
PID, OTHER = 'a' * 24, 'b' * 24


class StandIn:
    """The chat's program: runs until it is told to end, and remembers how it was asked to."""

    def __init__(self, command, cwd=None, env=None, *, stubborn=False):
        self.command, self.cwd, self.env = command, cwd, env
        self.code, self.asked, self.stubborn = None, [], stubborn

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired(self.command, timeout)
        return self.code

    def terminate(self):
        self.asked.append('terminate')
        if not self.stubborn:
            self.code = -15

    def kill(self):
        self.asked.append('kill')
        self.code = -9


class Starter:
    """Stands in for starting a program: keeps every chat it was asked to start."""

    def __init__(self, **how):
        self.started, self.how = [], how

    def __call__(self, command, cwd=None, env=None):
        chat = StandIn(command, cwd, env, **self.how)
        self.started.append(chat)
        return chat


def until(test, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.01)
    return False


def runs(**more):
    starter = Starter(**more.pop('how', {}))
    options = {'popen': starter, 'poll': 0.01, 'grace': 0.05}
    options.update(more)
    return catch_up.Runs(**options), starter


def state_of(found, project=PID):
    return (found.view(project) or {}).get('state')


# ---------------------------------------------------------------- the command line and the instruction
BYPASS = ('dangerously', 'bypass', 'skip-permissions', 'acceptEdits', 'dontAsk', '--yolo', '--full-auto', 'danger-full-access',
          'workspace-write', '--add-dir')


def test_claude_code_runs_in_print_mode_with_only_the_memory_tools_and_a_turn_limit():
    line = catch_up.command('claude-code', '/somewhere/claude')
    assert line[:3] == ['/somewhere/claude', '-p', catch_up.instruction()]
    options = line[3:]
    assert not [part for part in options if any(word in part for word in BYPASS)], options
    allowed = options[options.index('--allowedTools') + 1].split(',')
    assert allowed and all(tool.startswith('mcp__project-memory') for tool in allowed), 'only the Project Memory memory tools'
    assert int(options[options.index('--max-turns') + 1]) == catch_up.MAX_TURNS > 0
    # no permission mode is named (their names differ between versions of the app): in print mode nobody can answer
    # a permission question, so whatever is not on the allow-list is refused
    assert '--permission-mode' not in options and '--permission-prompts' not in options
    assert set(options[::2]) == {'--max-turns', '--allowedTools', '--disallowedTools'}, 'only options every version knows'
    refused = options[options.index('--disallowedTools') + 1].split(',')
    assert {'Bash', 'Edit', 'Write'} <= set(refused), 'nothing that changes a project file'
    assert '--model' not in options and '-m' not in options, 'the app\'s default model: the chat has to judge notes'


def test_codex_runs_exec_in_its_read_only_sandbox_on_its_default_model():
    line = catch_up.command('codex', '/somewhere/codex')
    assert line[:4] == ['/somewhere/codex', 'exec', '-s', 'read-only'] and line[-1] == catch_up.instruction()
    options = line[1:-1]
    assert not [part for part in options if any(word in part for word in BYPASS)], options
    assert not [part for part in options if 'model' in part], 'no model and no effort is picked'


def test_no_other_app_has_a_command_line_chat():
    for host in ('cowork', 'openclaw', 'cursor', ''):
        with pytest.raises(ValueError):
            catch_up.command(host, '/somewhere/app')


def test_the_instruction_says_what_the_brief_asks_in_one_plain_line():
    noon = time.mktime((2026, 12, 23, 23, 50, 0, 0, 0, -1))
    text = catch_up.instruction(now=noon)
    assert text.startswith('[Project Memory catch-up] ')
    assert 'began at 23:50 and is ended from outside at 00:20' in text          # a chat has no clock of its own
    for needed in ('catch-up for this project', 'capture this request', 'memory_task_lease', 'memory_prepare_context once',
                   'memory_consolidation_queue', 'source set to history', 'saved_already', 'memory_consolidation_disposition', 'decide_with',
                   'rejected for what is not worth keeping', 'can be understood on its own', 'next_groups', 'review.room',
                   'Never accept a proposal', 'change no project file', 'Go by the time in the reply', 'consolidation deferred'):
        assert needed in text, needed
    # handed to the app as one argument: nothing a command line could read as its own, on either system
    assert not [c for c in '"\'%&|<>^!`$\\\n\r\t' if c in text]
    assert '\u2014' not in text and text.isascii() and len(text) < 4000
    assert catch_up.RUN_SECONDS == 30 * 60


def test_the_chat_gets_the_programs_folder_first_on_its_path():
    cli = os.path.join(os.path.abspath(os.sep), 'apps', 'bin', 'claude')
    env = catch_up.chat_env(cli, {'PATH': os.pathsep.join(['one', 'two']), 'HOME': 'home'})
    assert env['PATH'].split(os.pathsep) == [os.path.dirname(cli), 'one', 'two'] and env['HOME'] == 'home'
    again = catch_up.chat_env(cli, env)
    assert again['PATH'] == env['PATH'], 'never added twice'


# ---------------------------------------------------------------- which app, and when none
def finder(found):
    asked = []

    def find(host, loc=None, app=None):
        asked.append(host)
        return found.get(host)
    find.asked = asked
    return find



def test_a_catch_up_chat_is_never_handed_an_api_key():
    """8.0.1: the chat runs on the app as the person is signed in to it; a pay-per-use key set where the panel runs
    stays out of the chat's environment."""
    base = {'PATH': 'one', 'HOME': 'home', 'ANTHROPIC_API_KEY': 'k', 'ANTHROPIC_AUTH_TOKEN': 't', 'OPENAI_API_KEY': 'k',
            'CODEX_API_KEY': 'k', 'CLAUDE_CODE_USE_BEDROCK': '1', 'CLAUDE_CODE_USE_VERTEX': '1', 'AZURE_OPENAI_API_KEY': 'k'}
    env = catch_up.chat_env(os.path.join('folder', 'claude'), base)
    assert not [name for name in env if 'KEY' in name or 'TOKEN' in name or 'BEDROCK' in name or 'VERTEX' in name]
    assert env['HOME'] == 'home'
    assert set(base) - set(env) == set(catch_up.API_KEY_NAMES)       # the caller's own mapping is left as it was
    assert 'ANTHROPIC_API_KEY' in base

def test_the_plan_names_an_app_the_project_already_uses_and_can_save_with():
    find = finder({'claude-code': '/bin/claude', 'codex': '/bin/codex'})
    plan = catch_up.plan(TRUSTED, ['codex', 'claude-code', 'cowork'], {'claude-code': True}, find=find)
    assert plan['can'] is True and plan['app'] == 'claude-code' and plan['minutes'] == 30 and plan['reason'] is None
    assert [(row['app'], row['name'], row['ready']) for row in plan['apps']] == [('claude-code', 'Claude Code', True),
                                                                                 ('codex', 'Codex', True)]
    public = catch_up.public_plan(plan)
    assert all(set(row) == {'app', 'name', 'ready', 'reason'} for row in public['apps']), 'no program path for the page'
    assert '/bin/claude' not in str(public)


def test_claude_code_without_its_saving_switch_and_codex_without_its_hooks_are_not_run():
    find = finder({'claude-code': '/bin/claude', 'codex': '/bin/codex'})
    plan = catch_up.plan(TRUSTED, ['codex', 'claude-code'], {'claude-code': False}, find=find)
    assert plan['can'] is True and plan['app'] == 'codex'
    claude = plan['apps'][0]
    assert claude['ready'] is False and 'may not save without asking' in claude['reason']
    assert find.asked == ['codex'], 'a program is only looked for when its app could save here'
    plan = catch_up.plan({}, ['codex'], {}, find=find)
    assert plan['can'] is False and plan['app'] is None
    assert 'allow the Project Memory hooks' in plan['reason'] and catch_up.GRADUALLY in plan['reason']


def test_with_no_command_line_program_it_says_chats_clear_the_notes_gradually():
    plan = catch_up.plan(TRUSTED, ['claude-code', 'codex'], {'claude-code': True}, find=finder({}))
    assert plan['can'] is False and plan['app'] is None
    assert "Claude Code's command line program was not found on this computer." in plan['reason']
    assert "Codex's command line program was not found on this computer." in plan['reason']
    assert plan['reason'].endswith(catch_up.GRADUALLY) and 'a few at a time' in catch_up.GRADUALLY


def test_a_project_of_another_app_is_never_opened_with_claude_code_or_codex():
    find = finder({'claude-code': '/bin/claude', 'codex': '/bin/codex'})
    for hosts, named in ((['cowork'], 'Cowork'), (['openclaw'], 'another app'), ([], 'an app')):
        plan = catch_up.plan(TRUSTED, hosts, {'claude-code': True, 'cowork': True}, find=find)
        assert plan['can'] is False and plan['apps'] == [] and plan['app'] is None, hosts
        assert named in plan['reason'] and catch_up.GRADUALLY in plan['reason']
    assert find.asked == [], 'no program is even looked for'
    # set up for Codex only: Claude Code is not offered, whatever is installed
    plan = catch_up.plan(TRUSTED, ['codex'], {'claude-code': True}, find=find)
    assert [row['app'] for row in plan['apps']] == ['codex'] and find.asked == ['codex']


def test_a_program_setups_own_detection_found_is_used_for_claude_code(tmp_path):
    program = tmp_path / 'claude.exe'
    program.write_text('stand-in')

    class Found:
        location = str(program)
    asked = []

    def detect():
        asked.append(1)
        return {'claude-code': Found()}
    plan = catch_up.plan({}, ['claude-code'], {'claude-code': True}, find=finder({}), detect=detect)
    assert plan['can'] is True and plan['apps'][0]['cli'] == str(program) and asked == [1], 'asked once'

    def broken():
        raise OSError('no detection here')
    assert catch_up.plan({}, ['claude-code'], {'claude-code': True}, find=finder({}), detect=broken)['can'] is False


# ---------------------------------------------------------------- never while Setup changes things, never read-only
def test_setup_installing_updating_or_going_back_counts_as_busy(tmp_path):
    assert catch_up.setup_running({'operation': {'mode': 'install', 'state': 'running'}}) is True
    assert catch_up.setup_running({'operation': {'mode': 'uninstall', 'state': 'running'}}) is True
    assert catch_up.setup_running({'rollback': {'state': 'running'}}) is True
    for quiet in ({}, None, {'operation': {'state': 'paused'}}, {'operation': {'state': 'ready_for_host_activation'}},
                  {'operation': 'running'}, {'rollback': {'state': 'complete'}}):
        assert catch_up.setup_running(quiet) is False, quiet
    data = tmp_path.resolve() / 'data'
    data.mkdir()
    assert catch_up.setup_holds_lock(data) is False
    with setup_lock(data / 'batch'):
        assert catch_up.setup_holds_lock(data) is True, 'a whole Setup run holds this one'
    with setup_lock(data):
        assert catch_up.setup_holds_lock(data) is True
    assert catch_up.setup_holds_lock(data) is False
    (data / 'installation.json').write_text('{"operation": {"state": "running", "mode": "install"}}')
    assert catch_up.setup_running(catch_up.read_state(data)) is True
    (data / 'installation.json').write_text('not json')
    assert catch_up.read_state(data) == {} and catch_up.read_state(tmp_path / 'nowhere') == {}


def test_a_project_that_is_read_only_here_gets_its_plain_reason():
    reason = catch_up.read_only_reason
    assert reason('here', True, 'Tide Notes', '8.0.1') is None
    assert 'moved to another computer' in reason('moved_out', False, 'Tide Notes', '8.0.1')
    assert 'copy of a memory from somewhere else' in reason('copied', False, 'Tide Notes', '8.0.1')
    assert 'copy of a memory from somewhere else' in reason('other_computer', False, 'Tide Notes', '8.0.1')
    assert 'cannot be read' in reason('missing', False, 'Tide Notes', '8.0.1')
    assert reason('here', False, 'Tide Notes', '8.0.1') == 'Update Tide Notes to 8.0.1 in Project Memory Setup first.'


# ---------------------------------------------------------------- the numbers
TIDY = {'days': 7, 'learned': {'promoted': 4, 'proposed': 1, 'records': 5}, 'passes': [], 'passes_in_days': 2,
        'notes_decided_in_days': 20, 'proposals_waiting': 3, 'proposals_max': 20,
        'waiting': {'ready': True, 'notes_waiting': 60, 'groups': 80, 'dealt_with': 20,
                    'waiting_by_field': {'user_constraints': 20, 'evidence': 30, 'open_questions': 10}},
        'nothing_learned': False}


def test_progress_is_counted_from_the_engines_numbers_before_and_now():
    before = catch_up.numbers(TIDY)
    assert before == {'saved': 4, 'proposed': 1, 'notes_waiting': 60, 'proposals_waiting': 3, 'proposals_max': 20}
    later = dict(TIDY, learned={'promoted': 16, 'proposed': 6, 'records': 22}, proposals_waiting=8,
                 waiting=dict(TIDY['waiting'], notes_waiting=41))
    assert catch_up.progress(before, catch_up.numbers(later)) == {
        'notes_waiting': 41, 'notes_waiting_before': 60, 'saved': 12, 'proposed': 5, 'review_room': 12}
    assert catch_up.progress(before, before) == {'notes_waiting': 60, 'notes_waiting_before': 60, 'saved': 0, 'proposed': 0,
                                                 'review_room': 17}
    # a week's window moving on can make a count fall: never shown as a negative
    fewer = dict(TIDY, learned={'promoted': 1, 'proposed': 0, 'records': 1})
    assert catch_up.progress(before, catch_up.numbers(fewer))['saved'] == 0


def test_numbers_that_cannot_be_read_stay_unknown_and_carry_no_text():
    assert catch_up.numbers(None) is None and catch_up.numbers('tidy') is None
    waiting = catch_up.numbers(dict(TIDY, waiting={'ready': False}))
    assert waiting['notes_waiting'] is None and waiting['saved'] == 4
    odd = catch_up.numbers({'learned': {'promoted': 'Never deploy on a Friday', 'proposed': -1}, 'waiting': {'ready': True,
                           'notes_waiting': True}})
    assert odd == {'saved': None, 'proposed': None, 'notes_waiting': None, 'proposals_waiting': None, 'proposals_max': None}
    blank = catch_up.progress(None, None)
    assert blank == {'notes_waiting': None, 'notes_waiting_before': None, 'saved': None, 'proposed': None, 'review_room': None}


# ---------------------------------------------------------------- one chat, its time limit, Stop
def test_a_chat_is_started_in_the_projects_folder_and_ends_by_itself(tmp_path):
    found, starter = runs()
    before = catch_up.numbers(TIDY)
    view = found.start(PID, tmp_path, 'claude-code', '/apps/bin/claude', before=before)
    chat = starter.started[0]
    assert chat.command == catch_up.command('claude-code', '/apps/bin/claude') and chat.cwd == str(tmp_path)
    assert chat.env['PATH'].split(os.pathsep)[0] == os.path.dirname(os.path.abspath('/apps/bin/claude'))
    assert view['state'] == 'running' and view['app'] == 'claude-code' and view['app_name'] == 'Claude Code'
    assert view['limit_seconds'] == catch_up.RUN_SECONDS and view['before'] == before and view['ended_ms'] is None
    assert view['progress']['saved'] == 0 and view['progress']['notes_waiting'] == 60
    assert found.running() == PID
    chat.code = 0
    assert until(lambda: state_of(found) == 'done')
    done = found.view(PID)
    assert done['exit_code'] == 0 and done['ended_ms'] >= done['started_ms'] and chat.asked == [], 'it ended by itself'
    assert found.running() is None


def test_a_chat_that_ends_with_an_error_is_failed_and_says_its_code(tmp_path):
    found, starter = runs()
    found.start(PID, tmp_path, 'codex', '/apps/bin/codex')
    starter.started[0].code = 2
    assert until(lambda: state_of(found) == 'failed')
    assert found.view(PID)['exit_code'] == 2 and found.running() is None


def test_one_project_at_a_time(tmp_path):
    found, starter = runs()
    found.start(PID, tmp_path, 'claude-code', '/apps/bin/claude')
    with pytest.raises(catch_up.Busy) as refused:
        found.start(OTHER, tmp_path, 'claude-code', '/apps/bin/claude')
    assert refused.value.project == PID and len(starter.started) == 1, 'no second program was started'
    with pytest.raises(catch_up.Busy):
        found.start(PID, tmp_path, 'claude-code', '/apps/bin/claude')
    assert found.view(OTHER) is None
    found.stop(PID, wait=2.0)
    assert state_of(found) == 'stopped'
    found.start(OTHER, tmp_path, 'codex', '/apps/bin/codex')
    assert found.running() == OTHER and state_of(found) == 'stopped', 'the last run of a project stays to be read'
    found.close(wait=2.0)


def test_stop_ends_the_program_asked_first_then_for_good(tmp_path):
    found, starter = runs()
    found.start(PID, tmp_path, 'claude-code', '/apps/bin/claude')
    view = found.stop(PID, wait=2.0)
    assert view['state'] == 'stopped' and starter.started[0].asked == ['terminate'] and found.running() is None
    assert found.stop(PID)['state'] == 'stopped', 'stopping again changes nothing'
    assert found.stop(OTHER) is None, 'no chat of that project'
    # a program that does not listen is ended for good after the grace time
    found, starter = runs(how={'stubborn': True})
    found.start(PID, tmp_path, 'claude-code', '/apps/bin/claude')
    assert found.stop(PID)['state'] == 'stopping', 'the answer does not wait for the program'
    assert until(lambda: state_of(found) == 'stopped')
    assert starter.started[0].asked == ['terminate', 'kill'] and starter.started[0].code == -9


def test_the_time_limit_stops_the_program_after_thirty_minutes(tmp_path):
    now = {'t': 1000.0}
    found, starter = runs(clock=lambda: now['t'])
    found.start(PID, tmp_path, 'claude-code', '/apps/bin/claude')
    assert found.view(PID)['limit_seconds'] == 1800
    now['t'] += 1799
    time.sleep(0.1)
    assert state_of(found) == 'running' and found.view(PID)['seconds'] == 1799
    now['t'] += 1
    assert until(lambda: state_of(found) == 'timed_out')
    assert starter.started[0].asked == ['terminate'] and found.running() is None


def test_a_chat_ends_when_setup_starts_changing_things(tmp_path):
    setup = {'busy': False, 'asked': 0}

    def busy():
        setup['asked'] += 1
        return setup['busy']
    found, starter = runs(busy=busy, busy_every=0.02)
    found.start(PID, tmp_path, 'claude-code', '/apps/bin/claude')
    assert until(lambda: setup['asked'] >= 2) and state_of(found) == 'running'
    setup['busy'] = True
    assert until(lambda: state_of(found) == 'setup_started')
    assert starter.started[0].asked == ['terminate']

    def broken():
        raise OSError('the state file is being written')
    found, starter = runs(busy=broken, busy_every=0.01)
    found.start(PID, tmp_path, 'claude-code', '/apps/bin/claude')
    time.sleep(0.15)
    assert state_of(found) == 'running', 'a question that cannot be answered ends nothing'
    found.close(wait=2.0)
    assert state_of(found) == 'panel_closed' and starter.started[0].asked == ['terminate']


def test_a_program_that_cannot_be_started_leaves_nothing_running(tmp_path):
    def refuse(command, cwd=None, env=None):
        raise FileNotFoundError('no such program')
    found = catch_up.Runs(popen=refuse)
    with pytest.raises(OSError):
        found.start(PID, tmp_path, 'claude-code', '/apps/bin/claude')
    assert found.running() is None and found.view(PID) is None
    found.close()


def test_the_numbers_are_read_while_it_runs_and_once_more_after_it_ended(tmp_path):
    now = {'t': 50.0}
    found, starter = runs(clock=lambda: now['t'])
    assert found.wants_numbers(PID, 15) is False, 'no run: nothing to read'
    before = catch_up.numbers(TIDY)
    found.start(PID, tmp_path, 'claude-code', '/apps/bin/claude', before=before)
    assert found.wants_numbers(PID, 15) is True
    later = catch_up.numbers(dict(TIDY, learned={'promoted': 9, 'proposed': 2, 'records': 11}))
    found.note(PID, later)
    assert found.wants_numbers(PID, 15) is False
    now['t'] += 15
    assert found.wants_numbers(PID, 15) is True
    assert found.view(PID)['progress']['saved'] == 5 and found.view(PID)['progress']['proposed'] == 1
    found.note(PID, None)
    assert found.view(PID)['now'] == later, 'numbers that could not be read keep the last ones'
    starter.started[0].code = 0
    assert until(lambda: state_of(found) == 'done')
    assert found.wants_numbers(PID, 15) is True
    found.note(PID, later, final=True)
    assert found.wants_numbers(PID, 15) is False


def test_the_view_is_numbers_times_and_closed_codes(tmp_path):
    found, _ = runs()
    found.start(PID, tmp_path, 'codex', '/apps/bin/codex', before=catch_up.numbers(TIDY))
    view = found.view(PID)
    assert set(view) == {'project', 'app', 'app_name', 'state', 'started_ms', 'ended_ms', 'seconds', 'limit_seconds',
                         'exit_code', 'error', 'before', 'now', 'progress'}
    assert str(tmp_path) not in str(view) and catch_up.instruction() not in str(view) and '/apps/bin/codex' not in str(view)
    found.close(wait=2.0)


# ---------------------------------------------------------------- a real program (this Python, sleeping)
def test_a_real_program_starts_without_a_window_and_is_ended(tmp_path):
    process = catch_up.open_chat([sys.executable, '-c', 'import time; time.sleep(120)'], cwd=tmp_path, env=dict(os.environ))
    try:
        assert process.pm_own_group is True and process.poll() is None
        assert process.stdin is None and process.stdout is None and process.stderr is None, 'nothing the chat says is read'
        started = time.monotonic()
        catch_up.end_process(process, grace=5.0)
        assert process.poll() is not None and time.monotonic() - started < 20
    finally:
        if process.poll() is None:
            process.kill()


def test_stop_ends_a_real_program_through_the_runner(tmp_path):
    def sleeper(command, cwd=None, env=None):
        return catch_up.open_chat([sys.executable, '-c', 'import time; time.sleep(120)'], cwd=cwd, env=env)
    found = catch_up.Runs(popen=sleeper, poll=0.02, grace=5.0)
    found.start(PID, tmp_path, 'claude-code', sys.executable)
    assert found.running() == PID
    view = found.stop(PID, wait=20.0)
    assert view['state'] == 'stopped' and found.running() is None
    assert not [t for t in threading.enumerate() if t.name == 'pm-catch-up' and t.is_alive()]
