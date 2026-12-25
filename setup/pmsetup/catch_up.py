# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.1: the control panel's Catch up button, Setup's half.

A tidy-up pass sorts the notes of its own chat. Notes of chats that ended without saving them wait in a list the
engine keeps for the whole project, grouped when they say the same thing. Any chat of the project can take a few,
restate them in its own checkpoint and save them through a normal pass, so the list empties a little at a time.
The Catch up button on a project's page runs ONE chat that does nothing else, so a long list clears in one sitting.

How: the way Setup runs a check chat (check_all.py). An app the project already uses is started through its own
command line program, without a window, in the project's folder, with one fixed instruction. Only Claude Code and
Codex have a command line. The chat uses the person's own plan of that app while it runs, which the button says
before it starts.

What it never does:
- It never uses a bypass or skip-permission option and names no permission mode at all (their names differ between
  versions of the app). Claude Code runs in print mode, where nobody can answer a permission question, so what is
  not allowed is refused: the allow-list holds the Project Memory memory tools only, the tools that change files
  or run commands are refused by name (a refusal wins over anything the person's own settings allow), and the
  chat has a turn limit. Codex runs `exec` in its read-only sandbox. Both use the app's default model.
- It never runs a second chat while one runs (one project at a time), never an app the project is not set up for,
  never a project that is read-only here, and never while Setup installs, updates, removes or goes back.
- It never runs longer than RUN_SECONDS: then the chat's program is stopped, as by Stop. A tidy-up pass left open
  in that chat belongs to that chat only and blocks nothing else.
- It never reads what the chat said: the program's output goes nowhere. Progress is numbers the engine counts
  (notes waiting, records saved, records proposed), read by the panel before and while the chat runs.

The program that starts the chat can be replaced (Runs(popen=...)), so the mechanics are tested with a stand-in:
no test starts a real AI app.
"""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path

from . import check_all
from .finish_steps import SHORT

RUN_SECONDS = 30 * 60           # one run's time limit
# Claude Code's own limit on the chat's steps: far more than fit into the time limit, so the time limit is what ends
# a long run, and a chat that lost its panel (the panel was ended by force) still ends by itself.
MAX_TURNS = 600
STOP_GRACE_SECONDS = 5.0        # asked to stop first; stopped for good after this
POLL_SECONDS = 0.5
SETUP_CHECK_SECONDS = 10.0
STATE_MAX_BYTES = 16 * 1024 * 1024
APPS = ('claude-code', 'codex')                               # the apps with a command line, in the order offered
MEMORY_TOOLS = 'mcp__project-memory,mcp__project-memory__*'   # every tool of the server named project-memory
FILE_TOOLS = 'Bash,Edit,Write,NotebookEdit'                   # refused by name, whatever the person's settings allow
RUNNING, STOPPING = 'running', 'stopping'
ENDED = ('done', 'failed', 'stopped', 'timed_out', 'setup_started', 'panel_closed',
         'switched_off', 'hours_over', 'on_battery', 'chat_working', 'watcher_stopped')      # 8.3.0: evening sorting's
GRADUALLY = 'Chats in this project clear the waiting notes a few at a time as they work.'

# The one instruction the chat gets. Shipping text: plain words, one line, and no character a command line could
# read as its own (quotes, percent signs, line ends), since it is handed to the app as one argument.
BY_BUTTON = 'started by its owner from the control panel'
BY_EVENING = 'started by evening sorting, which its owner switched on in the control panel'
INSTRUCTION = (
    '[Project Memory catch-up] This is a Project Memory catch-up for this project, {started}. Notes from earlier chats of this project never became lasting memory and wait in a list. Your '
    'only job is to work through that list. Use only the Project Memory memory tools, change no project file and '
    'start no other work. First search memory once, capture this request and save a first checkpoint, as the rules '
    'of this project say. Then claim the task of this chat with memory_task_lease (action claim) and call '
    'memory_prepare_context once with its task_fence. '
    'Read the first page of the list with memory_consolidation_queue, with source set to history, limit 20 and your current '
    'active_request_ref. saved_already beside a note names what the project has saved closest to it. '
    'Then decide every note of the page and send all decisions in one call of memory_consolidation_disposition, in the form '
    'the reply names under decide_with: rejected for what is not worth keeping, superseded for what the project has already '
    'or what is over, promote for a fact that will still matter next month (a step) or work still owed (a task), propose for '
    'a standing instruction of the person (a constraint) or what they decided (a decision). Write each record so that it can '
    'be understood on its own. Notes that say the same go into one record. The engine does the rest itself: you copy no '
    'text, write no checkpoint and run no pass. '
    'The reply brings the next notes (next_groups), the active_request_ref for the next call and the time of day. Decide '
    'those in the same way, call after call, without asking and without a word in between. '
    'Go by the time in the reply, never by a feeling: this run began at {begin} and is ended from outside at {end}. Stop only '
    'when next_groups is empty or the time is within a minute of {end}. When review.room is 0 the Review of the person is '
    'full: the engine leaves proposals in the list for later. Never accept a proposal: accepting is for the person alone. '
    'When you stop, complete the request with consolidation deferred and answer with numbers only: calls, saved, proposed, dropped.')


def instruction(seconds=RUN_SECONDS, *, evening=False, now=None):
    now = time.time() if now is None else now
    clock = lambda at: time.strftime('%H:%M', time.localtime(at))  # noqa: E731
    return INSTRUCTION.format(started=BY_EVENING if evening else BY_BUTTON, begin=clock(now), end=clock(now + int(seconds)))


@contextlib.contextmanager
def only_one(data):
    """8.3.0: one sorting chat on this computer at a time, the control panel's or the evening's. SetupError when one runs;
    the hold ends with the program that has it."""
    from .system import setup_lock
    with setup_lock(Path(data) / 'watch' / 'sorting'):
        yield


def runs_elsewhere(data):
    """True while another program of Project Memory runs a sorting chat (for the panel: the evening's)."""
    from .system import SetupError
    try:
        with only_one(data):
            return False
    except (SetupError, OSError):
        return True


def command(host, cli, words=None):
    """The chat's command line. Never a bypass or skip-permission option, and no model is picked: the chat has to
    judge notes, so it runs on the app's default model. Claude Code: print mode with the memory tools allowed, the
    file and command tools refused by name and a turn limit; only options every version of the app knows. Codex:
    exec in its read-only sandbox."""
    words = words or instruction()
    if host == 'claude-code':
        return [cli, '-p', words, '--max-turns', str(MAX_TURNS), '--allowedTools', MEMORY_TOOLS,
                '--disallowedTools', FILE_TOOLS]
    if host == 'codex':
        return [cli, 'exec', '-s', 'read-only', '--skip-git-repo-check', words]
    raise ValueError('No command line chat for ' + str(host))


# A catch-up runs on the app as the person is signed in to it, as when they open a chat themselves. A key for a
# pay-per-use API that happens to be set where the panel runs is never handed to the chat, so a catch-up can never
# be billed to one.
API_KEY_NAMES = ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX',
                 'OPENAI_API_KEY', 'CODEX_API_KEY', 'AZURE_OPENAI_API_KEY')


def chat_env(cli, base=None):
    """The chat's environment: the panel's own, with the program's folder first on PATH (an app started from the
    desktop has a short PATH, and a command line program often starts a helper that sits beside it), and without
    any API key (API_KEY_NAMES)."""
    env = dict(os.environ if base is None else base)
    for name in API_KEY_NAMES:
        env.pop(name, None)
    folder = os.path.dirname(os.path.abspath(str(cli)))
    parts = [p for p in env.get('PATH', '').split(os.pathsep) if p]
    if folder not in parts:
        env['PATH'] = os.pathsep.join([folder] + parts)
    return env


# ---------------------------------------------------------------- may it run, and with which app
def setup_running(state):
    """True while Setup's own record says an install, update, removal or Go back is under way."""
    if not isinstance(state, dict):
        return False
    for key in ('operation', 'rollback'):
        item = state.get(key)
        if isinstance(item, dict) and item.get('state') == 'running':
            return True
    return False


def setup_holds_lock(data):
    """True while a Setup run holds one of its locks (the long one of a whole run, or the short one of a change)."""
    from .system import SetupError, setup_lock
    for folder in (Path(data) / 'batch', Path(data)):
        try:
            with setup_lock(folder):
                pass
        except SetupError as error:
            if error.code == 'SETUP_BUSY':
                return True
        except OSError:
            continue
    return False


def read_state(data):
    """Setup's state file read plainly (no lock, no engine): only for the question whether Setup is changing things
    while a chat runs. Anything unreadable is an empty state."""
    path = Path(data) / 'installation.json'
    try:
        if path.is_symlink() or path.stat().st_size > STATE_MAX_BYTES:
            return {}
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def read_only_reason(card_state, writable, name, version):
    """Why this project's notes cannot be saved from this computer, in plain words, or None when they can."""
    if card_state == 'moved_out':
        return name + ' moved to another computer and is read-only here, so a chat here could save nothing.'
    if card_state in ('copied', 'other_computer'):
        return 'This folder holds a copy of a memory from somewhere else. It is read-only here, so a chat here could save nothing.'
    if card_state != 'here':
        return 'The memory of ' + name + ' cannot be read on this computer just now.'
    if not writable:
        return 'Update ' + name + ' to ' + str(version) + ' in Project Memory Setup first.'
    return None


def apps(state, hosts, grants, *, find=None, loc=None, detect=None):
    """Each app of this project that has a command line, ready or with the plain reason why not. Only the project's
    own apps: a project set up for another app is never opened with Claude Code or Codex from here. `detect()` gives
    the apps Setup finds on this computer ({app: Host}); it is asked once, and only when a program is looked for."""
    find = find or check_all.find_cli
    known = []

    def detected(host):
        if not known:
            try:
                known.append(dict(detect() or {}) if detect is not None else {})
            except Exception:  # noqa: BLE001 - nothing detected: the usual places are still looked in
                known.append({})
        return known[0].get(host)
    out = []
    for host in APPS:
        if host not in (hosts or ()):
            continue
        row = {'app': host, 'name': SHORT[host], 'ready': False, 'reason': None, 'cli': None}
        if host == 'claude-code' and not (grants or {}).get('claude-code'):
            row['reason'] = ('Claude Code may not save without asking in this project, so a chat started from here could '
                             'save nothing. Turn it on in Project Memory Setup (Claude Code saving).')
        elif host == 'codex' and not check_all.codex_hooks_allowed(state):
            row['reason'] = ('Codex needs you to allow the Project Memory hooks first: choose Allow Project Memory in '
                             'Setup (or type /hooks in Codex).')
        else:
            try:
                cli = find(host, loc=loc, app=detected(host))
            except Exception:  # noqa: BLE001 - a program that cannot be looked for is a program not found
                cli = None
            if not cli and host == 'claude-code':
                # where Setup's own detection found Claude Code's program (on Windows it has its own places)
                place = getattr(detected(host), 'location', '') or ''
                cli = place if place and os.path.isfile(place) else None
            if cli:
                row.update(ready=True, cli=str(cli))
            else:
                row['reason'] = SHORT[host] + "'s command line program was not found on this computer."
        out.append(row)
    return out


def plan(state, hosts, grants, *, find=None, loc=None, detect=None):
    """What a start would do: {'can', 'app', 'apps', 'reason', 'minutes'}. `app` is the first app that is ready;
    `reason` says why nothing can be run and that chats clear the notes gradually anyway."""
    rows = apps(state, hosts, grants, find=find, loc=loc, detect=detect)
    ready = [row for row in rows if row['ready']]
    out = {'can': bool(ready), 'app': ready[0]['app'] if ready else None, 'apps': rows, 'reason': None,
           'minutes': RUN_SECONDS // 60}
    if not rows:
        others = [SHORT.get(h, 'another app') for h in (hosts or ()) if h not in APPS]
        named = ' and '.join(dict.fromkeys(others)) or 'an app'
        out['reason'] = ('This project is used from ' + named + ' only, and a chat can be started from here only '
                         'with Claude Code or Codex. ' + GRADUALLY)
    elif not ready:
        out['reason'] = ' '.join(row['reason'] for row in rows) + ' ' + GRADUALLY
    return out


def public_plan(found):
    """The plan as the page gets it: no folder or program path."""
    return dict(found, apps=[{k: row[k] for k in ('app', 'name', 'ready', 'reason')} for row in found['apps']])


# ---------------------------------------------------------------- the numbers
def numbers(tidy):
    """The numbers progress is counted from, out of the engine's tidy-up data for the panel (or None when it could
    not be read): records passes saved and proposed in its window of days, notes waiting, room in Review."""
    if not isinstance(tidy, dict):
        return None
    learned = tidy.get('learned') if isinstance(tidy.get('learned'), dict) else {}
    waiting = tidy.get('waiting') if isinstance(tidy.get('waiting'), dict) else {}
    count = lambda value: value if type(value) is int and value >= 0 else None  # noqa: E731
    return {'saved': count(learned.get('promoted')), 'proposed': count(learned.get('proposed')),
            'notes_waiting': count(waiting.get('notes_waiting')) if waiting.get('ready') is True else None,
            'proposals_waiting': count(tidy.get('proposals_waiting')), 'proposals_max': count(tidy.get('proposals_max'))}


def progress(before, now):
    """What changed since the run began: saved and proposed are the records made since, notes_waiting what waits
    now (with what waited before). A number that could not be read stays None."""
    before, now = before or {}, now or before or {}
    since = lambda key: (max(0, now[key] - before[key])  # noqa: E731
                         if type(now.get(key)) is int and type(before.get(key)) is int else None)
    room = (max(0, now['proposals_max'] - now['proposals_waiting'])
            if type(now.get('proposals_max')) is int and type(now.get('proposals_waiting')) is int else None)
    return {'notes_waiting': now.get('notes_waiting'), 'notes_waiting_before': before.get('notes_waiting'),
            'saved': since('saved'), 'proposed': since('proposed'), 'review_room': room}


# ---------------------------------------------------------------- the chat's program
def open_chat(command_line, *, cwd, env=None):
    """Start the chat's program without a window and with nothing to read or write, as the head of a process group
    of its own, so Stop can end it together with what it started."""
    options = {'cwd': str(cwd), 'env': env, 'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL,
               'stderr': subprocess.DEVNULL}
    if os.name == 'nt':
        options['creationflags'] = (getattr(subprocess, 'CREATE_NO_WINDOW', 0x8000000)
                                    | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200))
    else:
        options['start_new_session'] = True
    process = subprocess.Popen([str(part) for part in command_line], **options)
    process.pm_own_group = True
    return process


def end_process(process, grace=STOP_GRACE_SECONDS):
    """End the chat's program and whatever it started: asked to stop first, stopped for good after `grace` seconds.
    Only a program open_chat started is ended as a group; any other (a stand-in) through its own terminate and kill."""
    own = getattr(process, 'pm_own_group', False) is True and type(getattr(process, 'pid', None)) is int
    if process.poll() is None:
        try:
            if not own:
                process.terminate()
            elif os.name == 'nt':
                # no group signal reaches a program without a console: its whole tree is ended by its number
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0x8000000))
            else:
                os.killpg(process.pid, signal.SIGTERM)
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
    try:
        if not own or os.name == 'nt':
            if process.poll() is None:
                process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)      # what the program started may outlive it: the group goes
    except OSError:
        pass
    try:
        process.wait(timeout=grace)
    except (subprocess.TimeoutExpired, OSError):
        pass


