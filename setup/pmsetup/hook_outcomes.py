# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F57): what each hook call really did, kept by the global dispatcher.

<data>/hook-outcomes/<host>/<project key>/<Event>.json holds the last 20 outcomes of one
event for one registered project: times, status, elapsed ms, exit code and closed
error/engine codes. Never prompt text, tool data, paths or hook output.

A 'running' entry is written before the engine starts. A hook the host stopped (Windows
TerminateProcess, SIGKILL, or a host timeout shorter than ours) therefore still shows:
readers report a 'running' entry older than the host limit as 'host_stopped'.
The project key is the SHA-256 of the project's registered folder (installation.json key).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

FORMAT = 1
KEEP = 20
MAX_BYTES = 16384
# Setup's hook entries give the host this limit (seconds, Codex and Claude Code); see
# integrations.integration_plan. The dispatcher stops the engine well before it, so a slow
# engine is ended (and recorded) by us, not silently by the host.
HOST_TIMEOUT_S = 20
CHILD_LIMIT_S = HOST_TIMEOUT_S - 4
STALE_AFTER_S = HOST_TIMEOUT_S + 10
STATUSES = ('running', 'ok', 'error', 'timeout', 'host_stopped', 'deferred', 'refused', 'skipped')
CODE = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,63}$')
ENGINE_CODES = ('prompt_recorded', 'prompt_saved_import_pending', 'prompt_not_recorded', 'prompt_skipped_helper_chat',
                'prompt_host_notice', 'checkpoint_requested',
                'checkpoint_redelivered', 'recovery_notice', 'identity_required', 'task_identity_required',
                'deferred_unverified', 'quiet', 'no_project', 'fail_open', 'prompt_check', 'moved_out', 'copied',
                'other_computer', 'not_claude_code')
# 6.7.4: Setup's check prompt ("[Project Memory check] ..."). The engine answers it and does
# not record it as a request: a successful run, never a lost message.
CHECK = 'prompt_check'
# 6.7.5: the project was moved out of this computer: its messages are not recorded here on
# purpose (the hook tells the agent why). Counted apart, never a failure.
MOVED = 'moved_out'
# A copy here (another folder, or a cloned disk) that was never moved in: not recorded either, on
# purpose, until Move in. Counted apart too.
COPIES = ('copied', 'other_computer')
OUTPUTS = ('none', 'additional_context', 'decision_block', 'system_message', 'continue_false')


def project_key(registered_folder):
    return hashlib.sha256(str(registered_folder).encode()).hexdigest()


def event_name(name):
    return name if isinstance(name, str) and name.isalpha() and len(name) <= 64 else 'unknown'


def session_digest(host, session):
    if not isinstance(session, str) or not session or len(session) > 256:
        return None
    return hashlib.sha256((host + ':' + session).encode()).hexdigest()[:16]


def code(value):
    return value if isinstance(value, str) and CODE.fullmatch(value) else None


def ring_path(data, host, key, event):
    return Path(data) / 'hook-outcomes' / host / key / (event_name(event) + '.json')


def read(path, now=None):
    """Entries oldest first, with inferred host stops. Bounded and fail-closed (unreadable = empty)."""
    now = time.time() if now is None else now
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return []
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    items = raw.get('outcomes') if type(raw) is dict and raw.get('format') == FORMAT else None
    out = []
    for item in items if type(items) is list else []:
        if type(item) is not dict or item.get('status') not in STATUSES or type(item.get('started_at')) not in (int, float):
            continue
        if item['status'] == 'running' and now - item['started_at'] > STALE_AFTER_S:
            item = dict(item, status='host_stopped', inferred=True)
        out.append(item)
    return out[-KEEP:]


class Ring:
    """One hook call's outcome entry. Every write is best effort: diagnostics never stop a hook."""

    def __init__(self, data, host, key, event, session=None, *, write=None):
        if write is None:
            from pmsetup.system import atomic_write as write
        self.path = ring_path(data, host, key, event)
        self.write_bytes = write
        self.started = time.monotonic()
        self.entry = {'id': os.urandom(6).hex(), 'event': event_name(event), 'started_at': round(time.time(), 3),
                      'status': 'running', 'session_sha256': session_digest(host, session)}

    def record(self, **changes):
        if changes.get('status') not in (None, 'running'):
            changes.setdefault('elapsed_ms', int((time.monotonic() - self.started) * 1000))
        for key in ('error_code', 'engine_code', 'trigger'):
            if key in changes:
                changes[key] = code(changes[key])
        self.entry.update({k: v for k, v in changes.items() if v is not None})
        try:
            entries = [e for e in read(self.path) if e.get('id') != self.entry['id']]
            entries.append(self.entry)
            self.write_bytes(self.path, json.dumps({'format': FORMAT, 'outcomes': entries[-KEEP:]},
                                                   separators=(',', ':')).encode())
        except Exception:  # noqa: BLE001 - an observation only
            pass


