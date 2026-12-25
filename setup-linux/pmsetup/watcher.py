# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.5.0: the live rule watcher, Setup's half.

A referee next to the player. The AI in the chat does the memory work; the watcher notices when one of Project
Memory's rules is broken and tells the person. Plain Python rules, no AI model, no network, no tokens.

It reads three things, never what was typed: Setup's own hook outcome rings (hook_outcomes.py), the engine's facts
file in the project (project_memory/runtime/watch-facts.json, memory_v75_watch_facts) and Setup's own state. It
writes only under <data>/watch: the current flags per app and project, an append-only log, the person's switches,
and the two size limits it may raise by itself (limits.json, read by the engine, memory_v75_watch_limits).

It never changes memory, a hook's answer or what the AI is told, never blocks or steers the AI, never answers a
form, and never enforces a permission the engine already enforces (W23 only watches and tells). Flags and the log
hold rule IDs, levels, counts, times, closed codes, record IDs and one-way fingerprints of chats and projects:
never prompt text, memory content, paths or project names. Every entry point is best effort and bounded: a
watcher problem is swallowed and noted as watcher_error, never raised into a hook.
"""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import hook_outcomes

FORMAT = 1
FOLDER = 'watch'
LOG_NAME = 'log.jsonl'
LOG_MAX_BYTES = 1024 * 1024
LOG_DAYS = 30
FLAGS_MAX_BYTES = 64 * 1024
FACTS_MAX_BYTES = 32 * 1024
STATE_MAX_BYTES = 256 * 1024
MINUTE, HOUR, DAY = 60000, 3600000, 86400000
CODE = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,63}$')
DIGEST = re.compile(r'^[0-9a-f]{16}$')
RECORD_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$')
AMBER, RED = 'amber', 'red'
LEVELS = (AMBER, RED)
APPS = {'codex': 'Codex', 'claude-code': 'Claude Code', 'cowork': 'Cowork'}
APP_OF_FACTS = {'code': 'claude-code', 'codex': 'codex', 'cowork': 'cowork', 'openclaw': 'openclaw'}

# Rule ID -> (what is wrong, what it means and what to do). The control panel's Watcher page and its settings show both; a
# notification shows the project's name and the first. 8.2.0: said for the person who reads it, in the words the panel uses,
# never in the engine's own (no lease, capture, hook event or index).
RULES = {
    'W1': ('A chat has not saved its work', 'It was asked for a checkpoint and has not made one yet. Write to that chat: save a '
           'checkpoint now.'),
    'W2': ('A chat works without its memory', 'The app shortened the chat to make room, and since then the chat has not read its '
           'memory. Write to it: read your project memory first.'),
    'W3': ('A chat lost its turn to save', 'Only one chat at a time can save to the same piece of work. The turn of this one ran '
           'out, and a save was refused. It usually takes a new turn by itself. If not, write to it: claim your task again, then save.'),
    'W4': ('Messages of yours were not noted yet', 'A chat holds back some of your messages, and until it has noted them it '
           'cannot save. Write to it: note my messages first, then save.'),
    'W5': ('Background work is stuck', 'Small jobs that run by themselves have waited too long or keep failing. Nothing is lost, '
           'but search and summaries fall behind. The button Do the waiting work now starts them.'),
    'W6': ('Finished work opened again', 'Something marked as finished became active again without a message from you. Ask the '
           'chat what is still open.'),
    'W7': ('The app cuts Project Memory off', 'The app calls Project Memory with every step, and several times it stopped waiting '
           'for the answer. Those steps were not seen. Open Setup and check this project.'),
    'W8': ('Memory no longer sees a chat', 'The chat goes on, but nothing of it has reached Project Memory for a while. Start a '
           'new chat in that project. If that changes nothing, open Setup and check the project.'),
    'W9': ('One chat reaches two projects', 'What it learns may be saved in the wrong one. Start the chat in the folder of its own '
           'project.'),
    'W10': ('A chat never finished reading its memory', 'The app shortened it hours ago, and it has not read everything back '
            'since. Write to it: read your project memory again.'),
    'W11': ('One of your rules was dropped', 'While sorting its notes, a chat set aside a rule or something you had asked for. '
            'Look at the rules of this project and put it back if you still want it.'),
    'W12': ('An empty checkpoint was saved', 'It does not say what the chat was doing or what comes next, so it is no help after a '
            'break. Write to the chat: save a new checkpoint.'),
    'W13': ('A chat ran out of room for its memory', 'What it had to read did not fit, or only just. The Watcher gives it more '
            'room by itself, up to a limit. If this stays, the project has very many rules: take away those that no longer count.'),
    'W14': ('Project Memory is called but does nothing', 'The app reaches it, and nothing comes of it. Open Setup and check this '
            'project.'),
    'W15': ('Nothing heard from an app yet', 'This project is set up for the app, but no chat there has reached Project Memory. '
            'Start a chat in the folder of the project. If the app asks about hooks, allow them.'),
    'W16': ('Memory cannot save', 'Every save is refused, so nothing new is remembered. The warning says why, and what to do.'),
    'W17': ('Memory keeps refusing a chat', 'What the chat sends is not accepted, so it is not saved. Write to it: read why it was '
            'refused, do what it says, then try again.'),
    'W18': ('A chat works without checkpoints', 'It has worked for a long while and nothing was saved on the way. Write to it: '
            'save a checkpoint now. If this comes back, open Setup and check this project.'),
    'W19': ('A checkpoint could not be read back', 'Project Memory could not check what a chat had saved, or could not hand it '
            'over. It asks for no more until that works. Write to the chat: save a new checkpoint.'),
    'W20': ('A long step stopped halfway', 'An update, a move or going back to an older version started a while ago and did not '
            'finish. Open Setup: it shows where it stopped.'),
    'W21': ('A setting was changed outside this panel', 'Someone changed the settings file of Project Memory by hand, or it holds '
            'a value that cannot be used. Open the settings of this project here and choose again.'),
    'W22': ('A chat cannot reach its memory', 'It goes on working and a checkpoint has waited for half an hour, but the chat never '
            'called Project Memory. Start a new chat. If that changes nothing, open Setup and check this project.'),
    'W23': ('A chat wants to read another project', 'It asked for a project it may not read, or keeps trying one that is private. '
            'A question that waits for your OK is in the settings of this project.'),
    'W24': ('Notes are sorted but none is kept', 'For a week the chats sorted their notes and none became a permanent memory. '
            'Write to a chat: go through your notes and keep what will still matter next month.'),
    'W25': ('No backup for a week', 'The daily backups are on, but the folder for them was not there or could not be written to. '
            'Connect the disk, or choose another folder: open Setup, Move tab, Daily backups.'),
}
NOTIFY_PER_DAY = 3
NOTIFY_SPACING_MS = 6 * HOUR
RAISES_PER_DAY = 2
# The limits the watcher raises by itself (the engine's memory_v75_watch_limits.LIMITS; a test keeps them equal).
LIMITS = {'catch_up_max_bytes': (262144, 393216, (262144, 327680, 393216)),
          'must_have_floor_bytes': (32768, 65536, (32768, 49152, 65536))}
NOTHING_DONE = {'refused', 'deferred', 'skipped'}
# 7.6.0: the live board's areas, one tile per project and area; a rule not listed yet is left out.
AREAS = (('hooks', 'Connections', ('W7', 'W8', 'W9', 'W14')),
         ('saves', 'Saves', ('W1', 'W3', 'W4', 'W6', 'W12', 'W16', 'W17', 'W18')),
         ('recovery', 'Starting again', ('W2', 'W10', 'W19')),
         ('jobs', 'Background work', ('W5', 'W20', 'W25')),
         ('room', 'Room to read', ('W13',)),
         ('apps', 'Apps', ('W15', 'W21', 'W22', 'W23')),
         ('rules', 'Your rules', ('W11', 'W24')))
LAST_PASSED = 'last-passed.json'

# 7.6.0: 'deferred_unverified' left out: it only means a message waits to be captured (W4's business),
# and it raised a false red W14 in the 7.6 build chat on 4 Nov.
NOTHING_DONE_CODES = {'fail_open', 'no_project', 'identity_required', 'task_identity_required'}
# 7.6.0: job kinds as the person reads them, and how far back failures and hook stops count.
JOB_KINDS = {'embedding': ('one memory to get ready for search', '{} memories to get ready for search'),
             'projection_refresh': ('the summary of the project', 'the summary of the project'),
             'continuity_delivery': ('one update for a chat', '{} updates for chats'), 'backup': ('a backup', '{} backups')}
LOOK_BACK_MS = 7 * 86400000
SAVE_OPERATIONS = {'commit_memory', 'checkpoint_task', 'request_plan_action', 'request_complete', 'prepare_context'}
# 7.6.0 (W17): refusals other rules already speak for are left out of "keeps getting refused".
OTHER_RULE_CODES = frozenset({'REQUEST_CAPTURE_PENDING', 'FENCE_EXPIRED', 'CONTEXT_INCOMPLETE', 'RECOVERY_BUDGET_EXCEEDED',
                              'RECOVERY_DELIVERY_INCOMPLETE', 'MOVED_OUT', 'SCOPE_MISMATCH', 'MIGRATION_REQUIRED',
                              'RECOVERY_REQUIRED', 'CURRENT_REQUEST_CAPTURE_REQUIRED'})
TOOL_EVENTS = ('PostToolUse', 'PostToolBatch')
# W16: the refusals that mean this memory takes no saves. 8.2.0: SCOPE_MISMATCH has a second meaning (a call that named the
# scope of its task wrongly), and on that one word alone the notice was red for a day in projects that saved well. It counts
# only with one of the reasons the engine gives for a memory that was copied here. Whatever was refused, a save that went
# through afterwards says that saving works. SWITCHED_OFF is about records only: checkpoints are saved all the same.
CANNOT_SAVE = ('MOVED_OUT', 'SCOPE_MISMATCH', 'MIGRATION_REQUIRED', 'RECOVERY_REQUIRED', 'CURRENT_REQUEST_CAPTURE_REQUIRED')
COPIED = ('memory_copied', 'memory_from_another_computer')
SWITCHED_OFF = 'CURRENT_REQUEST_CAPTURE_REQUIRED'
BUSY = ('STORAGE_BUSY', 'STORAGE_LOCK_TIMEOUT')
# 8.2.0: what a chat puts right by itself within moments. The watcher says it only when it is still so two minutes later:
# of the warnings of these kinds nearly all were gone again within one minute, and each was a line in the history.
SETTLES = frozenset({'W1', 'W2', 'W3', 'W4', 'W14', 'W17', 'W22'})
SETTLE_MS = 2 * MINUTE
# 8.2.0: how long a chat has worked, from its tool calls: the time between two of them, never more than this for one, so a
# pause of the person is no working time.
STEP_MS = 5 * MINUTE
FENCES = ('ROOT_PRIVATE', 'NOT_ALLOWED_FOR_APP', 'ASK_FIRST')


# ---------------------------------------------------------------- small safe files
def folder(data):
    return Path(data) / FOLDER


def _read(path, limit, default=None):
    """A bounded JSON object with format 1, or default (missing, linked, too big or unreadable: fail closed)."""
    try:
        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
            return default
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) and value.get('format') == FORMAT else default
    except (OSError, ValueError, UnicodeError, RecursionError):
        return default


LOCK_NAME = 'watch.lock'
LOCK_WAIT_S = 1.0
_held = threading.local()


@contextlib.contextmanager
def _locked(data, wait=LOCK_WAIT_S):
    """7.6.0: one writer at a time for the watcher's own files (flags, sessions, transcripts, the
    notification and never-heard records). The hooks, Setup and the control panel each read one, change it and write
    it back, so two at once could lose a change. Waits a moment, then gives up (the watcher never holds up a hook):
    yields True when held. Taken again inside the same thread it is simply held."""
    if getattr(_held, 'depth', 0):
        _held.depth += 1
        try:
            yield True
        finally:
            _held.depth -= 1
        return
    try:
        base = folder(data)
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        stream = open(base / LOCK_NAME, 'a+b')
    except OSError:
        stream = None
    if stream is None:
        yield False
        return
    held = False
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    if stream.seek(0, 2) == 0:
                        stream.write(b'0'); stream.flush()
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
        _held.depth = 1 if held else 0
        try:
            yield held
        finally:
            _held.depth = 0
            if held and os.name == 'nt':
                try:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
    finally:
        stream.close()


def _write(path, value):
    from .system import atomic_write
    data = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    atomic_write(Path(path), data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def digest(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:16] if isinstance(value, str) and value else None


def project_digest(project_key):
    """A project in flags and the log: a fingerprint of its ring key (itself a SHA-256 of the folder)."""
    return str(project_key)[:16]


def _clean_evidence(value, depth=0):
    """Only closed values survive in evidence: numbers, booleans, short codes, digests and record IDs."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value if abs(value) < 2 ** 53 else None
    if isinstance(value, str):
        return value if (CODE.fullmatch(value) or DIGEST.fullmatch(value) or RECORD_ID.fullmatch(value)) and len(value) <= 64 else None
    if isinstance(value, list) and depth < 3:
        return [v for v in (_clean_evidence(x, depth + 1) for x in value[:12]) if v is not None]
    if isinstance(value, dict) and depth < 3:
        out = {}
        for key, item in list(value.items())[:16]:
            if isinstance(key, str) and CODE.fullmatch(key):
                clean = _clean_evidence(item, depth + 1)
                if clean is not None:
                    out[key] = clean
        return out
    return None