class Busy(Exception):
    """A chat is running already: one project at a time."""

    def __init__(self, project):
        super().__init__('A catch-up is running already.')
        self.project = project


class Run:
    """One catch-up chat: who, since when, how it ended. Numbers, times and closed codes only."""

    def __init__(self, project, app, before, started, limit):
        self.project, self.app = project, app
        self.before, self.now = before, before
        self.started, self.limit = started, limit
        self.started_ms = int(time.time() * 1000)
        self.ended_ms = None
        self.state = RUNNING
        self.exit_code = None
        self.error = None                # the kind of error when the program could not be started
        self.final = False               # the numbers were read once more after it ended
        self.numbers_at = None
        self.halt = threading.Event()
        self.reason = None               # why it is being stopped: stopped, panel_closed
        self.process = None
        self.thread = None
        self.held = None                 # 8.3.0: the hold that lets one sorting chat run on this computer


class Runs:
    """The one catch-up chat a panel may run at a time, and the last one that ended for each project.
    popen(command, cwd=..., env=...) starts the chat's program (open_chat unless a stand-in is given); busy() is
    asked every few seconds whether Setup started changing things, which ends the chat. hold() (8.3.0) gives the hold
    that is kept while a chat runs (only_one), so the panel and the evening never run one each."""

    def __init__(self, *, popen=None, clock=time.monotonic, seconds=RUN_SECONDS, poll=POLL_SECONDS, busy=None,
                 grace=STOP_GRACE_SECONDS, busy_every=SETUP_CHECK_SECONDS, hold=None):
        self.popen, self.hold = popen or open_chat, hold
        self.clock, self.seconds, self.poll, self.busy = clock, seconds, poll, busy
        self.grace, self.busy_every = grace, busy_every
        self.lock = threading.Lock()
        self.current = None
        self.last = {}

    def running(self):
        """The project whose chat runs now, or None."""
        with self.lock:
            run = self.current
            return run.project if run is not None and run.state in (RUNNING, STOPPING) else None

    def pid(self, project):
        """The number of the program that runs this project's chat, or None."""
        with self.lock:
            run = self._find(project)
            number = getattr(run.process, 'pid', None) if run is not None else None
            return number if type(number) is int else None

    def start(self, project, root, app, cli, *, before=None, seconds=None, evening=False):
        """Start the one chat for `project` in its folder. Busy when one runs already; OSError when the program
        could not be started (nothing is left running then)."""
        from .system import SetupError
        seconds = self.seconds if seconds is None else min(seconds, self.seconds * 4)
        with self.lock:
            if self.current is not None and self.current.state in (RUNNING, STOPPING):
                raise Busy(self.current.project)
            run = Run(project, app, before, self.clock(), seconds)
            held = self.hold() if self.hold is not None else None
            if held is not None:
                try:
                    held.__enter__()
                except SetupError:
                    raise Busy(None) from None
            try:
                run.process = self.popen(command(app, cli, instruction(seconds, evening=evening)), cwd=str(root), env=chat_env(cli))
            except BaseException:
                self._let_go(held)
                raise
            run.held = held
            run.thread = threading.Thread(target=self._watch, args=(run,), daemon=True, name='pm-catch-up')
            self.current = run
            self.last.pop(project, None)
            run.thread.start()
        return self.view(project)

    @staticmethod
    def _let_go(held):
        try:
            if held is not None:
                held.__exit__(None, None, None)
        except Exception:  # noqa: BLE001 - the hold ends with this program at the latest
            pass

    def _watch(self, run):
        """Wait for the chat to end by itself, for Stop, for the time limit or for Setup, whichever comes first."""
        state, checked = None, self.clock()
        try:
            while state is None:
                code = run.process.poll()
                if code is not None:
                    run.exit_code = code if type(code) is int else None
                    state = 'done' if code == 0 else 'failed'
                elif run.halt.is_set():
                    state = run.reason or 'stopped'
                elif self.clock() - run.started >= run.limit:
                    state = 'timed_out'
                elif self.busy is not None and self.clock() - checked >= self.busy_every:
                    checked = self.clock()
                    try:
                        if self.busy():
                            state = 'setup_started'
                    except Exception:  # noqa: BLE001 - a question that cannot be answered ends nothing
                        pass
                if state is None:
                    run.halt.wait(self.poll)
            if state not in ('done', 'failed'):
                end_process(run.process, self.grace)
        except Exception as error:  # noqa: BLE001 - whatever happened, no program is left running
            run.error = type(error).__name__
            state = 'failed'
            try:
                end_process(run.process, self.grace)
            except Exception:  # noqa: BLE001
                pass
        held, run.held = run.held, None
        self._let_go(held)
        with self.lock:
            run.state, run.ended_ms = state, int(time.time() * 1000)
            self.last[run.project] = run
            if self.current is run:
                self.current = None

    def stop(self, project, *, wait=0.0, reason='stopped'):
        """Stop: the chat of `project` is ended (asked first, then for good). Returns its view, or None when no
        chat of that project runs. Waits up to `wait` seconds for the end."""
        with self.lock:
            run = self.current
            if run is None or run.project != project or run.state not in (RUNNING, STOPPING):
                run = None
            else:
                run.state, run.reason = STOPPING, reason
                run.halt.set()
        if run is None:
            return self.view(project)
        if wait > 0 and run.thread is not None:
            run.thread.join(wait)
        return self.view(project)

    def close(self, wait=STOP_GRACE_SECONDS * 2 + 2):
        """The panel is stopping: no chat is left running behind it."""
        project = self.running()
        if project is not None:
            self.stop(project, wait=wait, reason='panel_closed')

    def _find(self, project):
        run = self.current
        if run is not None and run.project == project:
            return run
        return self.last.get(project)

    def note(self, project, now, *, final=False):
        """Keep the newest numbers the panel read for this project's run."""
        with self.lock:
            run = self._find(project)
            if run is None:
                return
            if now is not None:
                run.now = now
            run.numbers_at = self.clock()
            if final:
                run.final = True

    def wants_numbers(self, project, every):
        """True when this project's run should have its numbers read again: while it runs, at most every `every`
        seconds; once more after it ended."""
        with self.lock:
            run = self._find(project)
            if run is None:
                return False
            if run.state in ENDED:
                return not run.final
            return run.numbers_at is None or self.clock() - run.numbers_at >= every

    def view(self, project):
        """This project's run for the page (running, or the last one that ended): numbers, times, closed codes."""
        with self.lock:
            run = self._find(project)
            if run is None:
                return None
            elapsed = ((run.ended_ms - run.started_ms) / 1000.0 if run.ended_ms is not None
                       else max(0.0, self.clock() - run.started))
            return {'project': run.project, 'app': run.app, 'app_name': SHORT.get(run.app, run.app), 'state': run.state,
                    'started_ms': run.started_ms, 'ended_ms': run.ended_ms, 'seconds': int(elapsed),
                    'limit_seconds': int(run.limit), 'exit_code': run.exit_code, 'error': run.error,
                    'before': run.before, 'now': run.now, 'progress': progress(run.before, run.now)}