def engine_result(path):
    """The engine's own closed codes (written to PROJECT_MEMORY_HOOK_OUTCOME_FILE), then removed."""
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024:
            return {}
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    finally:
        try:
            path.unlink()
        except OSError:
            pass
    if type(raw) is not dict:
        return {}
    out = {'engine_code': raw.get('code') if raw.get('code') in ENGINE_CODES else None,
           'error_code': code(raw.get('error_code')), 'trigger': code(raw.get('trigger')),
           'output': raw.get('output') if raw.get('output') in OUTPUTS else None}
    return {k: v for k, v in out.items() if v is not None}


def prompt_summary(data, host, key, now=None):
    """For Setup diagnostics: how the last prompts of one project fared (times and counts only)."""
    entries = read(ring_path(data, host, key, 'UserPromptSubmit'), now=now)
    # 6.7.4: answered check prompts are counted apart: they are not messages, and never a failure.
    checks = [e for e in entries if e['status'] == 'ok' and e.get('engine_code') == CHECK]
    moved = [e for e in entries if e['status'] == 'ok' and e.get('engine_code') == MOVED]
    copies = [e for e in entries if e['status'] == 'ok' and e.get('engine_code') in COPIES]
    entries = [e for e in entries if e.get('engine_code') not in (CHECK, MOVED, *COPIES)]
    # 6.6.8: a prompt whose notice file was saved while the store was busy is recorded too (the
    # engine imports it at the chat's next prompt, status or capture).
    recorded = [e for e in entries if e.get('engine_code') in ('prompt_recorded', 'prompt_saved_import_pending')]
    failed = [e for e in entries if e['status'] in ('timeout', 'host_stopped', 'error') or
              e.get('engine_code') == 'prompt_not_recorded']
    skipped = [e for e in entries if e.get('engine_code') == 'prompt_skipped_helper_chat']
    return {'last_recorded_at': recorded[-1]['started_at'] if recorded else None,
            'last_failure': ({k: failed[-1].get(k) for k in ('started_at', 'status', 'error_code', 'elapsed_ms')}
                             if failed else None),
            'recent': len(entries), 'recorded': len(recorded), 'failed': len(failed), 'helper_chats': len(skipped),
            'checks': len(checks), 'last_check_at': checks[-1]['started_at'] if checks else None,
            'moved_out': len(moved), 'last_moved_out_at': moved[-1]['started_at'] if moved else None,
            'copies': len(copies), 'last_copy_at': copies[-1]['started_at'] if copies else None}


# 6.6.8 (F57): Setup's diagnostics say, per project, whether its messages were recorded.
OBSERVED_WITHIN_S = 86400
STOPPED = {'timeout': 'timed out', 'host_stopped': 'was stopped by {app}', 'error': 'failed'}