# ---------------------------------------------------------------- the person's switches
EVENING = {'on': False, 'from': 20, 'to': 8, 'minutes': 30, 'app': 'auto'}
EVENING_MINUTES, EVENING_APPS = (10, 120), ('auto', 'claude-code', 'codex')


def evening_settings(raw):
    """8.3.0: evening sorting (evening.py), off until the person turns it on: the hours it may start in, how many
    minutes a night it may work, and with which app. A value that is not one of those stands for the usual one."""
    raw, out = raw if isinstance(raw, dict) else {}, dict(EVENING)
    if raw.get('on') is True:
        out['on'] = True
    for key in ('from', 'to'):
        if type(raw.get(key)) is int and 0 <= raw[key] <= 23:
            out[key] = raw[key]
    if type(raw.get('minutes')) is int and EVENING_MINUTES[0] <= raw['minutes'] <= EVENING_MINUTES[1]:
        out['minutes'] = raw['minutes']
    if raw.get('app') in EVENING_APPS:
        out['app'] = raw['app']
    return out


def settings(data):
    """{'enabled', 'notifications', 'share', 'background', 'projects': {digest: bool}, 'rules': {id: bool}}: on by
    default (sharing off). 'background' (7.6.0): the background watcher runs (pmsetup/background_watch.py)."""
    raw = _read(folder(data) / 'settings.json', STATE_MAX_BYTES, {}) or {}
    out = {'enabled': raw.get('enabled') is not False, 'notifications': raw.get('notifications') is not False,
           'share': raw.get('share') is True, 'background': raw.get('background') is not False, 'projects': {},
           'rules': {}, 'evening': evening_settings(raw.get('evening'))}
    for key, value in (raw.get('projects') or {}).items() if isinstance(raw.get('projects'), dict) else ():
        if isinstance(key, str) and DIGEST.fullmatch(key) and isinstance(value, bool):
            out['projects'][key] = value
    for key, value in (raw.get('rules') or {}).items() if isinstance(raw.get('rules'), dict) else ():
        if key in RULES and isinstance(value, bool):
            out['rules'][key] = value
    return out


def save_settings(data, changes):
    """The control panel's switches. Unknown names are refused; the rest stays as it was."""
    current = settings(data)
    for name in ('enabled', 'notifications', 'share', 'background'):
        if name in changes:
            if not isinstance(changes[name], bool):
                raise ValueError(name + ' must be on or off.')
            current[name] = changes[name]
    for key, value in (changes.get('projects') or {}).items():
        if not (isinstance(key, str) and DIGEST.fullmatch(key) and isinstance(value, bool)):
            raise ValueError('Unknown project switch.')
        current['projects'][key] = value
    for key, value in (changes.get('rules') or {}).items():
        if key not in RULES or not isinstance(value, bool):
            raise ValueError('Unknown rule switch.')
        current['rules'][key] = value
    if 'evening' in changes:
        wanted = changes['evening']
        if not isinstance(wanted, dict) or evening_settings(dict(current['evening'], **wanted)) != dict(current['evening'], **wanted):
            raise ValueError('Unknown evening sorting setting.')
        current['evening'] = dict(current['evening'], **wanted)
    _write(folder(data) / 'settings.json', {'format': FORMAT, **current})
    log(data, {'change': 'switches', 'enabled': current['enabled'], 'notifications': current['notifications'],
               'share': current['share'], 'background': current['background'], 'evening': current['evening']['on']})
    return current


def active(config, project_key, rule=None):
    if not config['enabled'] or config['projects'].get(project_digest(project_key)) is False:
        return False
    return rule is None or config['rules'].get(rule, True)


# ---------------------------------------------------------------- the log
def log(data, entry, now_ms=None):
    """One line in <data>/watch/log.jsonl (closed values only); rotated at 1 MB, entries older than 30 days dropped."""
    try:
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        line = dict(_clean_evidence({k: v for k, v in entry.items() if k != 'evidence'}) or {})
        if 'evidence' in entry:
            line['evidence'] = _clean_evidence(entry['evidence']) or {}
        line['at_ms'] = now_ms
        text = json.dumps(line, sort_keys=True, separators=(',', ':')) + '\n'
        base = folder(data)
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = base / LOG_NAME
        if path.is_symlink():
            return
        if path.is_file() and path.stat().st_size + len(text) > LOG_MAX_BYTES:
            # One older file is kept; readers drop entries older than 30 days.
            older = base / 'log.1.jsonl'
            if not older.is_symlink():
                os.replace(path, older)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        with os.fdopen(fd, 'a', encoding='utf-8') as stream:
            stream.write(text)
    except Exception:  # noqa: BLE001 - a log line never stops anything
        pass


