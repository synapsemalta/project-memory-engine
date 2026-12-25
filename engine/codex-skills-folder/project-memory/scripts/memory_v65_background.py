# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F61): background chores run by themselves. Counts, states and times only.

Quiet projects piled up hundreds of waiting jobs (continuity deliveries, INDEX updates,
search vectors): only the owning chat's next save ran them. After a hook (Stop, SessionStart,
UserPromptSubmit) or an MCP tool call, kick() starts at most one short, low-priority,
detached process per store and interval. It runs a few due jobs of idle chats through the
existing guarded worker (Foundation.background_drain: claims, claim generations,
delivery_guard), records what it did in runtime/background/status.json (counts and times,
never content) and sets when it is due next. No lease, request or context is ever taken.
"""
from __future__ import annotations

import contextlib
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

FOLDER = ('runtime', 'background')
NEXT_DUE, LOCK, STATUS = 'next-due', 'drain.lock', 'status.json'
# The whole run, after the engine is loaded. 6.7.1 (W33): Windows saves are slower (W32), and on a
# slow PC the 3 seconds ran out before the chores finished, so the run reported "busy" every time.
DRAIN_SECONDS = 6.0 if os.name == 'nt' else 3.0
STEP_MINIMUM_SECONDS = 0.5     # a step that would have less is left for the next run
IDLE_MS = 120000               # an owner chat idle at least 2 minutes
MAX_DELIVERIES, MAX_EMBEDDINGS = 4, 8
# 6.6.8 (F51): after the chores, one step of an unfinished search-model switch or fill (it may
# wait for the model to load), or a short refill of notes whose own embedding job gave up.
PLAN_STEP_SECONDS, HEAL_SECONDS = 20.0, 10.0
NOTHING_LEFT_SECONDS, BUSY_SECONDS, SKIPPED_SECONDS = 600, 300, 600
OFF_VALUES = ('0', 'false', 'off', 'no')


def _env_off():
    return os.environ.get('PROJECT_MEMORY_BACKGROUND', '').strip().lower() in OFF_VALUES


def _folder(memory):
    return os.path.join(os.fspath(memory), *FOLDER)


def _due(memory, now):
    """One stat. A missing or unreadable stamp, or one implausibly far ahead (a clock that
    jumped back), means due."""
    try:
        when = os.stat(os.path.join(_folder(memory), NEXT_DUE)).st_mtime
    except OSError:
        return True
    return when <= now or when - now > 3600 + 60


def _set_due(memory, when):
    folder = _folder(memory)
    path = os.path.join(folder, NEXT_DUE)
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        with open(path, 'a'):
            pass
        os.utime(path, (when, when))
        return True
    except OSError:
        return False


def _continuity_block(memory):
    """The continuity block of config.yaml, read exactly like memory_db.read_config_block."""
    out = {}
    try:
        with open(os.path.join(os.fspath(memory), 'config.yaml')) as stream:
            lines = stream.read().splitlines()
    except (OSError, ValueError):
        return out
    inside, base = False, 0
    for line in lines:
        if not inside:
            found = re.match(r'^(\s*)continuity:\s*$', line)
            if found:
                inside, base = True, len(found.group(1))
            continue
        if not line.strip():
            continue
        if len(line) - len(line.lstrip()) <= base:
            break
        found = re.match(r'^\s*([A-Za-z0-9_]+):\s*(.*?)\s*$', line)
        if not found:
            continue
        raw = re.sub(r'\s+#.*$', '', found.group(2)).strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
            raw = raw[1:-1]
        out[found.group(1)] = raw
    return out


def _settings(raw):
    """(enabled, interval seconds) from a continuity block; this module's sibling settings."""
    import importlib.util
    source = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'memory_v65_config.py')
    spec = importlib.util.spec_from_file_location('pm668_background_settings', source)
    settings = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(settings)
    values, _ = settings.parse(raw, keys=('background_chores_enabled', 'background_interval_seconds'))
    return values['background_chores_enabled'], values['background_interval_seconds']