def ago(seconds):
    """'less than a minute ago', '3 min ago', '2 hours ago' or '3 days ago'."""
    seconds = max(0, seconds)
    if seconds < 60:
        return 'less than a minute ago'
    minutes = int(seconds // 60)
    if minutes < 60:
        return f'{minutes} min ago'
    hours = minutes // 60
    if hours < 48:
        return f'{hours} hour{"s" if hours != 1 else ""} ago'
    return f'{hours // 24} days ago'


def clock(stamp, now):
    """'15:08' today, else '20 Oct 15:08' (local time)."""
    local = time.localtime(stamp)
    if local[:3] == time.localtime(now)[:3]:
        return time.strftime('%H:%M', local)
    return f'{local.tm_mday} {time.strftime("%b %H:%M", local)}'


def last_ok(data, host, key, now=None, within=OBSERVED_WITHIN_S):
    """When this project's newest hook call that ended 'ok' started (any event), within `within`
    seconds, else None. Running, deferred, refused, skipped and failed calls never count."""
    now = time.time() if now is None else now
    folder = Path(data) / 'hook-outcomes' / host / key
    try:
        if folder.is_symlink() or not folder.is_dir():
            return None
        paths = sorted(folder.glob('*.json'))[:32]
    except OSError:
        return None
    stamps = [e['started_at'] for path in paths for e in read(path, now=now)
              if e['status'] == 'ok' and now - e['started_at'] <= within]
    return max(stamps) if stamps else None


def prompt_line(data, host, key, now=None, app='the app'):
    """One plain line from prompt_summary(), e.g. "Last message recorded 3 min ago (17 of the last
    20; 1 timed out at 15:08 after 16 s; 2 helper chats skipped)". None when this project has no
    prompt outcomes (an older dispatcher, or no message since this one was installed)."""
    now = time.time() if now is None else now
    summary = prompt_summary(data, host, key, now=now)
    if summary['moved_out'] and (summary['last_recorded_at'] or 0) < summary['last_moved_out_at']:
        count = summary['moved_out']
        return (f'Moved to another computer: messages here are not recorded ({count} since the move, the last '
                f'{ago(now - summary["last_moved_out_at"])})')
    if summary['copies'] and (summary['last_recorded_at'] or 0) < summary['last_copy_at']:
        count = summary['copies']
        return (f'Not moved in yet: messages here are not recorded until Move in ({count}, the last '
                f'{ago(now - summary["last_copy_at"])})')
    if not summary['recent']:
        if summary['checks']:
            return f'Project Memory check answered {ago(now - summary["last_check_at"])}; no other message yet'
        return None
    parts = [f'{summary["recorded"]} of the last {summary["recent"]}']
    failure = summary['last_failure']
    if failure:
        kind = STOPPED.get(failure['status'], 'was not recorded').format(app=app)
        after = (f' after {max(1, round(failure["elapsed_ms"] / 1000))} s'
                 if type(failure.get('elapsed_ms')) is int else '')
        when = f'{kind} at {clock(failure["started_at"], now)}{after}'
        parts.append(f'1 {when}' if summary['failed'] == 1 else f'{summary["failed"]} not recorded, the last {when}')
    if summary['helper_chats']:
        count = summary['helper_chats']
        parts.append(f'{count} helper chat{"s" if count != 1 else ""} skipped')
    if summary['checks']:
        count = summary['checks']
        parts.append(f'{count} check prompt{"s" if count != 1 else ""} answered')
    if summary['last_recorded_at']:
        return f'Last message recorded {ago(now - summary["last_recorded_at"])} ({"; ".join(parts)})'
    entries = read(ring_path(data, host, key, 'UserPromptSubmit'), now=now)
    unreported = [e for e in entries if e['status'] == 'ok' and not e.get('engine_code')]
    if unreported and not summary['failed']:
        # The project's own hook helper predates 6.6.8: it ran, but does not say what it did.
        return (f'Hooks ran for the last {len(unreported)} message{"s" if len(unreported) != 1 else ""}, '
                f'the last {ago(now - unreported[-1]["started_at"])}. This project\'s Project Memory is older '
                'and does not report whether they were recorded; update the project to see it')
    return f'No message recorded yet ({"; ".join(parts)})'


def observation(data, host, key):
    """The latest-run note the dispatcher keeps per project (hook-observations), or None. A dispatcher
    older than 6.6.8 kept only this note; Diagnostics reads it the same way (Engine.older_observation)."""
    path = Path(data) / 'hook-observations' / host / (key + '.json')
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if type(value) is dict and type(value.get('at')) in (int, float) else None


def new_version_run(data, host, key, since, now=None):
    """6.7.4: has this project's hook run since `since` (when Setup set the project up),
    and with the version just installed? The same records and the same reading as Diagnostics:

    ('seen', when)  a hook call ended ok since then, and the latest message's call said what it did;
    ('older', when) the program that ran last does not report what it did, as Diagnostics puts it:
                    a message whose call carries no engine code (an older hook program, such as a
                    chat opened before the update, drops the codes it does not know, like the check
                    prompt's), or only an older dispatcher's latest-run note and no outcome record;
    ('none', None)  no hook has run since then."""
    now = time.time() if now is None else now
    folder = Path(data) / 'hook-outcomes' / host / key
    entries = []
    try:
        if not folder.is_symlink() and folder.is_dir():
            for path in sorted(folder.glob('*.json'))[:32]:
                entries.extend(read(path, now=now))
    except OSError:
        entries = []
    since_then = [e for e in entries if e['started_at'] >= since]
    ok = [e for e in since_then if e['status'] == 'ok']
    messages = [e for e in ok if e.get('event') == 'UserPromptSubmit']
    if messages:
        last = max(messages, key=lambda e: e['started_at'])
        return ('seen' if last.get('engine_code') in ENGINE_CODES else 'older'), last['started_at']
    if ok:
        return 'seen', max(e['started_at'] for e in ok)
    # A call that started just before `since` writes its note after it: such a call has an outcome
    # record, so the note counts only when no call has one from shortly before `since` on.
    if not [e for e in entries if e['started_at'] >= since - STALE_AFTER_S]:
        note = observation(data, host, key)
        if note is not None and note.get('outcome') == 'ran' and note['at'] >= since:
            return 'older', note['at']
    return 'none', None