def read_log(data, *, limit=500, now_ms=None):
    """The newest log entries (both files), newest last, within 30 days."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    out = []
    for name in ('log.1.jsonl', LOG_NAME):
        path = folder(data) / name
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * LOG_MAX_BYTES:
                continue
            for line in path.read_text(encoding='utf-8').splitlines():
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict) and type(item.get('at_ms')) is int and item['at_ms'] >= now_ms - LOG_DAYS * DAY:
                    out.append(item)
        except (OSError, UnicodeError):
            continue
    return out[-limit:]


# ---------------------------------------------------------------- inputs
def rings(data, host, project_key, now=None):
    """{event: [outcome entries]} for one app and project (hook_outcomes.read, bounded)."""
    base = Path(data) / 'hook-outcomes' / host / project_key
    out = {}
    try:
        if base.is_symlink() or not base.is_dir():
            return out
        for path in sorted(base.glob('*.json'))[:16]:
            out[path.stem] = hook_outcomes.read(path, now)
    except OSError:
        pass
    return out


def facts(project_root):
    return _read(Path(project_root) / 'project_memory' / 'runtime' / 'watch-facts.json', FACTS_MAX_BYTES)


def background(project_root):
    """7.6.0: the background chores' last report (counts only: why deliveries were left). 8.0.1: also what tidy-up
    passes did in the last seven days (passes_week) and how many earlier notes wait (earlier_notes)."""
    return _read(Path(project_root) / 'project_memory' / 'runtime' / 'background' / 'status.json', FACTS_MAX_BYTES)


def _w5_by_kind(now_ms, by_kind, failed_7d, chores, since=()):
    """7.6.0: stuck background jobs named by kind, as one W5 flag (flags are kept one per rule and chat).
    Not stuck: search fingerprints kept 'blocked' while search by meaning is off, and chat updates the chores left for a
    reason only that chat can resolve (its own message to capture, its own turn, a tidy-up). 8.3.0: an update made after the
    chores' last report (`since`: when the newest ones were made) cannot be in that report yet, so for a day it counts as
    one of those; before, each save of a chat beside another open chat could look like work that is stuck."""
    left = (chores or {}).get('deliveries') if isinstance(chores, dict) else None
    explained = sum(v for k, v in (left or {}).items() if type(v) is int and k in (
        'waiting_for_capture', 'waiting_for_idle_chat', 'left_for_own_chat', 'left_for_tidy_up'))
    reported = chores.get('finished_at_ms') if isinstance(chores, dict) else None
    if type(reported) is int:
        explained += sum(1 for at in since if type(at) is int and at > max(reported, now_ms - DAY))
    kinds, level = [], None
    for kind in sorted(by_kind):
        states = by_kind[kind] if isinstance(by_kind[kind], dict) else {}
        rows = [v for s, v in states.items() if s in ('queued', 'retry_wait', 'blocked', 'running') and isinstance(v, dict)
                and not (kind == 'embedding' and s == 'blocked')]
        count = sum(v.get('count', 0) for v in rows if type(v.get('count')) is int)
        expired = sum(v.get('claim_expired', 0) for v in rows if type(v.get('claim_expired')) is int)
        if not count or (kind == 'continuity_delivery' and count <= explained and not expired):
            continue
        age = now_ms - min((v.get('oldest_ms') or now_ms) for v in rows)
        attempts = max((v.get('max_attempts') or 0) for v in rows)
        here = RED if age >= DAY else AMBER if (age >= HOUR or attempts >= 3 or expired) else None
        if here is None:
            continue
        item = {'kind': kind, 'waiting': count, 'age_ms': age}   # closed values only; JOB_KINDS names them on screen
        if expired:
            item['claim_expired'] = expired
        kinds.append(item)
        level = RED if RED in (level, here) else AMBER
    failed = {k: v for k, v in (failed_7d or {}).items() if type(v) is int and v > 0}
    if sum(failed.values()) >= 3:
        level = level or AMBER
    if level is None:
        return []
    evidence = {'kinds': kinds}
    if failed:
        evidence['failed_7d'] = failed
    return [_flag('W5', level, None, **evidence)]


def _w24(now_ms, chores):
    """8.0.1: tidy-up passes sorted notes for a week and none became lasting memory. The background chores count it
    (their report's passes_week: passes ran in the last 7 days, decided 30 notes or more, and promoted and proposed
    none). One amber flag for the whole project, numbers only. A report older than the days it counts says nothing
    about now."""
    week = chores.get('passes_week') if isinstance(chores, dict) else None
    if not isinstance(week, dict) or week.get('nothing_learned') is not True:
        return []
    passes, notes, days = (week.get(key) for key in ('passes', 'notes_decided', 'days'))
    if not all(type(value) is int and value > 0 for value in (passes, notes, days)):
        return []
    written = chores.get('finished_at_ms')
    if type(written) is int and now_ms - written > days * DAY:
        return []
    return [_flag('W24', AMBER, None, passes=passes, notes_decided=notes, days=days)]


def _entries(ring_map, *, session=None, since_ms=None, events=None):
    items = []
    for event, entries in ring_map.items():
        if events is not None and event not in events:
            continue
        for item in entries:
            at = int(item.get('started_at', 0) * 1000)
            if since_ms is not None and at < since_ms:
                continue
            if session is not None and item.get('session_sha256') != session:
                continue
            items.append(dict(item, at_ms=at, event=event))
    return sorted(items, key=lambda i: i['at_ms'])


def _chat_rows(fact):
    return [c for c in (fact or {}).get('chats') or [] if isinstance(c, dict) and DIGEST.fullmatch(str(c.get('chat') or ''))]


def _events(fact):
    tasks = (fact or {}).get('events')
    return [dict(t, task_key=k) for k, t in tasks.items() if isinstance(t, dict)] if isinstance(tasks, dict) else []


def _refusals(task, now_ms, within_ms=10 * MINUTE):
    """W17: refusals in the last 10 minutes that no other rule speaks for, from the last 8 the engine keeps. 8.2.0: a
    save of the same chat that went through ends the row: what was refused before it is settled."""
    since = max(now_ms - within_ms, _saved(task))
    return [r for r in task.get('recent') or [] if isinstance(r, dict) and r.get('code') not in OTHER_RULE_CODES
            and type(r.get('at_ms')) is int and r['at_ms'] >= since]


def _saved(task, kind=None):
    """8.2.0: when this chat last saved something that went through (0: not that the engine noted), a checkpoint or a
    record, or only one of the two."""
    saved = task.get('saved_ms') if isinstance(task.get('saved_ms'), dict) else {}
    return max([at for name, at in saved.items() if kind in (None, name) and type(at) is int], default=0)


def _worked(times):
    """8.2.0: how long a chat worked over these moments (sorted): what lies between two of them, at most STEP_MS each."""
    return sum(min(max(later - earlier, 0), STEP_MS) for earlier, later in zip(times, times[1:]))


def _moment(text):
    """An engine time ('2026-12-22T17:43:21.651Z') in milliseconds, or 0."""
    try:
        return int(datetime.datetime.fromisoformat(str(text).replace('Z', '+00:00')).timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        return 0


def _cannot_save(task, events, now_ms):
    """W16: the refusal that says this memory takes no saves, or None. Only the engine knows why it refused, so
    SCOPE_MISMATCH needs its reason; a save that went through later, by any chat of the project, takes everything back
    except a switched-off app, which only a saved record of the same app can."""
    mine = [e for e in events if e.get('app') == task.get('app')]
    saved = max([_saved(e) for e in events], default=0)
    record = max([_saved(e, 'record') for e in mine], default=0)
    for code, item in sorted((task.get('codes') or {}).items()):
        if not isinstance(item, dict) or not (code in CANNOT_SAVE or str(code).startswith('STORAGE_')):
            continue
        if code == 'SCOPE_MISMATCH':
            reasons = item.get('reasons') if isinstance(item.get('reasons'), dict) else {}
            at = max([reasons[why] for why in COPIED if type(reasons.get(why)) is int], default=0)
        else:
            at = item.get('last_ms') if type(item.get('last_ms')) is int else 0
        if code in BUSY and (item.get('count') or 0) < 3:
            continue                    # another program had the files for a moment
        if at and now_ms - at <= DAY and (record if code == SWITCHED_OFF else saved) <= at:
            return code
    return None


def refusal_total(task):
    return sum(v.get('count', 0) for k, v in (task.get('codes') or {}).items()
               if isinstance(v, dict) and k not in OTHER_RULE_CODES and type(v.get('count')) is int)


def _flag(rule, level, chat=None, **evidence):
    return {'rule': rule, 'level': level, 'chat': chat if isinstance(chat, str) and DIGEST.fullmatch(chat) else None,
            'evidence': _clean_evidence(evidence) or {}}


# ---------------------------------------------------------------- the rules
def evaluate(now_ms, host, ring_map, fact, context=None):
    """Every flag the rules raise now for one app and project. Pure: inputs in, flags out."""
    context = context or {}
    flags = []
    chats = _chat_rows(fact)
    events = _events(fact)
    settings_fact = (fact or {}).get('settings') if isinstance((fact or {}).get('settings'), dict) else {}
    checkpoints_on = settings_fact.get('checkpoints_on') is not False
    for chat in chats:
        cid = chat['chat']
        app_host = APP_OF_FACTS.get(chat.get('app'))
        if app_host is not None and app_host != host:
            continue      # 7.6.0: every app's chats under their own app (Cowork is checked too now)
        # W1: a checkpoint request not answered
        requests = chat.get('checkpoint_requests') or {}
        waiting = [v for k, v in requests.items() if k in ('requested', 'delivered', 'overdue') and isinstance(v, dict)]
        if waiting:
            oldest = min(v.get('oldest_ms') or now_ms for v in waiting)
            age = now_ms - oldest
            calls = [t['at_ms'] for t in _entries(ring_map, session=cid, since_ms=oldest, events=TOOL_EVENTS)]
            tools = len(calls)
            # 8.2.0: red only when the chat went on working, not when the person took a break (the clock alone said red).
            if _worked([oldest] + calls) >= 30 * MINUTE or (tools >= hook_outcomes.KEEP and age >= 10 * MINUTE):
                flags.append(_flag('W1', RED, cid, age_ms=age, tool_calls=tools))
            elif age >= 10 * MINUTE or tools >= 3:
                flags.append(_flag('W1', AMBER, cid, age_ms=age, tool_calls=tools))
        recovery = chat.get('recovery') or {}
        # W2: a compaction with no recovery after it; W10: a recovery that never finished
        if chat.get('recovery_due') and recovery.get('state') == 'open' and type(recovery.get('created_ms')) is int:
            since = recovery['created_ms']
            prompts = len(_entries(ring_map, session=cid, since_ms=since, events=('UserPromptSubmit',)))
            if prompts >= 2:
                flags.append(_flag('W2', RED, cid, messages_since=prompts))
            if now_ms - since >= 2 * HOUR:
                flags.append(_flag('W10', AMBER, cid, age_ms=now_ms - since))
        # W12: an empty checkpoint
        empty = (chat.get('last_checkpoint') or {}).get('empty') or []
        if empty:
            flags.append(_flag('W12', AMBER, cid, empty_fields=[f for f in empty if isinstance(f, str)]))
        # W19: a checkpoint saved but never read back (the scheduler stops asking until it is)
        saved = requests.get('saved') if isinstance(requests.get('saved'), dict) else None
        if saved and now_ms - (saved.get('oldest_ms') or now_ms) >= 10 * MINUTE:
            flags.append(_flag('W19', RED, cid, kind='readback_pending', age_ms=now_ms - saved['oldest_ms']))
        # W4: messages left uncaptured while the chat tries to save
        pending = chat.get('pending_input') or {}
        count = pending.get('count') if type(pending.get('count')) is int else 0
        blocked = any(task.get('chat') == cid and _code_seen(task, 'REQUEST_CAPTURE_PENDING', now_ms, 30 * MINUTE, SAVE_OPERATIONS)
                      for task in events) or bool(waiting)
        if count and blocked:
            if count >= 10:
                flags.append(_flag('W4', RED, cid, waiting_messages=count))
            elif count >= 3 or now_ms - (pending.get('oldest_ms') or now_ms) >= 30 * MINUTE:
                flags.append(_flag('W4', AMBER, cid, waiting_messages=count))
        # 7.6.0 W18: automatic checkpoints went quiet (20 tool calls with no request, the chat still busy). 8.2.0: counted
        # from the last request or the last checkpoint, whichever is later, and in work, not on the clock: a break of the
        # person is no quiet time. Where the engine knows how much was added since, that decides: it asks after one step,
        # so two steps without a word are quiet, and less than that is not. A request that still waits is W1's to tell.
        since = max(chat.get('last_request_ms') or 0, _moment((chat.get('last_checkpoint') or {}).get('created')))
        tools = _entries(ring_map, session=cid, since_ms=since, events=TOOL_EVENTS)
        if checkpoints_on and not waiting and len(tools) >= hook_outcomes.KEEP and now_ms - tools[-1]['at_ms'] <= HOUR:
            work = chat.get('work') if isinstance(chat.get('work'), dict) else {}
            grown, step = (work.get(key) if type(work.get(key)) is int else None for key in ('grown', 'step'))
            worked = _worked(([since] if since else []) + [t['at_ms'] for t in tools])
            if grown is not None and step:
                quiet = grown >= 2 * step
            else:
                quiet = worked >= 30 * MINUTE or (work.get('tools') or 0) >= 60
            if quiet:
                flags.append(_flag('W18', AMBER, cid, tool_calls=max(len(tools), work.get('tools') or 0), worked_ms=worked))
        # 7.6.0 W22: memory not reachable (a checkpoint waited 30 minutes, no memory call since, the chat still busy)
        if waiting:
            oldest = min(v.get('oldest_ms') or now_ms for v in waiting)
            calls = [t.get('last_call_ms') for t in events if t.get('chat') == cid and type(t.get('last_call_ms')) is int]
            busy = _entries(ring_map, session=cid, since_ms=now_ms - 30 * MINUTE)
            if now_ms - oldest >= 30 * MINUTE and busy and not any(at >= oldest for at in calls):
                flags.append(_flag('W22', RED, cid, age_ms=now_ms - oldest))
    for task in events:
        cid = task.get('chat') if isinstance(task.get('chat'), str) else None
        app_host = APP_OF_FACTS.get(task.get('app'))
        if app_host is not None and app_host != host:
            continue
        # W3: a save refused because the chat no longer holds its task. 8.2.0: a turn that ran out by the clock is no trouble
        # by itself (checkpoints need none), and a save that went through since says the chat took a new one.
        if _code_seen(task, 'FENCE_EXPIRED', now_ms, 30 * MINUTE) and _saved(task) <= task['codes']['FENCE_EXPIRED']['last_ms']:
            flags.append(_flag('W3', AMBER, cid, code='FENCE_EXPIRED', count=task['codes']['FENCE_EXPIRED'].get('count')))
        # W13: memory ran out of room (red at a refusal, amber before it)
        sizes = [s for s in task.get('size') or [] if isinstance(s, dict) and now_ms - (s.get('at_ms') or 0) <= DAY]
        for item in sizes:
            if item.get('kind') in ('catch_up_exceeded', 'must_have_floor_exceeded'):
                flags.append(_flag('W13', RED, cid, kind=item['kind'], needed_bytes=item.get('needed_bytes'),
                                   floor_bytes=item.get('floor_bytes'), at_ms=item.get('at_ms')))
            elif item.get('kind') == 'catch_up_near_ceiling':
                flags.append(_flag('W13', AMBER, cid, kind='near_ceiling', used_bytes=item.get('used_bytes'),
                                   ceiling_bytes=item.get('ceiling_bytes')))
        if _code_seen(task, 'RECOVERY_BUDGET_EXCEEDED', now_ms, DAY):
            flags.append(_flag('W13', RED, cid, kind='recovery_refused', code='RECOVERY_BUDGET_EXCEEDED'))
        notes = task.get('budget_notes') or {}
        if type(notes.get('run')) is int and notes['run'] >= 3 and now_ms - (notes.get('last_ms') or 0) <= DAY:
            flags.append(_flag('W13', AMBER, cid, kind='budget_notes_in_a_row', run=notes['run']))
        # W16: memory cannot save here; W19: recovery delivery failed
        code = _cannot_save(task, events, now_ms)
        if code:
            flags.append(_flag('W16', RED, cid, code=code))
        if _code_seen(task, 'RECOVERY_DELIVERY_INCOMPLETE', now_ms, DAY):
            flags.append(_flag('W19', RED, cid, code='RECOVERY_DELIVERY_INCOMPLETE'))
        # W6: a finished request reopened by selection, with no message from the person just before it
        for item in task.get('lifecycle') or []:
            if isinstance(item, dict) and item.get('kind') == 'request_reopened' and now_ms - (item.get('at_ms') or 0) <= DAY:
                prompts = _entries(ring_map, session=cid, since_ms=(item.get('at_ms') or 0) - 2 * MINUTE, events=('UserPromptSubmit',))
                if not [p for p in prompts if p['at_ms'] <= (item.get('at_ms') or 0)]:
                    flags.append(_flag('W6', AMBER, cid, reason=item.get('reason')))
    # 7.6.0 W17: the AI keeps getting refused (amber: 3 in 10 minutes; red: 10, counted over time by the caller)
    counted = context.get('refusals') or {}
    for task in events:
        cid = task.get('chat') if isinstance(task.get('chat'), str) else None
        app_host = APP_OF_FACTS.get(task.get('app'))
        if app_host is not None and app_host != host:
            continue
        recent = _refusals(task, now_ms)
        # 8.2.0: the count over time knows nothing of a save in between, so it counts only when there was none.
        count = len(recent) if now_ms - _saved(task) <= 10 * MINUTE else max(len(recent), counted.get(task.get('task_key'), 0))
        if count >= 3:
            codes = sorted({r['code'] for r in recent if CODE.fullmatch(str(r.get('code')))})[:3]
            flags.append(_flag('W17', RED if count >= 10 else AMBER, cid, count=count, code=codes[0] if codes else None))
    # 7.6.0 W21: settings changed outside the panel (names only)
    invalid, edited = settings_fact.get('invalid') or [], settings_fact.get('outside_edits') or []
    if invalid or edited:
        flags.append(_flag('W21', AMBER, None, ignored_values=len(invalid), edited_outside=len(edited)))
    # W5: background jobs stuck (the whole project). 7.6.0: by kind when the engine reports kinds.
    if isinstance((fact or {}).get('jobs_by_kind'), dict):
        since = fact.get('deliveries_since_ms')
        flags += _w5_by_kind(now_ms, fact['jobs_by_kind'], fact.get('jobs_failed_7d'), context.get('background'),
                             since if isinstance(since, list) else ())
    jobs = {} if isinstance((fact or {}).get('jobs_by_kind'), dict) else ((fact or {}).get('jobs') or {})
    waiting = [v for k, v in jobs.items() if k in ('queued', 'retry_wait', 'blocked', 'running') and isinstance(v, dict)]
    failed = jobs.get('failed') if isinstance(jobs.get('failed'), dict) else {}
    if waiting:
        oldest = min(v.get('oldest_ms') or now_ms for v in waiting)
        attempts = max((v.get('max_attempts') or 0) for v in waiting)
        if now_ms - oldest >= DAY:
            flags.append(_flag('W5', RED, None, waiting=sum(v.get('count', 0) for v in waiting), age_ms=now_ms - oldest))
        elif now_ms - oldest >= HOUR or attempts >= 3:
            flags.append(_flag('W5', AMBER, None, waiting=sum(v.get('count', 0) for v in waiting), age_ms=now_ms - oldest,
                               attempts=attempts))
    if failed.get('count', 0) >= 3:
        flags.append(_flag('W5', AMBER, None, failed=failed['count']))
    # W11: a rule dropped by a tidy-up (a chat's change, never the person's own retirement in the panel)
    rules = (fact or {}).get('rules') or {}
    passes = [p for p in ((fact or {}).get('tidy_up') or {}).get('passes') or [] if isinstance(p, dict)]
    for change in rules.get('changed_7d') or []:
        if not isinstance(change, dict) or change.get('status') == 'accepted' or change.get('by_app') == 'panel':
            continue
        near_pass = any(abs((p.get('at_ms') or 0) - (change.get('at_ms') or 0)) <= 15 * MINUTE for p in passes)
        if near_pass and change.get('status') in ('superseded', 'rejected', 'retired', 'deleted'):
            flags.append(_flag('W11', RED, change.get('by_chat'), record=change.get('id'), status=change.get('status')))
    rejected = ((fact or {}).get('tidy_up') or {}).get('constraints_rejected_7d')
    if type(rejected) is int and rejected > 0:
        flags.append(_flag('W11', AMBER, None, kind='constraint_notes_rejected', count=rejected))
    # 8.0.1 W24: tidy-ups save nothing (the whole project, from the chores' report)
    flags += _w24(now_ms, context.get('background'))
    # W7: hooks timing out or stopped by the app; W14: hooks run but do nothing
    for event, entries in ring_map.items():
        # 7.6.0: the last 20 calls of the last 7 days (two stops from weeks before once kept W7 amber).
        recent = [e for e in entries if int(e.get('started_at', 0) * 1000) >= now_ms - LOOK_BACK_MS][-20:]
        stopped = [e for e in recent if e.get('status') in ('timeout', 'host_stopped')]
        in_a_row = 0
        for e in reversed(recent):
            if e.get('status') not in ('timeout', 'host_stopped'):
                break
            in_a_row += 1
        if len(stopped) >= 5 or in_a_row >= 3:
            flags.append(_flag('W7', RED, None, event=event, stopped=len(stopped), in_a_row=in_a_row))
        elif len(stopped) >= 2:
            flags.append(_flag('W7', AMBER, None, event=event, stopped=len(stopped)))
    every = _entries(ring_map)[-5:]
    if len(every) == 5 and all(e.get('status') in NOTHING_DONE or e.get('engine_code') in NOTHING_DONE_CODES for e in every):
        flags.append(_flag('W14', RED, None, last=[e.get('error_code') or e.get('engine_code') or e.get('status') for e in every]))
    # Context the hook path cannot see in the files above (W8, W9, W15, W16 switch, W23), given by the caller.
    for item in context.get('extra_flags') or []:
        if isinstance(item, dict) and item.get('rule') in RULES and item.get('level') in LEVELS:
            flags.append(_flag(item['rule'], item['level'], item.get('chat'), **(item.get('evidence') or {})))
    return _dedupe(flags)


def _code_seen(task, code, now_ms, within_ms, operations=None):
    item = (task.get('codes') or {}).get(code)
    if not isinstance(item, dict) or now_ms - (item.get('last_ms') or 0) > within_ms:
        return False
    return operations is None or bool(set(item.get('operations') or []) & set(operations))


def _dedupe(flags):
    best = {}
    for flag in flags:
        key = (flag['rule'], flag['chat'])
        if key not in best or (flag['level'] == RED and best[key]['level'] == AMBER):
            best[key] = flag
    return sorted(best.values(), key=lambda f: (f['rule'], f['chat'] or ''))


# ---------------------------------------------------------------- the context only Setup knows
def context(data, host, project_key, project_root, state, event=None, now_ms=None):
    """Flags from Setup's own files: W8 (a chat's transcript grows with no hook), W9 (one chat, two projects),
    W16 (Claude Code saving switched off while requests are open), W23 (asks and fence refusals)."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    extra = []
    session = None
    if isinstance(event, dict):
        session = hook_outcomes.session_digest(host, event.get('session_id') or event.get('thread_id'))
    try:
        extra += _sessions(data, host, project_key, session, now_ms)
    except Exception:  # noqa: BLE001
        pass
    try:
        extra += _transcripts(data, project_key, session, event, now_ms, host)
    except Exception:  # noqa: BLE001
        pass
    try:
        extra += _long_work(state, project_root, now_ms)
    except Exception:  # noqa: BLE001
        pass
    try:
        extra += _fences(data, project_root, now_ms, state)
    except Exception:  # noqa: BLE001
        pass
    try:
        entry = _project_entry(state, project_root)
        grant = (entry or {}).get('claude_code_grant')
        fact = facts(project_root)
        if host == 'claude-code' and entry is not None and not (isinstance(grant, dict) and grant.get('state') == 'active'):
            open_requests = sum((c.get('requests') or {}).get('open', 0) for c in _chat_rows(fact) if c.get('app') == 'code')
            if open_requests:
                extra.append({'rule': 'W16', 'level': RED, 'evidence': {'kind': 'claude_code_saving_off',
                                                                         'open_requests': open_requests}})
    except Exception:  # noqa: BLE001
        pass
    try:
        counts = _refusal_counts(data, project_key, facts(project_root), now_ms)
    except Exception:  # noqa: BLE001
        counts = {}
    return {'extra_flags': extra, 'refusals': counts}