def _spawn(memory, reason):
    """Start the drain detached. Its stdio is never a pipe of ours: the Setup dispatcher waits
    on the hook's pipes, so an inherited one would make every hook wait for the drain."""
    command = [sys.executable, '-I', '-B', os.path.abspath(__file__), '--drain', os.path.abspath(os.fspath(memory))]
    env = {k: v for k, v in os.environ.items() if k != 'PROJECT_MEMORY_HOOK_PROCESS'}
    env['MEMORY_DIRECT_IO'] = '1'
    env.pop('PROJECT_MEMORY_BACKGROUND_REASON', None)
    if isinstance(reason, str) and re.fullmatch(r'[A-Za-z0-9_:.-]{1,40}', reason):
        env['PROJECT_MEMORY_BACKGROUND_REASON'] = reason
    # stdin is named in each call below (W-quiet-child rule: every engine launch sets its own stdin).
    options = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, env=env, cwd=os.fspath(memory))
    if os.name == 'nt':
        flags = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200) | getattr(subprocess, 'CREATE_NO_WINDOW', 0x8000000)
        try:
            # Outlive a host job object that would end it with the hook, when the job allows.
            return subprocess.Popen(command, stdin=subprocess.DEVNULL, creationflags=flags | getattr(subprocess, 'CREATE_BREAKAWAY_FROM_JOB', 0x1000000), **options)
        except OSError:
            return subprocess.Popen(command, stdin=subprocess.DEVNULL, creationflags=flags, **options)
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True, **options)


def kick(project_memory_dir, reason=None):
    """Start this store's background chores when they are due; True when a drain was started.

    Cheap: one stat when not due. When due the stamp moves forward first, so two kicks at
    the same moment do not both start one (and the drain's own lock stops a second). Off with
    PROJECT_MEMORY_BACKGROUND=0 or continuity background_chores_enabled: false. Never raises.
    """
    try:
        if _env_off() or not sys.executable:
            return False
        memory = os.fspath(project_memory_dir)
        now = time.time()
        if not _due(memory, now):
            return False
        if not os.path.isfile(os.path.join(memory, 'memory.sqlite')):
            return False      # no store here: nothing is created or started
        enabled, interval = _settings(_continuity_block(memory))
        if not enabled:
            _set_due(memory, now + SKIPPED_SECONDS)
            return False
        if not _set_due(memory, now + interval):
            return False      # an unwritable stamp would start a drain after every hook
        _spawn(memory, reason)
        return True
    except Exception:  # noqa: BLE001 - best effort, never a hook or tool error
        return False


def soon(project_memory_dir):
    """8.2.0: a fact was just saved with "remember". Found by its words at once, by its meaning only after a background run,
    which could take ten minutes: the run is due now. This only moves the due time forward; the next kick (the same tool
    call's own, or the next hook's) starts it, with its switches, its lock and every rule of a run. Never raises."""
    try:
        memory = os.fspath(project_memory_dir)
        if _env_off() or not os.path.isfile(os.path.join(memory, 'memory.sqlite')):
            return False
        return _set_due(memory, time.time())
    except Exception:  # noqa: BLE001 - best effort
        return False


def run_now(project_memory_dir, reason=None, *, tidy_up=False):
    """7.6.0: the watcher's fix buttons. Start this store's chores now, whatever their due time; the
    drain's own lock, its switches and every rule of a run still apply (a delivery still waits for its chat). With
    tidy_up the store-wide tidy-up runs in it too (its once-a-day stamp is moved back, never removed): that is what
    retires deliveries that waited a week for an idle chat, each with a receipt. True when a drain was started."""
    try:
        if _env_off() or not sys.executable:
            return False
        memory = os.fspath(project_memory_dir)
        if not os.path.isfile(os.path.join(memory, 'memory.sqlite')):
            return False
        enabled, interval = _settings(_continuity_block(memory))
        if not enabled:
            return False
        if tidy_up:
            runtime = os.path.join(memory, 'runtime')
            for name in os.listdir(runtime) if os.path.isdir(runtime) else ():
                stamp = os.path.join(runtime, name)
                if name.startswith('housekeeping-sweep-') and os.path.isfile(stamp) and not os.path.islink(stamp):
                    os.utime(stamp, (0, 0))      # long ago: the next run's tidy-up is due
        if not _set_due(memory, time.time() + interval):
            return False
        _spawn(memory, reason)
        return True
    except Exception:  # noqa: BLE001 - a button that could not start says so; nothing else changes
        return False


def _lower_priority():
    """Below the chats and the person's own work, best effort."""
    if os.name == 'nt':
        try:
            import ctypes
            kernel = ctypes.windll.kernel32
            kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x00004000)   # BELOW_NORMAL_PRIORITY_CLASS
        except Exception:  # noqa: BLE001
            pass
        return
    try:
        os.nice(10)
    except (OSError, AttributeError):
        pass
    # Not macOS's background I/O class (PRIO_DARWIN_BG): it throttles disk work too, so a drain
    # holding the store's write lock could make a chat's hook wait past its deadline.


