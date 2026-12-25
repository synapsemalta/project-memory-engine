# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: Evening sorting. Notes of earlier chats that never became lasting memory sort themselves while nobody works.

A project's older notes wait in a list (see catch_up.py). "Sort them now" on a project's page runs one chat that does
nothing but work through that list. Evening sorting starts that same chat by itself, in the hours the person sets. It is
OFF until they turn it on in the control panel's settings, because the chat uses their own plan of Claude Code or Codex.

It starts only when all of this is true:
- the clock is inside the hours the person set, and the minutes a night they set are not used up;
- the computer is awake and runs on mains power (it is kept awake for as long as the chat works, never longer);
- no chat of any project did anything for QUIET_MS;
- no other sorting chat runs (the panel's own, one at a time) and Setup is not changing anything;
- a project has notes waiting, on this release, and its Need your OK list still takes proposals.
It stops when the minutes or the hours are over, when the computer goes on battery, when a chat of the person starts to
work, when Setup starts, or when the person turns it off. Projects take turns, so each gets its evening. It never accepts
a proposal: that is for the person alone.

The watcher runs it (background_watch.py), and still opens no memory: how many notes wait comes from the background
report of each project, what the evening did is counted by the control panel when its page is opened. What is kept here
(watch/evening.json) is numbers, times and codes, with a fingerprint in place of a project's folder.
"""
from __future__ import annotations

import datetime
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import catch_up, hook_outcomes, quiet_work, watcher

FORMAT = 1
FILE = 'evening.json'
QUIET_MS = 20 * 60 * 1000        # no chat did anything for this long
LEAST_SECONDS = 5 * 60           # a run shorter than this is not worth its start
RUNS_A_NIGHT = 4                 # a list that empties lets the next project have its turn, a few times a night
QUICK_SECONDS = 120              # an app that failed within this time was not able to work at all (not signed in)
KEEP_RUNS = 40
SHOW_MS = 24 * 60 * 60 * 1000    # how long the control panel tells what the last evening did


# ---------------------------------------------------------------- the hours
def night(config, now):
    """(the evening this moment belongs to as YYYY-MM-DD, the seconds left of it), or (None, 0) outside the hours.
    The hours may cross midnight: with 20 to 8 the early morning belongs to the evening before."""
    at = datetime.datetime.fromtimestamp(now)
    start, end = config['from'], config['to']
    over_midnight = end <= start              # the same hour twice means the whole day
    inside = (at.hour >= start or at.hour < end or start == end) if over_midnight else start <= at.hour < end
    if not inside:
        return None, 0
    first = at.date() if at.hour >= start else at.date() - datetime.timedelta(days=1)
    last = datetime.datetime.combine(first + datetime.timedelta(days=1 if over_midnight else 0), datetime.time(end))
    return first.isoformat(), max(0, int(last.timestamp() - now))


# ---------------------------------------------------------------- the computer
def on_power():
    """True on mains power (and on a computer without a battery), False on battery, None when it cannot be told."""
    try:
        if sys.platform == 'darwin':
            said = subprocess.run(['/usr/bin/pmset', '-g', 'batt'], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=10).stdout
            return True if "'AC Power'" in said else False if "Power'" in said else None
        if os.name == 'nt':
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [('ac', ctypes.c_ubyte), ('flag', ctypes.c_ubyte), ('percent', ctypes.c_ubyte),
                            ('saver', ctypes.c_ubyte), ('left', ctypes.c_ulong), ('full', ctypes.c_ulong)]
            status = Status()
            if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
                return None
            return {0: False, 1: True}.get(status.ac)
        return linux_power(Path('/sys/class/power_supply'))
    except Exception:  # noqa: BLE001 - a question that cannot be answered
        return None


def linux_power(base):
    mains, draining, seen = [], False, False
    for place in sorted(base.iterdir()) if base.is_dir() else []:
        def read(name):
            try:
                return (place / name).read_text(encoding='utf-8').strip()
            except (OSError, UnicodeError):
                return ''
        kind = read('type')
        if kind in ('Mains', 'USB'):
            mains.append(read('online') == '1')
        elif kind == 'Battery' and read('scope') != 'Device':      # a mouse or keyboard has a battery of its own
            seen, draining = True, draining or read('status') == 'Discharging'
    if any(mains):
        return True
    return not draining if seen else True


class Awake:
    """Keeps the computer awake while the chat works (the screen may go dark). Ends with the chat, on every system."""

    def __init__(self):
        self.helper = None

    def start(self, pid):
        self.stop()
        try:
            if sys.platform == 'darwin':
                command = ['/usr/bin/caffeinate', '-i', '-w', str(pid)]
            elif os.name == 'nt':
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)    # continuous, system required
                self.helper = 'windows'
                return
            else:
                program = shutil.which('systemd-inhibit')
                if not program:
                    return
                command = [program, '--what=idle:sleep', '--who=Project Memory', '--why=Evening sorting', '--mode=block',
                           'tail', '--pid=' + str(pid), '-f', '/dev/null']
            self.helper = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL)
        except Exception:  # noqa: BLE001 - a computer that falls asleep only pauses the chat
            self.helper = None

    def stop(self):
        helper, self.helper = self.helper, None
        try:
            if helper == 'windows':
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            elif helper is not None:
                if helper.poll() is None:
                    helper.terminate()
                helper.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- the chats
def chats(root):
    """The project's chats as its hooks last wrote them: [(fingerprint, app, the last time it did something)]."""
    found = watcher.facts(root)
    out = []
    for chat in (found.get('chats') if isinstance(found, dict) else None) or []:
        if isinstance(chat, dict) and isinstance(chat.get('chat'), str):
            times = [chat[k] for k in ('last_hook_ms', 'last_prompt_ms', 'updated_ms') if type(chat.get(k)) is int]
            out.append((chat['chat'], chat.get('app'), max(times or [0])))
    return out


def last_activity(roots, now_ms, *, leave_out=None):
    """When a chat of any of these projects last did something (0: never). `leave_out`: the sorting's own chat."""
    newest = 0
    for root in roots:
        for chat, _, at in chats(root):
            if at <= now_ms + 60000 and not (leave_out and chat == leave_out):
                newest = max(newest, at)
    return newest


# ---------------------------------------------------------------- which project, with which app
def waiting(root):
    """(notes waiting, proposals waiting, proposals it takes) from the project's background report, or None."""
    report = watcher.background(root)
    if not isinstance(report, dict) or report.get('result') not in ('done', 'busy', 'error'):
        return None
    notes = report.get('earlier_notes') if isinstance(report.get('earlier_notes'), dict) else {}
    count = notes.get('notes_waiting')
    if notes.get('state') != 'ready' or type(count) is not int:
        return None
    room = report.get('proposals') if isinstance(report.get('proposals'), dict) else {}
    held, most = room.get('waiting'), room.get('max')
    return count, held if type(held) is int else 0, most if type(most) is int else None


def choose(state, saved, version):
    """The projects that could have an evening now, the one whose turn it is first: [(root, entry)], and the reason why
    there is none (nothing_waiting, review_full)."""
    turns = saved.get('turns') if isinstance(saved.get('turns'), dict) else {}
    found, full = [], False
    for root, entry in ((state or {}).get('projects') or {}).items():
        if not isinstance(entry, dict) or not set(entry.get('hosts') or ()) & set(catch_up.APPS):
            continue
        known = entry.get('engine_scripts') if isinstance(entry.get('engine_scripts'), dict) else {}
        numbers = waiting(root)
        if numbers is None or not numbers[0] or (version and known.get(quiet_work.VERSION_FILE) != version):
            continue
        if numbers[2] is not None and numbers[1] >= numbers[2]:
            full = True
            continue
        at = turns.get(name_of(root))
        newest = max([at for _, _, at in chats(root)] or [0])
        found.append((at if type(at) is int else 0, -newest, root, entry))
    found.sort(key=lambda item: item[:3])
    return [(root, entry) for *_, root, entry in found], None if found else 'review_full' if full else 'nothing_waiting'


def name_of(root):
    return watcher.project_digest(hook_outcomes.project_key(root))


# ---------------------------------------------------------------- what is kept
def read(data):
    value = watcher._read(watcher.folder(data) / FILE, watcher.STATE_MAX_BYTES, {}) or {}
    return value if isinstance(value, dict) and value.get('format') == FORMAT else {'format': FORMAT}


def write(data, value):
    watcher._write(watcher.folder(data) / FILE, dict(value, format=FORMAT))


class Evening:
    """The watcher's evening sorting: one object for as long as the watcher runs. step() is called every minute."""

    def __init__(self, *, runs=None, power=on_power, awake=None, find=None, detect=None, version=None):
        self.runs, self.power, self.awake = runs, power, awake or Awake()
        self.find, self.detect, self.version = find, detect, version
        self.now = None                  # what this evening's chat is: {'root', 'project', 'app', 'started_ms', 'known', 'own'}

    # -------------------------------------------------------- while a chat works
    def _follow(self, data, state, config, now):
        """The chat that runs: stopped when a condition no longer holds, noted down once it has ended."""
        job, now_ms = self.now, int(now * 1000)
        view = self.runs.view(job['project']) or {}
        if view.get('state') in (catch_up.RUNNING, catch_up.STOPPING):
            reason = None
            if job['own'] is None:       # the first new chat of this app in this project after the start is the sorting's own
                fresh = sorted((at, chat) for chat, app, at in chats(job['root']) if chat not in job['known'] and app == job['app'])
                job['own'] = fresh[0][1] if fresh else None
            roots = list((state or {}).get('projects') or {})
            busy = last_activity(roots, now_ms, leave_out=job['own'])
            if not config['on']:
                reason = 'switched_off'
            elif night(config, now)[0] != job['night']:
                reason = 'hours_over'
            elif self.power() is False:
                reason = 'on_battery'
            elif busy > job['started_ms'] and (job['own'] is not None or now_ms - job['started_ms'] > 3 * 60000):
                reason = 'chat_working'
            if reason is None:
                return 'running'
            self.runs.stop(job['project'], wait=catch_up.STOP_GRACE_SECONDS * 2, reason=reason)
            view = self.runs.view(job['project']) or {}
            if view.get('state') in (catch_up.RUNNING, catch_up.STOPPING):
                return 'stopping'        # looked at again in a minute
        self.awake.stop()
        self.now = None
        saved = read(data)
        used = max(0, int(view.get('seconds') or 0))
        ended = min(now_ms, job['started_ms'] + used * 1000)
        how = view.get('state') if view.get('state') in catch_up.ENDED else 'failed'
        run = {'night': job['night'], 'project': job['project'], 'app': job['app'], 'started_ms': job['started_ms'],
               'ended_ms': ended, 'state': how, 'waiting_before': job['waiting']}
        saved['runs'] = ((saved.get('runs') if isinstance(saved.get('runs'), list) else []) + [run])[-KEEP_RUNS:]
        saved.pop('running', None)
        tonight = saved.get('tonight') if isinstance(saved.get('tonight'), dict) else {}
        if tonight.get('night') == job['night']:
            tonight['used_s'] = int(tonight.get('used_s') or 0) + int(used)
            if how == 'failed':
                tonight['failed'] = sorted(set((tonight.get('failed') or []) + [job['app']]))
            saved['tonight'] = tonight
        write(data, saved)
        watcher.log(data, {'change': 'evening', 'kind': how, 'project': job['project'], 'seconds': int(used)})
        return how

    # -------------------------------------------------------- one round
    def step(self, data, state, now=None):
        """One round. Returns what it did or why it waits (a code), or None when evening sorting is off."""
        now = time.time() if now is None else now
        config = watcher.settings(data)['evening']
        if self.now is not None:
            return self._follow(data, state, config, now)
        if not config['on']:
            return None
        evening, left = night(config, now)
        if evening is None:
            return None
        saved = read(data)
        tonight = saved.get('tonight') if isinstance(saved.get('tonight'), dict) else {}
        if tonight.get('night') != evening:
            tonight = {'night': evening, 'used_s': 0, 'runs': 0, 'failed': []}
        code, chosen = self._ready(data, state, config, saved, tonight, now, left)
        if chosen is None:
            if tonight.get('waits') != code or saved.get('tonight') != tonight:
                saved['tonight'] = dict(tonight, waits=code)
                write(data, saved)
            return code
        return self._start(data, saved, tonight, evening, now, *chosen)

    def _ready(self, data, state, config, saved, tonight, now, left):
        """(why it waits, None) or (None, (project, its record, the app with its program, the seconds it may work))."""
        seconds = min(config['minutes'] * 60 - int(tonight.get('used_s') or 0), left)
        if seconds < LEAST_SECONDS or int(tonight.get('runs') or 0) >= RUNS_A_NIGHT:
            return 'minutes_used', None
        roots = list((state or {}).get('projects') or {})
        if int(now * 1000) - last_activity(roots, int(now * 1000)) < QUIET_MS:
            return 'chat_working', None
        if self.power() is False:
            return 'on_battery', None
        if catch_up.setup_running(state) or catch_up.setup_holds_lock(data):
            return 'setup_busy', None
        if self.version is None:
            scripts = quiet_work.scripts_of()
            self.version = quiet_work.engine(scripts)[1] if scripts is not None else ''
        projects, why = choose(state, saved, self.version)
        if not projects:
            return why, None
        failed, seen = tonight.get('failed') or [], False
        for root, entry in projects:
            grants = {'claude-code': (entry.get('claude_code_grant') or {}).get('state') == 'active'}
            rows = catch_up.apps(state, entry.get('hosts') or (), grants, find=self.find, loc=self._place(data), detect=self._detect(data))
            for row in rows:
                if config['app'] not in ('auto', row['app']) or not row['ready']:
                    continue
                seen = True
                if row['app'] not in failed:
                    return None, (root, row, seconds)
        return 'app_failed' if seen else 'no_app', None

    def _place(self, data):
        if self.find is not None:
            return None
        from .system import Locations
        try:
            return Locations.current(data=Path(data))
        except Exception:  # noqa: BLE001 - the usual places are still looked in
            return None

    def _detect(self, data):
        if self.detect is not None or self.find is not None:
            return self.detect
        from .system import detect_hosts
        return lambda: {host.key: host for host in detect_hosts(self._place(data), probe_versions=False)}

    def _start(self, data, saved, tonight, evening, now, root, row, seconds):
        project, now_ms = name_of(root), int(now * 1000)
        if self.runs is None:
            self.runs = catch_up.Runs(busy=lambda: catch_up.setup_running(catch_up.read_state(data)), hold=lambda: catch_up.only_one(data))
        known = {chat for chat, _, _ in chats(root)}
        count = waiting(root)
        try:
            self.runs.start(project, root, row['app'], row['cli'], seconds=seconds, evening=True)
        except catch_up.Busy:
            code = 'panel_sorting'
            saved['tonight'] = dict(tonight, waits=code)
            write(data, saved)
            return code
        except OSError:
            saved['tonight'] = dict(tonight, waits='app_failed', failed=sorted(set((tonight.get('failed') or []) + [row['app']])))
            write(data, saved)
            return 'app_failed'
        self.now = {'root': root, 'project': project, 'app': row['app'], 'started_ms': now_ms, 'night': evening, 'known': known,
                    'own': None, 'waiting': count[0] if count else None}
        self.awake.start(self.runs.pid(project))
        turns = saved.get('turns') if isinstance(saved.get('turns'), dict) else {}
        saved['turns'] = dict(turns, **{project: now_ms})
        saved['tonight'] = dict({k: v for k, v in tonight.items() if k != 'waits'}, runs=int(tonight.get('runs') or 0) + 1)
        saved['running'] = {'project': project, 'app': row['app'], 'started_ms': now_ms, 'minutes': seconds // 60}
        write(data, saved)
        watcher.log(data, {'change': 'evening', 'kind': 'started', 'project': project, 'app': row['app']})
        return 'started'

    def close(self, data):
        """The watcher stops: no chat is left running behind it."""
        if self.now is not None:
            self.runs.stop(self.now['project'], wait=catch_up.STOP_GRACE_SECONDS * 2 + 2, reason='watcher_stopped')
            self._follow(data, {}, watcher.settings(data)['evening'], time.time())


# ---------------------------------------------------------------- what the control panel shows
def view(data, now=None):
    """{'settings', 'running', 'waits', 'last': the runs of the last evening that had any, at most a day old}."""
    now_ms = int((time.time() if now is None else now) * 1000)
    config, saved = watcher.settings(data)['evening'], read(data)
    tonight = saved.get('tonight') if isinstance(saved.get('tonight'), dict) else {}
    runs = [r for r in saved.get('runs') or [] if isinstance(r, dict) and type(r.get('ended_ms')) is int and type(r.get('started_ms')) is int]
    last = [r for r in runs if r.get('night') == runs[-1].get('night') and now_ms - r['ended_ms'] < SHOW_MS] if runs else []
    running = saved.get('running') if isinstance(saved.get('running'), dict) else None
    if running is not None and (type(running.get('started_ms')) is not int or now_ms - running['started_ms'] > 3 * 60 * 60 * 1000):
        running = None                   # left behind by a watcher that was ended by force
    inside = night(config, now_ms / 1000)[0]
    return {'settings': config, 'running': running if config['on'] or running else None,
            'waits': tonight.get('waits') if config['on'] and inside and tonight.get('night') == inside and not running else None,
            'failed': (tonight.get('failed') or []) if tonight.get('night') in (inside, (last[-1].get('night') if last else None)) else [],
            'last': last}