def _project_entry(state, project_root):
    projects = (state or {}).get('projects') if isinstance(state, dict) else None
    if not isinstance(projects, dict):
        return None
    named = os.path.normcase(str(project_root))
    matches = [v for k, v in projects.items() if os.path.normcase(k) == named and isinstance(v, dict)]
    return matches[0] if len(matches) == 1 else None


def _sessions(data, host, project_key, session, now_ms):
    """W9: the same chat reached two different projects within a day."""
    if not session:
        return []
    with _locked(data) as held:
        return _sessions_locked(data, host, project_key, session, now_ms) if held else []


def _sessions_locked(data, host, project_key, session, now_ms):
    path = folder(data) / 'sessions.json'
    state = _read(path, STATE_MAX_BYTES, {'format': FORMAT, 'chats': {}})
    chats = state.get('chats') if isinstance(state.get('chats'), dict) else {}
    flags = []
    key = host + ':' + session
    seen = chats.get(key) if isinstance(chats.get(key), dict) else None
    project = project_digest(project_key)
    if seen and seen.get('project') != project and now_ms - (seen.get('at_ms') or 0) <= DAY:
        flags.append({'rule': 'W9', 'level': RED, 'chat': session, 'evidence': {'other_project': seen.get('project')}})
    chats[key] = {'project': project, 'at_ms': now_ms}
    if len(chats) > 400:
        for old in sorted(chats, key=lambda k: chats[k].get('at_ms') or 0)[:len(chats) - 400]:
            del chats[old]
    _write(path, {'format': FORMAT, 'chats': chats})
    return flags


def _transcripts(data, project_key, session, event, now_ms, host=None):
    """W8 (Claude Code): a chat's own transcript keeps growing but no hook of that chat has arrived for 10 minutes.
    The transcript path is remembered privately (never in a flag or the log); only its size and time are read."""
    with _locked(data) as held:
        return _transcripts_locked(data, project_key, session, event, now_ms, host) if held else []


def _transcripts_locked(data, project_key, session, event, now_ms, host=None):
    path = folder(data) / 'transcripts.json'
    state = _read(path, STATE_MAX_BYTES, {'format': FORMAT, 'projects': {}})
    projects = state.get('projects') if isinstance(state.get('projects'), dict) else {}
    project = project_digest(project_key)
    known = projects.get(project) if isinstance(projects.get(project), dict) else {}
    transcript = event.get('transcript_path') if isinstance(event, dict) else None
    if session and isinstance(transcript, str) and os.path.isabs(transcript) and transcript.endswith('.jsonl'):
        try:
            size = os.stat(transcript).st_size
        except OSError:
            size = None
        known[session] = {'path': transcript, 'size': size, 'hook_ms': now_ms, 'app': host or 'claude-code'}
    flags = _silent_chats(known, now_ms, host, skip=session)
    for chat, item in list(known.items()):
        if isinstance(item, dict) and now_ms - (item.get('hook_ms') or 0) > 7 * DAY:
            del known[chat]
    projects[project] = dict(list(known.items())[-24:])
    _write(path, {'format': FORMAT, 'projects': projects})
    return flags