def _lock(folder):
    """A per-store non-blocking lock (released by the OS if this process dies); None if held."""
    try:
        fd = os.open(os.path.join(folder, LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _unlock(fd):
    try:
        if os.name == 'nt':
            import msvcrt
            os.lseek(fd, 0, 0)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_status(folder, status):
    path = os.path.join(folder, STATUS)
    temporary = path + '.' + str(os.getpid()) + '.tmp'
    try:
        with open(temporary, 'w', encoding='utf-8') as stream:
            json.dump(status, stream, sort_keys=True)
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, path)
    except OSError:
        try:
            os.remove(temporary)
        except OSError:
            pass


def _code(error):
    code = str(getattr(error, 'code', None) or type(error).__name__)
    return code if re.fullmatch(r'[A-Za-z0-9_]{1,64}', code) else 'ERROR'


def _offline_copy(memory, interface):
    """A rollback-journal (offline-copy) store is only ever copied, never opened in place."""
    if interface.get('storage_profile') == 'offline-copy':
        return True
    try:
        with open(os.path.join(os.fspath(memory), 'memory.sqlite'), 'rb') as handle:
            header = handle.read(20)
    except OSError:
        return True
    return not (len(header) == 20 and header[:16] == b'SQLite format 3\x00' and header[18:20] == b'\x02\x02')


@contextlib.contextmanager
def _storage(core):
    """The engine's own Windows storage context (deadlines, fault routing) around all store
    work, as every API call has it (memory_v65_vector_fill.storage); nothing elsewhere."""
    context = getattr(core.L, '_windows_fs_context', None)
    if os.name == 'nt' and context is not None and context.get() is None and hasattr(core.L, '_windows_operation'):
        with core.L._windows_operation(core.directory, core.remaining, core.fault):
            yield
    else:
        yield


def _engine():
    scripts = str(Path(__file__).resolve().parent)
    if sys.path[:1] != [scripts]:
        if scripts in sys.path:
            sys.path.remove(scripts)
        sys.path.insert(0, scripts)
    import memory_db as legacy
    return legacy, legacy._v61_adapter().core_module(legacy)


def _busy(progress, error):
    """True when this drain met STORAGE_BUSY (the claim, or the job it ran)."""
    if error is not None and getattr(error, 'code', None) == 'STORAGE_BUSY':
        return True
    for item in (progress or {}).get('processed') or []:
        errors = ((item.get('result') or {}).get('attempt_errors') or []) if isinstance(item, dict) else []
        if item.get('state') in ('retry_wait', 'failed') and errors and (errors[-1].get('error') or {}).get('code') == 'STORAGE_BUSY':
            return True
    return False


def _watch_activity(core, request):
    """Latest hook activity per chat (continuity pm65_watch), read before any durable read."""
    try:
        with core.connection(plane='continuity', maintenance=True) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pm65_watch'").fetchone() is None:
                return {}
            return {(row[0], row[1]): row[2] for row in conn.execute(
                'SELECT host_session_key,agent_id,MAX(updated_ms) FROM pm65_watch WHERE store_epoch=? '
                'GROUP BY host_session_key,agent_id', (request['store_epoch'],))}
    except Exception:  # noqa: BLE001 - unknown activity: every chat counts as active
        return None


def _waiting_input(foundation, conn, ident, request):
    """The owner's pending input exactly as delivery_guard checks it (without its guards), so a
    delivery that would fail REQUEST_CAPTURE_PENDING and spend an attempt is never claimed."""
    probe = copy.copy(foundation)
    probe.request = {**request, **ident}
    transfer = foundation.v.load_module('pm62_worker_transfer', 'memory_v62_transfer.py')
    control = transfer._control(probe)
    return bool(transfer._direct_pending(control, conn) or transfer.pending_origins(control, conn))


def _owner_state(foundation, conn, watch, ident, request, now):
    """'ready' when the owning chat has been idle IDLE_MS (hooks, saves, messages) and has no
    pending input. A chat in use runs its own jobs after its saves and holds the same guards."""
    v = foundation.v
    if watch is None:
        return 'active'
    owner = (ident['host_session_key'], ident['agent_id'])
    key = v.digest({'host_session_key': owner[0], 'agent_id': owner[1]})
    seen = [watch.get(owner),
            conn.execute('SELECT MAX(committed_at_ms) FROM pm_commits WHERE owner_key=?', (key,)).fetchone()[0],
            conn.execute('SELECT MAX(updated_at_ms) FROM pm_task_runs WHERE host_session_key=? AND agent_id=?', owner).fetchone()[0]]
    if v.table_exists(conn, 'pm_input_events'):
        seen.append(conn.execute('SELECT MAX(observed_at_ms) FROM pm_input_events WHERE ingress_owner_key=?', (key,)).fetchone()[0])
    if now - max([t for t in seen if type(t) is int] or [0]) < IDLE_MS:
        return 'active'
    try:
        return 'input' if _waiting_input(foundation, conn, ident, request) else 'ready'
    except Exception:  # noqa: BLE001 - an unreadable pending set counts as pending
        return 'input'


def _model_state(core):
    """'warm' only when the search model is loaded now; this never starts a model load."""
    if core.provider is not None:
        return 'warm'
    try:
        state, _ = core.L.embedding_model_state(core.embedding_config['endpoint'], core.embedding_config['model'])
        return state if state in ('warm', 'cold') else 'unknown'
    except Exception:  # noqa: BLE001
        return 'unknown'


def _spare_attempt(row):
    """6.6.8 (F61): a background run never spends a job's last attempt; that one stays with
    its own chat (or jobs_run), so the background alone can never make a job fail."""
    return row['attempts'] + 1 < row['max_attempts']


def _plan(foundation, core, request, now, status):
    """Due jobs this run may take, by kind, in the worker's own order (oldest first), from ids,
    owners, states and times only: a delivery payload is read for its owner fields, an
    embedding target for its provider identity. Due includes a claim left 'running' by a
    stopped worker once it has expired (6.6.8 G3)."""
    v = foundation.v
    epoch = request['store_epoch']
    select = ("SELECT job_id,state,attempts,max_attempts{} FROM pm_jobs WHERE kind=? AND store_epoch=? AND "
              "((state IN ('queued','retry_wait') AND available_at_ms<=?) OR (state='running' AND claim_expires_at_ms<=?)) "
              "{}ORDER BY created_at_ms,job_id LIMIT ?")
    spare = 'AND attempts+1<max_attempts '    # INDEX jobs and vectors do not depend on each other's order
    plan = {'index': [], 'deliveries': [], 'embeddings': [], 'running': set()}
    embedding = core.embedding_config.get('mode') != 'off'
    model = _model_state(core) if embedding else None      # network: outside every transaction
    identity = core._provider_identity() if embedding else None
    watch = _watch_activity(core, request)
    with core.connection(maintenance=True) as conn:
        for row in conn.execute(select.format('', spare), ('projection_refresh', epoch, now, now, 1)).fetchall():
            plan['index'].append(row['job_id'])
            if row['state'] == 'running':
                plan['running'].add(row['job_id'])
        owners = {}
        for row in conn.execute(select.format(',payload_json', ''), ('continuity_delivery', epoch, now, now, 256)).fetchall():
            if len(plan['deliveries']) >= MAX_DELIVERIES:
                break
            try:
                payload = v.strict_loads(row['payload_json'])
                ident = {k: payload[k] for k in ('task_run_id', 'host_session_key', 'agent_id', 'context_generation')}
                carries = 'checkpoint' in (payload.get('continuity_update') or {})
                closing = payload.get('reason') == 'task_close'
            except Exception:  # noqa: BLE001 - its own worker reports a malformed job
                continue
            payload = None
            if not (all(isinstance(ident[k], str) and ident[k] for k in ('task_run_id', 'host_session_key', 'agent_id'))
                    and type(ident['context_generation']) is int):
                continue
            task = conn.execute('SELECT status,context_generation FROM pm_task_runs WHERE task_run_id=?', (ident['task_run_id'],)).fetchone()
            if not carries and (task is None or (task['status'] != 'active' and not closing) or ident['context_generation'] < task['context_generation']):
                # Certainly obsolete: the tidy-up retires it writing only the durable store, where
                # running it would back up the whole continuity store first (6.6.8 G2).
                status['deliveries']['left_for_tidy_up'] += 1
                continue
            key = (ident['host_session_key'], ident['agent_id'], ident['task_run_id'])
            if key not in owners:
                owners[key] = _owner_state(foundation, conn, watch, ident, request, now)
            if owners[key] == 'ready' and not _spare_attempt(row):
                # A later delivery of this run must never overtake this one (it would make
                # this one obsolete), so the whole run waits for its own chat.
                owners[key] = 'last_attempt'
            if owners[key] != 'ready':
                field = {'active': 'waiting_for_idle_chat', 'input': 'waiting_for_capture'}.get(owners[key], 'left_for_own_chat')
                status['deliveries'][field] += 1
                continue
            plan['deliveries'].append(row['job_id'])
            if row['state'] == 'running':
                plan['running'].add(row['job_id'])
        if embedding and model == 'warm':
            for row in conn.execute(select.format(',target_json', spare), ('embedding', epoch, now, now, 64)).fetchall():
                if len(plan['embeddings']) >= MAX_EMBEDDINGS:
                    break
                try:
                    provider = json.loads(row['target_json']).get('provider')
                except (TypeError, ValueError, AttributeError):
                    continue
                if type(provider) is dict and provider != identity and \
                        {k for k in set(provider) | set(identity) if provider.get(k) != identity.get(k)} <= {'endpoint', 'config_generation'}:
                    # Queued by a process that reaches the model at another address: running it
                    # here would mark it obsolete. Its own path runs it.
                    status['embeddings']['other_endpoint'] += 1
                    continue
                plan['embeddings'].append(row['job_id'])
                if row['state'] == 'running':
                    plan['running'].add(row['job_id'])
    status['embeddings']['model'] = model if embedding else 'off'
    return plan


def _left(core, request):
    """How many jobs are due now (any chat, any kind): work left for a later run."""
    now = core.now()
    with core.connection(maintenance=True) as conn:
        return conn.execute("SELECT COUNT(*) FROM pm_jobs WHERE store_epoch=? AND attempts<max_attempts AND "
                            "((state IN ('queued','retry_wait') AND available_at_ms<=?) OR (state='running' AND claim_expires_at_ms<=?))",
                            (request['store_epoch'], now, now)).fetchone()[0]


def _run(memory, status, seconds, provider=None):
    """One drain under the lock: (result, skip reason)."""
    if not os.path.isfile(os.path.join(os.fspath(memory), 'memory.sqlite')):
        return 'skipped', 'no_store'
    legacy, module = _engine()
    from memory_v65_config import parse
    policy, _ = parse(legacy.read_config_block(os.fspath(memory), 'continuity'), keys=(
        'background_chores_enabled', 'background_interval_seconds', 'housekeeping_max_jobs',
        'automatic_run_idle_hours', 'manual_run_idle_days', 'housekeeping_sweep_minutes'))
    status['interval_seconds'] = policy['background_interval_seconds']
    if not policy['background_chores_enabled']:
        return 'skipped', 'switched_off'
    interface = module.read_interface(Path(memory) / 'config.yaml')
    if (interface.get('jobs') or {}).get('enabled', True) is False:
        return 'skipped', 'jobs_disabled'
    if _offline_copy(memory, interface):
        return 'skipped', 'offline_copy'
    core = module.Core(legacy, os.path.join(os.fspath(memory), 'memory.sqlite'), direct_io=True, provider=provider)
    # Never start a model load (a cold model would take seconds and the person's memory).
    core._embedding_warm_up_if_cold = lambda: False
    foundation = module.load_module('pm62_foundation', 'memory_v62.py').Foundation(core, vars(module))
    core.deadline = time.monotonic() + seconds      # the whole run, also for the storage context
    with _storage(core):
        result = _chores(module, core, foundation, policy, status, core.deadline)
    if result[0] in ('done', 'busy'):
        # 6.7.1 (W33): the notes step has its own time; chores that ran out of theirs ("busy")
        # no longer skip it (on a slow Windows PC that skipped it almost every time).
        _search_vectors(module, core, memory, status, foundation)
        # 7.2: then one step of the checkpoint index, with its own time too.
        _checkpoint_search(module, core, memory, status, foundation)
        # 8.0.1: then one step of the list of old notes that wait, and what tidy-up passes did this week.
        _catch_up(module, core, memory, status, foundation)
        # 8.1: then the words of memories the person deleted 30 days ago, before the backups are renewed.
        _erase_deleted(module, status, foundation)
        # 8.0.0: then the store files' backups, when they are due, with their own time.
        _store_backups(status, foundation)
    return result


CATCH_UP_STATUS_KEYS = ('state', 'notes_waiting', 'waiting_by_field', 'groups', 'dealt_with', 'grouped',
                        'waiting_for_vectors', 'error_code', 'ms')


def _catch_up(module, core, memory, status, foundation):
    """8.0.1: one bounded step of the list of earlier notes that never became lasting memory
    (memory_v801_catch_up.step: which notes are dealt with, then groups for texts that have none), and the numbers
    of what tidy-up passes did in the last seven days (memory_v801_tidy_up.activity). No model is called. Counts,
    states and codes only. Never raises: the chores are already done."""
    try:
        catch = module.load_module('pm801_catch_up', 'memory_v801_catch_up.py')
        reader = foundation._internal_core(catch.STEP_SECONDS + 4.0)
        reader.request = {k: foundation.request[k] for k in ('project_id', 'store_epoch')}
        with _storage(reader):
            summary = catch.step(reader, memory, seconds=catch.STEP_SECONDS)
            tidy = module.load_module('pm801_tidy_numbers', 'memory_v801_tidy_up.py')
            with reader.connection(maintenance=True) as durable:
                with reader.connection(plane='continuity', maintenance=True) as continuity:
                    reader._assert_continuity(continuity)
                    week = tidy.activity(durable, continuity, reader.now(), passes=0)
                held = tidy.proposals_waiting(durable)
        # 8.3.0: how full the person's Need your OK list is, so evening sorting knows it without opening the memory.
        status['proposals'] = {'waiting': held, 'max': tidy.proposals_allowed(_continuity_block(memory))}
        # (Not 'tidy_up': that key is the chores' own housekeeping sweep.)
        status['earlier_notes'] = {k: summary.get(k) for k in CATCH_UP_STATUS_KEYS if summary.get(k) is not None}
        status['passes_week'] = {'days': week['days'], 'passes': week['passes_in_days'], 'notes_decided': week['notes_decided_in_days'],
                             'promoted': week['learned']['promoted'], 'proposed': week['learned']['proposed'],
                             'nothing_learned': tidy.nothing_learned(week)}
        if summary.get('again_soon'):
            status['again_soon'] = True
    except Exception as error:  # noqa: BLE001 - best effort, recorded as a code
        status['earlier_notes'] = {'state': 'error', 'error_code': _code(error)}


ERASE_SECONDS = 20.0


def _erase_deleted(module, status, foundation):
    """8.1: what the person deleted in the control panel waits 30 days in Recently deleted; then its words are erased for
    good here (memory_v70_person_review.erase, at most 20 a run), and the store's file is written anew, so nothing of them
    is left on its free pages. Counts and codes only. Never raises: the chores are already done."""
    try:
        review = module.load_module('pm810_person_review', 'memory_v70_person_review.py')
        project = {k: foundation.request[k] for k in ('project_id', 'store_epoch')}

        def worker():
            core = foundation._internal_core(ERASE_SECONDS)
            core.request = dict(project)
            return core
        reader, gone = worker(), 0
        with _storage(reader):
            found = review.due(reader, module)
        for kind, record_id in found:
            one = worker()
            with _storage(one):
                gone += bool(review.erase(one, module, kind=kind, record_id=record_id, session='background', actor='Project Memory',
                                          by='after_30_days', **project)['erased'])
        last = worker()
        with _storage(last):
            clean = review.sweep(last, module)
        if gone or not clean:
            status['erased'] = {'memories': gone, 'file_written_anew': clean}
        if len(found) >= 20:
            status['again_soon'] = True
    except Exception as error:  # noqa: BLE001 - best effort, recorded as a code
        status['erased'] = {'state': 'error', 'error_code': _code(error)}


BACKUP_SECONDS = 120.0


def _store_backups(status, foundation):
    """8.0.0: the checked copy of each store file is renewed here when it is due (once per
    store_backup_interval_hours), so a chat's own call rarely has to make it and a store too large to copy
    within a chat's call still gets one. States only. Never raises: the chores are already done."""
    try:
        states = {}
        for plane in ('durable', 'continuity'):
            worker = foundation._internal_core(BACKUP_SECONDS + 5.0)
            with _storage(worker):
                state = worker.backup_now(plane, seconds=BACKUP_SECONDS)
            if state != 'fresh':
                states[plane] = state
        if states:
            status['backups'] = states
    except Exception as error:  # noqa: BLE001 - best effort, recorded as a code
        status['backups'] = {'state': 'error', 'error_code': _code(error)}


CHECKPOINT_STATUS_KEYS = ('state', 'checkpoints', 'added', 'removed', 'texts_added', 'texts_removed', 'vectors_added',
                          'vectors_left', 'vectors_skipped', 'meaning', 'error_code', 'ms')


def _checkpoint_search(module, core, memory, status, foundation):
    """7.2: one bounded step of the checkpoint index
    (memory_v72_checkpoint_index.sync): checkpoints the store no longer holds leave it, new ones join,
    newest first, then search vectors for the newest texts, only while the search model is loaded now
    (never starting a load). Counts, states and codes only. Never raises: the chores are already done."""
    try:
        index = module.load_module('pm720_checkpoint_index', 'memory_v72_checkpoint_index.py')
        reader = foundation._internal_core(index.STEP_SECONDS + 2.0)
        reader.request = {k: foundation.request[k] for k in ('project_id', 'store_epoch')}
        reader._embedding_warm_up_if_cold = lambda: False     # never a model load from here
        loaded = core.embedding_config.get('mode') != 'off' and _model_state(reader) == 'warm'
        with _storage(reader):
            summary = index.sync(reader, memory, seconds=index.STEP_SECONDS, model_loaded=loaded)
        status['checkpoint_search'] = {k: summary.get(k) for k in CHECKPOINT_STATUS_KEYS}
        if summary.get('again_soon'):
            status['again_soon'] = True      # more of the index is left for the next run
    except Exception as error:  # noqa: BLE001 - best effort, recorded as a code
        status['checkpoint_search'] = {'state': 'error', 'error_code': _code(error)}


def _search_vectors(module, core, memory, status, foundation):
    """6.6.8 (F51): one short step of a search-model switch or fill Setup could not finish (the
    project keeps its model until the notes are ready); else notes whose own embedding job gave
    up while the model was not running get their vector, only while it is loaded anyway. Counts
    and model names only. Never raises: the chores above are already done."""
    try:
        plans = module.load_module('pm668_search_plan', 'memory_v65_search_plan.py')
        fill = module.load_module('pm65_vector_fill', 'memory_v65_vector_fill.py')
        version = type(foundation).__init__.__globals__.get('VERSION') or 'engine'   # memory_v62's release version
        if plans.read(memory) is not None:
            summary = plans.step(core, memory, fill, seconds=PLAN_STEP_SECONDS, version=version)
            if summary is not None:
                status['search_vectors'] = {k: summary.get(k) for k in ('state', 'action', 'model', 'published', 'ready',
                                                                        'records') if summary.get(k) is not None}
                if plans.read(memory) is not None:
                    status['again_soon'] = True     # more of the plan is left for the next run
            return
        summary = plans.heal(core, memory, fill, seconds=HEAL_SECONDS)
        if summary is not None:
            status['search_vectors'] = {k: summary.get(k) for k in ('state', 'model', 'published', 'given_up_jobs')
                                        if summary.get(k) is not None}
    except Exception as error:  # noqa: BLE001 - best effort, recorded as a code
        status['search_vectors'] = {'state': 'error', 'error_code': _code(error)}
        try:
            if plans.read(memory) is not None:
                status['again_soon'] = True         # the plan stays; the next run tries again
        except Exception:  # noqa: BLE001
            pass


def _chores(module, core, foundation, policy, status, ends):
    """The store work of one run, in order, until `ends` (monotonic): (result, skip reason)."""
    def left():
        return ends - time.monotonic()

    # The store is checked exactly as an API-2 call checks it (migrated, not copied or moved,
    # no restore or migration in progress, this project and epoch) before anything else.
    try:
        foundation.background_drain([], maximum=1, seconds=max(0.1, left()))
    except Exception as error:  # noqa: BLE001
        if getattr(error, 'code', None) == 'STORAGE_BUSY':
            raise
        status['error_code'] = _code(error)
        return 'skipped', 'not_ready'
    request = {k: foundation.request[k] for k in ('project_id', 'store_epoch')}
    request.update(foundation.BACKGROUND_OWNER, task_run_id=None)
    reader = foundation._internal_core(max(0.1, left()))
    busy = False
    # (a) The store-wide tidy-up, throttled exactly as after a save (F49), including closing
    # automatic shells with a hook context reset (G1) and retiring deliveries of an older
    # context generation (G2), recorded under the background identity's receipts.
    automatic = module.load_module('pm650_auto_binding', 'memory_v65_auto_bind.py')
    swept = foundation._store_sweeps(foundation._internal_core(max(0.1, left())), request, policy, automatic)
    status['tidy_up'] = {'ran': swept['swept'], 'closed_runs': swept['closed_runs'], 'retired_jobs': swept['retired_jobs']}
    busy = swept['error_code'] == 'STORAGE_BUSY'
    status['again_soon'] = bool(swept['again_soon'])
    plan = _plan(foundation, reader, request, reader.now(), status) if not busy and left() > STEP_MINIMUM_SECONDS else None

    def run(job_id, kind):
        """One job through the guarded worker; False to stop (busy, an error or out of time)."""
        nonlocal busy
        if busy or left() < STEP_MINIMUM_SECONDS:
            return False
        try:
            progress, error = foundation.background_drain([job_id], maximum=1, seconds=left())
        except Exception as caught:  # noqa: BLE001 - the store could not be checked or read now
            busy = getattr(caught, 'code', None) == 'STORAGE_BUSY'
            status['error_code'] = None if busy else _code(caught)
            return False
        if _busy(progress, error):
            busy = True
            return False
        for item in progress.get('processed') or []:
            if isinstance(item, dict) and item.get('state') in ('succeeded', 'obsolete'):
                status[kind]['done'] += 1
                if job_id in plan['running']:
                    status['reclaimed'] += 1
        if error is not None:
            status['error_code'] = _code(error)
        # Out of time, or the embedding slot is held or the model is not loaded: the rest waits.
        return error is None and progress.get('stop_reason') not in ('deadline_budget', 'embedding_slot_busy', 'embedding_model_loading')

    if plan is not None:
        # (b)+(c) At most one INDEX job (an expired claim of a stopped worker included), then
        # every INDEX job the published INDEX now covers is marked done (nothing rendered).
        for job_id in plan['index']:
            run(job_id, 'index')
        if not busy and left() > STEP_MINIMUM_SECONDS:
            try:
                covered = automatic.retire_covered_projections(foundation._internal_core(max(0.1, left())), foundation.v,
                                                               request, limit=64, min_age_ms=0)
                status['index']['retired_covered'] = len((covered or {}).get('job_ids') or [])
            except Exception as error:  # noqa: BLE001 - best effort
                busy = getattr(error, 'code', None) == 'STORAGE_BUSY'
        # (d) Continuity deliveries of idle chats with no pending input, then (e) search
        # vectors while the search model is loaded.
        for kind in ('deliveries', 'embeddings'):
            for job_id in plan[kind]:
                if not run(job_id, kind):
                    break
    if busy:
        return 'busy', None
    core.deadline = time.monotonic() + 2.0           # one bounded count after the work
    try:
        status['left'] = _left(foundation._internal_core(2.0), request)
    except Exception:  # noqa: BLE001 - unknown: assume some is left
        status['left'] = None
        status['again_soon'] = True
    return 'done', None


def drain(project_memory_dir, *, seconds=DRAIN_SECONDS, reason=None, provider=None):
    """The background run for one store; returns its result code. Never raises.

    Exits at once when another drain holds this store's lock, when switched off, for an
    offline-copy store, when memory_interface jobs are disabled, or when the store is not one
    an API-2 call would use (not migrated, copied or moved, a restore unfinished). Otherwise at most about
    `seconds` of work, in order: the throttled tidy-up, expired claims, one INDEX job and the
    INDEX jobs it covers, up to 4 deliveries of idle chats, up to 8 search vectors while the
    model is loaded. Stops at the first STORAGE_BUSY. Then status.json and the next due time:
    the interval when work is left, 10 minutes when none, 5 after STORAGE_BUSY."""
    if _env_off():
        return 'switched_off'
    memory = os.path.abspath(os.fspath(project_memory_dir))
    folder = _folder(memory)
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
    except OSError:
        return 'unwritable'
    held = _lock(folder)
    if held is None:
        return 'already_running'
    started = time.time()
    status = {'format': 1, 'started_at_ms': int(started * 1000), 'kicked_by': reason, 'result': 'error',
              'reason': None, 'error_code': None, 'tidy_up': {'ran': False, 'closed_runs': 0, 'retired_jobs': 0},
              'index': {'done': 0, 'retired_covered': 0}, 'reclaimed': 0,
              'deliveries': {'done': 0, 'waiting_for_idle_chat': 0, 'waiting_for_capture': 0, 'left_for_tidy_up': 0,
                             'left_for_own_chat': 0},
              'embeddings': {'done': 0, 'model': None, 'other_endpoint': 0}, 'left': None, 'again_soon': False,
              'interval_seconds': 120}
    try:
        try:
            status['result'], status['reason'] = _run(memory, status, seconds, provider)
        except Exception as error:  # noqa: BLE001 - recorded as a code, never raised
            code = _code(error)
            status['result'], status['error_code'] = ('busy', None) if code == 'STORAGE_BUSY' else ('error', code)
        interval = status['interval_seconds']
        wait = {'busy': max(BUSY_SECONDS, interval), 'error': max(BUSY_SECONDS, interval),
                'skipped': max(SKIPPED_SECONDS, interval)}.get(status['result'])
        if wait is None:
            wait = interval if (status['left'] or status['again_soon']) else max(NOTHING_LEFT_SECONDS, interval)
        finished = time.time()
        status.update(finished_at_ms=int(finished * 1000), duration_ms=int((finished - started) * 1000),
                      next_due_at_ms=int((finished + wait) * 1000))
        _write_status(folder, status)
        _set_due(memory, finished + wait)
        return status['result']
    finally:
        _unlock(held)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2 or argv[0] != '--drain':
        return 2
    _lower_priority()
    reason = os.environ.get('PROJECT_MEMORY_BACKGROUND_REASON')
    try:
        drain(argv[1], reason=reason if isinstance(reason, str) and re.fullmatch(r'[A-Za-z0-9_:.-]{1,40}', reason) else None)
    except Exception:  # noqa: BLE001
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
