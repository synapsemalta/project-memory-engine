# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.5.0: the engine half of the live rule watcher.

Two small files in project_memory/runtime, read by Project Memory Setup's watcher (pmsetup/watcher.py), never by
the AI. Counts, times, record IDs and closed codes only: never prompt text, memory content or paths.
- watch-events.json: refused memory calls and size events (a must-have read near or past its ceiling, the recovery
  must-have floor used or exceeded), per task, bounded. Written at the call itself.
- watch-facts.json: what is open now (checkpoint requests, waiting messages, the task lease, background jobs,
  recoveries, the latest checkpoint's empty fields, recent changes to the always-applies rules) plus a copy of the
  events. Written at the end of a hook call, at most every 2 seconds, inside a 50 ms budget.
A chat is named by the first 16 hex digits of SHA-256 of its host_session_key, the digest Setup's hook outcome
rings already keep (pmsetup/hook_outcomes.session_digest), so the two halves meet without any chat ID on disk.
Best effort throughout: nothing here ever changes a call's or a hook's result.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

FORMAT = 1
EVENTS_FILE = 'watch-events.json'
FACTS_FILE = 'watch-facts.json'
MAX_EVENTS_BYTES = 12 * 1024
MAX_FACTS_BYTES = 16 * 1024
MAX_TASKS = 12
MAX_CODES = 16
MAX_RECENT = 8
MAX_SIZE = 6
MAX_CHATS = 12
FACTS_EVERY_MS = 2000
BUDGET_S = 0.05
WEEK_MS = 7 * 86400000
SKIP_OPERATIONS = frozenset({'hook_event', 'request_notice'})
MUST_HAVE_READS = ('prepare_context', 'resume_task')
NEAR_MISS = 0.8
SIZE_KINDS = ('must_have_floor_used', 'must_have_floor_exceeded', 'catch_up_near_ceiling', 'catch_up_exceeded')
APPS = (('claude-code:', 'code'), ('codex:', 'codex'), ('cowork:', 'cowork'), ('openclaw:', 'openclaw'))
CHECKPOINT_FIELDS = ('objective', 'exact_next_action')
LIFECYCLE_KINDS = ('request_reopened',)
CALL_EVERY_MS = 60000
# 8.2.0: one code can have two meanings: SCOPE_MISMATCH is a memory that was copied or moved here, and also a call that named
# its task's scope wrongly. The refusal's own reason (closed values only) tells them apart, and a save that went through
# afterwards says that this memory takes saves again.
REASONS = frozenset({'memory_copied', 'memory_from_another_computer', 'moved_out'})
SAVES = {'checkpoint_task': 'checkpoint', 'commit_memory': 'record', 'request_complete': 'record'}
# 7.6.0: the replies that land in a chat's context, by app and operation: count, total and largest.
SIZE_OPERATIONS = ('search_saved', 'search_memory', 'prepare_context', 'resume_task', 'recovery_package')
MAX_SIZE_KEYS = 24


def digest(value):
    """The chat or task fingerprint shared with Setup's hook outcome rings (never the value itself)."""
    return hashlib.sha256(str(value).encode()).hexdigest()[:16] if isinstance(value, str) and value else None


def app_of(host_session_key):
    for prefix, app in APPS:
        if isinstance(host_session_key, str) and host_session_key.startswith(prefix):
            return app
    return 'other'


def _code(value):
    import re
    return value if isinstance(value, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', value) else None


def _int(value):
    return value if type(value) is int and 0 <= value < 2 ** 53 else None


def _runtime(directory):
    folder = Path(directory) / 'runtime'
    if folder.is_symlink() or not folder.is_dir():
        return None
    return folder


def _read(path, limit):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
            return None
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if type(value) is dict and value.get('format') == FORMAT else None
    except (OSError, ValueError, UnicodeError):
        return None


def _write(path, value, limit):
    data = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    if len(data) > limit:
        return False
    temp = path.with_name('.' + path.name + '.' + os.urandom(4).hex() + '.tmp')
    try:
        fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        os.replace(str(temp), str(path))
        return True
    except OSError:
        try:
            os.unlink(str(temp))
        except OSError:
            pass
        return False


# ---------------------------------------------------------------- events (written at the call itself)
def _event_state(directory):
    folder = _runtime(directory)
    if folder is None:
        return None, None
    path = folder / EVENTS_FILE
    state = _read(path, MAX_EVENTS_BYTES) or {'format': FORMAT, 'tasks': {}}
    if type(state.get('tasks')) is not dict:
        state['tasks'] = {}
    return path, state


def _task_key(request):
    """A call that names no task is kept under its chat (8.2.0), so what one chat was refused is never shown at another."""
    request = request if isinstance(request, dict) else {}
    return digest(request.get('task_run_id')) or digest(request.get('host_session_key')) or 'unbound'


def _task_entry(state, request, now):
    request = request if isinstance(request, dict) else {}
    key = _task_key(request)
    chat = request.get('host_session_key')
    entry = state['tasks'].get(key)
    if type(entry) is not dict:
        entry = {'codes': {}, 'recent': [], 'size': []}
    entry.update(chat=digest(chat), app=app_of(chat), updated_ms=now)
    state['tasks'][key] = entry
    return entry


def _save_events(path, state, now):
    state['updated_ms'] = now
    tasks = sorted(state['tasks'].items(), key=lambda item: -(item[1].get('updated_ms') or 0))[:MAX_TASKS]
    state['tasks'] = dict(tasks)
    while not _write(path, state, MAX_EVENTS_BYTES) and state['tasks']:
        # Too big: drop the oldest task's detail first, never the newest.
        oldest = min(state['tasks'], key=lambda k: state['tasks'][k].get('updated_ms') or 0)
        del state['tasks'][oldest]


def _now(core):
    try:
        return int(core.now())
    except Exception:  # noqa: BLE001
        return int(time.time() * 1000)


def record_call(core, operation, request, response):
    """One finished memory call (memory_v62.Foundation.execute). Refusals by closed code; for the must-have reads,
    a reply close to its ceiling and the 'send a bigger budget next time' notes in a row."""
    try:
        if operation in SKIP_OPERATIONS or getattr(core, 'pm65_recovery_internal', False) or not isinstance(response, dict):
            return
        # 8.1.0: the person's own searches in the control panel are no chat's reads. They ask for little and get the
        # always-applies rules in full all the same; three of them in a row are no "memory ran out of room".
        key = (request or {}).get('host_session_key') if isinstance(request, dict) else None
        if isinstance(key, str) and key.startswith('search:panel:'):
            return
        error = response.get('error') if isinstance(response.get('error'), dict) else {}
        data = response.get('data') if isinstance(response.get('data'), dict) else {}
        note = data.get('budget_note') if isinstance(data.get('budget_note'), dict) else None
        refused = response.get('ok') is False and _code(error.get('code'))
        usage = data.get('budget_usage') if isinstance(data.get('budget_usage'), dict) else {}
        granted, ceiling = _int(usage.get('granted_max_bytes')), _int((note or {}).get('ceiling_bytes'))
        near = (operation in MUST_HAVE_READS and granted and ceiling and granted > NEAR_MISS * ceiling)
        over = (refused == 'CONTEXT_INCOMPLETE' and operation in MUST_HAVE_READS)
        plain = (not refused and note is None and not near)
        path, state = _event_state(core.directory)
        if path is None:
            return
        now = _now(core)
        known = state['tasks'].get(_task_key(request))
        known = known if type(known) is dict else {}
        # 7.6.0 (W22): when each chat last reached its memory, noted at most once a minute.
        stale_call = now - (_int(known.get('last_call_ms')) or 0) >= CALL_EVERY_MS
        sized = operation in SIZE_OPERATIONS and response.get('ok') is True
        saved = SAVES.get(operation) if response.get('ok') is True else None
        if plain:
            notes_running = bool((known.get('budget_notes') or {}).get('run'))
            ends_run = operation in MUST_HAVE_READS and response.get('ok') is True and notes_running
            if not ends_run and not stale_call and not sized and not saved:
                return
        entry = _task_entry(state, request, now)
        entry['last_call_ms'] = now
        if sized:
            _count_size(state, entry.get('app'), operation, response)
        if saved:
            entry['saved_ms'] = dict(entry['saved_ms'] if type(entry.get('saved_ms')) is dict else {}, **{saved: now})
        if refused:
            item = entry['codes'].get(refused) or {'count': 0, 'first_ms': now, 'operations': []}
            item['count'] = min(item.get('count', 0) + 1, 10 ** 6)
            item['last_ms'] = now
            if operation not in item['operations']:
                item['operations'] = (item['operations'] + [operation])[-4:]
            why = (error.get('details') if isinstance(error.get('details'), dict) else {}).get('reason')
            reasons = item['reasons'] if type(item.get('reasons')) is dict else {}
            item['reasons'] = dict(reasons, **{why: now}) if why in REASONS else reasons
            entry['codes'][refused] = item
            if len(entry['codes']) > MAX_CODES:
                oldest = min(entry['codes'], key=lambda k: entry['codes'][k].get('last_ms') or 0)
                del entry['codes'][oldest]
            entry['recent'] = (entry.get('recent') or [])[-(MAX_RECENT - 1):] + [{'code': refused, 'operation': operation,
                                                                                   'at_ms': now}]
        if over:
            details = error.get('details') if isinstance(error.get('details'), dict) else {}
            _size(entry, 'catch_up_exceeded', now, operation=operation, needed_bytes=_int(details.get('minimum_required_bytes')))
        if near:
            _size(entry, 'catch_up_near_ceiling', now, operation=operation, used_bytes=granted, ceiling_bytes=ceiling)
        notes = entry.get('budget_notes') if isinstance(entry.get('budget_notes'), dict) else {'run': 0}
        if plain and not (operation in MUST_HAVE_READS and response.get('ok') is True):
            _save_events(path, state, now)       # only the time of the call changed
            return
        if note is not None:
            entry['budget_notes'] = {'run': min(notes.get('run', 0) + 1, 10 ** 6), 'last_ms': now, 'operation': operation}
        elif operation in MUST_HAVE_READS and response.get('ok') is True:
            entry['budget_notes'] = {'run': 0, 'last_ms': now, 'operation': operation}
        _save_events(path, state, now)
    except Exception:  # noqa: BLE001 - an observation only
        pass


def _count_size(state, app, operation, response):
    """7.6.0: a running total of reply sizes for the cost meter (bytes of the reply as sent)."""
    try:
        size = len(json.dumps(response, separators=(',', ':'), ensure_ascii=False).encode('utf-8'))
    except (TypeError, ValueError):
        return
    sizes = state.get('sizes') if type(state.get('sizes')) is dict else {}
    key = f'{app or "other"}:{operation}'
    if key not in sizes and len(sizes) >= MAX_SIZE_KEYS:
        return
    item = sizes.get(key) if type(sizes.get(key)) is dict else {'count': 0, 'total': 0, 'largest': 0}
    item['count'] = min(int(item.get('count', 0)) + 1, 10 ** 9)
    item['total'] = min(int(item.get('total', 0)) + size, 10 ** 15)
    item['largest'] = max(int(item.get('largest', 0)), size)
    sizes[key] = item
    state['sizes'] = sizes


def _size(entry, kind, now, **numbers):
    if kind not in SIZE_KINDS:
        return
    item = {'kind': kind, 'at_ms': now}
    for name, value in numbers.items():
        if name == 'operation' and value in MUST_HAVE_READS:
            item[name] = value
        elif _int(value) is not None:
            item[name] = value
    entry['size'] = (entry.get('size') or [])[-(MAX_SIZE - 1):] + [item]


def note_size(core, request, kind, **numbers):
    """A size event decided inside the engine (memory_v65_recovery_guard: the must-have floor used or exceeded)."""
    try:
        path, state = _event_state(core.directory)
        if path is None:
            return
        now = _now(core)
        _size(_task_entry(state, request, now), kind, now, **numbers)
        _save_events(path, state, now)
    except Exception:  # noqa: BLE001
        pass


def note_lifecycle(core, request, kind, reason=None):
    """A request lifecycle event (W6: a finished request reopened), with its closed reason. Best effort."""
    try:
        if kind not in LIFECYCLE_KINDS:
            return
        path, state = _event_state(core.directory)
        if path is None:
            return
        now = _now(core)
        entry = _task_entry(state, request, now)
        item = {'kind': kind, 'at_ms': now}
        if isinstance(reason, str) and reason.replace('_', '').isalnum() and len(reason) <= 64:
            item['reason'] = reason
        entry['lifecycle'] = (entry.get('lifecycle') or [])[-(MAX_SIZE - 1):] + [item]
        _save_events(path, state, now)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- facts (written at the end of a hook call)
def _empty(value):
    """W12: a checkpoint field that says nothing (missing, a redaction, or under 3 characters)."""
    if not isinstance(value, str):
        return True
    text = value.strip()
    return len(text) < 3 or text.replace('[REDACTED]', '').strip() == ''


def _chats(core, conn, now, deadline, first=None):
    out = {}
    rows = conn.execute('SELECT watch_key,host_session_key,task_run_id,state_json,updated_ms FROM pm65_watch '
                        'WHERE updated_ms>=? ORDER BY updated_ms DESC LIMIT ?', (now - WEEK_MS, MAX_CHATS)).fetchall()
    # 7.5.0 Windows build (W36): on Windows this read first waits for the store's exclusive lock, which can use up
    # the whole budget before the first row (a hosted test run). The chat of this hook call comes first and is always
    # read; the others stop at the budget as before.
    rows.sort(key=lambda row: row[1] != first)
    for row in rows:
        if out and time.monotonic() > deadline:
            break
        try:
            state = json.loads(row[3])
        except (TypeError, ValueError):
            state = {}
        chat = {'chat': digest(row[1]), 'app': app_of(row[1]), 'task': digest(row[2]), 'updated_ms': row[4],
                'recovery_due': bool(state.get('recovery_due')), 'episode_pending': bool(state.get('episode_pending')),
                'last_hook_ms': _int(state.get('last_hook_ms')), 'last_prompt_ms': _int(state.get('last_prompt_ms'))}
        requests = conn.execute("SELECT state,COUNT(*),MIN(created_ms) FROM pm65_checkpoint_requests WHERE watch_key=? "
                                "AND state IN ('requested','delivered','saved','overdue') GROUP BY state", (row[0],)).fetchall()
        if requests:
            chat['checkpoint_requests'] = {r[0]: {'count': r[1], 'oldest_ms': r[2]} for r in requests}
        # 7.6.0 (W18): when the scheduler last asked this chat for a checkpoint, whatever became of it.
        last = conn.execute('SELECT MAX(created_ms) FROM pm65_checkpoint_requests WHERE watch_key=?', (row[0],)).fetchone()
        if last is not None and type(last[0]) is int:
            chat['last_request_ms'] = last[0]
        # 8.2.0 (W18): the tool calls since the last checkpoint and, where the engine can measure it, how much was added
        # since then and after how much it asks for the next one. Numbers only.
        work = {'tools': _int(state.get('tool_gap'))}
        if state.get('meter_available') and not state.get('fallback_active') and 'awaiting_baseline_after_sequence' not in state:
            work.update(grown=_int(state.get('growth_upper_bound_tokens')), step=_int(state.get('interval_tokens')))
        chat['work'] = {name: value for name, value in work.items() if value is not None}
        ledger = conn.execute("SELECT state,allowance_json,charged_bytes,created_ms FROM pm65_recovery_ledger WHERE watch_key=? "
                              "ORDER BY created_ms DESC LIMIT 1", (row[0],)).fetchone()
        if ledger is not None:
            try:
                allowance = json.loads(ledger[1])
            except (TypeError, ValueError):
                allowance = {}
            chat['recovery'] = {'state': ledger[0], 'created_ms': ledger[3], 'charged_bytes': ledger[2],
                                'max_bytes': _int(allowance.get('max_bytes')),
                                'basis': allowance.get('basis') if isinstance(allowance.get('basis'), str) else None}
        latest = conn.execute('SELECT payload_json,created_ts FROM checkpoints WHERE host_session_key=? '
                              'ORDER BY created_ts DESC LIMIT 1', (row[1],)).fetchone()
        if latest is not None:
            try:
                payload = json.loads(latest[0])
            except (TypeError, ValueError):
                payload = {}
            payload = payload if isinstance(payload, dict) else {}
            chat['last_checkpoint'] = {'created': str(latest[1])[:32],
                                       'empty': [f for f in CHECKPOINT_FIELDS if _empty(payload.get(f))]}
        out[row[0]] = chat
    return out


def _durable(core, conn, now, chats, deadline):
    facts = {}
    pending = conn.execute("SELECT host_session_key,COUNT(*),MIN(observed_at_ms) FROM pm_input_events WHERE state='pending' "
                           "GROUP BY host_session_key").fetchall()
    by_chat = {digest(r[0]): {'count': r[1], 'oldest_ms': r[2]} for r in pending}
    for chat in chats.values():
        if chat['chat'] in by_chat:
            chat['pending_input'] = by_chat[chat['chat']]
    leases = conn.execute('SELECT l.fence,l.expires_at_ms,r.host_session_key FROM pm_leases l '
                          'LEFT JOIN pm_task_runs r ON r.task_run_id=l.owner_task_run_id').fetchall()
    holders = {}
    for fence, expires, holder in leases:
        if holder:
            holders[digest(holder)] = {'fence': fence, 'expires_ms': expires, 'live': bool(expires and expires > now)}
    for chat in chats.values():
        if chat['chat'] in holders:
            chat['lease'] = holders[chat['chat']]
    bindings = conn.execute("SELECT r.host_session_key,b.binding_state,b.completion_receipt_id FROM pm_request_bindings b "
                            "JOIN pm_task_runs r ON r.task_run_id=b.task_run_id WHERE b.binding_state IN ('active','paused')").fetchall()
    for host_key, state, completed in bindings:
        chat = next((c for c in chats.values() if c['chat'] == digest(host_key)), None)
        if chat is not None:
            counts = chat.setdefault('requests', {'open': 0, 'completion_pending': 0})
            counts['completion_pending' if completed else 'open'] += 1
    jobs = conn.execute("SELECT state,COUNT(*),MIN(created_at_ms),MAX(attempts) FROM pm_jobs "
                        "WHERE state IN ('queued','running','retry_wait','blocked','failed') GROUP BY state").fetchall()
    facts['jobs'] = {r[0]: {'count': r[1], 'oldest_ms': r[2], 'max_attempts': r[3]} for r in jobs}
    # 7.6.0: the same jobs by kind, so the watcher can name them and give advice per kind (7.5.0 called
    # every waiting job "search vectors or index updates"), with running jobs whose claim has expired, and failures
    # of the last 7 days only (failed rows are kept for good, so 7.5.0 counted them for ever).
    by_kind = {}
    for kind, state, count, oldest, attempts, expired in conn.execute(
            "SELECT kind,state,COUNT(*),MIN(created_at_ms),MAX(attempts),SUM(CASE WHEN state='running' AND "
            "claim_expires_at_ms IS NOT NULL AND claim_expires_at_ms<? THEN 1 ELSE 0 END) FROM pm_jobs "
            "WHERE state IN ('queued','running','retry_wait','blocked') GROUP BY kind,state", (now,)).fetchall():
        by_kind.setdefault(kind, {})[state] = {'count': count, 'oldest_ms': oldest, 'max_attempts': attempts,
                                               'claim_expired': expired or 0}
    facts['jobs_by_kind'] = by_kind
    # 8.3.0: when the newest updates for chats were made (times only). The background chores' report says how many of them
    # wait for a good reason; one made after that report cannot be in it yet.
    facts['deliveries_since_ms'] = [row[0] for row in conn.execute(
        "SELECT created_at_ms FROM pm_jobs WHERE kind='continuity_delivery' AND state IN ('queued','running','retry_wait','blocked') "
        'ORDER BY created_at_ms DESC LIMIT 64').fetchall()]
    facts['jobs_failed_7d'] = {kind: count for kind, count in conn.execute(
        "SELECT kind,COUNT(*) FROM pm_jobs WHERE state='failed' AND updated_at_ms>=? GROUP BY kind",
        (now - WEEK_MS,)).fetchall()}
    rules = conn.execute("SELECT kind,record_id,status,updated_at_ms FROM pm_records WHERE kind IN ('decision','constraint') "
                         "AND updated_at_ms>=? ORDER BY updated_at_ms DESC LIMIT 12", (now - WEEK_MS,)).fetchall()
    changed = []
    for kind, record_id, status, updated in rules:
        if time.monotonic() > deadline:
            break
        author = conn.execute('SELECT author_json,operation_id FROM pm_versions WHERE kind=? AND record_id=? '
                              'ORDER BY version DESC LIMIT 1', (kind, record_id)).fetchone()
        try:
            who = json.loads(author[0]) if author else {}
        except (TypeError, ValueError):
            who = {}
        host_key = who.get('host_session_key') if isinstance(who, dict) else None
        changed.append({'kind': kind, 'id': str(record_id)[:64], 'status': str(status)[:32], 'at_ms': updated,
                        'by_app': 'panel' if isinstance(host_key, str) and host_key.startswith('panel') else app_of(host_key),
                        'by_chat': digest(host_key)})
    facts['rules'] = {'accepted': conn.execute("SELECT COUNT(*) FROM pm_records WHERE kind IN ('decision','constraint') "
                                               "AND status='accepted'").fetchone()[0],
                      'changed_7d': changed}
    return facts


def _tidy_ups(conn, now):
    passes = conn.execute("SELECT state,updated_ms,host_session_key FROM pm65_consolidation_passes WHERE updated_ms>=? "
                          "ORDER BY updated_ms DESC LIMIT 6", (now - WEEK_MS,)).fetchall()
    rejected = conn.execute("SELECT COUNT(*) FROM pm65_consolidation_items WHERE field='user_constraints' "
                            "AND disposition='rejected' AND updated_ms>=?", (now - WEEK_MS,)).fetchone()[0]
    return {'passes': [{'state': p[0], 'at_ms': p[1], 'chat': digest(p[2])} for p in passes],
            'constraints_rejected_7d': rejected}


SETTING_NAME = __import__('re').compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$')


def _settings(core):
    """7.6.0 (W21, W18): settings that drifted (a value Project Memory ignores, or config.yaml edited apart from the
    control panel), by name only, and whether automatic checkpoints are on. None when it cannot be read."""
    try:
        import memory_v70_settings as owned
        from memory_db import read_config_file_block
        root = Path(core.directory).parent
        view = owned.view(root, read_config_file_block)
        names = lambda items: [n for n in items if isinstance(n, str) and SETTING_NAME.fullmatch(n)][:8]
        out = {'invalid': names(view.get('invalid') or []),
               'outside_edits': names([e.get('name') for e in view.get('outside_edits') or [] if isinstance(e, dict)])}
        enabled = ((view.get('settings') or {}).get('continuity.enabled') or {}).get('value')
        if isinstance(enabled, bool):
            out['checkpoints_on'] = enabled
        return out
    except Exception:  # noqa: BLE001 - an observation only
        return None


def collect(core, event_name=None, host_session_key=None, now=None, budget_s=BUDGET_S):
    """The facts as a dict (also used by Setup's panel when it opens). Parts that fail or run out of time are named
    in 'missing'; the rest still counts."""
    started = time.monotonic()
    deadline = started + budget_s
    now = _now(core) if now is None else now
    facts = {'format': FORMAT, 'written_ms': now, 'missing': []}
    if event_name:
        facts['event'] = {'name': str(event_name)[:32], 'app': app_of(host_session_key), 'chat': digest(host_session_key)}
    chats = {}
    try:
        with core.connection(plane='continuity', maintenance=True) as conn:
            chats = _chats(core, conn, now, deadline, host_session_key)
            facts['tidy_up'] = _tidy_ups(conn, now)
    except Exception as error:  # noqa: BLE001
        facts['missing'].append({'part': 'continuity', 'code': getattr(error, 'code', type(error).__name__)[:64]})
    try:
        with core.connection(maintenance=True) as conn:
            facts.update(_durable(core, conn, now, chats, deadline))
    except Exception as error:  # noqa: BLE001
        facts['missing'].append({'part': 'durable', 'code': getattr(error, 'code', type(error).__name__)[:64]})
    facts['chats'] = list(chats.values())
    settings = _settings(core)
    if settings is not None:
        facts['settings'] = settings
    folder = _runtime(core.directory)
    events = _read(folder / EVENTS_FILE, MAX_EVENTS_BYTES) if folder is not None else None
    if events is not None:
        facts['events'] = events.get('tasks') if type(events.get('tasks')) is dict else {}
        if type(events.get('sizes')) is dict:
            facts['sizes'] = events['sizes']          # 7.6.0: the cost meter
    if time.monotonic() > deadline:
        facts['missing'].append({'part': 'time', 'code': 'over_budget'})
    facts['elapsed_ms'] = int((time.monotonic() - started) * 1000)
    return facts


def write_after_hook(core, event_name, host_session_key, force=False):
    """At the end of a hook call (memory_v61_hook.handle): refresh watch-facts.json, at most every 2 seconds."""
    try:
        folder = _runtime(core.directory)
        if folder is None:
            return False
        path = folder / FACTS_FILE
        now = _now(core)
        try:
            if not force and not path.is_symlink() and now - int(path.stat().st_mtime * 1000) < FACTS_EVERY_MS:
                return False
        except OSError:
            pass
        facts = collect(core, event_name, host_session_key, now)
        while not _write(path, facts, MAX_FACTS_BYTES):
            # Too big: shorten the longest lists, the events copy last.
            if facts.get('chats') and len(facts['chats']) > 1:
                facts['chats'] = facts['chats'][:-1]
            elif (facts.get('rules') or {}).get('changed_7d'):
                facts['rules']['changed_7d'] = facts['rules']['changed_7d'][:-1]
            elif facts.get('events'):
                facts['events'] = {}
            else:
                return False
            facts.setdefault('missing', []).append({'part': 'size', 'code': 'shortened'})
        return True
    except Exception:  # noqa: BLE001
        return False