def _silent_chats(known, now_ms, host=None, skip=None):
    """W8: chats of this app whose transcript grew by more than 50 KB with no hook of theirs for 10 minutes."""
    flags = []
    for chat, item in list(known.items()):
        if chat == skip or not isinstance(item, dict) or not isinstance(item.get('path'), str):
            continue
        if host is not None and item.get('app', 'claude-code') != host:
            continue
        try:
            info = os.stat(item['path'])
        except OSError:
            continue
        grown = info.st_size - (item.get('size') or 0)
        quiet = now_ms - (item.get('hook_ms') or now_ms)
        if grown > 50000 and quiet >= 10 * MINUTE and int(info.st_mtime * 1000) > (item.get('hook_ms') or 0) + 5 * MINUTE:
            flags.append({'rule': 'W8', 'level': RED, 'chat': chat, 'evidence': {'grown_bytes': grown, 'quiet_ms': quiet}})
    return flags


def _silent_now(data, project_key, host, now_ms):
    """7.6.0: W8 between hooks (the background watcher's minute), reading only."""
    state = _read(folder(data) / 'transcripts.json', STATE_MAX_BYTES, {}) or {}
    projects = state.get('projects') if isinstance(state.get('projects'), dict) else {}
    known = projects.get(project_digest(project_key))
    return _silent_chats(known, now_ms, host) if isinstance(known, dict) else []


def _refusal_counts(data, project_key, fact, now_ms):
    """7.6.0 W17's red: refusals in the last 10 minutes counted over time (the engine keeps only the last 8 with
    their times). A total per task at most once a minute in watch/refusals.json, kept 20 minutes."""
    tasks = {t['task_key']: refusal_total(t) for t in _events(fact)}
    if not tasks:
        return {}
    with _locked(data) as held:
        if not held:
            return {}
        path = folder(data) / 'refusals.json'
        state = _read(path, STATE_MAX_BYTES, {}) or {}
        projects = {k: v for k, v in (state.get('projects') or {}).items() if isinstance(v, dict) and any(
            isinstance(h, list) and h and isinstance(h[-1], list) and now_ms - h[-1][0] <= 20 * MINUTE for h in v.values())}
        digest = project_digest(project_key)
        mine = projects.get(digest) if isinstance(projects.get(digest), dict) else {}
        out, keep = {}, {}
        for key, total in list(tasks.items())[:24]:
            history = [h for h in mine.get(key) or [] if isinstance(h, list) and len(h) == 2 and type(h[0]) is int
                       and type(h[1]) is int and now_ms - h[0] <= 20 * MINUTE]
            older = [h for h in history if h[0] <= now_ms - 10 * MINUTE]
            base = older[-1][1] if older else (history[0][1] if history else total)
            out[key] = max(total - base, 0)
            if not history or now_ms - history[-1][0] >= MINUTE:
                history.append([now_ms, total])
            keep[key] = history[-30:]
        projects[digest] = keep
        _write(path, {'format': FORMAT, 'projects': projects})
        return out


def _long_work(state, project_root, now_ms):
    """7.6.0 W20: long work that started and has not finished: a Setup run or Go back marked running (amber after 30
    minutes), or one of the project's update journals left part way (amber after 10 minutes); red after a day."""
    out = []

    def add(kind, age, amber_after):
        level = RED if age >= DAY else AMBER if age >= amber_after else None
        if level:
            out.append({'rule': 'W20', 'level': level, 'evidence': {'kind': kind, 'age_ms': age}})

    operation = (state or {}).get('operation')
    if isinstance(operation, dict) and operation.get('state') == 'running' and isinstance(operation.get('started'), (int, float)):
        add('setup_' + (operation.get('mode') if operation.get('mode') in ('install', 'uninstall', 'move') else 'run'),
            now_ms - int(operation['started'] * 1000), 30 * MINUTE)
    back = (state or {}).get('rollback')
    if isinstance(back, dict) and back.get('state') == 'running' and isinstance(back.get('started'), (int, float)) \
            and str(project_root) in (back.get('projects') or []):
        add('go_back', now_ms - int(back['started'] * 1000), 30 * MINUTE)
    runtime = Path(project_root) / 'project_memory' / 'runtime'
    try:
        from .upgrade_backups import installed_version, _version_key, _journal
        installed = _version_key(installed_version(runtime.parent) or '0')
        journals = sorted(runtime.glob('upgrade-*.json'))[-20:] + sorted(runtime.glob('rollback-*.json'))[-20:]
        for path in journals:
            version = path.stem.split('-', 1)[1]
            if _version_key(version) < installed or path.is_symlink():
                continue                      # an older version's journal: a later update finished
            value = _journal(path)
            mtime = int(path.stat().st_mtime * 1000)
            if value and value.get('state') != 'complete' and now_ms - mtime <= 7 * DAY:
                add('update' if path.name.startswith('upgrade-') else 'project_go_back', now_ms - mtime, 10 * MINUTE)
    except (OSError, ValueError):
        pass
    return out


def _fences(data, project_root, now_ms, state=None):
    """W23: chats asking to read another project (waiting for the person), or hitting private or locked projects.
    Watches and tells only: the engine and the connectors enforce every fence themselves."""
    flags = []
    try:
        from .families import open_asks
        asks = [a for a in open_asks(state or {}, data, now_ms=now_ms) if isinstance(a, dict) and
                os.path.normcase(str(a.get('from') or '')) == os.path.normcase(str(project_root))]
    except Exception:  # noqa: BLE001
        asks = []
    if asks:
        flags.append({'rule': 'W23', 'level': AMBER, 'evidence': {'kind': 'asks_waiting', 'count': len(asks)}})
    from .project_access import read_log_path
    raw = _read(read_log_path(data, project_root), 256 * 1024)
    refusals = [e for e in (raw or {}).get('reads') or [] if isinstance(e, dict) and e.get('ok') is False
                and e.get('code') in FENCES and now_ms - (e.get('at_ms') or 0) <= DAY]
    if len(refusals) >= 3:
        flags.append({'rule': 'W23', 'level': AMBER, 'evidence': {'kind': 'fence_refusals', 'count': len(refusals),
                                                                  'code': refusals[-1].get('code')}})
    return flags


# ---------------------------------------------------------------- flags, size fixes and notifications
def flags_path(data, host, project_key):
    return folder(data) / 'flags' / host / (project_digest(project_key) + '.json')


def current_flags(data, host, project_key):
    raw = _read(flags_path(data, host, project_key), FLAGS_MAX_BYTES, {}) or {}
    return [f for f in raw.get('flags') or [] if isinstance(f, dict) and f.get('rule') in RULES and f.get('level') in LEVELS]


def apply(data, host, project_key, flags, now_ms=None, *, project_root=None, config=None, name=None, settle_ms=0):
    """Merge the new flags into the current ones (first and last seen, count), clear what passes again, log every
    change, raise a size limit one step where W13 allows it, and send at most a few notifications for new reds.
    8.2.0: with settle_ms (the watcher's own checks) a flag of SETTLES waits: it is told, shown and logged only when it
    is still there that much later, and one that goes before leaves nothing behind."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    config = config or settings(data)
    with _locked(data) as held:
        if not held:
            return current_flags(data, host, project_key)
        return _apply_locked(data, host, project_key, flags, now_ms, project_root, config, name, settle_ms)


def _apply_locked(data, host, project_key, flags, now_ms, project_root, config, name, settle_ms=0):
    flags = [f for f in flags if active(config, project_key, f['rule'])]
    previous = {(f['rule'], f.get('chat')): f for f in current_flags(data, host, project_key)}
    before = (_read(flags_path(data, host, project_key), FLAGS_MAX_BYTES, {}) or {}).get('waiting')
    before = {(w['rule'], w.get('chat')): w['since_ms'] for w in (before if isinstance(before, list) else [])
              if isinstance(w, dict) and w.get('rule') in SETTLES and type(w.get('since_ms')) is int}
    merged, changes, waiting = [], [], []
    for flag in flags:
        key = (flag['rule'], flag['chat'])
        old = previous.pop(key, None)
        since = before.get(key, now_ms)
        if old is None and flag['rule'] in SETTLES and 0 <= now_ms - since < settle_ms:
            waiting.append({'rule': flag['rule'], 'chat': flag['chat'], 'since_ms': since})
            continue
        item = {'rule': flag['rule'], 'level': flag['level'], 'chat': flag['chat'], 'evidence': flag['evidence'],
                'first_ms': (old or {}).get('first_ms', since), 'last_ms': now_ms,
                'count': min(((old or {}).get('count') or 0) + 1, 10 ** 6),
                'false_alarm': bool((old or {}).get('false_alarm'))}
        merged.append(item)
        if old is None or old.get('level') != flag['level']:
            changes.append(('new' if old is None else 'level', item))
    for old in previous.values():
        changes.append(('cleared', old))
    _write(flags_path(data, host, project_key), {'format': FORMAT, 'app': host, 'project': project_digest(project_key),
                                                 'updated_ms': now_ms, 'flags': merged, **({'waiting': waiting} if waiting else {})})
    for change, item in changes:
        log(data, {'change': change, 'app': host, 'project': project_digest(project_key), 'rule': item['rule'],
                   'level': item['level'], 'chat': item.get('chat'), 'evidence': item.get('evidence')}, now_ms)
    raised = []
    if project_root is not None:
        for change, item in changes:
            if change in ('new', 'level') and item['rule'] == 'W13' and item['level'] == RED:
                done = _raise_for(data, project_root, project_key, host, item, now_ms)
                if done:
                    raised.append(done)
    news = [item for change, item in changes if change in ('new', 'level') and item['level'] == RED]
    if config['notifications'] and (news or raised):
        notify(data, host, project_key, news, raised, now_ms, name=name)
    return merged


def _explicit_catch_up(data, project_root):
    """True when the person set a catch-up size themselves (control panel or config.yaml): never overridden."""
    settings_file = Path(data) / 'settings.json'
    raw = _read(settings_file, 1024 * 1024, {}) or {}
    for key, entry in (raw.get('projects') or {}).items() if isinstance(raw.get('projects'), dict) else ():
        if (isinstance(entry, dict) and os.path.normcase(os.path.realpath(key)) == os.path.normcase(os.path.realpath(str(project_root)))
                and 'continuity.catch_up_max_bytes' in (entry.get('values') or {})):
            return True
    try:
        text = (Path(project_root) / 'project_memory' / 'config.yaml').read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return False
    return re.search(r'^\s+catch_up_max_bytes\s*:', text, re.M) is not None


def limits_state(data):
    return _read(folder(data) / 'limits.json', 256 * 1024, {'format': FORMAT, 'projects': {}}) or {'format': FORMAT, 'projects': {}}


def raised_limits(data, project_root):
    """{name: {'value', 'steps': [...]}} the watcher raised for this project (only limits above their default)."""
    state = limits_state(data)
    named = os.path.normcase(os.path.realpath(str(project_root)))
    for key, entry in (state.get('projects') or {}).items():
        if os.path.normcase(key) == named and isinstance(entry, dict):
            return {k: v for k, v in entry.items() if k in LIMITS and isinstance(v, dict) and
                    v.get('value') in LIMITS[k][2] and v['value'] > LIMITS[k][0]}
    return {}


def _raise_for(data, project_root, project_key, host, flag, now_ms):
    kind = (flag.get('evidence') or {}).get('kind')
    name = {'catch_up_exceeded': 'catch_up_max_bytes', 'must_have_floor_exceeded': 'must_have_floor_bytes'}.get(kind)
    if name is None:
        return None
    if name == 'catch_up_max_bytes' and _explicit_catch_up(data, project_root):
        log(data, {'change': 'not_raised', 'reason': 'persons_own_setting', 'app': host,
                   'project': project_digest(project_key), 'rule': 'W13', 'limit': name}, now_ms)
        return None
    return raise_limit(data, project_root, name, now_ms, project_key=project_key, host=host)


def raise_limit(data, project_root, name, now_ms=None, *, project_key=None, host=None):
    """One step up, at most 2 a day, never past the hard maximum. Returns the step, or None at the maximum or the
    daily cap (both logged; at the maximum the flag stays red for the person)."""
    from .system import setup_lock
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    default, maximum, steps = LIMITS[name]
    with setup_lock(Path(data)):
        state = limits_state(data)
        projects = state.setdefault('projects', {})
        key = os.path.realpath(str(project_root))
        entry = projects.setdefault(key, {})
        item = entry.get(name) if isinstance(entry.get(name), dict) else {'value': default, 'steps': []}
        value = item.get('value') if item.get('value') in steps else default
        recent = [s for s in item.get('steps') or [] if isinstance(s, dict) and not s.get('undo')
                  and now_ms - (s.get('at_ms') or 0) < DAY]
        project = project_digest(project_key or hashlib.sha256(str(project_root).encode()).hexdigest())
        if value >= maximum:
            log(data, {'change': 'at_maximum', 'app': host, 'project': project, 'rule': 'W13', 'limit': name,
                       'value': value}, now_ms)
            return None
        if len(recent) >= RAISES_PER_DAY:
            log(data, {'change': 'daily_cap', 'app': host, 'project': project, 'rule': 'W13', 'limit': name,
                       'value': value}, now_ms)
            return None
        new = steps[steps.index(value) + 1]
        item = {'value': new, 'steps': (item.get('steps') or [])[-9:] + [{'from': value, 'to': new, 'at_ms': now_ms}]}
        entry[name] = item
        _write(folder(data) / 'limits.json', state)
    log(data, {'change': 'raised', 'app': host, 'project': project, 'rule': 'W13', 'limit': name, 'from_bytes': value,
               'to_bytes': new}, now_ms)
    return {'limit': name, 'from_bytes': value, 'to_bytes': new}


def undo_limit(data, project_root, name, now_ms=None):
    """The control panel's Undo: back to the default (the engine's own limit). The steps stay in the history, so
    the daily cap still counts them and Undo can never turn into a loop of raises."""
    from .system import setup_lock
    if name not in LIMITS:
        raise ValueError('Unknown limit.')
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    previous = None
    with setup_lock(Path(data)):
        state = limits_state(data)
        named = os.path.normcase(os.path.realpath(str(project_root)))
        for key, entry in list((state.get('projects') or {}).items()):
            item = entry.get(name) if isinstance(entry, dict) else None
            if os.path.normcase(key) == named and isinstance(item, dict) and item.get('value', LIMITS[name][0]) > LIMITS[name][0]:
                previous = item.get('value')
                entry[name] = {'value': LIMITS[name][0], 'steps': (item.get('steps') or [])[-9:] + [
                    {'from': previous, 'to': LIMITS[name][0], 'at_ms': now_ms, 'undo': True}]}
        if previous is not None:
            _write(folder(data) / 'limits.json', state)
    if previous is not None:
        log(data, {'change': 'undone', 'limit': name, 'from_bytes': previous,
                   'project': project_digest(hashlib.sha256(str(project_root).encode()).hexdigest())}, now_ms)
    return previous is not None


def mark_false_alarm(data, host, project_key, rule, chat=None, now_ms=None):
    """The panel's "false alarm" button: kept on the flag and in the log, for tuning the thresholds."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    with _locked(data, wait=5.0) as held:
        return _mark_false_alarm_locked(data, host, project_key, rule, chat, now_ms) if held else False


def _mark_false_alarm_locked(data, host, project_key, rule, chat, now_ms):
    path = flags_path(data, host, project_key)
    raw = _read(path, FLAGS_MAX_BYTES, {}) or {}
    hit = False
    for flag in raw.get('flags') or []:
        if isinstance(flag, dict) and flag.get('rule') == rule and flag.get('chat') == chat:
            flag['false_alarm'] = True
            hit = True
    if hit:
        _write(path, raw)
        log(data, {'change': 'false_alarm', 'app': host, 'project': project_digest(project_key), 'rule': rule, 'chat': chat}, now_ms)
    return hit


def notify(data, host, project_key, news, raised, now_ms, *, name=None):
    """A desktop notification for new reds (and after a size raise): one per rule per project every 6 hours, 3 a day
    in all. macOS: osascript; Windows: a PowerShell toast; Linux: notify-send where present. Never waits for it."""
    with _locked(data) as held:
        return _notify_locked(data, host, project_key, news, raised, now_ms, name) if held else False


def _notify_locked(data, host, project_key, news, raised, now_ms, name):
    path = folder(data) / 'notify.json'
    state = _read(path, STATE_MAX_BYTES, {'format': FORMAT}) or {'format': FORMAT}
    today = datetime.datetime.fromtimestamp(now_ms / 1000).strftime('%Y-%m-%d')
    if state.get('day') != today:
        state = {'format': FORMAT, 'day': today, 'count': 0, 'last': state.get('last') or {}}
    lines = []
    for item in news:
        key = project_digest(project_key) + ':' + item['rule']
        if now_ms - (state['last'].get(key) or 0) < NOTIFY_SPACING_MS:
            continue
        state['last'][key] = now_ms
        lines.append(RULES[item['rule']][0])
    for step in raised:
        lines.append('A chat got more room to read its memory: {} KB'.format(step['to_bytes'] // 1024))
    if not lines or state.get('count', 0) >= NOTIFY_PER_DAY:
        _write(path, state)
        return False
    state['count'] = state.get('count', 0) + 1
    _write(path, state)
    title = 'Project Memory'
    where = (name + ': ') if isinstance(name, str) and name else ''      # 8.2.0: the project first, so every title reads well
    body = where + lines[0] + ('.' if len(lines) == 1 else ' (and {} more).'.format(len(lines) - 1)) + ' See the control panel, Watcher.'
    _send(title, body)
    log(data, {'change': 'notified', 'app': host, 'project': project_digest(project_key), 'count': len(lines)}, now_ms)
    return True


def _send(title, body):
    if os.environ.get('PROJECT_MEMORY_WATCH_NOTIFY', '').strip().lower() in ('0', 'off', 'false', 'no'):
        return
    clean = lambda text: re.sub(r'[^\w .,:()\'-]', '', text)[:240]      # letters of every language; no quotes, $ or backslash
    try:
        if sys.platform == 'darwin':
            script = 'display notification "{}" with title "{}"'.format(clean(body), clean(title))
            subprocess.Popen(['/usr/bin/osascript', '-e', script], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        elif os.name == 'nt':
            ps = ('[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime] > $null;'
                  '$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(1);'
                  '$t=$x.GetElementsByTagName("text");$t.Item(0).AppendChild($x.CreateTextNode("{}")) > $null;'
                  '$t.Item(1).AppendChild($x.CreateTextNode("{}")) > $null;'
                  '[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("Project Memory").Show('
                  '[Windows.UI.Notifications.ToastNotification]::new($x))').format(clean(title), clean(body))
            subprocess.Popen(['powershell', '-NoProfile', '-NonInteractive', '-Command', ps], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        elif sys.platform.startswith('linux'):
            # Linux: the desktop's notifications through notify-send (libnotify), where the desktop has it.
            import shutil
            program = shutil.which('notify-send')
            if program:
                subprocess.Popen([program, '--app-name=Project Memory', clean(title), clean(body)],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
    except Exception:  # noqa: BLE001 - toasts unavailable: silently nothing
        pass


# ---------------------------------------------------------------- the three moments
def after_hook(data, host, project_root, registered, project_key, event_name, event, state, now_ms=None):
    """Moment 1: after a hook call (hook.py), once the answer is written. Never raises; bounded."""
    started = time.monotonic()
    try:
        config = settings(data)
        if not active(config, project_key):
            return None
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        with _locked(data) as held:
            if not held:
                return None     # another update is running; the next hook call checks again
            ring_map = rings(data, host, project_key)
            fact = facts(project_root)
            extra = context(data, host, project_key, project_root, state, event, now_ms)
            extra['background'] = background(project_root)
            flags = evaluate(now_ms, host, ring_map, fact, extra)
            name = _name(state, registered)
            return apply(data, host, project_key, flags, now_ms, project_root=project_root, config=config, name=name,
                         settle_ms=SETTLE_MS)
    except Exception as error:  # noqa: BLE001 - the watcher never changes a hook's outcome
        log(data, {'change': 'watcher_error', 'app': host, 'error': type(error).__name__[:64]})
        return None
    finally:
        elapsed = int((time.monotonic() - started) * 1000)
        if elapsed > 250:
            log(data, {'change': 'slow', 'app': host, 'elapsed_ms': elapsed})


def _name(state, registered):
    try:
        from .project_links import project_name
        return project_name(state, registered)
    except Exception:  # noqa: BLE001
        return None


def check_all(data, state, now_ms=None, *, hosts=('codex', 'claude-code', 'cowork')):
    """Moments 2 and 3: when Setup or the control panel opens (and after memory tool calls through Setup's own
    connectors): every registered project and app, plus W15 (never heard from). Returns {project: [flags]}."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    out, skipped = {}, set()
    config = settings(data)
    for root, entry in ((state or {}).get('projects') or {}).items():
        if not isinstance(entry, dict):
            continue
        key = hook_outcomes.project_key(root)
        if not active(config, key):
            continue
        for host in [h for h in entry.get('hosts') or [] if h in hosts]:
            try:
                with _locked(data, wait=2.0) as held:
                    if not held:     # another update is running: show what is there and move on
                        out.setdefault(root, {})[host] = current_flags(data, host, key)
                        skipped.add((root, host))
                        continue
                    ring_map = rings(data, host, key)
                    extra = {'extra_flags': []}
                    heard = any(ring_map.values())
                    # 7.6.0: Cowork has no hooks: "never heard from" is about hooks, so not for Cowork.
                    since = None if host == 'cowork' else _unheard_since(data, key, host, heard, now_ms)
                    set_up = (entry.get('set_up_ms') or {}).get(host) if isinstance(entry.get('set_up_ms'), dict) else None
                    if since is not None and type(set_up) is int:
                        since = min(since, set_up)     # 7.6.0: from when Setup set it up, where Setup recorded it
                    if not heard and since is not None:
                        age = now_ms - since
                        if age >= 3 * DAY:
                            extra['extra_flags'].append({'rule': 'W15', 'level': RED, 'evidence': {'age_ms': age}})
                        elif age >= DAY:
                            extra['extra_flags'].append({'rule': 'W15', 'level': AMBER, 'evidence': {'age_ms': age}})
                    try:
                        extra['extra_flags'] += _fences(data, root, now_ms, state)
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        from . import backups                    # 8.3.0
                        extra['extra_flags'] += backups.flags(data, root, now_ms)
                    except Exception:  # noqa: BLE001
                        pass
                    extra['background'] = background(root)
                    fact = facts(root)
                    for more in (lambda: _silent_now(data, key, host, now_ms), lambda: _long_work(state, root, now_ms)):
                        try:
                            extra['extra_flags'] += more()
                        except Exception:  # noqa: BLE001
                            pass
                    try:
                        extra['refusals'] = _refusal_counts(data, key, fact, now_ms)
                    except Exception:  # noqa: BLE001
                        pass
                    flags = evaluate(now_ms, host, ring_map, fact, extra)
                    out.setdefault(root, {})[host] = apply(data, host, key, flags, now_ms, project_root=root, config=config,
                                                           name=_name(state, root), settle_ms=SETTLE_MS)
            except Exception as error:  # noqa: BLE001
                log(data, {'change': 'watcher_error', 'app': host, 'error': type(error).__name__[:64]})
    try:
        _record_passed(data, out, now_ms, skipped)
    except Exception:  # noqa: BLE001 - the board is a convenience
        pass
    try:
        record_sizes(data, state, now_ms)
    except Exception:  # noqa: BLE001 - the weekly summary is a convenience
        pass
    try:
        drop_unlisted(data, state, now_ms)
    except Exception:  # noqa: BLE001
        pass
    return out


def outside_change(data):
    """7.6.0 (F4): Setup's state file changed by something other than Setup since Setup last wrote it
    (Setup seals each of its own writes: pmsetup.system.seal_state). {'at_ms': when the file changed} or None.
    No seal yet (an older Setup wrote last) says nothing."""
    path = Path(data) / 'installation.json'
    seal = _read(folder(data) / 'state-seal.json', 16 * 1024)
    if not seal or not isinstance(seal.get('sha256'), str):
        return None
    try:
        if path.is_symlink() or path.stat().st_size > 16 * 1024 * 1024:
            return None
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        changed = int(path.stat().st_mtime * 1000)
    except OSError:
        return None
    return None if digest == seal['sha256'] else {'at_ms': changed}


def reseal(data, now_ms=None):
    """The person says the outside change was expected: the file as it is now becomes Setup's again (logged)."""
    from .system import seal_state
    path = Path(data) / 'installation.json'
    seal_state(path, path.read_bytes())
    log(data, {'change': 'accepted_outside_change'}, now_ms)


def drop_unlisted(data, state, now_ms=None):
    """7.6.0 (F4): flags of a project that moved or left Setup's list go (an old place once still showed red
    after a project moved). Only the watcher's own files; each drop is a line in the log."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    listed = {project_digest(hook_outcomes.project_key(root)) for root in ((state or {}).get('projects') or {})}
    if not listed:
        return []          # an empty or unread list is never a reason to drop anything
    dropped = []
    with _locked(data) as held:
        if not held:
            return []
        base = folder(data) / 'flags'
        for host_folder in (base.iterdir() if base.is_dir() else ()):
            if not host_folder.is_dir() or host_folder.is_symlink() or host_folder.name not in APP_OF_FACTS.values():
                continue
            for path in host_folder.glob('*.json'):
                if path.stem in listed or path.is_symlink() or not DIGEST.fullmatch(path.stem):
                    continue
                path.unlink()
                dropped.append((host_folder.name, path.stem))
                log(data, {'change': 'dropped', 'app': host_folder.name, 'project': path.stem}, now_ms)
        unheard = folder(data) / 'unheard.json'
        raw = _read(unheard, STATE_MAX_BYTES, {}) or {}
        first = raw.get('first') if isinstance(raw.get('first'), dict) else {}
        kept = {k: v for k, v in first.items() if k.split(':', 1)[0] in listed}
        if len(kept) != len(first):
            _write(unheard, {'format': FORMAT, 'first': kept})
    return dropped


# ---------------------------------------------------------------- 7.6.0: sizes once a day, the week
SIZES_NAME = 'sizes.jsonl'
SIZES_DAYS = 90
STORE_FILES = ('memory.sqlite', 'memory.sqlite-wal', 'continuity.sqlite', 'continuity.sqlite-wal')


def _day(now_ms):
    return datetime.datetime.fromtimestamp(now_ms / 1000).strftime('%Y-%m-%d')


def _bytes(folder):
    total = 0
    for dirpath, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                continue
    return total


def project_sizes(project_root):
    """Sizes in bytes from file sizes only (no memory database is opened): the two stores, the upgrade backups,
    the runtime folder."""
    memory = Path(project_root) / 'project_memory'
    stores = 0
    for name in STORE_FILES:
        try:
            stores += (memory / name).stat().st_size
        except OSError:
            continue
    return {'stores': stores, 'backups': _bytes(memory / 'upgrade-audits') if (memory / 'upgrade-audits').is_dir() else 0,
            'runtime': _bytes(memory / 'runtime') if (memory / 'runtime').is_dir() else 0}


def record_sizes(data, state, now_ms=None):
    """Once a day: one line per project in <data>/watch/sizes.jsonl (fingerprints and byte counts only), kept 90
    days. Returns True when a day was written."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    today = _day(now_ms)
    path = folder(data) / SIZES_NAME
    lines = read_sizes(data, now_ms=now_ms, days=SIZES_DAYS)
    if any(item.get('day') == today for item in lines):
        return False
    with _locked(data) as held:
        if not held:
            return False
        fresh = []
        for root in ((state or {}).get('projects') or {}):
            if Path(root).is_dir():
                fresh.append(dict(project_sizes(root), day=today, at_ms=now_ms,
                                  project=project_digest(hook_outcomes.project_key(root))))
        keep = lines + fresh
        text = ''.join(json.dumps(item, sort_keys=True, separators=(',', ':')) + '\n' for item in keep[-20000:])
        from .system import atomic_write
        atomic_write(path, text.encode())
        return True


def read_sizes(data, *, now_ms=None, days=SIZES_DAYS):
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    path = folder(data) / SIZES_NAME
    out = []
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8 * LOG_MAX_BYTES:
            return out
        for line in path.read_text(encoding='utf-8').splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and type(item.get('at_ms')) is int and item['at_ms'] >= now_ms - days * DAY:
                out.append(item)
    except (OSError, UnicodeError):
        pass
    return out


def weekly(data, projects, now_ms=None):
    """The Watcher tab's week: flags raised and cleared, fixes started, limits raised, and how much each project's
    memory and backups grew (from the daily sizes)."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    since = now_ms - 7 * DAY
    log_items = [e for e in read_log(data, limit=5000, now_ms=now_ms) if e['at_ms'] >= since]
    raised = [e for e in log_items if e.get('change') == 'new']
    by_rule = {}
    for e in raised:
        if e.get('rule') in RULES:
            by_rule[e['rule']] = by_rule.get(e['rule'], 0) + 1
    sizes = read_sizes(data, now_ms=now_ms, days=8)
    rows = []
    for project in projects:
        digest = project_digest(hook_outcomes.project_key(project['path']))
        mine = sorted((s for s in sizes if s.get('project') == digest), key=lambda s: s['at_ms'])
        if not mine:
            continue
        first, last = mine[0], mine[-1]
        rows.append({'id': project.get('id'), 'name': project.get('name'), 'days': len({s.get('day') for s in mine}),
                     **{k: last.get(k, 0) for k in ('stores', 'backups', 'runtime')},
                     **{k + '_grew': last.get(k, 0) - first.get(k, 0) for k in ('stores', 'backups', 'runtime')}})
    return {'raised': len(raised), 'cleared': sum(1 for e in log_items if e.get('change') == 'cleared'),
            'fixes': sum(1 for e in log_items if e.get('change') == 'fix'),
            'limits_raised': sum(1 for e in log_items if e.get('change') == 'raised'),
            'by_rule': dict(sorted(by_rule.items(), key=lambda kv: -kv[1])[:5]), 'projects': rows}


def _record_passed(data, results, now_ms, skipped=()):
    """7.6.0 (A1): when each rule last passed, per project and app, for the live board: one small file, overwritten
    at every check of every project (it never grows: projects that are not checked any more drop out)."""
    with _locked(data) as held:
        if not held:
            return
        path = folder(data) / LAST_PASSED
        state = _read(path, STATE_MAX_BYTES, {}) or {}
        known = state.get('projects') if isinstance(state.get('projects'), dict) else {}
        projects = {}
        for root, hosts in results.items():
            digest = project_digest(hook_outcomes.project_key(root))
            before = known.get(digest) if isinstance(known.get(digest), dict) else {}
            entry = projects.setdefault(digest, {})
            for host, flags in hosts.items():
                old = before.get(host) if isinstance(before.get(host), dict) else {}
                if (root, host) in skipped:     # not checked this time: what it said last time stays
                    if old:
                        entry[host] = old
                    continue
                flagged = {f.get('rule') for f in flags or [] if isinstance(f, dict)}
                passed = {k: v for k, v in (old.get('passed') or {}).items() if k in RULES and type(v) is int}
                passed.update({rule: now_ms for rule in RULES if rule not in flagged})
                entry[host] = {'checked_ms': now_ms, 'passed': passed}
        _write(path, {'format': FORMAT, 'updated_ms': now_ms, 'projects': projects})


def last_passed(data):
    raw = _read(folder(data) / LAST_PASSED, STATE_MAX_BYTES, {}) or {}
    return raw.get('projects') if isinstance(raw.get('projects'), dict) else {}


LEVEL_ORDER = {None: 0, AMBER: 1, RED: 2}


def _strip(entries, current, now_ms, cells=24):
    """Hour by hour for the last day, the worst level a set of flags had (None: clear), oldest hour first.
    entries: the log's new / level / cleared lines for these flags, oldest first; current: the flags now."""
    start = now_ms - cells * HOUR
    spans = []                     # (from_ms, to_ms, level)
    by_key = {}
    for item in entries:
        by_key.setdefault((item.get('rule'), item.get('chat'), item.get('app')), []).append(item)
    now_keys = {(f.get('rule'), f.get('chat'), f.get('app')): f.get('level') for f in current}
    for key in set(by_key) | set(now_keys):
        items = by_key.get(key, [])
        level = None
        if items and items[0].get('change') in ('cleared', 'level'):
            level = items[0].get('level') if items[0].get('change') == 'cleared' else AMBER  # it was on before
        elif not items and key in now_keys:
            level = now_keys[key]                                                          # on all day
        since = start
        for item in items:
            at = item['at_ms']
            if level is not None:
                spans.append((since, at, level))
            level = None if item.get('change') == 'cleared' else item.get('level')
            since = at
        if level is not None:
            spans.append((since, now_ms, level))
    out = []
    for cell in range(cells):
        low, high = start + cell * HOUR, start + (cell + 1) * HOUR
        worst = None
        for begin, end, level in spans:
            if begin < high and end > low and LEVEL_ORDER.get(level, 0) > LEVEL_ORDER.get(worst, 0):
                worst = level
        out.append(worst or 'clear')
    return out


def board(data, projects, now_ms=None):
    """7.6.0 (A1): the live board. For each project (dicts with id, name, path, hosts) and area (AREAS): its level now
    (red, amber, clear or off), when it was last checked, and a 24-hour strip, from the flags, last-passed.json and
    the log. Reads only the watcher's own files."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    config = settings(data)
    passed = last_passed(data)
    since = now_ms - 24 * HOUR
    changes = [e for e in read_log(data, limit=5000, now_ms=now_ms)
               if e.get('change') in ('new', 'level', 'cleared') and e['at_ms'] >= since]
    rows = []
    for project in projects:
        key = hook_outcomes.project_key(project['path'])
        digest = project_digest(key)
        on = config['enabled'] and config['projects'].get(digest, True)
        flags = []
        for host in project.get('hosts') or []:
            flags += [dict(f, app=host) for f in current_flags(data, host, key) if not f.get('false_alarm')]
        seen = passed.get(digest) if isinstance(passed.get(digest), dict) else {}
        checked = max([v.get('checked_ms') for v in seen.values() if isinstance(v, dict)
                       and type(v.get('checked_ms')) is int] or [None], key=lambda v: v or 0)
        mine = [e for e in changes if e.get('project') == digest]
        areas = []
        for area, title, rules in AREAS:
            listed = [r for r in rules if r in RULES]
            if not listed:
                continue
            here = [f for f in flags if f.get('rule') in listed and config['rules'].get(f.get('rule'), True)]
            level = 'off' if not on else (RED if any(f['level'] == RED for f in here) else
                                          AMBER if here else 'clear')
            areas.append({'key': area, 'title': title, 'level': level, 'rules': listed, 'flags': len(here),
                          'strip': _strip([e for e in mine if e.get('rule') in listed], here, now_ms) if on else
                          ['off'] * 24})
        rows.append({'id': project.get('id'), 'name': project.get('name'), 'checked_ms': checked, 'areas': areas})
    return rows


def _unheard_since(data, project_key, host, heard, now_ms):
    """W15: since when the watcher has seen this project and app set up with no hook outcome at all (Setup does
    not record when a project was set up for an app). None once a hook has been heard."""
    with _locked(data) as held:
        return _unheard_locked(data, project_key, host, heard, now_ms) if held else None


def _unheard_locked(data, project_key, host, heard, now_ms):
    path = folder(data) / 'unheard.json'
    state = _read(path, STATE_MAX_BYTES, {'format': FORMAT, 'first': {}}) or {'format': FORMAT, 'first': {}}
    first = state.get('first') if isinstance(state.get('first'), dict) else {}
    key = project_digest(project_key) + ':' + host
    if heard:
        if key in first:
            del first[key]
            _write(path, {'format': FORMAT, 'first': first})
        return None
    if type(first.get(key)) is not int:
        first[key] = now_ms
        _write(path, {'format': FORMAT, 'first': first})
    return first[key]


# ---------------------------------------------------------------- what the person sees
def _span(ms):
    """'a minute', '25 minutes', 'an hour', '3 hours' or '2 days'."""
    minutes = max(int(ms or 0), 0) // MINUTE
    if minutes < 60:
        return 'a minute' if minutes < 2 else '{} minutes'.format(minutes)
    if minutes < 48 * 60:
        return 'an hour' if minutes < 120 else '{} hours'.format(minutes // 60)
    return '{} days'.format(minutes // (24 * 60))


def _many(n, one, more):
    return one if n == 1 else more.format('{:,}'.format(n))


def _why_no_saves(e):
    code = str(e.get('code') or '')
    if e.get('kind') == 'claude_code_saving_off' or code == SWITCHED_OFF:
        return 'This app may not save here without asking. You can switch that on in Setup.'
    if code == 'MOVED_OUT':
        return 'It was moved to another computer. To use it here again, open Move in Setup.'
    if code == 'SCOPE_MISMATCH':
        return 'This folder is a copy. To use it here, open Move in Setup.'
    if code == 'MIGRATION_REQUIRED':
        return 'It is from an older version. Open Setup and update this project.'
    if code in BUSY:
        return 'Another program holds its files. Close what else is using this folder.'
    if code.startswith('STORAGE_'):
        return 'Its files cannot be written here. A project on a shared or network disk does not work: keep it on this computer.'
    return 'Its files need a look first. Open Setup and check this project.' if code else None


def words(rule, evidence):
    """8.2.0: one plain sentence on what exactly was seen, for the project a warning is about, or None. Made from the
    flag's own closed numbers and codes, so it can never hold a text, a name or a folder."""
    e = evidence if isinstance(evidence, dict) else {}
    n = lambda key: e[key] if type(e.get(key)) is int and e[key] > 0 else 0      # noqa: E731
    kind = e.get('kind')
    if rule == 'W1' and n('age_ms'):
        return 'It was asked {} ago{}.'.format(_span(n('age_ms')), ' and went on working' if n('tool_calls') else '')
    if rule == 'W2' and n('messages_since'):
        return _many(n('messages_since'), 'You wrote one message since.', 'You wrote {} messages since.')
    if rule == 'W4' and n('waiting_messages'):
        return _many(n('waiting_messages'), 'One message waits.', '{} messages wait.')
    if rule == 'W5':
        rows = [k for k in e.get('kinds') or [] if isinstance(k, dict) and k.get('kind') in JOB_KINDS and type(k.get('waiting')) is int]
        said = [_many(k['waiting'], *JOB_KINDS[k['kind']]) for k in rows]
        oldest = max([k.get('age_ms') or 0 for k in rows] + [n('age_ms')])
        lost = sum(v for v in (e.get('failed_7d') or {}).values() if type(v) is int) if isinstance(e.get('failed_7d'), dict) else n('failed')
        out = []
        if said:
            out.append('Waiting for {}: {}.'.format(_span(oldest), said[0] if len(said) == 1 else ', '.join(said[:-1]) + ' and ' + said[-1]))
        elif n('waiting'):
            out.append(_many(n('waiting'), 'One job has', '{} jobs have') + ' waited for up to {}.'.format(_span(oldest)))
        if lost:
            out.append(_many(lost, 'One job failed this week.', '{} jobs failed this week.'))
        return ' '.join(out) or None
    if rule == 'W7' and n('stopped'):
        return _many(n('stopped'), 'One of the last 20 calls was cut off.', '{} of the last 20 calls were cut off.')
    if rule == 'W8' and n('quiet_ms'):
        return 'Nothing arrived for {}.'.format(_span(n('quiet_ms')))
    if rule == 'W10' and n('age_ms'):
        return 'That was {} ago.'.format(_span(n('age_ms')))
    if rule == 'W11':
        if n('count'):
            return _many(n('count'), 'One thing you had asked for was dropped from its notes.', '{} things you had asked for were dropped from its notes.')
        return 'It is the one called {}.'.format(e['record']) if RECORD_ID.fullmatch(str(e.get('record') or '')) else None
    if rule == 'W12':
        gone = [text for key, text in (('objective', 'what it was doing'), ('exact_next_action', 'what comes next')) if key in (e.get('empty_fields') or [])]
        return 'Missing: {}.'.format(' and '.join(gone)) if gone else None
    if rule == 'W13':
        if kind in ('catch_up_exceeded', 'must_have_floor_exceeded') and n('needed_bytes'):
            return 'It needed {:,} KB.'.format(-(-n('needed_bytes') // 1024))
        if kind == 'near_ceiling' and n('used_bytes') and n('ceiling_bytes'):
            return 'It used {:,} of {:,} KB.'.format(n('used_bytes') // 1024, n('ceiling_bytes') // 1024)
        if kind == 'budget_notes_in_a_row' and n('run'):
            return '{} answers in a row were longer than the room it asked for.'.format(n('run'))
        return 'After the app shortened it, its memory did not fit.' if kind == 'recovery_refused' else None
    if rule == 'W15' and n('age_ms'):
        return 'It was set up {} ago.'.format(_span(n('age_ms')))
    if rule == 'W16':
        return _why_no_saves(e)
    if rule == 'W17' and n('count'):
        return '{} times in ten minutes.'.format(n('count'))
    if rule == 'W18' and (n('worked_ms') or n('tool_calls')):
        return ('No checkpoint in {} of work.'.format(_span(n('worked_ms'))) if n('worked_ms') >= 10 * MINUTE else
                'No checkpoint in {:,} steps.'.format(n('tool_calls')))
    if rule == 'W19' and n('age_ms'):
        return 'It has waited for {}.'.format(_span(n('age_ms')))
    if rule == 'W20' and n('age_ms'):
        what = {'update': 'The update', 'setup_install': 'The update', 'setup_move': 'The move', 'setup_uninstall': 'The removal',
                'go_back': 'Going back', 'project_go_back': 'Going back'}.get(kind, 'It')
        return '{} started {} ago.'.format(what, _span(n('age_ms')))
    if rule == 'W21':
        out = [_many(n('ignored_values'), 'One value cannot be used.', '{} values cannot be used.') if n('ignored_values') else '',
               _many(n('edited_outside'), 'One was changed by hand.', '{} were changed by hand.') if n('edited_outside') else '']
        return ' '.join(x for x in out if x) or None
    if rule == 'W22' and n('age_ms'):
        return 'The checkpoint has waited for {}.'.format(_span(n('age_ms')))
    if rule == 'W23' and n('count'):
        return (_many(n('count'), 'One question waits for your answer.', '{} questions wait for your answer.') if kind == 'asks_waiting' else
                'It tried {} times in a day.'.format(n('count')))
    if rule == 'W24' and n('passes') and n('notes_decided'):
        return _many(n('passes'), 'Sorted once', 'Sorted {} times') + _many(n('notes_decided'), ', one note.', ', {} notes.')
    if rule == 'W25' and evidence:
        return 'The last one is {} old.'.format(_span(n('age_ms'))) if n('age_ms') else 'There is none yet.'
    return None


def summary(data, host=None, project_key=None):
    """Counts for the status line light and the panel: {'red': n, 'amber': n} over the chosen flags."""
    counts = {RED: 0, AMBER: 0}
    base = folder(data) / 'flags'
    hosts = [host] if host else [p.name for p in base.iterdir()] if base.is_dir() else []
    for app in hosts:
        files = [flags_path(data, app, project_key)] if project_key else sorted((base / app).glob('*.json'))
        for path in files:
            raw = _read(path, FLAGS_MAX_BYTES, {}) or {}
            for flag in raw.get('flags') or []:
                if isinstance(flag, dict) and flag.get('level') in counts and not flag.get('false_alarm'):
                    counts[flag['level']] += 1
    return counts


def light(data, host, project_key):
    """The status line's short "Memory" light: one line, no project name."""
    counts = summary(data, host, project_key)
    if counts[RED]:
        return 'Memory: {} red'.format(counts[RED]) + (', {} amber'.format(counts[AMBER]) if counts[AMBER] else '')
    if counts[AMBER]:
        return 'Memory: {} amber'.format(counts[AMBER])
    return 'Memory: ok'


def export(data, now_ms=None):
    """'Help improve Project Memory': exactly what could leave, made into a file the person can send themselves.
    Rule codes, levels, counts, times and versions only (no fingerprints, names or paths)."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    rows = {}
    for item in read_log(data, limit=5000, now_ms=now_ms):
        if item.get('rule') in RULES:
            key = (item['rule'], item.get('level'), item.get('change'))
            rows[key] = rows.get(key, 0) + 1
    try:
        from . import VERSION
    except Exception:  # noqa: BLE001
        VERSION = None
    return {'format': FORMAT, 'kind': 'project-memory-watcher-export', 'made_ms': now_ms, 'setup_version': VERSION,
            'days': LOG_DAYS,
            'counts': [{'rule': r, 'level': l, 'change': c, 'count': n} for (r, l, c), n in sorted(rows.items(), key=str)]}
