# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Project Memory 6.1 shared interface and transactional core.

No installed migration or worker starts on import. All source/control writes enter
this core; providers and generated-file rendering run after storage release.
"""
from __future__ import annotations
import contextlib
import contextvars
import copy
from datetime import datetime, timezone
import functools
import hashlib
import hmac
import importlib.util
import json
import math
import os
from pathlib import Path, PurePosixPath
import platform
import re
import secrets
import shutil
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import uuid
import weakref

VERSION = '6.1.0'
API_VERSION = 1
DURABLE_VERSION = 7
CONTINUITY_VERSION = 2
SELECTOR_VERSION = 1
# API-1 is the schema-7 engine; API-2 dispatches to request-aware schema-8 controls.
API2_OPS = {'recovery_end','recovery_package','task_binding_status','task_bind','request_notice','notice_status','notice_bind','notice_resolve_epoch',
            'request_capture','request_select','request_transfer','request_plan_action','request_progress','request_complete','request_status'}
MAX_REQUEST = 1024 * 1024
TURN_MS = 30 * 60 * 1000       # 8.3.0: how long a task lease goes on after a call that used it (memory_v65_lease.LEASE_SECONDS)
COMMON = {'api_version', 'request_id', 'project_id', 'store_epoch', 'task_run_id',
          'host_session_key', 'agent_id', 'context_generation', 'deadline_ms', 'extensions'}
OP_FIELDS = {
    'hook_event': {'operation_id','event_name','event_id','count','trigger','observed_host_generation'},
    'discover': set(), 'status': set(),
    'migrate_project': {'operation_id', 'confirmed', 'dry_run', 'storage_profile', 'durability', 'quiesced', 'adopt_full'},
    'register_worktree': {'operation_id', 'worktree_id', 'canonical_root', 'branch_ref', 'observed_commit', 'repository_identity', 'confirmed'},
    'task_open': {'operation_id', 'task_id', 'objective', 'worktree_id', 'scope', 'resume_task_run_id'},
    'task_close': {'operation_id', 'task_fence', 'expected_status', 'summary'},
    'task_claim': {'operation_id', 'task_id', 'expected_fence', 'lease_seconds'},
    'task_renew': {'operation_id', 'task_id', 'fence', 'lease_seconds'},
    'task_release': {'operation_id', 'task_id', 'fence'},
    'context_reset': {'operation_id', 'reason', 'observed_host_generation', 'previous_context_generation', 'scope'},
    'operation_status': {'operation_id', 'owner_identity'},
    'prepare_context': {'objective', 'query', 'intent', 'exact_refs', 'scope', 'baseline', 'include_continuity', 'budget', 'max_records'},
    'expand_records': {'context_id', 'refs', 'budget', 'max_records'},
    'memory_changes': {'cursor', 'context_id', 'baseline_if_needed', 'budget', 'max_events', 'query'},
    'commit_memory': {'operation_id', 'context_id', 'mutations', 'dependencies', 'task_fence', 'continuity_update', 'wait_for'},
    'checkpoint_task': {'operation_id', 'payload', 'trigger', 'task_fence'},
    'resume_task': {'budget'},
    'rebind_task_checkpoint': {'operation_id', 'checkpoint_id', 'confirmed', 'task_fence'},
    'promote_task_checkpoint': {'operation_id', 'checkpoint_id', 'items', 'context_id', 'task_fence', 'dependencies'},
    'jobs_run': {'max_jobs', 'once', 'worker_id', 'receipt_id', 'job_ids'},
    'jobs_status': {'limit', 'receipt_id', 'job_ids', 'include_completed'},
    'jobs_retry': {'operation_id', 'job_ids', 'confirmed'},
    'request_backfill': {'operation_id', 'confirmed', 'refs', 'provider_permission'},
    'import_ferry': {'operation_id', 'path', 'confirmed', 'legacy_policy'},
    'maintenance': {'operation_id', 'action', 'confirmed', 'expected_revision', 'value', 'ids', 'limit'},
    'restore_project': {'operation_id', 'confirmed', 'accept_data_loss', 'durable_backup', 'continuity_backup', 'reason'},
}
MUTATIONS = set(OP_FIELDS) - {'hook_event','discover', 'status', 'operation_status', 'prepare_context', 'expand_records', 'memory_changes', 'resume_task', 'jobs_status'}
DISCOVERY_OPS = {'discover', 'status', 'migrate_project'}
ADMIN_OPS = {'register_worktree', 'jobs_run', 'jobs_status', 'jobs_retry', 'request_backfill', 'maintenance', 'restore_project', 'import_ferry'}
KINDS = {'decision', 'constraint', 'task', 'step', 'artifact', 'implementation', 'verification', 'wording'}
LEGACY = {'step': ('steps', 'step_id'), 'task': ('tasks', 'task_id'),
          'decision': ('decisions', 'decision_id'), 'artifact': ('artifacts', 'artifact_id')}
STATUS = {'decision': {'proposed','accepted','rejected','superseded','deleted'},
          'constraint': {'proposed','accepted','rejected','superseded','deleted'},
          'wording': {'draft','approved','retired','superseded','deleted'},
          'implementation': {'claimed','observed','withdrawn','superseded','deleted'},
          'verification': {'passed','failed','inconclusive','superseded','deleted'},
          'step': {'recorded','superseded','deleted'}, 'artifact': {'registered','stale','superseded','deleted'}}
CONTENT_FIELDS = {
    'decision': {'summary','body','rationale','tags'}, 'constraint': {'summary','body','rationale','tags'},
    'task': {'summary','status','next_action','tags'},
    'step': {'summary','details','type','session_id','files_changed','related_refs','tags'},
    'artifact': {'path','description','content_hash','media_type','tags'},
    'implementation': {'summary','claim','worktree_id','branch_ref','commit_id','changed_paths'},
    'verification': {'summary','subject_refs','method','result','environment','evidence_uri','evidence_sha256','observed_at'},
    'wording': {'title','body','locale','intended_use','valid_until','tags'},
}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256((value if isinstance(value, bytes) else canonical(value).encode('utf-8'))).hexdigest()


def finite_f32(value):
    # Check bounds before conversion: arbitrarily large JSON integers can overflow float().
    return type(value) in (int, float) and -3.4028234663852886e38 <= value <= 3.4028234663852886e38


def strict_loads(text):
    if isinstance(text, bytes):
        text = text.decode('utf-8', errors='strict')
    if len(text.encode('utf-8')) > MAX_REQUEST:
        raise PMError('VALIDATION_ERROR', 'Request exceeds 1 MiB.')
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise PMError('VALIDATION_ERROR', 'Duplicate JSON key: ' + key[:64])
            result[key] = value
        return result
    def bad(value):
        raise PMError('VALIDATION_ERROR', 'Non-finite JSON number.')
    try:
        result = json.loads(text, object_pairs_hook=pairs, parse_constant=bad)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise PMError('VALIDATION_ERROR', 'Invalid UTF-8 JSON object.') from error
    if not isinstance(result, dict):
        raise PMError('VALIDATION_ERROR', 'Request must be an object.')
    return result


class PMError(Exception):
    def __init__(self, code, message, details=None, commit_state='not_committed', plane='durable'):
        super().__init__(message)
        self.code, self.details, self.commit_state, self.plane = code, details or {}, commit_state, plane


def expect(condition, code='VALIDATION_ERROR', message='Invalid request.', details=None):
    if not condition:
        raise PMError(code, message, details)


# 7.6.0: each of these names its field in details.field, the step a refusal names to fix it.
def identifier(value, name='id', optional=False):
    if value is None and optional: return
    expect(value is not None, message='Missing ' + name + '; this operation requires it.', details={'field': name})
    expect(isinstance(value, str) and 0 < len(value) <= 128 and not any(ord(c)<32 for c in value),
           message='Invalid ' + name + ': a text of 1 to 128 characters.', details={'field': name})


def uuid_field(value, name):
    if value is None: raise PMError('VALIDATION_ERROR', 'Missing ' + name + '; this operation requires it.', {'field': name})
    try: uuid.UUID(value)
    except (TypeError, ValueError, AttributeError): raise PMError('VALIDATION_ERROR', name + ' must be a UUID.', {'field': name})


def integer(value, low, high, name):
    expect(value is not None, message='Missing ' + name + '; this operation requires it.', details={'field': name})
    expect(type(value) is int and low <= value <= high, message=f'Invalid {name}: a whole number from {low} to {high}.',
           details={'field': name, 'minimum': low, 'maximum': high})


# 8.0.0: the engine's modules are compiled once, not in every process. load_module reads each module's source afresh
# and compiled it every time: in a hook, which is a new process for every message and tool call, that was about two
# thirds of the hook's life (about half on Windows). The compiled code is now kept in the private cache the hook
# dispatcher already names for Python's own compiled files (sys.pycache_prefix, in Setup's data folder, never in a
# project), under a name made from the exact source bytes and the module's path, so code is only ever reused for
# the very bytes it was compiled from: a changed helper gets a new name and is compiled again. The source is still
# read afresh every time, exactly as before. Without that private cache (a caller that names none) nothing is kept.
# A cache file that is cut short, altered by accident or made for another Python is ignored and replaced.
_CODE_CACHE_FOLDER = 'pm-engine-code'
_CODE_CACHE_MAGIC = b'PMC1'


def _code_cache_folder():
    """The private folder for compiled engine modules, or None when this process has none it can trust."""
    prefix = sys.pycache_prefix
    if not prefix or not os.path.isabs(prefix):
        return None
    tag = '%s-%s' % (sys.implementation.cache_tag or 'python', importlib.util.MAGIC_NUMBER.hex())
    folder = os.path.join(prefix, _CODE_CACHE_FOLDER, tag)
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        info = os.lstat(folder)
        import stat as _stat
        if not _stat.S_ISDIR(info.st_mode):
            return None                     # a link or a file where the folder should be: never followed
        if os.name != 'nt' and (info.st_uid != os.getuid() or info.st_mode & 0o022):
            return None                     # another account's folder, or one others can write to
    except OSError:
        return None
    return folder


def _code_cache_path(folder, path, source):
    return os.path.join(folder, hashlib.sha256(os.fsencode(path) + b'\0' + source).hexdigest() + '.bin')


def _cached_code(path, source):
    folder = _code_cache_folder()
    if folder is None:
        return None
    try:
        with open(_code_cache_path(folder, path, source), 'rb') as stream:
            raw = stream.read(64 * 1024 * 1024 + 1)
    except OSError:
        return None
    # magic, then the SHA-256 of the body, then the body (the marshalled code)
    if len(raw) < 36 or raw[:4] != _CODE_CACHE_MAGIC or hashlib.sha256(raw[36:]).digest() != raw[4:36]:
        return None
    try:
        import marshal
        code = marshal.loads(raw[36:])
    except Exception:  # noqa: BLE001 - an unreadable entry is compiled again
        return None
    return code if isinstance(code, type(_cached_code.__code__)) and code.co_filename == path else None


def _store_code(path, source, code):
    folder = _code_cache_folder()
    if folder is None:
        return
    try:
        import marshal
        body = marshal.dumps(code)
        target = _code_cache_path(folder, path, source)
        staged = target + '.' + secrets.token_hex(8) + '.tmp'
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(_CODE_CACHE_MAGIC + hashlib.sha256(body).digest() + body)
            os.replace(staged, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(staged)
            raise
    except Exception:  # noqa: BLE001 - the cache is an optimisation: a failure to keep code changes nothing
        pass


@functools.lru_cache(maxsize=64)
def _compile_module_source(path, source):
    # Cache compilation only. Exact freshly read bytes are part of the key;
    # permissions, capability resolution and module globals are never cached.
    code = _cached_code(path, source)
    if code is None:
        code = compile(source, path, 'exec', dont_inherit=True)
        _store_code(path, source, code)
    return code


_module_inputs = contextvars.ContextVar('pm_module_inputs', default=None)
# 6.7.5: this computer's hashed ID, read once per process by memory_v67_location.
_LOCATION_CACHE = {}
_read_segments = contextvars.ContextVar('pm_read_segments', default=())


def phase_inputs(conn):
    """Find only the existing owner of this exact connection, never a grant."""
    inputs = getattr(conn, 'read_inputs', None)
    if inputs is not None:
        inputs.check()
        return inputs
    for inputs in reversed(_read_segments.get()):
        if inputs.raw is conn:
            inputs.check()
            return inputs
    return None


@contextlib.contextmanager
def module_bundle():
    # Dependency construction only, lexical to one operation/transaction phase.
    token = _module_inputs.set({})
    try: yield
    finally: _module_inputs.reset(token)


@contextlib.contextmanager
def read_phase(core, conn):
    # A nested pure consumer shares the current owning segment explicitly.
    if getattr(conn, 'read_inputs', None) is not None:
        conn.read_inputs.check(); yield conn; return
    if getattr(core, '_writer_protocol', 1) != 2:
        yield conn; return
    if any(inputs.raw is conn for inputs in _read_segments.get()):
        # An inner raw entry must not replace then clear the outer authorizer.
        # Internal consumers explicitly borrow the existing view instead.
        raise RuntimeError('Raw connection already has an owning read phase')
    # The owning connection already has its fresh dependency scope. Do not
    # create another cold controller graph inside that same uninterrupted cut.
    module = getattr(conn, 'pm_read_phase_code', None)
    if module is None:
        raise RuntimeError('Current read phase has no connection-local code')
    inputs = module.Inputs(core, conn)
    view = module.ReadView(inputs)
    inputs.view = view
    token = _read_segments.set((*_read_segments.get(), inputs))
    conn.set_authorizer(inputs.authorize)
    try: yield view
    finally:
        inputs.expire()
        # Python before 3.11 treats None as a callback, so the next statement
        # fails with SQLITE_AUTH. Restore the pre-phase behavior only after all
        # borrowed views have expired; the core's write guards are unchanged.
        conn.set_authorizer(None if sys.version_info >= (3, 11)
                            else _after_read_phase_authorizer)
        _read_segments.reset(token)


def _after_read_phase_authorizer(*_arguments):
    return sqlite3.SQLITE_OK


def load_module(name, filename):
    path = str(Path(__file__).with_name(filename))
    source = Path(path).read_bytes()
    bundle = _module_inputs.get()
    key = (path, source)
    if bundle is not None and key in bundle: return bundle[key]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    exec(_compile_module_source(path, source), module.__dict__)
    if bundle is not None: bundle[key] = module
    return module


@functools.lru_cache(maxsize=64)
def _decode_version_source(raw):
    # Pure interpretation only, keyed by exact freshly queried SQL bytes.
    # Callers never receive this dictionary; stored/head authority stays fresh.
    payload = json.loads(raw)
    return payload, digest(payload), digest(payload['scope']) if 'scope' in payload else None


def table_exists(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def metadata(conn, plane='durable'):
    inputs = phase_inputs(conn)
    if inputs is not None:
        return inputs.metadata(plane)
    table = 'meta' if plane == 'durable' else 'continuity_meta'
    cache = getattr(conn, 'pm_snapshot_metadata', None)
    key = None
    if cache is not None and conn.in_transaction:
        # Only a physically read-only Core snapshot uses this map. Write
        # transactions cannot use total_changes as an invalidation generation:
        # SAVEPOINT rollback restores values without decreasing that counter.
        # Callers get a copy, never the shared snapshot map.
        key = (conn.total_changes, conn.execute('PRAGMA schema_version').fetchone()[0])
        previous = cache.get(plane)
        if previous is not None and previous[0] == key:
            return dict(previous[1])
    result = dict(conn.execute('SELECT key,value FROM ' + table)) if table_exists(conn, table) else {}
    if key is not None: cache[plane] = (key, result)
    return dict(result)


def set_meta(conn, key, value, plane='durable'):
    table = 'meta' if plane == 'durable' else 'continuity_meta'
    conn.execute('INSERT INTO '+table+'(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, str(value)))


def read_interface(path):
    """Read the versioned mapping without rewriting unrelated YAML/comments.

    The interface accepts mappings and JSON/YAML scalars, not YAML object tags,
    aliases or executable constructors. Existing unrelated blocks remain opaque.
    """
    if not Path(path).exists(): return {}
    lines=Path(path).read_text(encoding='utf-8').splitlines();active=False;root={};stack=[(-1,root)]
    for raw in lines:
        if not active:
            if re.match(r'^memory_interface:\s*(?:#.*)?$',raw):active=True
            continue
        if raw.strip() and not raw.startswith((' ','\t')):break
        if not raw.strip() or raw.lstrip().startswith('#'):continue
        expect('\t' not in raw[:len(raw)-len(raw.lstrip())],message='Tabs are unsupported in memory_interface indentation.')
        indent=len(raw)-len(raw.lstrip());item=raw.strip()
        expect(':' in item,message='Invalid memory_interface mapping.')
        key,value=item.split(':',1);value=value.strip()
        expect(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*',key) is not None,message='Invalid interface configuration key.')
        while stack[-1][0]>=indent:stack.pop()
        target=stack[-1][1]
        expect(key not in target,message='Duplicate interface configuration key.')
        if not value or value.startswith('#'):
            target[key]={};stack.append((indent,target[key]));continue
        if value.startswith('"'):
            try:parsed=json.loads(value)
            except ValueError:raise PMError('VALIDATION_ERROR','Invalid quoted configuration value.')
        elif value.startswith("'") and value.endswith("'"):parsed=value[1:-1].replace("''","'")
        else:
            value=value.split(' #',1)[0].strip()
            if value.lower() in {'true','false'}:parsed=value.lower()=='true'
            elif value.lower() in {'null','~'}:parsed=None
            elif re.fullmatch(r'-?\d+',value):parsed=int(value)
            else:parsed=value
        target[key]=parsed
    return root


class _DirectReaderCache(dict):
    """Idle handles are closed only by their creating thread."""
    def close(self):
        for path in list(self):
            self[path][0].close()
            del self[path]


class _DirectReaderOwners(dict):
    """Owner-thread leases survive destruction of a Core on another thread."""
    def reap(self):
        for key, (owner, readers) in list(self.items()):
            if owner() is None:
                readers.close()
                del self[key]

    def __del__(self):
        # The process-anchored thread-local drops this dictionary on its owner
        # thread's exit, rather than when a foreign thread destroys a Core.
        for _, readers in self.values():
            readers.close()


# Helpers may be freshly loaded without a sys.modules entry. Anchor resource
# ownership outside those ephemeral module/Core lifetimes. This holds only
# idle handles and weak Core references, never transactions or caller authority.
_direct_reader_owner_state = vars(threading).setdefault(
    '_project_memory_direct_reader_owner_state_v1', threading.local())


def _direct_reader_owners():
    owners = getattr(_direct_reader_owner_state, 'owners', None)
    if owners is None:
        owners = _direct_reader_owner_state.owners = _DirectReaderOwners()
    owners.reap()
    return owners


MODEL_ABSENT = 'The search model is not on this computer. The save is found by its words.'


def waits_for_the_model(error):
    """8.1.0: True for the error a vector job keeps when this computer has no search model."""
    return isinstance(error, dict) and error.get('code') == 'PROVIDER_UNAVAILABLE' and error.get('message') == MODEL_ABSENT


def vector_owed(job, provider, mode):
    """8.1.0: True when a save's vector is missing only because this computer has no search model: its job was tried and
    says so. The save is whole and found by its words; the job stays and makes the vector once the model is there. A
    project whose search by meaning is "required" still waits for it."""
    if job['kind'] != 'embedding' or job['state'] not in ('retry_wait', 'queued') or provider.get('embeddings_enabled') is not True or mode == 'required':
        return False
    try:
        return waits_for_the_model(json.loads(job['last_error_json'] or 'null'))
    except ValueError:
        return False


class Core:
    def __init__(self, legacy, db_path, direct_io=None, *, fault_hook=None, clock=None,
                 approval_attestor=None, allowed_roots=None, provider=None):
        self.L = legacy
        if os.name == 'nt':
            self.L._windows_fs().validate_prefix(os.path.abspath(db_path))
        self.db = str(Path(db_path).resolve())
        self.directory = Path(self.db).parent
        self.project_root = self.directory.parent
        self.cdb = str(self.directory/'runtime/continuity.sqlite')
        self.explicit_direct = direct_io
        self.pid = os.getpid()
        self.fault_hook = fault_hook
        self.clock = clock or (lambda: int(time.time()*1000))
        self.approval_attestor = approval_attestor
        self.allowed_roots = [Path(p).resolve() for p in (allowed_roots or [self.project_root])]
        self.provider = provider
        self.request = {}
        self.deadline = float('inf')
        self.metrics = {}
        self.known_result = None
        self._turn = None                  # 8.3.0: this call's turn to save, made to last again when the call writes (_lease_check)
        self.committed_planes = {'durable': 0, 'continuity': 0}
        self.worker_progress = None
        self.worker_cleanup_deadline = None
        self.worker_storage_cost = 0.0
        self.last_worker_trace = []
        # Idle read-only handles retain SQLite's coherent statement/page cache,
        # never a transaction, permission or observation from an earlier call.
        self._direct_reader_key = object()
        self.interface = read_interface(self.directory/'config.yaml')
        expect(isinstance(self.interface, dict), message='memory_interface must be an object.')
        self.embedding_config = self.L.embed_config(str(self.directory))
        self.policy_hash = digest({k:v for k,v in self.interface.items() if k not in {'logging','context','jobs','runtime_attestation'}})

    def fault(self, name, **details):
        if self.fault_hook:
            for inputs in _read_segments.get(): inputs.expire()
            bundle = _module_inputs.get()
            if bundle is not None: bundle.clear()
            self.fault_hook(name, self, details)

    def now(self): return int(self.clock())

    def remaining(self):
        value = self.deadline-time.monotonic()
        expect(value > 0, 'STORAGE_BUSY', 'Request deadline exhausted.')
        return max(0.001, min(value, 30.0))

    def profile(self):
        try:
            self.L._assert_local_storage_paths(self.db, self.cdb)
        except self.L.StorageModeError as error:
            raise PMError(getattr(error, 'code', 'STORAGE_LOCATION_UNVERIFIED'), str(error)) from error
        selected = self.interface.get('storage_profile', 'local-direct')
        if self.explicit_direct is not None:
            selected = 'local-direct' if self.explicit_direct else 'offline-copy'
        elif 'MEMORY_DIRECT_IO' in os.environ:
            selected = 'local-direct' if self.L.direct_io_enabled() else 'offline-copy'
        expect(selected in {'local-direct','offline-copy'}, 'UNSUPPORTED_STORAGE_LOCATION', 'Live remote/shared-filesystem stores are unsupported.')
        return selected

    def _guard(self, path, *, shared=False):
        expect(self.pid == os.getpid(), 'RECOVERY_REQUIRED', 'Inherited core/connection after fork; use spawn/exec.')
        begin = time.monotonic()
        try:
            # Direct transactions are often shorter than the legacy 20 ms
            # polling quantum. Keep the same exclusive OS lock and deadline;
            # only bound the wake-up interval for this local-direct caller.
            poll_interval = 0.001 if self.profile() == 'local-direct' else 0.02
            state = self.L._acquire_io_guard(path, timeout=self.remaining(), poll_interval=poll_interval, shared=shared)
        except TypeError:
            state = self.L._acquire_io_guard(path)
        except sqlite3.OperationalError as error:
            if any(word in str(error).lower() for word in ('busy', 'locked', 'timed out')):
                raise PMError('STORAGE_BUSY', 'Coordination is busy; retain the operation ID.') from error
            raise
        self.metrics['guard_wait_ms'] = self.metrics.get('guard_wait_ms',0)+(time.monotonic()-begin)*1000
        return state

    @contextlib.contextmanager
    def _coordinate(self, *, task_id=None, worktree_id=None):
        """Short OS coordination, never a cross-database transaction.

        Order is worktree, logical task, individual database. Callers do not
        retain database handles while waiting. File contents and providers are
        prepared before entering; unrelated task IDs use independent guards.
        """
        guards=[];owner=object()
        try:
            for kind, identifier_value in (('worktree',worktree_id),('task',task_id)):
                if identifier_value is None:continue
                identifier(identifier_value,kind+'_id')
                path=self.directory/'runtime/coordination'/(kind+'-'+digest(identifier_value))
                guard=self._guard(str(path))
                if guard.get('pm_coordination_owner') is not None:
                    self.L._release_io_guard(guard)
                    raise PMError('STORAGE_BUSY','Another operation owns this task coordination boundary.')
                guard['pm_coordination_owner']=owner
                guards.append(guard)
            yield
        finally:
            for guard in reversed(guards):
                if guard.get('pm_coordination_owner') is owner:guard.pop('pm_coordination_owner')
                self.L._release_io_guard(guard)

    def _coordination_task(self, run_id=None):
        # Only stable identity is inspected here. Receipt replay must not depend
        # on a later branch, file path, task status, generation or lease.
        with self.connection() as conn:
            self._assert_store(conn,self.envelope(self.request),task=False)
            row=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',
                             (run_id or self.request.get('task_run_id'),)).fetchone()
            expect(row is not None,'IDENTITY_REQUIRED','Unknown task run.')
            return dict(row)

    @property
    def _direct_readers(self):
        # sqlite3 connections belong to their creating thread. A Core can move
        # sequentially between threads, but its idle handles cannot follow it.
        # Reap orphaned leases at the next owner-thread cache boundary. Explicit
        # owner drainage or thread exit also closes them without cyclic GC.
        owners = _direct_reader_owners()
        entry = owners.get(self._direct_reader_key)
        if entry is None:
            entry = owners[self._direct_reader_key] = (weakref.ref(self), _DirectReaderCache())
        return entry[1]

    @_direct_readers.setter
    def _direct_readers(self, readers):
        _direct_reader_owners()[self._direct_reader_key] = (weakref.ref(self), _DirectReaderCache(readers))

    @staticmethod
    def _drain_orphaned_direct_readers():
        """Owner-thread cleanup boundary after a sequential Core transfer."""
        owners = getattr(_direct_reader_owner_state, 'owners', None)
        if owners is not None:
            owners.reap()

    def _close_direct_readers(self):
        readers, self._direct_readers = self._direct_readers, {}
        for conn, _ in readers.values():
            conn.close()

    def __del__(self):
        if getattr(self, 'pid', None) != os.getpid(): return
        owners = getattr(_direct_reader_owner_state, 'owners', None)
        if owners is not None:
            entry = owners.pop(getattr(self, '_direct_reader_key', None), None)
            if entry is not None:
                entry[1].close()

    def _read_file_identity(self, path):
        stat = os.stat(path)
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    # 8.0.0: the rolling backup of a store file. Before 8.0.0 almost every change first copied the whole store to
    # <store>.bak and checked the copy: six copies in one ordinary save, each as long as the store is large (past
    # the time a call is allowed at about 0.9 GB, so saving stopped). Nothing reads that copy by itself: a crash
    # or a power cut is covered by SQLite's own journal (WAL with synchronous FULL), exactly as before, and the
    # copy is what a person restores from by hand when a store file is damaged. It is now renewed before the first
    # change after store_backup_interval_hours (24), and whenever there is none. A copy that fails its check still
    # refuses the change, as before. A copy that runs out of time does not: the change goes on, the backup that
    # was there stays, and the background chores make it with more time (memory_v65_background).
    BACKUP_LATE_SUFFIX = '.bak.late'
    BACKUP_RETRY_SECONDS = 3600

    def _backup_interval_seconds(self):
        try:
            from memory_v65_config import parse
            values, _ = parse(self.L.read_config_block(str(self.directory), 'continuity'),
                              keys=('store_backup_interval_hours',))
            return values['store_backup_interval_hours'] * 3600
        except Exception:  # noqa: BLE001 - an unreadable setting means the default
            return 86400

    @staticmethod
    def _age(path, now):
        """Seconds since the file was written, or None when it is missing or dated in the future (a clock that
        jumped back): both mean "not known to be recent"."""
        try:
            age = now - os.stat(path).st_mtime
        except OSError:
            return None
        return age if age >= 0 else None

    def backup_due(self, path, *, now=None):
        """True when <path>.bak is missing or older than the interval."""
        interval = self._backup_interval_seconds()
        age = self._age(path + '.bak', time.time() if now is None else now)
        return not interval or age is None or age >= interval

    def _rolling_backup(self, path, *, seconds=None, background=False):
        """Called with the store's guard held, before a change. Returns 'fresh', 'made', 'late' or 'waiting'."""
        interval = self._backup_interval_seconds()
        if not interval:                      # the pre-8.0.0 behaviour: before every change, its time-out a refusal
            self.L._sqlite_snapshot_locked(path, path + '.bak')
            return 'made'
        now = time.time()
        if not self.backup_due(path, now=now):
            return 'fresh'
        late = path + self.BACKUP_LATE_SUFFIX
        if not background:
            waited = self._age(late, now)
            if waited is not None and waited < self.BACKUP_RETRY_SECONDS:
                return 'waiting'              # it ran out of time within the last hour: not again in a chat's call
            # Leave the change itself a second of the call's time.
            seconds = min(10.0, self.deadline - time.monotonic() - 1.0)
            if seconds < 0.5:
                return 'waiting'
        try:
            with self.L.snapshot_within(seconds or 10.0):
                self.L._sqlite_snapshot_locked(path, path + '.bak')
        except self.L.BackupDeadline:
            try:
                with open(late, 'w', encoding='utf-8') as handle:
                    handle.write('The backup of this store ran out of time; the background chores make it.\n')
                os.utime(late, (now, now))
            except OSError:
                pass
            return 'late'
        with contextlib.suppress(OSError):
            os.remove(late)
        return 'made'

    def backup_now(self, plane='durable', *, seconds=120.0):
        """The background chores' call: renew this store file's backup when it is due, with more time than a
        chat's call has. It waits for the same guards a change takes, so it never copies a store mid-change.
        Returns 'fresh', 'made' or 'late'; a copy that fails its check raises, as in a change."""
        path = self.db if plane == 'durable' else self.cdb
        if self.profile() != 'local-direct' or not Path(path).is_file() or not Path(path).stat().st_size:
            return 'fresh'
        if not self.backup_due(path):
            return 'fresh'
        admission = guard = None
        try:
            if os.name != 'nt' and getattr(self, '_writer_protocol', 1) == 2:
                admission = self._guard(path + '.admission')
            guard = self._guard(path)
            return self._rolling_backup(path, seconds=seconds, background=True)
        finally:
            for held in (guard, admission):
                if held is not None:
                    self.L._release_io_guard(held)

    @contextlib.contextmanager
    def connection(self, *, write=False, semantic=False, plane='durable', maintenance=False,
                   create=False, publish_unchanged=True, durability_floor=None,
                   checkpoint_barrier=False):
        if write:self._check_v8_boundary()
        known_at_entry=copy.deepcopy(self.known_result)
        path = self.db if plane == 'durable' else self.cdb
        expect(create or Path(path).is_file(), 'NOT_INITIALIZED', 'Existing memory store not found.')
        direct = self.profile() == 'local-direct'
        expect(durability_floor is None or
               (durability_floor == 'FULL' and write and maintenance and plane == 'durable'),
               message='The internal durability floor is restricted to durable maintenance.')
        expect(not checkpoint_barrier or
               (direct and write and maintenance and not semantic and not create),
               message='A checkpoint barrier requires existing direct maintenance access.')
        reusable = direct and not write and not create and getattr(self, '_writer_protocol', 1) == 2
        ordered_direct = direct and os.name != 'nt' and getattr(self, '_writer_protocol', 1) == 2
        shared_read = ordered_direct and not write and not create
        if not direct:
            self._close_direct_readers()
        # Load fresh helper source before any database guard is acquired.
        stage_module = load_module('pm62_offline_stage', 'memory_v62_offline_stage.py') if write and not direct else None
        phase_code = (load_module('pm62_phase', 'memory_v62_phase.py')
                      if getattr(self, '_writer_protocol', 1) == 2 else None)
        token = None; conn = None; temp = None; guard = None; offline_stage = None; admission = None
        conn_closed = False; read_identity = None; read_completed = False
        held = None; committed = False; publishing = False; preflight_complete = False
        primary = None; teardown_error = None
        storage_started = time.monotonic()
        try:
            if ordered_direct:
                admission = self._guard(path + '.admission')
            guard = self._guard(path, shared=shared_read); held = time.monotonic()
            if shared_read:
                self.L._release_io_guard(admission); admission = None
            if reusable:
                read_identity = self._read_file_identity(path)
                idle = self._direct_readers.pop(path, None)
                if idle is not None:
                    cached, identity = idle
                    if identity == read_identity and not cached.in_transaction:
                        conn = cached
                    else:
                        cached.close()
            if write:self._check_v8_boundary()
            if write:
                token=self._owned_nonce(path)
            if not direct:
                self.L._check_offline_copy(path)
                if write:
                    offline_stage = stage_module.OfflineStage(self, path)
                    temp = offline_stage.prepare()
            # Read the verified rollback-journal store through a read-only URI
            # under the SAME exclusive OS guard and SQLite read transaction.
            # The backup API already needed this read capability. Avoid making
            # and validating a whole temporary database merely to observe jobs.
            # Offline writes still copy/publish; this is not WAL/direct fallback
            # or a parallel-reader mode and changes no storage/durability policy.
            selected = temp if temp is not None else path
            if create and not Path(selected).exists():
                Path(selected).parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(selected, timeout=self.remaining(), factory=self.L.MemoryConnection)
            elif conn is None:
                from urllib.parse import quote
                mode = 'rw' if write else 'ro'
                conn = sqlite3.connect('file:'+quote(selected, safe='/')+'?mode='+mode, uri=True, timeout=self.remaining(), factory=self.L.MemoryConnection)
            conn.row_factory = sqlite3.Row
            conn.io_guard = guard; guard = None
            conn.direct_store = direct; conn.command_started = write
            conn.pm_authorized = False; conn.pm_maintenance = maintenance
            conn.pm_snapshot_metadata = None
            conn.pm_read_phase_code = phase_code
            owner = getattr(conn, 'pm_callback_owner', None)
            if owner is None or owner() is not self:
                conn_ref, core_ref = weakref.ref(conn), weakref.ref(self)
                # Register code once per connection, not its authorization. Each
                # SQL invocation reads the current flags/protocol; missing
                # owners deny. Weak callbacks retain no Core/handle cycle.
                conn.create_function('pm_write_authorized', 0, lambda: 1 if conn_ref() is not None and conn_ref().pm_authorized else 0)
                conn.create_function('pm_writer_api_version', 0, lambda: getattr(core_ref(), '_writer_protocol', 1) if core_ref() is not None else 0)
                conn.create_function('pm_maintenance_authorized', 0, lambda: 1 if conn_ref() is not None and conn_ref().pm_authorized and conn_ref().pm_maintenance else 0)
                conn.pm_callback_owner = core_ref
            self.L._conn_meta[id(conn)] = {'original':path,'tmp':temp,'direct':direct}
            if shared_read:
                # Concurrent readers establish their snapshot before any
                # schema, profile or caller-authority observation. Writers are
                # still excluded by the shared application guard throughout.
                # Re-setting this pragma expires prepared SQL even when ON.
                # Observe its current connection-local value every use instead.
                if conn.execute('PRAGMA foreign_keys').fetchone()[0] != 1:
                    conn.execute('PRAGMA foreign_keys=ON')
                conn.execute('PRAGMA busy_timeout='+str(max(1,int(self.remaining()*1000))))
                conn.execute('BEGIN')
                conn.pm_snapshot_metadata = {}
            meta = metadata(conn, plane)
            schema = int(meta.get('schema_version', '0') or 0)
            supported = getattr(self, '_supported_durable_schema', DURABLE_VERSION) if plane == 'durable' else getattr(self, '_supported_continuity_schema', CONTINUITY_VERSION)
            expect(schema <= supported, 'UNSUPPORTED_VERSION', 'Newer database schema; observer remains read-only.')
            if not maintenance and write:
                m2_ready = (getattr(self, '_writer_protocol', 1) == 2 and getattr(self, '_m2_foundation', None) is not None and meta.get('pm_migration_state') == 'foundation_only')
                expect(schema == supported and (meta.get('pm_migration_state') == 'ready' or m2_ready), 'RECOVERY_REQUIRED', 'Migration must finish before normal writes.')
            if meta.get('pm_storage_profile'):
                expect(meta['pm_storage_profile']==self.profile(), 'STORAGE_PROFILE_MISMATCH', 'Explicit/profile selection conflicts with the stored profile.')
            if write:
                # Inspect metadata BEFORE any journal-mode or schema mutation.
                if direct:
                    expect(conn.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower()=='wal','STORAGE_PROFILE_MISMATCH','WAL could not be selected.')
                durability = meta.get('pm_durability', self.interface.get('durability', 'FULL'))
                expect(durability in {'FULL','NORMAL'}, message='Unknown durability policy.')
                effective_durability = 'FULL' if durability_floor == 'FULL' else durability
                conn.execute('PRAGMA main.synchronous='+effective_durability)
                if durability_floor == 'FULL':
                    expect(conn.execute('PRAGMA main.synchronous').fetchone()[0] == 2,
                           'PLATFORM_DURABILITY_UNAVAILABLE',
                           'The notice import synchronization floor was not established.')
            if not shared_read:
                conn.execute('PRAGMA foreign_keys=ON')
                conn.execute('PRAGMA busy_timeout='+str(max(1,int(self.remaining()*1000))))
            # 8.0.0: for a store used directly the once-a-day rule decides here (_rolling_backup); the copy below
            # is then only made for a store used through a working copy, before every change as before.
            if semantic and temp is None and Path(path).exists() and Path(path).stat().st_size:
                self._rolling_backup(path)
                semantic = False
            if semantic and Path(path).exists() and Path(path).stat().st_size:
                if temp is not None and os.name != 'nt':
                    # The offline write preimage was already coherently copied
                    # and quick-checked under this same exclusive guard. No
                    # transaction or mutation has started: preserve those exact
                    # validated bytes without a second SQLite backup/check.
                    with offline_stage.span('semantic_backup'):
                        self.L._streamed_atomic_copy(temp, path+'.bak', owner_db_path=path, mode=0o600)
                else:
                    # Windows's immutable file copy denies write sharing, so
                    # it cannot read the owned working image while SQLite has
                    # that image open for writing. Snapshot the authoritative
                    # original instead, under this same exclusive application
                    # guard, before the new transaction starts. This preserves
                    # a coherent, validated semantic preimage and every flush.
                    self.L._sqlite_snapshot_locked(path, path+'.bak')
            if not shared_read:
                if not checkpoint_barrier:
                    conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                if not write and not create and direct and getattr(self, '_writer_protocol', 1) == 2:
                    conn.pm_snapshot_metadata = {}
            if write and not create:
                # 6.7.5: a moved-out memory, or one from another computer, never saves.
                # Asked inside the write transaction, so a Move out committed before it is seen.
                refusal = load_module('pm67_location', 'memory_v67_location.py').write_refusal(conn, plane, _LOCATION_CACHE)
                if refusal is not None:
                    raise PMError(*refusal)
            preflight_complete = True
            conn.pm_storage_started = storage_started
            # 8.0.0: while this connection is open, the storage profile observed when it was opened (at the top, before
            # its guard was taken) stands for every record read through it (_evaluate_head). Before, each record
            # read observed the store's disk again, a system call per note: a third of prepare_context's time.
            # The files are open and guarded for as long as this holds, so the repeat could not change what is read.
            opened = self.__dict__.setdefault('_open_profiles', [])
            opened.append('local-direct' if direct else 'offline-copy')
            try:
                with module_bundle():
                    yield conn
            finally:
                opened.pop()
            if write:
                if plane == 'durable' and conn.pm_authorized and self._turn:
                    # 8.3.0: the call named its turn and writes, so the turn lasts again (_lease_check): saved with the
                    # call, or not at all when the call fails. A turn that changed hands in this very call stays as it is.
                    conn.execute('UPDATE pm_leases SET expires_at_ms=?,updated_at_ms=? WHERE task_id=? AND fence=? AND owner_task_run_id=?',
                                 self._turn)
                    self._turn = None
                self.fault('before_commit', plane=plane)
                if getattr(self,'_writer_protocol',1)==2:self.remaining()
                conn.commit()
                changes = conn.total_changes
                if not direct:
                    self.fault('offline_before_close', plane=plane, original_path=path,
                               stage_path=temp, native_clone=offline_stage.native_clone)
                    # SQLite must close BEFORE its file is renamed. Detach its
                    # app guard to the outer owner so close cannot unlock storage.
                    guard, conn.io_guard = conn.io_guard, None
                    self.L._conn_meta.pop(id(conn),None)
                    with offline_stage.span('sqlite_close'):
                        conn.close(); conn_closed = True
                    self.fault('offline_after_close', plane=plane, original_path=path,
                               stage_path=temp, native_clone=offline_stage.native_clone)
                    if publish_unchanged or changes:
                        publishing = True
                        offline_stage.publish()
                        publishing = False
                committed = True
                if changes:
                    self.committed_planes[plane] += 1
                self.fault('after_commit', plane=plane)
            else:
                conn.rollback()
                read_completed = True
        except BaseException as error:
            primary = error
            self._close_direct_readers()
            # A deadline may expire after acquiring storage but before the
            # claiming body runs. Retain the phase diagnostic on this refusal;
            # do not extend the budget, swallow the error, or claim any work.
            if (held is not None and not preflight_complete and self.worker_progress is not None and
                isinstance(error,PMError) and error.code=='STORAGE_BUSY' and self.deadline<=time.monotonic()):
                self._trace_worker('admission_refused_after_acquisition',phase='connection_preflight',plane=plane,
                                   acquisition_ms=(time.monotonic()-storage_started)*1000)
            if isinstance(error, (KeyboardInterrupt, SystemExit)): raise
            if committed:
                raise PMError('FOLLOW_UP_FAILED', self.L.redact_text(str(error))[:300], commit_state='committed', plane=plane) from error
            if publishing or bool(getattr(conn,'commit_unknown',False)):
                self.known_result=known_at_entry
                raise PMError('COMMIT_UNKNOWN','Commit/publication outcome is uncertain; replay the same operation or inspect its receipt.',commit_state='unknown',plane=plane) from error
            self.known_result=known_at_entry
            if isinstance(error, self.L.StorageModeError):
                raise PMError('UNSAFE_COPY_MODE',str(error)) from error
            if isinstance(error, sqlite3.OperationalError) and any(s in str(error).lower() for s in ['locked','busy']):
                raise PMError('STORAGE_BUSY','Storage is busy; retain the operation ID.') from error
            raise
        finally:
          try:
            try:
                if conn is not None:
                    self.L._conn_meta.pop(id(conn),None)
                    conn.pm_snapshot_metadata = None
                    conn.pm_read_phase_code = None
                    clean = False
                    if not conn_closed:
                        try:
                            conn.rollback()
                            clean = not conn.in_transaction
                        except sqlite3.Error: pass
                    if token:
                        self.L.release_lock(path,token);token=None
                    if not conn_closed:
                        same_file = False
                        if reusable and read_completed and clean and self.pid == os.getpid():
                            try: same_file = read_identity == self._read_file_identity(path)
                            except OSError: pass
                        if same_file:
                            # Detach ownership only after rollback. An idle handle
                            # owns no lock and is revalidated on its next fresh use.
                            idle_guard, conn.io_guard = conn.io_guard, None
                            conn.pm_authorized = False
                            old = self._direct_readers.pop(path, None)
                            if old is not None: old[0].close()
                            self._direct_readers[path] = (conn, read_identity)
                            self.L._release_io_guard(idle_guard)
                        else:
                            conn.close()
                if token:
                    self.L.release_lock(path,token);token=None
                self.L._release_io_guard(guard)
                if offline_stage is not None:
                    offline_stage.cleanup()
                elif temp and Path(temp).exists(): Path(temp).unlink()
                if token: self.L.release_lock(path,token)
                if held is not None:self.metrics['guard_hold_ms']=self.metrics.get('guard_hold_ms',0)+(time.monotonic()-held)*1000
                if self.worker_progress is not None:
                    # Observe owned storage service, not a past competitor's wait.
                    # Repeating that wait as the cost of *every* future stage can
                    # starve all subsequent admissions. Current acquisition time is
                    # still checked separately before claiming. No real-time promise.
                    if held is not None:
                        self.worker_storage_cost=max(self.worker_storage_cost*.9,time.monotonic()-held)
            finally:
                self.L._release_io_guard(admission)
          except Exception as error:
            # 6.6.8 (F35): teardown after the outcome is decided (private stage removal, handle
            # checks that on Windows also observe the request deadline) never replaces it.
            teardown_error = error
          if teardown_error is not None:
            self.metrics['teardown_error'] = {'code': getattr(teardown_error, 'code', type(teardown_error).__name__),
                                              'plane': plane, 'after_commit': committed}
            if primary is None:
                if committed:
                    raise PMError('FOLLOW_UP_FAILED', 'Storage teardown failed after a known commit: ' +
                                  self.L.redact_text(str(teardown_error))[:200], commit_state='committed', plane=plane) from teardown_error
                raise teardown_error

    def _check_v8_boundary(self):
        """Candidate compatibility gate, not a retrofit of historical binaries.

        Read-only; apply before dispatch (including maintenance) and again at
        write acquisition. API 2 owns its explicit foundation-only paths.
        Quiescence is still required before creating the migration journal.
        """
        if getattr(self, '_writer_protocol', 1) == 2:
            return
        path = self.directory / 'runtime/migration-v8.json'
        expect(not path.is_symlink(), 'RECOVERY_REQUIRED', 'Unsafe v8 migration journal.')
        if not path.exists():
            return
        expect(path.is_file() and path.stat().st_size <= 4*1024*1024,
               'RECOVERY_REQUIRED', 'Invalid v8 migration journal.')
        journal = strict_loads(path.read_bytes())
        expected = journal.pop('integrity_sha256', None)
        expect(isinstance(expected, str) and digest(journal) == expected and
               journal.get('store_path') == self.db and type(journal.get('stage')) is int,
               'RECOVERY_REQUIRED', 'Invalid v8 migration journal identity/integrity.')
        expect(False, 'RECOVERY_REQUIRED' if journal['stage'] < 6 else 'UNSUPPORTED_VERSION',
               'API-1 writes are blocked by the v8 migration boundary; resume the exact API-2 migration or use supported foundation diagnostics.')

    def validate_request(self, operation, request):
        expect(operation in OP_FIELDS, 'UNSUPPORTED_VERSION', 'Unknown operation.')
        request = strict_loads(canonical(request))
        expect(not (set(request)-COMMON-OP_FIELDS[operation]), message='Unknown request fields.',details={'fields':sorted(set(request)-COMMON-OP_FIELDS[operation])})
        expect(type(request.get('api_version')) is int and request['api_version']==1, 'UNSUPPORTED_VERSION','Unsupported API version.')
        uuid_field(request.get('request_id'),'request_id')
        integer(request.get('deadline_ms',5000),1,30000,'deadline_ms')
        if 'extensions' in request:
            expect(isinstance(request['extensions'],dict) and len(canonical(request['extensions']).encode())<=1024,message='Invalid extensions.')
        for field in ('project_id','store_epoch','task_run_id','host_session_key','agent_id'):
            if field in request: identifier(request[field],field)
        if 'context_generation' in request:integer(request['context_generation'],0,2**53,'context_generation')
        if operation in MUTATIONS:uuid_field(request.get('operation_id'), 'operation_id') if operation!='jobs_run' else None
        if 'budget' in request:
            budget=request['budget'];expect(isinstance(budget,dict),message='budget must be an object.')
            expect(not(set(budget)-{'max_bytes','max_tokens','tokenizer_id','require_exact_tokens'}),message='Unknown budget field.')
            integer(budget.get('max_bytes',16000),512,262144,'max_bytes');integer(budget.get('max_tokens',3000),128,32768,'max_tokens')
            expect(type(budget.get('require_exact_tokens',False)) is bool,message='Invalid exact-token flag.')
        if 'max_records' in request:integer(request['max_records'],1,100,'max_records')
        return request

    def envelope(self, request):
        return {'api_version':1,'request_id':request.get('request_id'),'ok':True,'status':'ok',
                'project_id':request.get('project_id'),'store_epoch':request.get('store_epoch'),
                'data':{},'error':None,'warnings':[],'metrics':{'token_count_kind':'unavailable'}}

    def mutation_fields(self, response, *, state='committed', plane='durable', replayed=False):
        response.update(operation_id=self.request.get('operation_id'),commit_state=state,
                        durable_committed=(plane=='durable' if state=='committed' else None if state=='unknown' else False),
                        continuity_committed=(plane=='continuity' if state=='committed' else None if state=='unknown' and plane=='continuity' else False),
                        retry_safe=state=='not_committed',same_request_retry_safe=state in {'committed','unknown'},
                        receipt_id=None,replayed=replayed,follow_up={})
        return response

    def execute(self, operation, request):
        if os.name == 'nt':
            with self.L._windows_operation(self.directory, self.remaining, self.fault):
                return self._execute_operation(operation, request)
        return self._execute_operation(operation, request)

    def _execute_operation(self, operation, request):
        if isinstance(request, dict) and type(request.get('api_version')) is int and request['api_version'] == 2:
            foundation = load_module('pm62_foundation', 'memory_v62.py')
            return foundation.Foundation(self, globals()).execute(operation, request)
        self.metrics={};self.known_result=None;self.request={};self.workspace_root=self.project_root;self._redaction_counts={}
        self._turn=None
        self.committed_planes={'durable':0,'continuity':0}
        self.worker_progress=None;self.worker_cleanup_deadline=None
        self.last_worker_trace=[];self.worker_trace_started=time.monotonic()
        response=self.envelope(request if isinstance(request,dict) else {})
        started=time.monotonic()
        try:
            self.request=self.validate_request(operation,request)
            # Windows migration publishes multiple protected files and paired
            # database journals. Use the existing administrative maximum when
            # the caller omitted a budget; never extend an explicit deadline.
            # Ordinary calls and every non-Windows default remain unchanged.
            default_deadline = 30000 if os.name=='nt' and operation=='migrate_project' else 5000
            self.deadline=started+self.request.get('deadline_ms',default_deadline)/1000
            self.interface=read_interface(self.directory/'config.yaml')
            self.embedding_config=self.L.embed_config(str(self.directory))
            self.policy_hash=digest({k:v for k,v in self.interface.items() if k not in {'logging','context','jobs','runtime_attestation'}})
            response=self.envelope(self.request)
            if operation not in {'discover','status'}:self._check_v8_boundary()
            restore_journal=self.directory/'runtime/restore-v7.json'
            if operation not in DISCOVERY_OPS|{'restore_project'} and restore_journal.exists():
                expect(strict_loads(restore_journal.read_text(encoding='utf-8')).get('stage')==5,'RECOVERY_REQUIRED','Complete the paired restore before task operations.')
            if operation not in DISCOVERY_OPS|{'restore_project'}:
                journal=self.directory/'runtime/migration-v7.json'
                if journal.exists():
                    expect(strict_loads(journal.read_text(encoding='utf-8')).get('stage')==7,'RECOVERY_REQUIRED','Finish the paired migration before task operations.')
            if operation in {'prepare_context','expand_records','memory_changes','commit_memory','checkpoint_task','promote_task_checkpoint','task_claim','task_renew','task_close'} and self._pending_event_paths():
                self._reconcile_pending()
            method=getattr(self,'op_'+operation,None)
            expect(method is not None,'UNSUPPORTED_VERSION','Operation is unavailable in this build.')
            response=method(response)
            if response.get('ok') and operation in {'task_open','task_close','context_reset'}:
                run_id=response.get('data',{}).get('task_run_id') or self.request.get('task_run_id')
                if run_id:self._sync_hook_binding(run_id)
        except Exception as error:
            if not isinstance(error,PMError):error=PMError('RECOVERY_REQUIRED' if isinstance(error,(sqlite3.Error,OSError)) else 'VALIDATION_ERROR',self.L.redact_text(str(error))[:300])
            if operation=='jobs_run':
                response=self._worker_response(response,error)
            elif self.known_result is not None and self.known_result.get('commit_state')=='committed':
                response=copy.deepcopy(self.known_result)
                response['warnings'].append({'code':error.code,'message':str(error)[:150]})
                if operation=='restore_project' and 'restore_stage' in error.details:
                    response.update(ok=False,status='restore_incomplete',error={
                        'code':error.code,'message':str(error),'retry_action':'retry_identical_restore',
                        'details':error.details})
                    response['data']['paired_restore_complete']=False
                    response['data']['restore_stage']=error.details['restore_stage']
                    if error.details.get('outcome_uncertain'):
                        response['commit_state']='unknown'
            else:
                response.update(ok=False,status=error.code.lower(),data={},error={'code':error.code,'message':str(error)[:300],'retry_action':'inspect_receipt' if error.commit_state=='unknown' else 'correct_or_rebaseline','details':error.details})
                if operation in MUTATIONS:self.mutation_fields(response,state=error.commit_state,plane=error.plane)
        self.metrics['elapsed_ms']=(time.monotonic()-started)*1000
        response['metrics'].update(self.metrics)
        if 'budget' in self.request or operation in {'prepare_context','expand_records','memory_changes','resume_task'}:
            response=self.fit_response(response)
        return response

    def op_discover(self,response):
        if not Path(self.db).exists():
            response.update(status='not_initialized')
            response['data']={'software_version':VERSION,'durable_schema':None,'continuity_schema':None,'migration_required':True,'storage_profile':self.profile()}
            return response
        with self.connection(maintenance=True) as conn:
            meta=metadata(conn);runtime=self.runtime(conn)
            response.update(project_id=meta.get('pm_project_id'),store_epoch=meta.get('pm_store_epoch'))
            response['data']={'software_version':VERSION,'durable_schema':meta.get('schema_version'),'continuity_schema':None,
                'storage_profile':self.profile(),'migration_state':meta.get('pm_migration_state','legacy'),'migration_required':meta.get('schema_version')!='7',
                'runtime':runtime,'supported_operations':sorted(OP_FIELDS),'index_format':2,'reply_cache_enabled':False,'worker_state':'not_started'}
        if Path(self.cdb).exists():
            with self.connection(plane='continuity',maintenance=True) as conn:
                cm=metadata(conn,'continuity');response['data']['continuity_schema']=cm.get('schema_version')
                if cm.get('pm_migration_state') not in {None,'ready'}:response['data']['migration_state']='migration_in_progress'
        return response

    op_status=op_discover

    def runtime(self,conn):
        source=conn.execute('SELECT sqlite_source_id()').fetchone()[0]
        attestation=self.interface.get('runtime_attestation') or {}
        evidence=attestation.get('evidence') if isinstance(attestation,dict) else None
        attested=bool(isinstance(attestation,dict) and attestation.get('sqlite_source_id')==source and evidence and attestation.get('wal_reset_fix_confirmed') is True)
        return {'python_executable':sys.executable,'python_version':platform.python_version(),'python_build':platform.python_build(),
                'sqlite_version':sqlite3.sqlite_version,'sqlite_source_id':source,'compile_options':[r[0] for r in conn.execute('PRAGMA compile_options')],
                'backup_available':hasattr(conn,'backup'),'fts5_available':any('ENABLE_FTS5' in r[0] for r in conn.execute('PRAGMA compile_options')),
                'journal_mode':conn.execute('PRAGMA journal_mode').fetchone()[0],'synchronous':conn.execute('PRAGMA synchronous').fetchone()[0],
                'platform':platform.platform(),'runtime_attestation':'operator_attested' if attested else 'unverified',
                'attestation_evidence':evidence if attested else None,'certified':False}

    def fit_response(self,response):
        budget=self.request.get('budget') or {};limit=budget.get('max_bytes',16000)
        if budget.get('require_exact_tokens'):
            response.update(ok=False,status='tokenizer_unavailable',data={},error={'code':'TOKENIZER_UNAVAILABLE','message':'No supported exact tokenizer is installed.','retry_action':'use_byte_budget','details':{}})
        metrics=response.setdefault('metrics',{})
        metrics['token_count_kind']='estimate';metrics['tokenizer_id']=None
        while True:
            text=canonical(response);size=len(text.encode('utf-8'))
            metrics['response_bytes']=size;metrics['returned_tokens_estimate']=math.ceil(size/4)
            final=len(canonical(response).encode('utf-8'))
            if final<=limit and final==size:return response
            if final<=limit:continue
            data=response.get('data') or {}
            if data.get('relevant'):
                data['relevant'].pop();continue
            # Never clip operative required knowledge or issue a partial ticket.
            minimum=final
            response.update(ok=False,status='context_incomplete',data={'context_id':None,'required_complete':False,'mutation_ready':False,'minimum_required_bytes':minimum},
                error={'code':'CONTEXT_INCOMPLETE','message':'Raise the byte budget or rebaseline a narrower task scope.','retry_action':'rebaseline','details':{}},warnings=[])
            response['metrics']={'token_count_kind':'estimate'}
            if len(canonical(response).encode())>limit:
                response['error']['message']='Raise budget.';response['error']['details']={};response['data']={'context_id':None,'required_complete':False,'minimum_required_bytes':minimum}
            # This minimum complete envelope is smaller than the validated 512-byte floor.
            if len(canonical(response).encode())>limit:
                response['error']['message']='';response['error']['retry_action']='';response['metrics']={}
            if len(canonical(response).encode())>limit:raise PMError('VALIDATION_ERROR','Budget cannot fit response envelope.')
            return response

    def _sql_script(self,conn,script):
        statement=''
        for line in script.splitlines(True):
            statement+=line
            if sqlite3.complete_statement(statement):
                conn.execute(statement);statement=''
        expect(not statement.strip(),message='Incomplete internal migration SQL.')

    def _insert(self,conn,table,values):
        columns=','.join('"'+k+'"' for k in values)
        conn.execute('INSERT INTO '+table+' ('+columns+') VALUES ('+','.join('?' for _ in values)+')',tuple(values.values()))

    def _install_guards(self,conn,plane):
        tables=([v[0] for v in LEGACY.values()]+['sessions','files','meta','checkpoint_promotions','index_snapshot','index_item_policy','index_projection_state'] if plane=='durable'
                else ['continuity_meta','host_sessions','agent_state','checkpoints','emergency_snapshots','compaction_events'])
        tables += [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'pm_%'")]
        for table in sorted(set(tables)):
            if not table_exists(conn,table):continue
            for operation in ('INSERT','UPDATE','DELETE'):
                conn.execute(f'''CREATE TRIGGER IF NOT EXISTS pm_guard_{table}_{operation.lower()}
                    BEFORE {operation} ON {table} WHEN pm_write_authorized() != 1
                    BEGIN SELECT RAISE(ABORT,'PM_WRITE_AUTHORIZATION_REQUIRED'); END''')
        for operation in ('UPDATE','DELETE'):
            if table_exists(conn,'pm_versions'):
                conn.execute(f'''CREATE TRIGGER IF NOT EXISTS pm_history_{operation.lower()}
                    BEFORE {operation} ON pm_versions WHEN pm_maintenance_authorized() != 1
                    BEGIN SELECT RAISE(ABORT,'PM_HISTORY_IMMUTABLE'); END''')

    def _source_fingerprint(self,conn,plane):
        names=([v[0] for v in LEGACY.values()]+['sessions','files','embeddings','checkpoint_promotions','index_snapshot','index_item_policy'] if plane=='durable'
               else ['host_sessions','agent_state','checkpoints','emergency_snapshots','compaction_events'])
        result={}
        for name in names:
            if table_exists(conn,name):
                values=[[{'blob_hex':v.hex()} if isinstance(v,bytes) else v for v in row] for row in conn.execute('SELECT * FROM '+name)]
                result[name]={'rows':len(values),'sha256':digest(sorted(values,key=canonical))}
        return result

    def _actor(self,request=None):
        r=request or self.request
        for name in ('host_session_key','agent_id'):identifier(r.get(name),name)
        return {k:r.get(k) for k in ('host_session_key','agent_id','task_run_id')}

    def _owner_key(self,request=None):
        actor=self._actor(request)
        if getattr(self,'_writer_protocol',1)==2:
            actor={k:actor[k] for k in ('host_session_key','agent_id')}
        return digest(actor)

    def _request_hash(self,operation):
        excluded={'request_id','deadline_ms','budget','max_records','wait_for','extensions'}
        return digest({'operation':operation,'request':{k:v for k,v in self.request.items() if k not in excluded}})

    def _receipt(self,conn,operation,plane='durable'):
        table='pm_commits' if plane=='durable' else 'pm_continuity_receipts'
        if not table_exists(conn,table):return None
        meta=metadata(conn,plane)
        if operation!='migrate_project':
            expect(self.request.get('project_id')==meta.get('pm_project_id'),'SCOPE_MISMATCH','Receipt project mismatch.')
            expect(self.request.get('store_epoch')==meta.get('pm_store_epoch'),'EPOCH_CHANGED','Receipt domain changed after restore.')
            if plane=='durable' and meta.get('pm_store_path'):expect(meta['pm_store_path']==self.db,'SCOPE_MISMATCH','Copied store requires explicit attach/clone resolution before replay.')
        row=conn.execute('SELECT * FROM '+table+' WHERE owner_key=? AND operation_id=?',
                         (self._owner_key(),self.request['operation_id'])).fetchone()
        if row:
            expect(row['request_sha256']==self._request_hash(operation) and row['operation_type']==operation,'IDEMPOTENCY_KEY_REUSE','Operation ID already belongs to a different request.')
            result=json.loads(row['result_json']);result['request_id']=self.request['request_id'];result['replayed']=True
            self.known_result=copy.deepcopy(result)
            return result
        if plane=='durable' and getattr(self,'_writer_protocol',1)==2:
            self._m2_foundation._assert_operation_unreserved(conn)
        return None

    def _save_receipt(self,conn,operation,response,validation=None,plane='durable'):
        self.mutation_fields(response,plane=plane)
        # 6.6.0: say how many values were blanked as secrets, in the receipt itself.
        redacted=(self.__dict__.get('_redaction_counts') or {}).pop(self.request.get('operation_id'),0)
        if redacted and isinstance(response.get('data'),dict):
            response['data']['redactions']=redacted
            if isinstance(response.get('warnings'),list):
                response['warnings'].append({'code':'CONTENT_REDACTED','message':str(redacted)+' value(s) that looked like '
                    'secrets were blanked before saving. Save a description instead of the secret itself.'})
        response['receipt_id']='RCPT-'+str(uuid.uuid4())
        values={'receipt_id':response['receipt_id'],'owner_key':self._owner_key(),'operation_id':self.request['operation_id'],
                'operation_type':operation,'task_run_id':self.request.get('task_run_id'),'store_epoch':response['store_epoch'],
                'request_sha256':self._request_hash(operation),'result_json':canonical(response),'committed_at_ms':self.now()}
        if plane=='durable':
            if getattr(self,'_writer_protocol',1)==2:
                validation={**(validation or {}),'project_id':self.request['project_id'],'owner':self._owner_key(),'api2_service':True,
                            'active_request_ref':copy.deepcopy(self.request.get('active_request_ref'))}
            values.update(context_id=self.request.get('context_id'),validation_manifest_json=canonical(validation or {}))
        self._insert(conn,'pm_commits' if plane=='durable' else 'pm_continuity_receipts',values)
        return response['receipt_id']

    def _finish_receipt(self,conn,response,plane='durable'):
        table='pm_commits' if plane=='durable' else 'pm_continuity_receipts'
        conn.execute('UPDATE '+table+' SET result_json=? WHERE receipt_id=?',(canonical(response),response['receipt_id']))
        self.known_result=copy.deepcopy(response)

    def _event(self,conn,receipt,ordinal,action,kind=None,record_id=None,version=None,before=None,after=None,required=False,extra=None):
        values={'receipt_id':receipt,'ordinal':ordinal,'action':action,'kind':kind,'record_id':record_id,'record_version':version,
                'before_scope_json':canonical(before) if before else None,'after_scope_json':canonical(after) if after else None,
                'required_impact':int(required),'event_json':canonical(extra or {}),'created_at_ms':self.now()}
        self._insert(conn,'pm_changes',values)
        return conn.execute('SELECT last_insert_rowid()').fetchone()[0]

    def _enqueue(self,conn,receipt,kind,target,payload,*,state='queued'):
        identifier_value=str(uuid.uuid4());now=self.now()
        key=digest({'kind':kind,'target':target,'payload':payload,'receipt':receipt})
        row=conn.execute('SELECT job_id FROM pm_jobs WHERE dedupe_key=?',(key,)).fetchone()
        if row:return row[0]
        self._insert(conn,'pm_jobs',{'job_id':identifier_value,'dedupe_key':key,'receipt_id':receipt,'kind':kind,
            'store_epoch':metadata(conn)['pm_store_epoch'],'target_json':canonical(target),'payload_json':canonical(payload),
            'input_sha256':digest(payload),'state':state,'attempts':0,'max_attempts':int((self.interface.get('jobs') or {}).get('max_attempts',5)),
            'available_at_ms':now,'claim_generation':0,'created_at_ms':now,'updated_at_ms':now})
        return identifier_value

    def _assert_store(self,conn,response,*,task=True,generation=True,binding=True):
        if getattr(self, '_writer_protocol', 1) == 2 and phase_inputs(conn) is None:
            with read_phase(self, conn):
                # Preserve the real owning connection passed to observation and
                # receipt hooks. Raw values flow through this private evaluator.
                return self._assert_store_rows(conn,response,task=task,generation=generation,binding=binding)
        return self._assert_store_rows(conn,response,task=task,generation=generation,binding=binding)

    def _assert_store_rows(self,conn,response,*,task=True,generation=True,binding=True):
        meta=metadata(conn)
        if getattr(self, '_writer_protocol', 1) == 2:
            foundation=getattr(self,'_m2_foundation',None)
            expect(foundation is not None,'RECOVERY_REQUIRED','Request-aware foundation guard required.')
            foundation._store_check(conn,meta=meta)
        else:
            expect(meta.get('schema_version')=='7' and meta.get('pm_migration_state')=='ready','RECOVERY_REQUIRED','Complete explicit migration before using task operations.')
        # 6.7.5: the copied-store refusal says what fixes it (Move in, in Project Memory Setup).
        if meta.get('pm_store_path')!=self.db:
            raise PMError('SCOPE_MISMATCH',load_module('pm67_location','memory_v67_location.py').COPIED_TEXT,
                          {'reason':'memory_copied','next_step':'move_in_with_project_memory_setup'})
        expect(self.request.get('project_id')==meta.get('pm_project_id'),'SCOPE_MISMATCH','Project identity mismatch.')
        expect(self.request.get('store_epoch')==meta.get('pm_store_epoch'),'EPOCH_CHANGED','Store epoch changed; reconcile and rebaseline.')
        response.update(project_id=meta['pm_project_id'],store_epoch=meta['pm_store_epoch'])
        self._actor()
        if getattr(self,'_writer_protocol',1)==2 and getattr(self,'_m2_route_guard',None) is not None:
            guard=self._m2_route_guard
            if getattr(getattr(guard,'__self__',None),'_accepts_store_inputs',False):
                guard(conn,meta=meta)
            else:guard(conn)
        if not task:return meta,None
        identifier(self.request.get('task_run_id'),'task_run_id')
        inputs=phase_inputs(conn)
        row=inputs._task(self.request['task_run_id']) if inputs is not None else conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(self.request['task_run_id'],)).fetchone()
        expect(row is not None,'IDENTITY_REQUIRED','Unknown task run.')
        expect((row['host_session_key'],row['agent_id'])==(self.request['host_session_key'],self.request['agent_id']),'OWNER_MISMATCH','Task run belongs to another owner.')
        if generation:expect(self.request.get('context_generation')==row['context_generation'],'REBASE_REQUIRED','Task context generation changed.')
        worktree=inputs._worktree(row['worktree_id']) if inputs is not None else conn.execute('SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1',(row['worktree_id'],)).fetchone()
        expect(worktree is not None,'SCOPE_MISMATCH','Task worktree registration is unavailable.')
        self.workspace_root=Path(worktree['canonical_root'])
        expect(str(self.workspace_root.resolve())==str(self.workspace_root),'SCOPE_MISMATCH','Registered worktree path now resolves elsewhere.')
        if binding:
            scope=json.loads(row['scope_json'])
            self._scope_worktree(scope,worktree)
            observed=meta.get('pm_run_worktree_'+digest(row['task_run_id']))
            expect(observed==self._worktree_fingerprint(worktree),'REBASE_REQUIRED',
                   'Worktree observation changed or is unbound; explicitly reset scope against the current registration.')
        return meta,dict(row)

    def _worktree_fingerprint(self,worktree):
        return digest({key:worktree[key] for key in ('canonical_root','branch_ref','observed_commit','repository_identity')})

    def _scope_worktree(self,scope,worktree):
        if scope.get('branch_ref'):
            expect(scope['branch_ref']==worktree['branch_ref'],'SCOPE_MISMATCH',
                   'Task branch requires a matching known worktree branch observation.')

    def _bind_worktree(self,conn,task,worktree):
        self._scope_worktree(json.loads(task['scope_json']),worktree)
        set_meta(conn,'pm_run_worktree_'+digest(task['task_run_id']),self._worktree_fingerprint(worktree))

    def _scope(self,value,project_id,default=None):
        value=copy.deepcopy(value if value is not None else default or {'project_id':project_id,'level':'project'})
        expect(isinstance(value,dict),message='scope must be an object.')
        expect(not(set(value)-{'project_id','level','task_id','worktree_id','branch_ref','path_prefixes','topic_keys','observed_commit'}),message='Unknown scope field.')
        expect(value.get('project_id')==project_id,'SCOPE_MISMATCH',"Scope project mismatch: scope.project_id must equal this "
               "request's project_id. Send the complete scope object (project_id, level, task_id, worktree_id, branch_ref, "
               "observed_commit, path_prefixes, topic_keys); a checkpoint repeats its task's scope exactly.")
        expect(value.get('level') in {'project','task','worktree','branch'},'SCOPE_MISMATCH','Unknown scope level.')
        for field in ('task_id','worktree_id','branch_ref','observed_commit'):
            if value.get(field) is not None:identifier(value[field],field)
        for field in ('path_prefixes','topic_keys'):
            values=value.get(field,[]);expect(isinstance(values,list) and len(values)<=200,message='Invalid scope list.')
            expect(all(isinstance(v,str) and len(v)<=1024 for v in values),message='Invalid scope value.')
            value[field]=sorted(set(self._relative_path(v) if field=='path_prefixes' else v for v in values))
        if value['level']=='task':identifier(value.get('task_id'),'scope.task_id')
        if value['level'] in {'worktree','branch'}:identifier(value.get('worktree_id'),'scope.worktree_id')
        # Unknown branch observations are retained conservatively.
        return value

    def _relative_path(self,value,root=None):
        expect(isinstance(value,str) and '\x00' not in value,message='Invalid path.')
        value=value.replace('\\','/')
        path=PurePosixPath(value)
        expect(not path.is_absolute() and '..' not in path.parts and not re.match(r'^[A-Za-z]:',value),'SCOPE_MISMATCH','Paths must be relative to the project folder (src/app.py, not /Users/... or C:\\...) and cannot leave it. Fix the paths and send the same call again with the same operation_id.',
               details={'path':value[:240],'field':'path'})  # 7.6.0: the path at fault, named
        normalized=path.as_posix().strip('/')
        expected_root=Path(root or getattr(self,'workspace_root',self.project_root)).resolve();resolved=(expected_root/normalized).resolve()
        expect(resolved==expected_root or expected_root in resolved.parents,'SCOPE_MISMATCH','Path symlink escapes worktree.',
               details={'path':normalized[:240],'field':'path'})
        return '' if normalized=='.' else normalized

    def _scope_matches(self,scope,task_scope):
        if scope['project_id']!=task_scope['project_id']:return False
        if scope['level']=='project':return True
        for key in ('task_id','worktree_id','branch_ref'):
            if scope.get(key) and task_scope.get(key) and scope[key]!=task_scope[key]:return False
        left,right=scope.get('path_prefixes',[]),task_scope.get('path_prefixes',[])
        if left and right and not any(a==b or a.startswith(b.rstrip('/')+'/') or b.startswith(a.rstrip('/')+'/') or not a or not b for a in left for b in right):return False
        left,right=scope.get('topic_keys',[]),task_scope.get('topic_keys',[])
        if left and right and not set(left).intersection(right):return False
        return True

    def _scope_within(self,scope,task_scope):
        if task_scope['level']=='project':return True
        rank={'project':0,'task':1,'worktree':1,'branch':2}
        if rank[scope['level']]<rank[task_scope['level']]:return False
        for key in ('task_id','worktree_id','branch_ref'):
            if task_scope.get(key) and scope.get(key)!=task_scope[key]:return False
        for field in ('path_prefixes','topic_keys'):
            if task_scope.get(field):
                if not scope.get(field):return False
                if field=='topic_keys' and not set(scope[field]).issubset(task_scope[field]):return False
                if field=='path_prefixes' and not all(any(p==q or p.startswith(q.rstrip('/')+'/') or not q for q in task_scope[field]) for p in scope[field]):return False
        return True

    def _legacy_payload(self,kind,row,project_id):
        legacy=copy.deepcopy(row);identifier_value=row[LEGACY[kind][1]]
        defaults={'step':'recorded','artifact':'registered','task':'pending','decision':'proposed'}
        status=row.get('status') or defaults[kind]
        authority='legacy_unverified'
        if kind=='decision' and self.L._normalize_index_status(status) not in self.L.DECISION_UNRESOLVED|self.L.DECISION_RETIRED|{'deleted'}:
            authority='legacy_operative'
        content={key:row.get(key) for key in CONTENT_FIELDS[kind] if key in row}
        if kind=='decision':content['body']=row.get('summary','')
        if kind=='step':content['type']=row.get('type',row.get('step_type','legacy'));content['files_changed']=row.get('files_changed',row.get('files',''))
        return {'kind':kind,'id':identifier_value,'version':1,'status':status,'authority':authority,
                'content':content,'scope':self._scope(None,project_id),'provenance':{'origin':'legacy_import','acceptance':'unverified_legacy'},
                'evidence_refs':[],'supersedes':[],'legacy':legacy}

    def _required_candidate(self,payload):
        return bool(payload['status'] not in {'rejected','superseded','deleted','retired'} and
                    payload['kind'] in {'decision','constraint'} and payload['authority'] in {'accepted','legacy_operative'})

    def _write_version(self,conn,payload,author,operation_id,*,importing=False):
        scope=payload['scope'];now=self.now();sha=digest(payload)
        row={'kind':payload['kind'],'record_id':payload['id'],'current_version':payload['version'],'payload_sha256':sha,
             'status':payload['status'],'authority':payload['authority'],'required_candidate':int(self._required_candidate(payload)),
             'scope_level':scope['level'],'scope_task_id':scope.get('task_id'),'scope_worktree_id':scope.get('worktree_id'),
             'scope_branch_ref':scope.get('branch_ref'),'scope_json':canonical(scope),'scope_sha256':digest(scope),
             'deleted_at_ms':now if payload['status']=='deleted' else None,'updated_at_ms':now}
        columns=list(row)
        sql='INSERT INTO pm_records('+','.join(columns)+') VALUES('+','.join('?' for _ in row)+') ON CONFLICT(kind,record_id) DO UPDATE SET '+','.join(k+'=excluded.'+k for k in columns if k not in {'kind','record_id'})
        conn.execute(sql,tuple(row.values()))
        self._insert(conn,'pm_versions',{'kind':payload['kind'],'record_id':payload['id'],'version':payload['version'],
            'payload_json':canonical(payload),'payload_sha256':sha,'author_json':canonical(author),'provenance_json':canonical(payload['provenance']),
            'evidence_json':canonical(payload.get('evidence_refs',[])),'supersedes_json':canonical(payload.get('supersedes',[])),
            'operation_id':operation_id,'created_at_ms':now})
        if not importing:
            self._mirror(conn,payload)
            self._keyword(conn,payload)
            conn.execute('DELETE FROM pm_vectors WHERE kind=? AND record_id=?',(payload['kind'],payload['id']))
        return sha

    def op_migrate_project(self,response):
        r=self.request
        if r.get('storage_profile'):
            expect(r['storage_profile'] in {'local-direct','offline-copy'},'UNSUPPORTED_STORAGE_LOCATION','Unsupported migration profile.')
            expect(self.explicit_direct is None or bool(self.explicit_direct)==(r['storage_profile']=='local-direct'),'STORAGE_PROFILE_MISMATCH','Explicit I/O conflicts with requested profile.')
            self.explicit_direct=r['storage_profile']=='local-direct'
        observations={};existed={}
        for plane,path in [('durable',self.db),('continuity',self.cdb)]:
            existed[plane]=Path(path).is_file()
            if existed[plane]:
                with self.connection(plane=plane,maintenance=True) as conn:
                    meta=metadata(conn,plane);observations[plane]={'metadata':meta,'corpus':self._source_fingerprint(conn,plane),'runtime':self.runtime(conn)}
            else:observations[plane]={'metadata':{},'corpus':{}}
        if r.get('dry_run',not r.get('confirmed')):
            response['status']='migration_dry_run';response['data']={'observed':observations,'new_tables':{'durable':10,'continuity':4},
                'pending_emergency_files':len(list((self.directory/'runtime/pending').glob('*.json'))),'available_bytes':shutil.disk_usage(self.directory).free,
                'backups':[p.name for p in self.directory.glob('*.bak')],'requires_quiescence':True}
            return response
        expect(r.get('confirmed') is True and r.get('quiesced') is True,message='Explicit migration confirmation and quiesced clients are required.')
        actor=self._actor()
        dm=observations['durable']['metadata'];cm=observations['continuity']['metadata']
        if dm.get('pm_migration_state')=='ready' and cm.get('pm_migration_state')=='ready':
            expect(dm.get('pm_store_epoch')==cm.get('pm_store_epoch'),'RECOVERY_REQUIRED','Paired migration markers disagree.')
            expect(dm.get('pm_store_path')==self.db,'SCOPE_MISMATCH','Copied store requires explicit attach or clone.')
            journal_path=self.directory/'runtime/migration-v7.json'
            if journal_path.exists():
                journal=strict_loads(journal_path.read_text(encoding='utf-8'))
                if journal['stage']==6:
                    journal['stage']=7;self.L.atomic_write_text(str(journal_path),canonical(journal))
            with self.connection(maintenance=True) as conn:
                replay=self._receipt(conn,'migrate_project')
                if replay:return replay
            response.update(project_id=dm['pm_project_id'],store_epoch=dm['pm_store_epoch'],status='already_current')
            response['data']={'durable_schema':7,'continuity_schema':2,'no_op':True}
            self.mutation_fields(response,state='not_committed');return response
        # One maintenance owner across stages, without holding either DB connection.
        maintenance_guard=self._guard(self.db+'.maintenance')
        journal_path=self.directory/'runtime/migration-v7.json'
        if os.name=='nt':
            self.L._windows_fs().private_directory(journal_path.parent)
        else:
            self.directory.mkdir(parents=True,exist_ok=True);journal_path.parent.mkdir(parents=True,exist_ok=True)
        try:
            if journal_path.exists():journal=strict_loads(journal_path.read_text(encoding='utf-8'))
            else:
                journal={'migration_id':str(uuid.uuid4()),'operation_id':r['operation_id'],'stage':0,'project_id':dm.get('pm_project_id') or str(uuid.uuid4()),
                    'store_epoch':dm.get('pm_store_epoch') or str(uuid.uuid4()),'profile':self.profile(),'before':observations,'existed':existed,'backups':{}}
                self.L.atomic_write_text(str(journal_path),canonical(journal))
            expect(journal['profile']==self.profile(),'STORAGE_PROFILE_MISMATCH','Resume with the original migration profile.')
            def stage(number):
                journal['stage']=number;self.L.atomic_write_text(str(journal_path),canonical(journal));self.fault('migration_stage_'+str(number))
            if journal['stage']<1:
                for plane,path,version in [('durable',self.db,7),('continuity',self.cdb,2)]:
                    if journal['existed'][plane]:
                        destination=path+f'.pre-v{version}-'+journal['migration_id']+'.bak'
                        if not Path(destination).exists():
                            try:self.L._sqlite_snapshot(path,destination,exclusive=os.name=='nt')
                            except FileExistsError:
                                if os.name!='nt':raise
                        from urllib.parse import quote
                        with contextlib.closing(sqlite3.connect('file:'+quote(str(Path(destination)),safe='/')+'?mode=ro',uri=True)) as c:
                            expect(c.execute('PRAGMA integrity_check').fetchone()[0]=='ok','RECOVERY_REQUIRED','Migration preimage failed integrity.')
                            if os.name=='nt':
                                expect(self._source_fingerprint(c,plane)==journal['before'][plane]['corpus'],
                                       'RECOVERY_REQUIRED','Migration preimage differs from the accepted original records.')
                        if os.name=='nt':self.L._windows_fs().ensure_durable(destination,self.directory.parent)
                        journal['backups'][plane]={'path':destination,'sha256':hashlib.sha256(Path(destination).read_bytes()).hexdigest()}
                recovery=journal_path.parent/'migrations'/journal['migration_id']
                if os.name=='nt':self.L._windows_fs().private_directory(recovery)
                else:recovery.mkdir(parents=True,exist_ok=True)
                for filename in ('config.yaml','INDEX.md','scripts/memory_db.py','scripts/continuity_hook.py','scripts/checkpoint.sh','scripts/checkpoint.ps1'):
                    path=self.directory/filename
                    if path.is_file():
                        dest=recovery/filename
                        if os.name=='nt':self.L._windows_fs().immutable_copy(path,dest)
                        else:
                            dest.parent.mkdir(parents=True,exist_ok=True)
                            if not dest.exists():shutil.copy2(path,dest)
                stage(1)
            schema=load_module('pm61_schema','memory_v61_schema.py')
            if journal['stage']<2:
                with self.connection(write=True,maintenance=True,create=True) as conn:
                    conn.pm_authorized=True
                    self._sql_script(conn,self.L.DEFAULT_SCHEMA);self._sql_script(conn,self.L.PROMOTION_SCHEMA);self._sql_script(conn,self.L.INDEX_SCHEMA_V6)
                    for table in self.L.INDEX_SOURCE_TABLES:
                        for suffix,op,reason in [('ai','INSERT','insert'),('au','UPDATE','update'),('ad','DELETE','delete')]:
                            conn.execute(f'''CREATE TRIGGER IF NOT EXISTS trg_index_dirty_{table}_{suffix} AFTER {op} ON {table}
                            BEGIN UPDATE index_projection_state SET source_revision=source_revision+1,dirty_reason='{table}:{reason}',dirty_ts=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE singleton=1; END''')
                    self._sql_script(conn,schema.DURABLE_SCHEMA)
                    for key,value in {'pm_project_id':journal['project_id'],'pm_store_epoch':journal['store_epoch'],'pm_min_writer_version':VERSION,
                        'pm_migration_state':'preparing','pm_migration_id':journal['migration_id'],'pm_storage_profile':self.profile(),
                        'pm_required_selector_version':1,'pm_policy_config_hash':self.policy_hash,'pm_change_retention_floor':0,
                        'pm_store_path':self.db,'pm_durability':r.get('durability') or ('FULL' if r.get('adopt_full') or not journal['existed']['durable'] else 'NORMAL'),
                        'pm_cursor_secret':secrets.token_hex(32),'pm_last_clock_ms':self.now()}.items():set_meta(conn,key,value)
                    for kind,(table,key) in LEGACY.items():
                        for item in conn.execute('SELECT * FROM '+table).fetchall():
                            if not conn.execute('SELECT 1 FROM pm_records WHERE kind=? AND record_id=?',(kind,item[key])).fetchone():
                                self._write_version(conn,self._legacy_payload(kind,dict(item),journal['project_id']),{'origin':'legacy_import','author':'unknown'},journal['operation_id'],importing=True)
                    if not table_exists(conn,'mem_fts'):
                        try:conn.execute(self.L.FTS_SCHEMA);capability='available'
                        except sqlite3.OperationalError as error:
                            if 'no such module' not in str(error).lower():raise
                            capability='unavailable'
                        set_meta(conn,'pm_fts_capability',capability)
                    else:set_meta(conn,'pm_fts_capability','available')
                    if metadata(conn).get('pm_fts_capability')=='available':
                        # Migration is explicit and backed up. Rebuild the derived
                        # lexical representation from every imported current head.
                        conn.execute('DELETE FROM mem_fts')
                        for record in conn.execute('SELECT kind,record_id FROM pm_records').fetchall():
                            _,payload=self._head(conn,record['kind'],record['record_id'])
                            self._keyword(conn,payload,replace=False)
                    self._install_guards(conn,'durable')
                    self._insert(conn,'pm_worktrees',{'worktree_id':'WT-main','project_id':journal['project_id'],'canonical_root':str(self.project_root),
                        'observed_at_ms':self.now(),'registration_json':canonical({'origin':'explicit_migration','actor':actor}),'active':1}) if not conn.execute("SELECT 1 FROM pm_worktrees WHERE worktree_id='WT-main'").fetchone() else None
                stage(2)
            if journal['stage']<3:
                with self.connection(write=True,plane='continuity',maintenance=True,create=True) as conn:
                    conn.pm_authorized=True
                    self._sql_script(conn,self.L.CONTINUITY_SCHEMA);self._sql_script(conn,schema.CONTINUITY_SCHEMA)
                    for key,value in {'pm_project_id':journal['project_id'],'pm_store_epoch':journal['store_epoch'],'pm_min_writer_version':VERSION,
                        'pm_migration_state':'preparing','pm_migration_id':journal['migration_id'],'pm_storage_profile':self.profile(),
                        'pm_durability':r.get('durability') or ('FULL' if r.get('adopt_full') or not journal['existed']['continuity'] else 'NORMAL')}.items():set_meta(conn,key,value,'continuity')
                    for item in conn.execute('SELECT * FROM checkpoints').fetchall():
                        payload=json.loads(item['payload_json']);conn.execute('INSERT OR IGNORE INTO pm_checkpoint_meta(checkpoint_id,payload_version,scope_json,owner_provenance_json,imported_legacy) VALUES(?,?,?,?,1)',
                            (item['checkpoint_id'],payload.get('payload_version',1),canonical({'project_id':journal['project_id'],'level':'project'}),canonical({'origin':'legacy_import','binding':'unresolved'})))
                    self._install_guards(conn,'continuity')
                stage(3)
            if journal['stage']<4:
                # Only an explicitly confirmed migration installs project-local copies.
                scripts=self.directory/'scripts'
                if os.name=='nt':self.L._windows_fs().private_directory(scripts)
                else:scripts.mkdir(exist_ok=True)
                names=('memory_db.py','memory_v61.py','memory_v61_schema.py','memory_v61_adapter.py','memory_v61_hook.py','continuity_hook.py','checkpoint.sh','checkpoint.ps1')
                if os.name=='nt':names+=('memory_v62_fs.py','memory_v62_offline_stage.py')
                for name in names:
                    source=Path(self.L.__file__).parent/name
                    if source.is_file() and source.resolve()!=(scripts/name).resolve():
                        self.L.atomic_write_text(str(scripts/name),source.read_text(encoding='utf-8'));os.chmod(scripts/name,source.stat().st_mode&0o777)
                cfg=self.directory/'config.yaml'
                # Preserve original bytes, including CRLF, while appending defaults.
                text=cfg.read_bytes().decode('utf-8') if cfg.exists() else ''
                if not re.search(r'^memory_interface:',text,re.M):
                    addition='\nmemory_interface:\n  api_version: 1\n  storage_profile: '+self.profile()+'\n  jobs:\n    enabled: true\n    embedding_parallelism: 1\n    max_attempts: 5\n  reply_cache:\n    enabled: false\n'
                    newline='\r\n' if '\r\n' in text else '\n'
                    text+=addition.replace('\n',newline)
                    self.L.atomic_write_text(str(cfg),text)
                stage(4)
            if journal['stage']<5:
                for plane in ('durable','continuity'):
                    with self.connection(plane=plane,maintenance=True) as conn:
                        current=self._source_fingerprint(conn,plane)
                        for name,item in journal['before'][plane]['corpus'].items():expect(current.get(name)==item,'RECOVERY_REQUIRED','Preservation check failed.',{'table':name})
                        expect(conn.execute('PRAGMA integrity_check').fetchone()[0]=='ok','RECOVERY_REQUIRED','Post-migration integrity check failed.')
                        meta=metadata(conn,plane);expect(meta['pm_project_id']==journal['project_id'] and meta['pm_store_epoch']==journal['store_epoch'],'RECOVERY_REQUIRED','Paired identity mismatch.')
                stage(5)
            if journal['stage']<6:
                with self.connection(write=True,plane='continuity',maintenance=True) as conn:
                    conn.pm_authorized=True;set_meta(conn,'schema_version',2,'continuity');set_meta(conn,'skill_version',VERSION,'continuity');set_meta(conn,'pm_migration_state','prepared','continuity')
                with self.connection(write=True,maintenance=True) as conn:
                    conn.pm_authorized=True;set_meta(conn,'schema_version',7);set_meta(conn,'skill_version',VERSION);set_meta(conn,'pm_migration_state','prepared')
                stage(6)
            if journal['stage']<7:
                with self.connection(write=True,plane='continuity',maintenance=True) as conn:
                    conn.pm_authorized=True;set_meta(conn,'pm_migration_state','ready','continuity')
                with self.connection(write=True,maintenance=True) as conn:
                    conn.pm_authorized=True;set_meta(conn,'pm_migration_state','ready')
                    response.update(project_id=journal['project_id'],store_epoch=journal['store_epoch'],status='migrated')
                    response['data']={'durable_schema':7,'continuity_schema':2,'migration_id':journal['migration_id'],'preserved':journal['before'],'backups':journal['backups'],'worktree_id':'WT-main','native_certified':False}
                    receipt=self._save_receipt(conn,'migrate_project',response)
                    self._event(conn,receipt,0,'policy_changed',extra={'migration_id':journal['migration_id']})
                    self._enqueue(conn,receipt,'projection_refresh',{'target':'INDEX.md'}, {'revision':self.L._index_projection_state(conn)['source_revision']})
                    response['follow_up']={'projection':'pending','worker_state':'not_started'};self._finish_receipt(conn,response)
                stage(7)
            return response
        finally:self.L._release_io_guard(maintenance_guard)

    def _timestamp(self, milliseconds=None):
        return datetime.fromtimestamp((self.now() if milliseconds is None else milliseconds)/1000, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')

    def _clock_check(self,conn):
        now=self._clock_validate(conn)
        set_meta(conn,'pm_last_clock_ms',now)
        return now

    def _clock_validate(self,conn,plane='durable',floor=0):
        now=self.now();previous=int(metadata(conn,plane).get('pm_last_clock_ms',0))
        if now<max(previous,floor):
            raise PMError('RECOVERY_REQUIRED','Server clock moved backwards; ownership must be reconciled.',
                          {'current_clock_ms':now,'last_stored_clock_ms':previous,'clock_floor_ms':floor})
        return now

    def _lease_check(self,conn,task,*,fence=None,owner_optional=False):
        row=conn.execute('SELECT * FROM pm_leases WHERE task_id=?',(task['task_id'],)).fetchone()
        if row and row['fence']>0:
            token=self.request.get('task_fence') if fence is None else fence
            now=self.now()
            live=row['expires_at_ms'] is not None and row['expires_at_ms']>now
            mine=row['owner_task_run_id']==task['task_run_id']
            # 8.0.0 (owner_optional: a checkpoint, and filing a message as changing nothing): a lease keeps other
            # chats out while its owner works. These two calls are accepted when this run holds the live lease
            # (a fence that is sent must still be the current one) and when nobody holds a live one, the state in
            # which this run's own claim would succeed. They are still refused while another run's lease is live.
            # Before, a task stayed closed to them after any claim until it was claimed again, which cost a claim
            # and a prepare before every later checkpoint.
            if owner_optional and (not live or (mine and token is None)):
                return dict(row)
            # 8.3.0: a turn that ran out by the clock stays this run's until another run claims the task. Every claim
            # raises the fence, so the current fence with its last owner says that nobody came between. A call that names
            # it goes on, and a call that writes makes the turn last again; so does one made in its second half. A call
            # that names none is accepted once the turn has run out (nobody holds a live one: this run's own claim would
            # succeed), and starts no new turn. Before, a chat at work for more than 30 minutes was refused its next save.
            late=mine and not live and row['expires_at_ms'] is not None and (token is None or token==row['fence'])
            if not late and not (mine and token==row['fence'] and live):
                cause,message=self._fence_refusal(row,token,mine,live)
                expect(False,'FENCE_EXPIRED',message,{'cause':cause,'fence':row['fence'],'expires_at_ms':row['expires_at_ms']})
            if late or row['expires_at_ms']-now<TURN_MS//2:
                row=dict(row,expires_at_ms=now+TURN_MS)
                if token is not None:self._turn=(row['expires_at_ms'],now,row['task_id'],row['fence'],row['owner_task_run_id'])
        return dict(row) if row else None

    @staticmethod
    def _fence_refusal(row,token,mine,live):
        """6.6.3: say which part of the fence failed and the next call (fixed templates).

        A task stays fenced after any claim (a tidy-up pass needs one), so every later
        write in it carries task_fence. Until 6.6.2 a missing task_fence read as an
        expired lease and the model gave up on a live one (live test 12).
        """
        fence=row['fence']
        until=time.strftime('%H:%M:%S',time.gmtime(row['expires_at_ms']/1000)) if row['expires_at_ms'] else None
        claim=f'Claim it again (task_lease action claim, expected_fence {fence}), prepare again and pass the new task_fence; nothing was saved.'
        if row['owner_task_run_id'] is None:
            return 'task_lease_released',f'This task lease (fence {fence}) was released. '+claim
        if mine:
            if token is None:
                return 'task_fence_missing',f'This task is under a lease (fence {fence}, yours until {until} UTC). Send it as a new call (new operation_id) with task_fence {fence}; nothing was saved.'
            return 'task_fence_stale',f'This call carries task_fence {int(token) if type(token) is int else 0}, but the task lease is at fence {fence}. Prepare again and use the current fence; nothing was saved.'
        if live:
            return 'task_lease_other_owner',f'Another chat holds this task lease (fence {fence}) until {until} UTC. Check task_lease_status and wait; nothing was saved.'
        return 'task_lease_expired',f'The task lease (fence {fence}) expired at {until} UTC. '+claim

    def _task_active(self,task):
        expect(task['status']=='active','OWNER_MISMATCH','Task run is not active.')

    def _task_delivery(self,conn,receipt,task,reason,extra=None):
        payload={'task_run_id':task['task_run_id'],'host_session_key':task['host_session_key'],'agent_id':task['agent_id'],
                 'context_generation':task['context_generation'],'baseline_required':bool(task['baseline_required']),
                 'scope':json.loads(task['scope_json']),'reason':reason,**(extra or {}),
                 'causal_change_id':conn.execute('SELECT COALESCE(MAX(change_id),0) FROM pm_changes').fetchone()[0]}
        if getattr(self,'_writer_protocol',1)==2 and 'active_request_ref' not in payload:
            binding=conn.execute('SELECT * FROM pm_request_bindings WHERE task_run_id=? AND selected=1',(task['task_run_id'],)).fetchone()
            if binding:
                _,current=self._head(conn,'task',binding['active_request_id'])
                expect(current is not None,'RECOVERY_REQUIRED','Selected request head unavailable for continuity.')
                payload['active_request_ref']={'id':binding['active_request_id'],'intent_revision':current['content']['request']['intent_revision'],
                    'record_version':current['version'],'binding_revision':binding['binding_revision'],'input_revision':task['input_revision']}
        return self._enqueue(conn,receipt,'continuity_delivery',{'task_run_id':task['task_run_id']},payload)

    def op_register_worktree(self,response):
        r=self.request;identifier(r.get('worktree_id'),'worktree_id')
        expect(r.get('confirmed') is True,message='Worktree registration requires explicit confirmation.')
        expect(isinstance(r.get('canonical_root'),str),message='canonical_root is required.')
        root=Path(r['canonical_root']).resolve()
        expect(root.is_dir() and any(root==base or base in root.parents for base in self.allowed_roots),
               'SCOPE_MISMATCH','Worktree path is outside the adapter allowlist.')
        observation={'canonical_root':str(root),'observed_at':self._timestamp(),'branch_ref':r.get('branch_ref'),'observed_commit':r.get('observed_commit')}
        for key in ('branch_ref','observed_commit','repository_identity'):identifier(r.get(key),key,optional=True)
        with self._coordinate(worktree_id=r['worktree_id']), self.connection(write=True) as conn:
            conn.pm_authorized=True
            replay=self._receipt(conn,'register_worktree')
            if replay:return replay
            meta,_=self._assert_store(conn,response,task=False);self._clock_check(conn)
            old=conn.execute('SELECT * FROM pm_worktrees WHERE worktree_id=?',(r['worktree_id'],)).fetchone()
            expect(old is None or old['canonical_root']==str(root),'SCOPE_MISMATCH','A worktree ID cannot be silently rebound.')
            values={'worktree_id':r['worktree_id'],'project_id':meta['pm_project_id'],'canonical_root':str(root),
                    'repository_identity':r.get('repository_identity'),'branch_ref':r.get('branch_ref'),'observed_commit':r.get('observed_commit'),
                    'observed_at_ms':self.now(),'registration_json':canonical({'actor':self._actor(),'observation':observation}),'active':1}
            if old:
                conn.execute('UPDATE pm_worktrees SET branch_ref=?,observed_commit=?,repository_identity=?,observed_at_ms=?,registration_json=?,active=1 WHERE worktree_id=?',
                             (values['branch_ref'],values['observed_commit'],values['repository_identity'],values['observed_at_ms'],values['registration_json'],r['worktree_id']))
                # An updated branch observation invalidates registered runs instead of rebinding their scope.
                if self._worktree_fingerprint(old)!=self._worktree_fingerprint(values):
                    conn.execute('UPDATE pm_task_runs SET baseline_required=1 WHERE worktree_id=?',(r['worktree_id'],))
                    conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE task_run_id IN (SELECT task_run_id FROM pm_task_runs WHERE worktree_id=?) AND revoked_at_ms IS NULL',(self.now(),r['worktree_id']))
            else:self._insert(conn,'pm_worktrees',values)
            response['data']={'worktree_id':r['worktree_id'],'worktree_observation':observation}
            receipt=self._save_receipt(conn,'register_worktree',response)
            self._event(conn,receipt,0,'policy_changed',extra={'worktree_id':r['worktree_id']})
            self._finish_receipt(conn,response)
        return response

    def op_task_open(self,response):
        r=self.request
        identifier(r.get('task_id'),'task_id');identifier(r.get('worktree_id'),'worktree_id')
        expect(isinstance(r.get('objective'),str) and 0<len(r['objective'])<=4000,message='objective must be 1-4000 characters.')
        with self._coordinate(worktree_id=r['worktree_id'],task_id=r['task_id']), self.connection(write=True,semantic=True) as conn:
            conn.pm_authorized=True
            replay=self._receipt(conn,'task_open')
            if replay:return replay
            meta,_=self._assert_store(conn,response,task=False);now=self._clock_check(conn)
            worktree=conn.execute('SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1',(r['worktree_id'],)).fetchone()
            expect(worktree is not None and worktree['project_id']==meta['pm_project_id'],'SCOPE_MISMATCH','Unknown worktree registration.')
            self.workspace_root=Path(worktree['canonical_root'])
            scope=self._scope(r.get('scope'),r.get('project_id'))
            expect(scope.get('task_id',r['task_id'])==r['task_id'] and scope.get('worktree_id',r['worktree_id'])==r['worktree_id'],
                   'SCOPE_MISMATCH','Task scope and declared task/worktree disagree.')

            self._scope_worktree(scope,worktree)
            resumed=r.get('resume_task_run_id')
            if resumed:
                task=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(resumed,)).fetchone()
                expect(task is not None,'IDENTITY_REQUIRED','Unknown run to resume.')
                expect((task['host_session_key'],task['agent_id'])==(r['host_session_key'],r['agent_id']),'OWNER_MISMATCH','Resume requires the original owner; use explicit checkpoint cloning for transfer.')
                expect(task['task_id']==r['task_id'] and task['scope_sha256']==digest(scope) and task['worktree_id']==r['worktree_id'],
                       'SCOPE_MISMATCH','Resume cannot silently replace a run scope.')
                expect(task['status'] in {'active','paused'},'OWNER_MISMATCH','Closed or abandoned runs require a new task run.')
                conn.execute("UPDATE pm_task_runs SET status='active',baseline_required=1,updated_at_ms=? WHERE task_run_id=?",(now,resumed))
                task=dict(conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(resumed,)).fetchone())
            else:
                session='SES-'+str(uuid.uuid4());run=str(uuid.uuid4())
                self._insert(conn,'sessions',{'session_id':session,'start_ts':self._timestamp(now)})
                task={'task_run_id':run,'task_id':r['task_id'],'host_session_key':r['host_session_key'],'agent_id':r['agent_id'],
                      'worktree_id':r['worktree_id'],'durable_session_id':session,'objective':r['objective'],'scope_json':canonical(scope),
                      'scope_sha256':digest(scope),'context_generation':0,'baseline_required':1,'status':'active','created_at_ms':now,'updated_at_ms':now}
                self._insert(conn,'pm_task_runs',task)
            self._bind_worktree(conn,task,worktree)
            lease=conn.execute('SELECT owner_task_run_id,fence,expires_at_ms FROM pm_leases WHERE task_id=?',(r['task_id'],)).fetchone()
            response['data']={k:task[k] for k in ('task_run_id','task_id','durable_session_id','context_generation')}
            response['data'].update(baseline_required=True,worktree_observation={k:worktree[k] for k in ('canonical_root','branch_ref','observed_commit','observed_at_ms')},ownership=dict(lease) if lease else None)
            receipt=self._save_receipt(conn,'task_open',response)
            self._event(conn,receipt,0,'task_opened',after=scope,extra={'task_run_id':task['task_run_id']})
            job=self._task_delivery(conn,receipt,task,'task_open')
            response['follow_up']={'job_ids':[job],'continuity':'pending','worker_state':'not_started'}
            self._finish_receipt(conn,response)
        return response

    def _lease_operation(self,response,operation):
        r=self.request;identifier(r.get('task_id'),'task_id')
        lease_seconds=r.get('lease_seconds',300);integer(lease_seconds,30,3600,'lease_seconds')
        with self._coordinate(task_id=r['task_id']), self.connection(write=True) as conn:
            conn.pm_authorized=True
            replay=self._receipt(conn,operation)
            if replay:return replay
            _,task=self._assert_store(conn,response,binding=operation!='task_release');self._task_active(task);now=self._clock_check(conn)
            expect(r['task_id']==task['task_id'],'SCOPE_MISMATCH','Lease task does not match this run.')
            row=conn.execute('SELECT * FROM pm_leases WHERE task_id=?',(r['task_id'],)).fetchone();old=dict(row) if row else None
            if operation=='task_claim':
                expected=r.get('expected_fence');current=old['fence'] if old else 0
                if expected is not None:integer(expected,0,2**53,'expected_fence');expect(expected==current,'FENCE_EXPIRED','Task fence changed.')
                if old and old['owner_task_run_id'] and old['expires_at_ms']>now:
                    expect(old['owner_task_run_id']==task['task_run_id'],'TASK_OWNED','Another task run currently owns this task.')
                    fence=current
                else:fence=current+1
                expires=now+lease_seconds*1000;owner=task['task_run_id']
            else:
                integer(r.get('fence'),1,2**53,'fence')
                self._lease_check(conn,task,fence=r['fence'])
                expect(old is not None,'FENCE_EXPIRED','No active lease.')
                fence=old['fence'];owner=None if operation=='task_release' else task['task_run_id']
                expires=None if operation=='task_release' else now+lease_seconds*1000
            conn.execute('INSERT INTO pm_leases(task_id,owner_task_run_id,fence,expires_at_ms,updated_at_ms) VALUES(?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET owner_task_run_id=excluded.owner_task_run_id,fence=excluded.fence,expires_at_ms=excluded.expires_at_ms,updated_at_ms=excluded.updated_at_ms',
                         (r['task_id'],owner,fence,expires,now))
            if operation=='task_claim' and (old is None or fence>old['fence']):
                conn.execute('UPDATE pm_task_runs SET baseline_required=1 WHERE task_run_id=?',(task['task_run_id'],))
                conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE task_run_id=? AND revoked_at_ms IS NULL',(now,task['task_run_id']))
            response['data']={'owner_task_run_id':owner,'fence':fence,'expires_at':self._timestamp(expires) if expires else None,'server_time':self._timestamp(now)}
            receipt=self._save_receipt(conn,operation,response)
            self._event(conn,receipt,0,'ownership_changed',after=json.loads(task['scope_json']),extra=response['data'])
            self._finish_receipt(conn,response)
        return response

    def op_task_claim(self,response):return self._lease_operation(response,'task_claim')
    def op_task_renew(self,response):return self._lease_operation(response,'task_renew')
    def op_task_release(self,response):return self._lease_operation(response,'task_release')

    def op_task_close(self,response):
        r=self.request
        coordination=self._coordination_task()
        with self._coordinate(task_id=coordination['task_id']), self.connection(write=True,semantic=True) as conn:
            conn.pm_authorized=True
            replay=self._receipt(conn,'task_close')
            if replay:return replay
            _,task=self._assert_store(conn,response,binding=False);self._clock_check(conn);self._lease_check(conn,task)
            expect(task['status']==r.get('expected_status','active'),'STALE_RECORD','Task status changed.')
            conn.execute("UPDATE pm_task_runs SET status='closed',baseline_required=1,updated_at_ms=? WHERE task_run_id=?",(self.now(),task['task_run_id']))
            conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE task_run_id=? AND revoked_at_ms IS NULL',(self.now(),task['task_run_id']))
            conn.execute('UPDATE sessions SET end_ts=? WHERE session_id=?',(self._timestamp(),task['durable_session_id']))
            task.update(status='closed',baseline_required=1)
            response['data']={'task_run_id':task['task_run_id'],'status':'closed'}
            receipt=self._save_receipt(conn,'task_close',response);self._event(conn,receipt,0,'task_closed',after=json.loads(task['scope_json']))
            response['follow_up']={'job_ids':[self._task_delivery(conn,receipt,task,'task_close')],'worker_state':'not_started'}
            self._finish_receipt(conn,response)
        return response

    def op_context_reset(self,response):
        r=self.request
        expect(r.get('reason') in {'compaction','resume','uncertain','host_restart','scope_change'},message='Unknown reset reason.')
        integer(r.get('previous_context_generation'),0,2**53,'previous_context_generation')
        replacement=None
        if r.get('reason')=='scope_change':expect(r.get('scope') is not None,message='scope_change requires a replacement scope.')
        coordination=self._coordination_task()
        with self._coordinate(task_id=coordination['task_id']), self.connection(write=True) as conn:
            conn.pm_authorized=True
            replay=self._receipt(conn,'context_reset')
            if replay:return replay
            meta,task=self._assert_store(conn,response,generation=False,binding=False);self._task_active(task);self._clock_check(conn)
            replacement=self._scope(r.get('scope'),r.get('project_id')) if r.get('reason')=='scope_change' else None
            observed=r.get('observed_host_generation')
            event_key='pm_host_generation_'+digest({'run':task['task_run_id'],'reason':r['reason']})
            duplicate=False
            if observed is not None:
                integer(observed,0,2**53,'observed_host_generation')
                previous=meta.get(event_key)
                if previous is not None:expect(observed>=int(previous),'REBASE_REQUIRED','Host event generation moved backwards.');duplicate=observed==int(previous)
                set_meta(conn,event_key,observed)
            if duplicate:
                response['data']={'context_generation':task['context_generation'],'baseline_required':bool(task['baseline_required']),'deduplicated_host_event':True}
                receipt=self._save_receipt(conn,'context_reset',response);self._event(conn,receipt,0,'context_reset_replayed',after=json.loads(task['scope_json']),extra=response['data']);self._finish_receipt(conn,response);return response
            expect(r['previous_context_generation']==task['context_generation'] and r.get('context_generation')==task['context_generation'],'REBASE_REQUIRED','Reset generation is stale.')
            generation=task['context_generation']+1
            if replacement:
                expect(replacement.get('task_id',task['task_id'])==task['task_id'] and replacement.get('worktree_id',task['worktree_id'])==task['worktree_id'],
                       'SCOPE_MISMATCH','A scope reset cannot rebind task or worktree identity.')
            scope=replacement or json.loads(task['scope_json'])
            conn.execute('UPDATE pm_task_runs SET context_generation=?,baseline_required=1,scope_json=?,scope_sha256=?,updated_at_ms=? WHERE task_run_id=?',
                         (generation,canonical(scope),digest(scope),self.now(),task['task_run_id']))
            conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE task_run_id=? AND revoked_at_ms IS NULL',(self.now(),task['task_run_id']))
            task.update(context_generation=generation,baseline_required=1,scope_json=canonical(scope),scope_sha256=digest(scope))
            if replacement:
                worktree=conn.execute('SELECT * FROM pm_worktrees WHERE worktree_id=?',(task['worktree_id'],)).fetchone()
                self._bind_worktree(conn,task,worktree)
            response['data']={'context_generation':generation,'baseline_required':True,'deduplicated_host_event':duplicate}
            receipt=self._save_receipt(conn,'context_reset',response);self._event(conn,receipt,0,'scope_changed' if replacement else 'context_reset',after=scope,extra=response['data'])
            response['follow_up']={'job_ids':[self._task_delivery(conn,receipt,task,'context_reset')],'continuity':'pending','worker_state':'not_started'}
            self._finish_receipt(conn,response)
        return response

    def op_operation_status(self,response):
        r=self.request;uuid_field(r.get('operation_id'),'operation_id')
        owner=r.get('owner_identity') or self._actor()
        expect(owner==self._actor(),'OWNER_MISMATCH','Receipt inspection is restricted to the explicit owner.')
        with self.connection() as conn:
            self._assert_store(conn,response,task=False)
            row=conn.execute('SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?',(digest(owner),r['operation_id'])).fetchone()
            if row:
                result=json.loads(row['result_json']);result['request_id']=r['request_id'];result['replayed']=True
                result['follow_up']['jobs']=[dict(j) for j in conn.execute('SELECT job_id,kind,state,attempts,last_error_json FROM pm_jobs WHERE receipt_id=?',(row['receipt_id'],))]
                return result
        if Path(self.cdb).exists():
            with self.connection(plane='continuity') as conn:
                self._assert_continuity(conn)
                row=conn.execute('SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=?',(digest(owner),r['operation_id'])).fetchone()
                if row:
                    result=json.loads(row['result_json']);result['request_id']=r['request_id'];result['replayed']=True;return result
        raise PMError('NOT_FOUND','No receipt found in this epoch; absence does not prove a different epoch did not commit.')

    def _kind(self,kind):
        normalized={table:k for k,(table,_) in LEGACY.items()}.get(kind,kind)
        expect(normalized in KINDS,message='Unknown record kind.')
        return normalized

    def _refs(self,values,maximum=200,*,versions=True,sections=False,field='refs'):
        # 6.6.1: name the field and the expected item shape, so a caller can fix the
        # request without reading engine code (live test 9 sent text in source_refs).
        shape={'kind':'<record kind>','id':'<record id>'}
        if versions:shape['version']='<integer>'
        allowed={'kind','id','version','payload_sha256'}|({'sections'} if sections else set())
        expect(isinstance(values,list) and len(values)<=maximum,
               message=f'Invalid {field}: expected a list of at most {maximum} saved-record references (use [] when there are none).',
               details={'field':field,'expected_item':shape,'max_items':maximum})
        result=[]
        for index,value in enumerate(values):
            expect(isinstance(value,dict) and not(set(value)-allowed),
                   message=(f'Invalid reference in {field}[{index}]: each item must be a saved-record reference object like '
                            +json.dumps(shape)+', not text; use [] when there are none.'),
                   details={'field':f'{field}[{index}]','expected_item':shape,'allowed_keys':sorted(allowed)})
            item=copy.deepcopy(value);item['kind']=self._kind(item.get('kind'));identifier(item.get('id'),'record id')
            if versions or 'version' in item:integer(item.get('version'),1,2**53,'record version')
            if 'payload_sha256' in item:expect(isinstance(item['payload_sha256'],str) and re.fullmatch('[0-9a-f]{64}',item['payload_sha256']),message='Invalid payload hash.')
            if 'sections' in item:expect(isinstance(item['sections'],list) and set(item['sections'])<={'content','rationale','evidence','provenance','history'},message='Unknown expansion section.')
            result.append(item)
        return result

    def _head(self,conn,kind,record_id,version=None):
        inputs = phase_inputs(conn)
        if inputs is not None:
            head, row = inputs._head_rows(kind, record_id, version)
            head,payload,_ = self._evaluate_head(head,row,inputs)
            return (dict(head) if head is not None else None,
                    copy.deepcopy(payload) if payload is not None else None)
        head=conn.execute('SELECT * FROM pm_records WHERE kind=? AND record_id=?',(kind,record_id)).fetchone()
        if not head:return None,None
        row=conn.execute('SELECT * FROM pm_versions WHERE kind=? AND record_id=? AND version=?',(kind,record_id,version or head['current_version'])).fetchone()
        return self._head_from_rows(head, row)

    def _head_from_rows(self, head, row):
        head,payload,shared=self._evaluate_head(head,row)
        return (dict(head) if head is not None else None,
                copy.deepcopy(payload) if shared else payload)

    def _head_readonly(self,conn,kind,record_id,version=None):
        """Private leaf input, never returned to a mutating consumer/callback."""
        inputs=phase_inputs(conn)
        if inputs is None:return self._head(conn,kind,record_id,version)
        head,row=inputs._head_rows(kind,record_id,version)
        head,payload,_=self._evaluate_head(head,row,inputs)
        return head,payload

    def _evaluate_head(self, head, row, inputs=None):
        if head is None:return None,None,False
        if row is None:return head,None,False
        opened = self.__dict__.get('_open_profiles')
        reuse = (getattr(self, '_writer_protocol', 1) == 2 and (opened[-1] if opened else self.profile()) == 'local-direct'
                  and len(row['payload_json']) <= 16384)
        if inputs is not None:
            def decode(raw):
                # Own the native tree in this phase. The global exact-byte
                # decoder supplies only pure digests, never its mutable tree.
                payload=json.loads(raw)
                if reuse:
                    _,sha,scope_sha=_decode_version_source(raw)
                else:sha,scope_sha=digest(payload),None
                return payload,sha,scope_sha
            # Preserve the old _document deadline before interpretation. The
            # decoder's closed-over reuse flag and its semantic functions are
            # in the key; no row authority or previous comparison is retained.
            inputs.check()
            cell=inputs._cell(('head',reuse),row['payload_json'],decode,
                decoder_identity=(decode.__code__,json.loads,digest,_decode_version_source))
            payload,sha,scope_sha=cell.value()
        elif reuse:
            payload, sha, scope_sha = _decode_version_source(row['payload_json'])
        else:
            payload = json.loads(row['payload_json'])
            sha = digest(payload)
            scope_sha = None
        expect(sha==row['payload_sha256'],'RECOVERY_REQUIRED','Immutable revision hash mismatch.')
        if row['version']==head['current_version']:
            expect(row['payload_sha256']==head['payload_sha256'] and
                   (scope_sha if reuse and 'scope' in payload else digest(payload['scope']))==head['scope_sha256'] and
                   payload['authority']==head['authority'] and payload['status']==head['status'] and
                   self._required_candidate(payload)==bool(head['required_candidate']),
                   'RECOVERY_REQUIRED','Source head and immutable revision disagree.')
        return head,payload,cell if inputs is not None else reuse

    def _manifest_ref(self,head):
        return {'kind':head['kind'],'id':head['record_id'],'version':head['current_version'],
                'payload_sha256':head['payload_sha256'],'scope_sha256':head['scope_sha256'],'authority':head['authority']}

    def _item(self,payload,*,complete=False,head=None):
        content=copy.deepcopy(payload['content'])
        if not complete:
            # Deterministic previews retain exact revision references; never summarize required rules.
            content={k:(v[:600] if isinstance(v,str) else v) for k,v in content.items() if k in {'summary','title','description','body','claim','path','result','status','next_action'}}
            if not content:content={'summary':canonical(payload['content'])[:600]}
        return {'kind':payload['kind'],'id':payload['id'],'version':payload['version'],'authority':payload['authority'],
                'status':payload['status'],'scope':payload['scope'],'content':content,
                'provenance_summary':copy.deepcopy(payload['provenance']) if complete else {k:v for k,v in payload['provenance'].items() if k in {'origin','acceptance','trust','source_ref'}},
                'evidence_refs':payload.get('evidence_refs',[]),'expansion_ref':{'kind':payload['kind'],'id':payload['id'],'version':payload['version']},
                'current':head is None or head['current_version']==payload['version']}

    def _item_field_accesses(self,payload,head):
        # Preserve _item(complete=True)'s implicit malformed-record refusal order
        # when a leaf needs the manifest, not the discarded response objects.
        payload['content']
        for key in ('kind','id','version','authority','status','scope','provenance'):
            payload[key]
        payload.get('evidence_refs',[])
        for key in ('kind','id','version'):payload[key]
        head['current_version']==payload['version']

    def _required(self,conn,scope,*,exhaustive=False,with_items=True):
        sql='SELECT * FROM pm_records'+('' if exhaustive else ' WHERE required_candidate=1')+' ORDER BY kind,record_id'
        view_inputs=getattr(conn,'read_inputs',None)
        rows=view_inputs._required_rows(sql) if view_inputs is not None else conn.execute(sql).fetchall()
        inputs = phase_inputs(conn)
        if inputs is not None: inputs.prefetch_heads([(row['kind'], row['record_id']) for row in rows])
        manifest=[];items=[]
        for row in rows:
            head,payload=(self._head(conn,row['kind'],row['record_id']) if with_items else
                          self._head_readonly(conn,row['kind'],row['record_id']))
            if not self._required_candidate(payload) or not self._scope_matches(payload['scope'],scope):continue
            if with_items:item=self._item(payload,complete=True,head=head)
            else:self._item_field_accesses(payload,head)
            conflicts=[]
            for ref in payload['provenance'].get('conflicts_with',[]):
                other,knowledge=self._head_readonly(conn,ref['kind'],ref['id'])
                if knowledge and self._required_candidate(knowledge) and self._scope_matches(knowledge['scope'],scope):conflicts.append(self._manifest_ref(other))
            if with_items:
                if conflicts:item['unresolved_conflicts']={'status':'requires_review','refs':conflicts}
                items.append(item)
            manifest.append(self._manifest_ref(head))
        required_hash=digest({'selector_version':SELECTOR_VERSION,'policy_config_hash':self.policy_hash,'records':manifest})
        return manifest,items,required_hash

    def _validate_dependencies(self,conn,refs):
        inputs = phase_inputs(conn)
        if inputs is not None: inputs.prefetch_heads([(ref['kind'], ref['id']) for ref in refs])
        result=[]
        for ref in refs:
            head,_=self._head_readonly(conn,ref['kind'],ref['id'])
            expect(head is not None and head['deleted_at_ms'] is None and head['current_version']==ref['version'] and
                   (ref.get('payload_sha256') is None or head['payload_sha256']==ref['payload_sha256']),
                   'STALE_DEPENDENCY','A named dependency changed.',{'ref':ref})
            result.append(self._manifest_ref(head))
        return result

    def _ticket(self,conn,task,context_id,*,validate=True):
        identifier(context_id,'context_id')
        inputs=phase_inputs(conn)
        row=inputs._one('SELECT * FROM pm_contexts WHERE context_id=?',(context_id,)) if inputs is not None else conn.execute('SELECT * FROM pm_contexts WHERE context_id=?',(context_id,)).fetchone()
        expect(row is not None,'REBASE_REQUIRED','Unknown or expired context ticket.')
        ticket=dict(row)
        expect(ticket['task_run_id']==task['task_run_id'],'OWNER_MISMATCH','Context belongs to another task run.')
        expect(ticket['store_epoch']==self.request['store_epoch'],'EPOCH_CHANGED','Context belongs to an older store epoch.')
        expect(ticket['context_generation']==task['context_generation'] and ticket['revoked_at_ms'] is None and ticket['expires_at_ms']>self.now()
               and ticket['scope_sha256']==task['scope_sha256'] and ticket['required_complete'] and not task['baseline_required'],
               'REBASE_REQUIRED','Task requires a fresh complete baseline.')
        expect(ticket['selector_version']==SELECTOR_VERSION and ticket['policy_config_hash']==self.policy_hash,
               'REBASE_REQUIRED','Context selection policy changed.')
        if validate:
            required,_,sha=self._required(conn,json.loads(task['scope_json']),with_items=False)
            expect(required==json.loads(ticket['required_manifest_json']) and sha==ticket['required_set_hash'],
                   'REQUIRED_SET_CHANGED','Applicable accepted knowledge changed; prepare a complete new baseline.')
            self._validate_dependencies(conn,json.loads(ticket['dependency_manifest_json']))
        return ticket

    def _provider_identity(self):
        config=self.embedding_config
        extra=self.interface.get('embeddings') or {}
        from urllib.parse import urlsplit, urlunsplit
        parsed=urlsplit(config['endpoint'])
        safe_endpoint=urlunsplit((parsed.scheme,parsed.netloc.rsplit('@',1)[-1],parsed.path,'',''))
        identity={'model_id':config['model'],'model_revision':extra.get('model_revision'),'endpoint':safe_endpoint,
                  'dimension':extra.get('dimension'),'encoding':'f32le',
                  'config_generation':digest({'model':config['model'],'endpoint':config['endpoint'],'policy':extra})}
        return identity

    def _embedding_input(self,payload):
        content=payload['content']
        if payload.get('authority')=='user_intent' and isinstance(content,dict) and isinstance(content.get('request'),dict):
            # 6.6.0: a captured request is embedded by its safe summary only, exactly
            # what its keyword mirror already exposes; the request body never leaves.
            content={'summary':content.get('summary')}
        return canonical({'kind':payload['kind'],'content':content})

    def _vector_owed(self,job,provider):
        return vector_owed(job,provider,self.L.embed_config(str(self.directory)).get('mode'))      # 8.1.0

    def _query_text(self,query):
        # 6.6.7 (F31): a search question gets its model's retrieval instruction, when it has one.
        build=getattr(self.L,'query_input',None)
        return build(query,self.embedding_config) if build is not None else query

    def _provider_embed(self,texts,identity):
        expect(self.embedding_config['mode']!='off','PROVIDER_UNAVAILABLE','Embedding provider is disabled.')
        self.fault('provider_boundary')
        values=(self.provider(texts,identity,self.remaining()) if self.provider else
                self.L.embed_texts(texts,self.embedding_config['endpoint'],identity['model_id'],timeout=self.remaining(),quiet=True))
        if values is None and not self.provider:
            # 8.1.0: no search model on this computer is not a failure that passes by itself: it is said in its own words.
            absent=getattr(self.L,'embedding_absent',None)
            expect(absent is None or not absent(self.embedding_config['endpoint'],identity['model_id']),'PROVIDER_UNAVAILABLE',MODEL_ABSENT)
            self._embedding_warm_up_if_cold()
        expect(isinstance(values,list) and len(values)==len(texts),'PROVIDER_UNAVAILABLE','Provider did not return a complete vector batch.')
        for vector in values:
            expect(isinstance(vector,(tuple,list)) and 0<len(vector)<=65536 and all(finite_f32(v) for v in vector),
                   'PROVIDER_INVALID','Provider returned an invalid vector.')
            if identity.get('dimension') is not None:expect(len(vector)==identity['dimension'],'PROVIDER_INVALID','Provider returned the wrong vector dimension.')
        return values

    def _lexical(self,conn,query,limit):
        if table_exists(conn,'mem_fts'):
            rows=[]
            for operator in ('AND','OR'):
                expression=self.L._fts_query_string(query,operator)
                if not expression:break
                # A damaged existing FTS table is an error, not an absent optional capability.
                rows=conn.execute('SELECT kind,ref_id FROM mem_fts WHERE mem_fts MATCH ? ORDER BY rank LIMIT ?',(expression,limit)).fetchall()
                if rows:break
            return [(self._kind(r['kind']),r['ref_id']) for r in rows],'available'
        expect(metadata(conn).get('pm_fts_capability')=='unavailable','RECOVERY_REQUIRED','Expected FTS table is missing; repair it explicitly.')
        words=re.findall(r'\w+',query.lower());ranked=[]
        for row in conn.execute('SELECT h.kind,h.record_id,v.payload_json FROM pm_records h JOIN pm_versions v ON v.kind=h.kind AND v.record_id=h.record_id AND v.version=h.current_version'):
            content=canonical(json.loads(row['payload_json'])['content']).lower();score=sum(word in content for word in words)
            if score:ranked.append((-score,row['kind'],row['record_id']))
        return [(k,i) for _,k,i in sorted(ranked)[:limit]],'unavailable_lexical_fallback'

    def _word_shares(self,conn,query,ranking,limit=200):
        """8.3.0: ({(kind, id): the share of the question's words the saved record holds}, how the words were looked for),
        for the ranking of memory_v830_ranking. Everyday words and single letters count only when there are no others."""
        index=load_module('pm720_checkpoint_index','memory_v72_checkpoint_index.py');every=list(dict.fromkeys(index.words_in(query)))[:200]
        words=[w for w in every if w not in index.STOP_WORDS and (len(w)>2 or any(c.isdigit() for c in w))][:60] or every[:60]
        if not table_exists(conn,'mem_fts'):
            found,status=self._lexical(conn,' '.join(words),limit)
            return {ref:1.0-place/(len(found) or 1) for place,ref in enumerate(found)},status
        texts=conn.execute('SELECT COUNT(*) FROM mem_fts').fetchone()[0]
        found=ranking.shares(conn,'mem_fts',('kind','ref_id'),words,texts,limit)
        return {(self._kind(kind),rid):share for (kind,rid),share in found.items()},'available'

    def _cursor(self,meta,task,high):
        import base64
        value={'cursor_version':1,'project_id':meta['pm_project_id'],'store_epoch':meta['pm_store_epoch'],'task_run_id':task['task_run_id'],
               'context_generation':task['context_generation'],'scope_hash':task['scope_sha256'],'selector_version':SELECTOR_VERSION,
               'last_scanned_change_id':high,'retention_floor':int(meta.get('pm_change_retention_floor',0)),'policy_config_hash':self.policy_hash}
        raw=canonical(value).encode();token=base64.urlsafe_b64encode(raw).decode().rstrip('=')
        return token+'.'+hmac.new(bytes.fromhex(meta['pm_cursor_secret']),raw,hashlib.sha256).hexdigest()

    def _parse_cursor(self,token,meta,task):
        import base64
        try:
            expect(isinstance(token,str) and len(token)<4096,'REBASE_REQUIRED','Invalid cursor.')
            encoded,signature=token.split('.');raw=base64.urlsafe_b64decode(encoded+'='*((-len(encoded))%4))
            expect(hmac.compare_digest(signature,hmac.new(bytes.fromhex(meta['pm_cursor_secret']),raw,hashlib.sha256).hexdigest()),'REBASE_REQUIRED','Cursor integrity check failed.')
            cursor=strict_loads(raw)
        except (ValueError,KeyError):raise PMError('REBASE_REQUIRED','Invalid cursor.')
        for key,expected in {'cursor_version':1,'project_id':meta['pm_project_id'],'store_epoch':meta['pm_store_epoch'],'task_run_id':task['task_run_id'],
                             'context_generation':task['context_generation'],'scope_hash':task['scope_sha256'],'selector_version':SELECTOR_VERSION,'policy_config_hash':self.policy_hash}.items():
            expect(cursor.get(key)==expected,'EPOCH_CHANGED' if key=='store_epoch' else 'REBASE_REQUIRED','Cursor binding changed.')
        expect(cursor['last_scanned_change_id']>=int(meta.get('pm_change_retention_floor',0)),'REBASE_REQUIRED','Cursor history has expired.')
        return cursor

    def _register_context(self,conn,task,required,required_hash,dependencies,high,observation,context_id=None):
        context_id=context_id or 'CTX-'+str(uuid.uuid4());now=self.now()
        ttl=(self.interface.get('context') or {}).get('ticket_ttl_hours',24)
        integer(ttl,1,168,'ticket_ttl_hours')
        self._insert(conn,'pm_contexts',{'context_id':context_id,'task_run_id':task['task_run_id'],'store_epoch':self.request['store_epoch'],
            'context_generation':task['context_generation'],'scope_json':task['scope_json'],'scope_sha256':task['scope_sha256'],
            'selector_version':SELECTOR_VERSION,'policy_config_hash':self.policy_hash,'required_manifest_json':canonical(required),'required_set_hash':required_hash,
            'dependency_manifest_json':canonical(dependencies),'snapshot_change_id':high,'continuity_observation_json':canonical(observation),
            'required_complete':1,'created_at_ms':now,'expires_at_ms':now+ttl*3600000})
        return context_id

    def _response_fits_ticket(self,response):
        # Reserve measured final-metric growth before issuing a ticket. Required material is never clipped.
        trial=copy.deepcopy(response)
        trial['metrics'].update({'elapsed_ms':999999.999999999,'guard_wait_ms':999999.999999999,'guard_hold_ms':999999.999999999})
        fitted=self.fit_response(trial)
        response['data']=fitted['data']
        if not fitted['ok']:response.update(ok=False,status=fitted['status'],error=fitted['error'],warnings=fitted['warnings'])
        return fitted['ok']

    def _continuity_observation(self,task):
        result={'available':False,'checkpoint_id':None,'payload_version':None,'revision':None,'provisional':True,
                'unfinished':None,'next_action':None,'recovery_required':bool(task['baseline_required'])}
        if not self.request.get('include_continuity',True) or not Path(self.cdb).exists():return result
        try:
            with self.connection(plane='continuity') as conn:
                self._assert_continuity(conn)
                row=conn.execute('SELECT * FROM pm_task_state WHERE task_run_id=?',(task['task_run_id'],)).fetchone()
                if not row:return result
                expect((row['host_session_key'],row['agent_id'])==(task['host_session_key'],task['agent_id']),'OWNER_MISMATCH','Continuity task owner mismatch.')
                result.update(available=True,revision=row['provisional_revision'],checkpoint_id=row['last_checkpoint_id'],recovery_required=bool(row['resume_required']))
                if row['last_checkpoint_id']:
                    checkpoint=conn.execute('SELECT payload_json FROM checkpoints WHERE checkpoint_id=?',(row['last_checkpoint_id'],)).fetchone()
                    if checkpoint:
                        payload=json.loads(checkpoint[0]);result.update(payload_version=payload.get('payload_version'),unfinished=payload.get('current_subtask'),next_action=payload.get('exact_next_action'))
        except (PMError,sqlite3.Error,OSError) as error:
            result.update(available=False,reason=getattr(error,'code','CONTINUITY_UNAVAILABLE'))
        return result

    def op_prepare_context(self,response):
        r=self.request;query=r.get('query');expect(isinstance(query,str) and 0<len(query)<=8000,message='query must be 1-8000 characters.')
        intent=r.get('intent','auto');expect(intent in {'auto','exact','conceptual','history','implementation'},message='Unknown retrieval intent.')
        refs=self._refs(r.get('exact_refs',[]),50,versions=False)
        evidence_scope=None
        if (r.get('budget') or {}).get('require_exact_tokens'):raise PMError('TOKENIZER_UNAVAILABLE','No supported exact tokenizer is installed.')
        route='direct' if refs or intent=='exact' else 'hybrid' if intent in {'conceptual','history','implementation'} or (intent=='auto' and len(query.split())>2) else 'lexical'
        query_vector=None;semantic_status='not_requested';provider_identity=self._provider_identity()
        if route=='hybrid':
            try:query_vector=self._provider_embed([self._query_text(query)],provider_identity)[0];semantic_status='available'
            except (PMError,OSError,ValueError):semantic_status='unavailable'
        for attempt in range(2):
            with self.connection() as conn:
                meta,task=self._assert_store(conn,response);self._task_active(task)
                scope=json.loads(task['scope_json'])
                evidence_scope=self._scope(r['scope'],r['project_id']) if 'scope' in r else None
                if evidence_scope:expect(self._scope_within(evidence_scope,scope),'SCOPE_MISMATCH','Evidence filter exceeds registered scope.')
                required,items,sha=self._required(conn,scope)
                high=conn.execute('SELECT COALESCE(MAX(change_id),0) FROM pm_changes').fetchone()[0]
                candidates=[];keyword_status='not_requested';rank={}
                if route=='direct':
                    if not refs:
                        candidates=[(row['kind'],row['record_id'],None) for row in conn.execute('SELECT kind,record_id FROM pm_records WHERE record_id=?',(query.strip(),))]
                    else:candidates=[(x['kind'],x['id'],x.get('version')) for x in refs]
                else:
                    lexical,keyword_status=self._lexical(conn,query,200)
                    for position,ref in enumerate(lexical):rank[ref]=rank.get(ref,0)+1/(60+position)
                    if query_vector is not None:
                        fp=digest(dict(provider_identity,dimension=len(query_vector)))
                        semantic=[]
                        for row in conn.execute('SELECT v.*,h.payload_sha256 FROM pm_vectors v JOIN pm_records h ON h.kind=v.kind AND h.record_id=v.record_id AND h.current_version=v.record_version WHERE v.provider_fingerprint=? AND h.deleted_at_ms IS NULL',(fp,)):
                            _,payload=self._head(conn,row['kind'],row['record_id'])
                            if row['input_sha256']!=digest(self._embedding_input(payload).encode()):continue
                            vec=struct.unpack('<%df'%row['dimension'],row['vector']);score=self.L._cosine(query_vector,vec)
                            if score>=self.embedding_config['vector_min_cos']:semantic.append((-score,row['kind'],row['record_id']))
                        for position,(_,k,i) in enumerate(sorted(semantic)):rank[k,i]=rank.get((k,i),0)+1/(60+position)
                    candidates=[(k,i,None) for (k,i),score in sorted(rank.items(),key=lambda x:(-x[1],x[0]))]
                relevant=[];heads={};seen={(x['kind'],x['id'],x['version']) for x in items}
                for kind,identifier_value,version in candidates:
                    head,payload=self._head(conn,kind,identifier_value,version)
                    if not payload or (kind,identifier_value,payload['version']) in seen:continue
                    if not self._scope_matches(payload['scope'],evidence_scope or scope):continue
                    if payload['status'] in {'deleted','rejected','superseded','retired','withdrawn'} and intent!='history' and version is None:continue
                    seen.add((kind,identifier_value,payload['version']));relevant.append(self._item(payload,head=head))
                    if head['current_version']==payload['version'] and head['deleted_at_ms'] is None:heads[kind,identifier_value]=self._manifest_ref(head)
                total=len(relevant);relevant=relevant[:r.get('max_records',(self.interface.get('context') or {}).get('max_optional_records',24))]
                lease=conn.execute('SELECT owner_task_run_id,fence,expires_at_ms FROM pm_leases WHERE task_id=?',(task['task_id'],)).fetchone()
                ownership=[dict(lease)] if lease and lease['owner_task_run_id'] not in {None,task['task_run_id']} and (lease['expires_at_ms'] or 0)>self.now() else []
                cursor=self._cursor(meta,task,high)
            observation=self._continuity_observation(task)
            candidate_id='CTX-'+str(uuid.uuid4())
            response['data']={'context_id':candidate_id,'mutation_context_id':candidate_id,'context_generation':task['context_generation'],
                'required_complete':True,'mutation_ready':True,'required_set_hash':sha,'selector_version':SELECTOR_VERSION,'snapshot_change_id':high,'cursor':cursor,
                'required':items,'relevant':relevant,'continuity':observation,'ownership_conflicts':ownership,
                'retrieval':{'route':route,'keyword_status':keyword_status,'semantic_status':semantic_status,'degraded':semantic_status=='unavailable' or keyword_status=='unavailable_lexical_fallback',
                    'reason':'provider unavailable or disabled' if semantic_status=='unavailable' else None,'candidate_count':len(candidates),'returned_count':len(relevant),'omitted_optional_count':total-len(relevant)}}
            if not self._response_fits_ticket(response):return response
            dependencies=[heads[x['kind'],x['id']] for x in response['data']['relevant'] if (x['kind'],x['id']) in heads]
            self.fault('prepare_snapshot_released',attempt=attempt)
            try:
                with self.connection(write=True) as conn:
                    conn.pm_authorized=True
                    _,fresh=self._assert_store(conn,response);self._task_active(fresh)
                    expect(fresh['scope_sha256']==task['scope_sha256'],'STALE_DURING_PREPARE','Task scope changed during preparation.')
                    current,_,current_sha=self._required(conn,scope)
                    expect(current==required and current_sha==sha,'STALE_DURING_PREPARE','Required knowledge changed during preparation.')
                    self._validate_dependencies(conn,dependencies)
                    self._register_context(conn,fresh,required,sha,dependencies,high,observation,candidate_id)
                    conn.execute('UPDATE pm_task_runs SET baseline_required=0 WHERE task_run_id=? AND context_generation=?',(task['task_run_id'],task['context_generation']))
                response['data']['retrieval']['returned_count']=len(response['data']['relevant'])
                response['data']['retrieval']['omitted_optional_count']=total-len(response['data']['relevant'])
                try:
                    self._ack_baseline(fresh)
                    response['data']['continuity']['recovery_required']=False
                except (PMError,sqlite3.Error,OSError):
                    response['warnings'].append({'code':'CONTINUITY_UNAVAILABLE','message':'Durable baseline is complete; continuity acknowledgment is pending.'})
                return response
            except PMError as error:
                if error.code not in {'STALE_DURING_PREPARE','STALE_DEPENDENCY'}:raise
                if attempt==1:raise PMError('STALE_DURING_PREPARE','Snapshot changed twice; retry preparation.')
        raise PMError('STALE_DURING_PREPARE','Unable to register a stable context.')

    def _redact_value(self,value):
        clean=self.L.redact_value(value)
        # 6.6.0: count newly blanked values per operation; _save_receipt reports them.
        try:added=canonical(clean).count('[REDACTED]')-canonical(value).count('[REDACTED]')
        except (TypeError,ValueError):added=0
        if added>0 and isinstance(getattr(self,'request',None),dict):
            counts=self.__dict__.setdefault('_redaction_counts',{});key=self.request.get('operation_id')
            counts[key]=counts.get(key,0)+added
        return clean

    def _mutations(self,values):
        expect(isinstance(values,list) and 1<=len(values)<=50,message='mutations must contain 1-50 items.')
        output=[];targets=set()
        for value in values:
            expect(isinstance(value,dict) and not(set(value)-{'action','kind','id','expected_version','content','status','scope','provenance','evidence_refs','supersedes','reason'}),message='Invalid mutation fields.')
            item=copy.deepcopy(value);item['kind']=self._kind(item.get('kind'))
            expect(item.get('action') in {'create','update','accept','reject','supersede','delete'},message='Unknown mutation action.')
            if item.get('id') is None:
                expect(item['action']=='create',message='Existing record ID is required.')
            else:
                identifier(item['id'],'record id');target=item['kind'],item['id']
                expect(target not in targets,message='A batch may mutate each record only once.');targets.add(target)
            integer(item.get('expected_version'),0 if item['action']=='create' else 1,2**53,'expected_version')
            if item['action']=='create':expect(item['expected_version']==0,message='Create requires expected_version=0.')
            if 'content' in item:
                expect(isinstance(item['content'],dict),message='Unknown kind-specific content fields: content must be an object.')
                # 6.6.7 (F39): name the unknown fields and the allowed ones for this kind.
                allowed=sorted(CONTENT_FIELDS[item['kind']]);unknown=sorted(str(k)[:64] for k in set(item['content'])-set(allowed))
                expect(not unknown,message='Unknown kind-specific content fields for '+item['kind']+': '+', '.join(unknown[:8])+
                       '. Allowed: '+', '.join(allowed)+'.',details={'kind':item['kind'],'unknown_fields':unknown[:20],'allowed_fields':allowed})
                content=item['content']
                for key in ('path','evidence_uri'):
                    if key in content and content[key] and not (key=='evidence_uri' and re.match(r'^(https?|urn):',str(content[key]))):content[key]=self._relative_path(content[key])
                for key in ('files_changed','changed_paths'):
                    if key in content:
                        expect(isinstance(content[key],list),message=key+' must be a list.');content[key]=[self._relative_path(v) for v in content[key]]
                if 'subject_refs' in content:content['subject_refs']=self._refs(content['subject_refs'],field='subject_refs')
                if 'related_refs' in content:content['related_refs']=self._refs(content['related_refs'],versions=False,field='related_refs')
            if 'scope' in item:item['scope']=self._scope(item['scope'],self.request.get('project_id'))
            if 'provenance' in item:expect(isinstance(item['provenance'],dict),message='provenance must be an object.')
            else:item['provenance']={}
            if 'conflicts_with' in item['provenance']:
                item['provenance']['conflicts_with']=self._refs(item['provenance']['conflicts_with'],50,field='provenance.conflicts_with')
            if 'evidence_refs' in item:expect(isinstance(item['evidence_refs'],list) and len(item['evidence_refs'])<=200,message='Invalid evidence references.')
            item['supersedes']=self._refs(item.get('supersedes',[]),50,field='supersedes')
            if item['action']=='delete':expect(isinstance(item.get('reason'),str) and item['reason'].strip(),message='Deletion requires a reason.')
            safe=copy.deepcopy(item)
            for field in ('content','provenance','evidence_refs','reason'):
                if field in safe:safe[field]=self._redact_value(safe[field])
            for field in ('subject_refs','related_refs','session_id','worktree_id','branch_ref','commit_id','path','files_changed','changed_paths'):
                if field in item.get('content',{}):safe['content'][field]=copy.deepcopy(item['content'][field])
            for field in ('content_hash','evidence_sha256'):
                if field in item.get('content',{}):
                    value=item['content'][field]
                    expect(value is None or isinstance(value,str) and re.fullmatch(r'(?:sha256:)?[0-9a-fA-F]{64}',value),message=field+' must be a SHA-256 digest.')
                    safe['content'][field]=value
            if 'conflicts_with' in item['provenance']:safe['provenance']['conflicts_with']=copy.deepcopy(item['provenance']['conflicts_with'])
            if item['kind']=='wording' and (item.get('status')=='approved' or item['action']=='accept'):
                expect(safe.get('content')==item.get('content'),message='Approved wording contains a secret; review and provide safe exact wording.')
            approval=None
            if self.approval_attestor:
                approval=self.approval_attestor(copy.deepcopy(item),copy.deepcopy(self._actor()))
                if approval is not None:expect(isinstance(approval,dict) and approval.get('approved') is True and approval.get('actor') and approval.get('source_ref'),message='Adapter approval attestation must be attributable.')
            output.append((safe,approval))
        return output

    def _payload_for(self,item,old,task,approval):
        kind=item['kind'];action=item['action'];default={'decision':'proposed','constraint':'proposed','task':'pending','step':'recorded','artifact':'registered','implementation':'claimed','verification':'inconclusive','wording':'draft'}
        content=copy.deepcopy(old['content'] if old else {});content.update(item.get('content',{}))
        scope=item.get('scope') or (old['scope'] if old else json.loads(task['scope_json']))
        expect(self._scope_within(scope,json.loads(task['scope_json'])),'SCOPE_MISMATCH','Mutation exceeds the prepared task scope.')
        status=item.get('status',old['status'] if old else default[kind])
        if action=='accept':
            expect(kind in {'decision','constraint','wording'},message='This record kind cannot be accepted.')
            status='approved' if kind=='wording' else 'accepted'
        elif action=='reject':
            expect(kind in {'decision','constraint','wording'},message='This record kind cannot be rejected.')
            status='retired' if kind=='wording' else 'rejected'
        elif action in {'delete','supersede'}:status='deleted' if action=='delete' else 'superseded'
        if kind=='task':expect(isinstance(status,str) and 0<len(status)<=64,message='Task status must be 1-64 characters.')
        else:expect(status in STATUS[kind],message='Invalid record status.')
        required_fields={'decision':['summary','body'],'constraint':['summary','body'],'task':['summary'],'step':['summary'],
                         'artifact':['path'],'implementation':['summary','claim'],'verification':['summary','method','result','observed_at'],
                         'wording':['title','body']}[kind]
        for field in required_fields:expect(isinstance(content.get(field),str) and bool(content[field].strip()),message=kind+'.'+field+' is required.')
        if kind=='verification':
            expect(bool(content.get('subject_refs')) and isinstance(content.get('environment'),dict) and bool(content.get('evidence_uri') or content.get('evidence_sha256')),
                   message='Verification requires exact subjects, environment and attributable evidence.')
            try:datetime.fromisoformat(content['observed_at'].replace('Z','+00:00'))
            except ValueError:raise PMError('VALIDATION_ERROR','Invalid verification observation timestamp.')
        operative=bool(old and old['authority'] in {'accepted','legacy_operative','approved_wording'} and old['status'] not in {'deleted','superseded','retired','rejected'})
        accepting=status in {'accepted','approved'} and kind in {'decision','constraint','wording'}
        expect(not (operative or accepting) or approval is not None,'VALIDATION_ERROR','Changing or accepting operative knowledge requires attributable approval; create a proposed successor instead.')
        provenance=copy.deepcopy(item.get('provenance') or {'origin':'agent_claim'})
        provenance['trust']='adapter_attested' if approval else 'caller_claimed'
        provenance['acceptance']='attested' if approval else 'unverified'
        if approval:provenance['approval_attestation']=approval
        else:provenance.pop('approval_attestation',None)
        authority=('approved_wording' if kind=='wording' and status=='approved' else 'accepted' if kind in {'decision','constraint'} and status=='accepted' else
                   'verification_evidence' if kind=='verification' else 'provisional' if kind in {'decision','constraint','implementation'} else 'reference')
        result={'kind':kind,'id':item.get('id') or str(uuid.uuid4()),'version':old['version']+1 if old else 1,'status':status,'authority':authority,
                'scope':scope,'content':content,'provenance':provenance,'evidence_refs':item.get('evidence_refs',old.get('evidence_refs',[]) if old else []),
                'supersedes':item.get('supersedes',[]),'created_at':self._timestamp()}
        if old and 'legacy' in old:result['legacy']=old['legacy']
        if item.get('reason'):result['reason']=item['reason']
        return result

    def _mirror(self,conn,payload):
        kind=payload['kind']
        if kind not in LEGACY:return
        table,key=LEGACY[kind];content=payload['content'];ref=payload['id'];now=self._timestamp()
        if kind=='artifact' and payload['status']=='deleted':conn.execute('DELETE FROM artifacts WHERE artifact_id=?',(ref,));return
        tags=content.get('tags','');tags=canonical(tags) if not isinstance(tags,str) else tags
        if kind=='task':values={key:ref,'summary':content['summary'],'status':payload['status'],'updated_ts':now,'tags':tags}
        elif kind=='decision':values={key:ref,'summary':content['summary'],'status':'rejected' if payload['status']=='deleted' else payload['status'],'rationale':content.get('rationale',''),'updated_ts':now,'tags':tags}
        elif kind=='artifact':values={key:ref,'path':content['path'],'description':content.get('description',''),'updated_ts':now,'tags':tags}
        else:
            run=conn.execute('SELECT durable_session_id FROM pm_task_runs WHERE task_run_id=?',(self.request.get('task_run_id'),)).fetchone()
            session=run[0] if run else content.get('session_id')
            expect(session and content.get('session_id',session)==session,'OWNER_MISMATCH','Step session must belong to the current task run.')
            values={key:ref,'ts':now,'session_id':session,'type':content.get('type','note'),'summary':content['summary'],'details':content.get('details',''),
                    'files_changed':canonical(content.get('files_changed',[])),'tags':tags}
        columns=list(values)
        conn.execute('INSERT INTO '+table+'('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+') ON CONFLICT('+key+') DO UPDATE SET '+','.join(k+'=excluded.'+k for k in columns if k!=key),tuple(values.values()))

    def _keyword(self,conn,payload,*,replace=True):
        if payload.get('authority')=='user_intent':
            payload=copy.deepcopy(payload);payload['content']={'summary':payload['content']['summary']}
        if not table_exists(conn,'mem_fts'):
            expect(metadata(conn).get('pm_fts_capability')=='unavailable','RECOVERY_REQUIRED','FTS is missing; explicit repair is required.');return
        kind=payload['kind'];legacy_kind=LEGACY.get(kind,(kind,None))[0]
        # A full rebuild has already emptied the table inside this transaction.
        # Per-row deletion there would repeatedly scan the growing FTS table.
        if replace:conn.execute('DELETE FROM mem_fts WHERE kind IN (?,?) AND ref_id=?',(kind,legacy_kind,payload['id']))
        if payload['status']=='deleted':return
        content=payload['content']
        conn.execute('INSERT INTO mem_fts(kind,ref_id,summary,details,tags,extra) VALUES(?,?,?,?,?,?)',
                     (kind,payload['id'],content.get('summary') or content.get('title') or content.get('description',''),canonical(content),canonical(content.get('tags',[])),canonical(payload['scope'])))

    def op_commit_memory(self,response):
        return self._commit_memory(response)

    def _commit_memory(self,response,operation='commit_memory',promotion=None):
        r=self.request
        # A committed operation is replayed before revisiting mutable filesystem observations.
        with self.connection() as conn:
            replay=self._receipt(conn,operation)
            if replay:return replay
            self._assert_store(conn,response)
        mutations=self._mutations(r.get('items') if promotion else r.get('mutations'));dependencies=self._refs(r.get('dependencies',[]),field='dependencies');identifier(r.get('context_id'),'context_id')
        if promotion:dependencies+=promotion['source_refs']
        expect(r.get('wait_for','saved') in {'saved','follow_up'},message='Invalid wait_for.')
        continuity_update=r.get('continuity_update',{})
        expect(isinstance(continuity_update,dict) and not(set(continuity_update)-{'checkpoint','checkpoint_id'}) and len(continuity_update)<=1,message='continuity_update accepts one checkpoint payload or checkpoint_id reference.')
        if 'checkpoint' in continuity_update:continuity_update={'checkpoint':self._checkpoint_payload(continuity_update['checkpoint'])}
        if 'checkpoint_id' in continuity_update:identifier(continuity_update['checkpoint_id'],'checkpoint_id')
        expect(len(canonical(continuity_update).encode())<=65536,message='Continuity update exceeds 64 KiB.')
        provider_identity=self._provider_identity()
        with self.connection(write=True,semantic=True) as conn:
            conn.pm_authorized=True
            replay=self._receipt(conn,operation)
            if replay:return replay
            meta,task=self._assert_store(conn,response);self._task_active(task);self._clock_check(conn);self._lease_check(conn,task)
            if 'checkpoint' in continuity_update:
                expect(continuity_update['checkpoint']['scope']==json.loads(task['scope_json']),'SCOPE_MISMATCH','Delivered checkpoint scope must match its source task.')
            # Target compare-and-swap gives a precise stale-record diagnosis before dependency checks.
            prepared=[];targets=set()
            for item,approval in mutations:
                head,old=self._head(conn,item['kind'],item['id']) if item.get('id') else (None,None)
                expect((head['current_version'] if head else 0)==item['expected_version'],'STALE_RECORD','Target version changed.',{'kind':item['kind'],'id':item.get('id'),'expected_version':item['expected_version'],'current_version':head['current_version'] if head else 0})
                payload=self._payload_for(item,old,task,approval);prepared.append((payload,old,item['action'],approval));targets.add((payload['kind'],payload['id']))
            ticket=self._ticket(conn,task,r['context_id']);extra=self._validate_dependencies(conn,dependencies)
            for payload,old,action,approval in list(prepared):
                for predecessor in payload['supersedes']:
                    ref=predecessor['kind'],predecessor['id']
                    expect(ref not in targets and ref!=(payload['kind'],payload['id']),message='Duplicate, cyclic or self supersession.')
                    phead,previous=self._head(conn,*ref)
                    expect(previous is not None and phead['current_version']==predecessor['version'],'STALE_RECORD','Supersession predecessor changed.')
                    expect(payload['status'] in {'accepted','approved'} and approval is not None,message='Supersession requires an approved successor.')
                    expect(previous['scope']==payload['scope'],'SCOPE_MISMATCH','Supersession scopes must match; independent policy requires a separate authorized transition.')
                    pending=list(previous.get('supersedes',[]));visited=set()
                    while pending:
                        link=pending.pop();key=link['kind'],link['id'];expect(key!=(payload['kind'],payload['id']),message='Supersession cycle.')
                        if key in visited:continue
                        visited.add(key);_,ancestor=self._head(conn,*key,link['version'])
                        if ancestor:pending.extend(ancestor.get('supersedes',[]))
                    retired=copy.deepcopy(previous);retired.update(version=previous['version']+1,status='superseded',authority='reference',created_at=self._timestamp())
                    retired['provenance']=dict(retired['provenance'],approval_attestation=approval,trust='adapter_attested',superseded_by={'kind':payload['kind'],'id':payload['id'],'version':payload['version']})
                    prepared.append((retired,previous,'supersede',approval));targets.add(ref)
            if promotion:
                for item,_ in mutations:
                    key=digest(item)
                    expect(not conn.execute('SELECT 1 FROM checkpoint_promotions WHERE checkpoint_id=? AND item_key=?',(promotion['checkpoint_id'],key)).fetchone(),'ALREADY_PROMOTED','This checkpoint item was already promoted.')
            response['data']={'records':[]}
            validation={'required_manifest':json.loads(ticket['required_manifest_json']),'dependencies':json.loads(ticket['dependency_manifest_json'])+extra,
                        'scope':json.loads(task['scope_json']),'selector_version':SELECTOR_VERSION,'policy_config_hash':self.policy_hash,'task_fence':r.get('task_fence')}
            receipt=self._save_receipt(conn,operation,response,validation)
            jobs=[];ordinal=0
            for payload,old,action,approval in prepared:
                self.fault('source_write',ordinal=ordinal)
                sha=self._write_version(conn,payload,self._actor(),r['operation_id']);self.fault('after_source_write',ordinal=ordinal)
                impact=self._required_candidate(payload) or bool(old and self._required_candidate(old))
                event_action={'create':'created','update':'updated','accept':'accepted','reject':'rejected','delete':'deleted','supersede':'superseded'}[action]
                if old and old['scope']!=payload['scope']:event_action='scope_changed'
                high=self._event(conn,receipt,ordinal,event_action,payload['kind'],payload['id'],payload['version'],old['scope'] if old else None,payload['scope'],impact,
                                 {'supersedes':payload['supersedes'],'reason':payload.get('reason')});ordinal+=1
                response['data']['records'].append({'kind':payload['kind'],'id':payload['id'],'version':payload['version'],'payload_sha256':sha,'authority':payload['authority'],'status':payload['status']})
                if payload['status'] not in {'deleted','superseded'}:
                    text=self._embedding_input(payload)
                    target={'kind':payload['kind'],'id':payload['id'],'version':payload['version'],'input_sha256':digest(text.encode()),'provider':provider_identity}
                    blocked=self.embedding_config['mode']=='off' or (self.interface.get('jobs') or {}).get('enabled',True) is False
                    jobs.append(self._enqueue(conn,receipt,'embedding',target,{'text':text},state='blocked' if blocked else 'queued'))
            if promotion:
                for (item,_),created in zip(mutations,response['data']['records']):
                    self._insert(conn,'checkpoint_promotions',{'checkpoint_id':promotion['checkpoint_id'],'item_key':digest(item),'kind':created['kind'],'ref_id':created['id'],'promoted_ts':self._timestamp()})
            self.fault('after_events')
            # New kinds must also invalidate the legacy projection revision.
            self.L._mark_index_dirty(conn,'v6.1:source_commit')
            jobs.append(self._enqueue(conn,receipt,'projection_refresh',{'target':'INDEX.md'},{'revision':self.L._index_projection_state(conn)['source_revision']}))
            jobs.append(self._task_delivery(conn,receipt,task,'source_commit',{'durable_receipt_id':receipt,'continuity_update':continuity_update,**({'promotion_checkpoint_id':promotion['checkpoint_id']} if promotion else {})}))
            self.fault('after_jobs');self._lease_check(conn,task)
            response['data']['snapshot_change_id']=high
            response['status']='saved_pending_enrichment';response['follow_up']={'job_ids':jobs,'state':'pending','worker_state':'not_started'}
            self._finish_receipt(conn,response)
        if r.get('wait_for')=='follow_up':self._wait_for_jobs(response)
        return response

    def _assert_continuity(self,conn):
        meta=metadata(conn,'continuity')
        supported=str(getattr(self,'_supported_continuity_schema',CONTINUITY_VERSION))
        state='foundation_only' if getattr(self,'_writer_protocol',1)==2 else 'ready'
        expect(meta.get('schema_version')==supported and meta.get('pm_migration_state')==state,'RECOVERY_REQUIRED','Continuity migration is incomplete.')
        expect(meta.get('pm_project_id')==self.request.get('project_id'),'SCOPE_MISMATCH','Continuity project mismatch.')
        expect(meta.get('pm_store_epoch')==self.request.get('store_epoch'),'EPOCH_CHANGED','Continuity restore epoch mismatch.')
        return meta

    def op_expand_records(self,response):
        r=self.request;refs=self._refs(r.get('refs'),50,sections=True)
        if (r.get('budget') or {}).get('require_exact_tokens'):raise PMError('TOKENIZER_UNAVAILABLE','No supported exact tokenizer is installed.')
        with self.connection() as conn:
            meta,task=self._assert_store(conn,response);ticket=self._ticket(conn,task,r.get('context_id'));scope=json.loads(task['scope_json'])
            required=json.loads(ticket['required_manifest_json']);dependencies=json.loads(ticket['dependency_manifest_json']);result=[]
            for ref in refs:
                head,payload=self._head(conn,ref['kind'],ref['id'],ref['version'])
                item={'ref':ref,'status':'missing'}
                if payload:
                    if not self._scope_matches(payload['scope'],scope):item['status']='denied'
                    else:
                        item.update(status='tombstoned' if payload['status']=='deleted' else 'historical' if head['current_version']!=ref['version'] else 'current',record=self._item(payload,complete=True,head=head))
                        sections=ref.get('sections',['content','provenance','evidence'])
                        if 'history' in sections:
                            item['history']=[{'version':v['version'],'payload_sha256':v['payload_sha256'],'created_at':self._timestamp(v['created_at_ms'])} for v in conn.execute('SELECT version,payload_sha256,created_at_ms FROM pm_versions WHERE kind=? AND record_id=? ORDER BY version',(ref['kind'],ref['id']))]
                        if item['status']=='current':
                            manifest=self._manifest_ref(head)
                            if manifest not in dependencies:dependencies.append(manifest)
                result.append(item)
            high=conn.execute('SELECT COALESCE(MAX(change_id),0) FROM pm_changes').fetchone()[0];cursor=self._cursor(meta,task,high)
        context_id='CTX-'+str(uuid.uuid4())
        response['data']={'records':result,'context_id':context_id,'mutation_context_id':context_id,'required_complete':True,'mutation_ready':True,'context_generation':task['context_generation'],'cursor':cursor,'superset_of':r['context_id']}
        if not self._response_fits_ticket(response):return response
        self.fault('expand_snapshot_released')
        with self.connection(write=True) as conn:
            conn.pm_authorized=True;_,fresh=self._assert_store(conn,response);self._ticket(conn,fresh,r['context_id']);self._validate_dependencies(conn,dependencies)
            self._register_context(conn,fresh,required,ticket['required_set_hash'],dependencies,high,json.loads(ticket['continuity_observation_json']),context_id)
        return response

    def op_memory_changes(self,response):
        r=self.request;integer(r.get('max_events',100),1,1000,'max_events')
        if (r.get('budget') or {}).get('require_exact_tokens'):raise PMError('TOKENIZER_UNAVAILABLE','No supported exact tokenizer is installed.')
        try:
            with self.connection() as conn:
                meta,task=self._assert_store(conn,response);scope=json.loads(task['scope_json']);cursor=self._parse_cursor(r.get('cursor'),meta,task)
                expect(not task['baseline_required'],'REBASE_REQUIRED','Task baseline was reset.')
                high=conn.execute('SELECT COALESCE(MAX(change_id),0) FROM pm_changes').fetchone()[0]
                expect(cursor['last_scanned_change_id']<=high,'REBASE_REQUIRED','Cursor is ahead of retained history.')
                ticket=self._ticket(conn,task,r.get('context_id'),validate=False) if r.get('context_id') else None
                last=cursor['last_scanned_change_id'];changes=[];rebaseline=ticket is None
                if ticket:
                    try:self._ticket(conn,task,r['context_id'])
                    except PMError as error:
                        if error.code not in {'REQUIRED_SET_CHANGED','STALE_DEPENDENCY','REBASE_REQUIRED'}:raise
                        rebaseline=True
                groups=conn.execute('SELECT receipt_id,MAX(change_id) AS tail FROM pm_changes WHERE change_id>? AND change_id<=? GROUP BY receipt_id ORDER BY MIN(change_id) LIMIT ?',
                                    (last,high,r.get('max_events',100))).fetchall()
                for group in groups:
                    events=conn.execute('SELECT e.*,c.operation_id FROM pm_changes e JOIN pm_commits c ON c.receipt_id=e.receipt_id WHERE e.receipt_id=? AND e.change_id>? AND e.change_id<=? ORDER BY e.change_id',
                                        (group['receipt_id'],last,high)).fetchall()
                    matching=[]
                    for event in events:
                        before=json.loads(event['before_scope_json']) if event['before_scope_json'] else None
                        after=json.loads(event['after_scope_json']) if event['after_scope_json'] else None
                        relevant=(before is None and after is None) or (before is not None and self._scope_matches(before,scope)) or (after is not None and self._scope_matches(after,scope))
                        if relevant:
                            matching.append({'sequence':event['change_id'],'receipt_id':event['receipt_id'],'operation_id':event['operation_id'],'action':event['action'],
                                             'kind':event['kind'],'id':event['record_id'],'version':event['record_version'],'before_scope':before,'after_scope':after,
                                             'required_context_impact':bool(event['required_impact']),'details':json.loads(event['event_json'])})
                    if changes and len(changes)+len(matching)>r.get('max_events',100):break
                    changes.extend(matching);last=group['tail']
                next_cursor=self._cursor(meta,task,last)
                response['data']={'changes':changes,'next_cursor':next_cursor,'has_more':last<high,'snapshot_change_id':high,'last_scanned_change_id':last,
                                  'rebaseline_required':rebaseline,'context_id':None if rebaseline else r['context_id'],'mutation_ready':not rebaseline}
        except PMError as error:
            if r.get('baseline_if_needed') and error.code in {'REBASE_REQUIRED','REQUIRED_SET_CHANGED','STALE_DEPENDENCY'}:
                saved=self.request;self.request=dict(r,query=r.get('query','Resume this task safely'),baseline=True)
                try:return self.op_prepare_context(response)
                finally:self.request=saved
            raise
        if response['data']['rebaseline_required'] and r.get('baseline_if_needed'):
            saved=self.request;self.request=dict(r,query=r.get('query','Resume this task safely'),baseline=True)
            try:return self.op_prepare_context(response)
            finally:self.request=saved
        # An operation group is indivisible; budget overflow requests a complete rebaseline.
        self._response_fits_ticket(response)
        return response

    def _trace_worker(self,event,job=None,**details):
        """Bounded audit telemetry, not model-visible context or persisted truth.

        The measurement caller collects this after execute() returns. No logging
        callback or filesystem/network I/O runs while a database is owned.
        """
        if len(self.last_worker_trace)>=8192:
            self.metrics['worker_trace_dropped']=self.metrics.get('worker_trace_dropped',0)+1
            return
        now=time.monotonic();original=self.worker_cleanup_deadline or self.deadline
        item={'event':event,'request_id':self.request.get('request_id'),
              'operation_id':self.request.get('operation_id'),'store_epoch':self.request.get('store_epoch'),
              'elapsed_ms':(now-getattr(self,'worker_trace_started',now))*1000,
              'processing_remaining_ms':max(0,self.deadline-now)*1000,
              'original_remaining_ms':max(0,original-now)*1000,**details}
        if job:
            item.update({k:job.get(k) for k in ('job_id','receipt_id','kind','claim_generation','claim_owner','claim_expires_at_ms','attempts')})
        self.last_worker_trace.append(item)

    def _worker_admission_seconds(self,kind=None,acquisition=0.0):
        # These are capacity floors, not enlarged timeouts or lease changes.
        # Check them again *after* acquiring/copying the database, not only
        # before a possibly expensive guard wait. Provider work remains bounded
        # by the shortened processing deadline; cleanup uses only the original.
        offline=self.profile()=='offline-copy'
        floor=(1.0 if kind in (None,'embedding') else 1.5) if offline else .30
        stages={'embedding':2,'projection_refresh':5,'continuity_delivery':4}.get(kind,2)
        observed=max(self.worker_storage_cost,acquisition)
        return max(floor,observed*(stages+1))

    # 6.6.6 (W14, W17): the time an embedding needs before it is claimed while the local
    # model is known to be unloaded. A cold load took 4.6-5.2 s on the slowest supported PC
    # (Windows on ARM), and a request that gives up during the load makes Ollama abort it,
    # so a short call would only burn an attempt and leave the model cold. After this process
    # has seen a cold load, its own measurement replaces the default.
    EMBEDDING_COLD_SECONDS=8.0

    def _embedding_admission(self):
        """(seconds, model_state) an embedding needs; never runs inside a transaction."""
        base=self._worker_admission_seconds('embedding')
        if self.provider is not None or self.embedding_config.get('mode')=='off' or not hasattr(self.L,'embedding_model_state'):
            return base,'unchecked'
        try:state,seen=self.L.embedding_model_state(self.embedding_config['endpoint'],self.embedding_config['model'])
        except Exception:return base,'unknown'
        if state=='warm':
            # A loaded model still needs its own observed call time (0.3-0.6 s on the
            # slowest PC, where a 1 s housekeeping run used to lose to it).
            call=seen.get('call_seconds')
            return (max(base,3*call) if call else base),state
        if state!='cold':return base,state
        observed=seen.get('load_seconds')
        cold=min(2*self.EMBEDDING_COLD_SECONDS,max(2.0,1.5*observed+1.0)) if observed else self.EMBEDDING_COLD_SECONDS
        return max(base,cold),'cold'

    def _embedding_warm_up_if_cold(self):
        """Start a background model load when Ollama reports the model unloaded (no text sent)."""
        if self.provider is not None or self.embedding_config.get('mode')=='off' or not hasattr(self.L,'embed_warm_up'):return False
        try:
            state,_=self.L.embedding_model_state(self.embedding_config['endpoint'],self.embedding_config['model'])
            return state=='cold' and self.L.embed_warm_up(self.embedding_config['endpoint'],self.embedding_config['model'])
        except Exception:return False

    def _offline_poll_has_work(self,job_ids,receipt_id):
        """Cheap guarded observation, never an authority to claim a job.

        The write transaction still repeats selection, clock/epoch checks and
        the global slot predicate after this snapshot is released. An empty or
        slot-blocked poll need not copy/publish an entire offline database.
        """
        with self.connection() as conn:
            self._assert_store(conn,self.envelope(self.request),task=False)
            now=self._clock_validate(conn)
            parameters=[now,now]
            where="((state IN ('queued','retry_wait') AND available_at_ms<=?) OR (state='running' AND claim_expires_at_ms<=?))"
            if job_ids is not None:
                if not job_ids:return False
                where+=' AND job_id IN ('+','.join('?' for _ in job_ids)+')';parameters+=list(job_ids)
            if receipt_id is not None:
                where+=' AND receipt_id=?';parameters.append(receipt_id)
            candidates=conn.execute('SELECT kind,attempts,max_attempts FROM pm_jobs WHERE '+where+
                                    ' ORDER BY created_at_ms,job_id LIMIT 100',parameters).fetchall()
            parallel=(self.interface.get('jobs') or {}).get('embedding_parallelism',1)
            integer(parallel,1,2,'embedding_parallelism')
            running=conn.execute("SELECT COUNT(*) FROM pm_jobs WHERE kind='embedding' AND state='running' AND claim_expires_at_ms>?",(now,)).fetchone()[0]
            return any(row['attempts']>=row['max_attempts'] or row['kind']!='embedding' or
                       self.embedding_config['mode']=='off' or running<parallel for row in candidates)

    def _claim_job(self,worker_id,job_ids=None,receipt_id=None):
        # Empty polling performs no control write or offline publication. This
        # transaction contains only DML, so total_changes detects every effect.
        if self.profile()=='offline-copy':
            if not self._offline_poll_has_work(job_ids,receipt_id):
                self.metrics['empty_offline_polls']=self.metrics.get('empty_offline_polls',0)+1
                return None
            self.fault('job_poll_preflight',receipt_id=receipt_id,job_ids=job_ids)
        # 6.6.6: what an embedding needs is observed before the store is owned (no network
        # I/O inside a transaction); a model known to be unloaded needs time to load.
        admission=self._embedding_admission() if self.worker_progress is not None else None
        claim_started=time.monotonic()
        with self.connection(write=True,publish_unchanged=False) as conn:
            conn.pm_authorized=True;self._assert_store(conn,self.envelope(self.request),task=False);now=self._clock_validate(conn)
            if self.worker_progress is not None:
                acquisition=time.monotonic()-claim_started
                if self.deadline-time.monotonic()<self._worker_admission_seconds(acquisition=acquisition):
                    self.worker_progress['stop_reason']='deadline_budget'
                    self._trace_worker('admission_refused_after_acquisition',acquisition_ms=acquisition*1000)
                    return None
            parameters=[now,now];where="((state IN ('queued','retry_wait') AND available_at_ms<=?) OR (state='running' AND claim_expires_at_ms<=?))"
            if job_ids is not None:
                if not job_ids:return None
                where+=' AND job_id IN ('+','.join('?' for _ in job_ids)+')';parameters+=list(job_ids)
            if receipt_id is not None:
                where+=' AND receipt_id=?';parameters.append(receipt_id)
            candidates=conn.execute('SELECT * FROM pm_jobs WHERE '+where+' ORDER BY created_at_ms,job_id LIMIT 100',parameters).fetchall()
            parallel=(self.interface.get('jobs') or {}).get('embedding_parallelism',1);integer(parallel,1,2,'embedding_parallelism')
            selected=None;waiting=None
            for candidate in candidates:
                if candidate['attempts']>=candidate['max_attempts']:
                    conn.execute("UPDATE pm_jobs SET state='failed',last_error_json=?,updated_at_ms=? WHERE job_id=?",(canonical({'code':'ATTEMPTS_EXHAUSTED'}),now,candidate['job_id']));continue
                if candidate['kind']=='embedding':
                    if self.embedding_config['mode']=='off':
                        conn.execute("UPDATE pm_jobs SET state='blocked',last_error_json=?,updated_at_ms=? WHERE job_id=?",(canonical({'code':'PROVIDER_DISABLED'}),now,candidate['job_id']));continue
                    running=conn.execute("SELECT COUNT(*) FROM pm_jobs WHERE kind='embedding' AND state='running' AND claim_expires_at_ms>?",(now,)).fetchone()[0]
                    if running>=parallel:
                        # 6.6.6 (W17): say which claim holds the embedding slot and until when,
                        # instead of reporting that nothing was due.
                        if waiting is None:
                            holder=conn.execute("SELECT job_id,claim_expires_at_ms FROM pm_jobs WHERE kind='embedding' AND state='running' AND claim_expires_at_ms>? "
                                                "ORDER BY claim_expires_at_ms,job_id LIMIT 1",(now,)).fetchone()
                            waiting={'reason':'embedding_slot_busy','job_id':candidate['job_id'],
                                     'slot_job_id':holder['job_id'] if holder else None,
                                     'slot_claim_expires_at_ms':holder['claim_expires_at_ms'] if holder else None}
                        continue
                    if admission is not None and self.deadline-time.monotonic()<admission[0]:
                        # 6.6.6 (W14): left queued, unclaimed and with its attempts unchanged, for a
                        # call with time to load the model (request_complete, jobs_run); other kinds go on.
                        if waiting is None:
                            waiting={'reason':'embedding_model_loading','job_id':candidate['job_id'],'model_state':admission[1],
                                     'required_ms':int(admission[0]*1000),'remaining_ms':int(max(0,self.deadline-time.monotonic())*1000)}
                        continue
                if self.worker_progress is not None:
                    required=self._worker_admission_seconds(candidate['kind'],time.monotonic()-claim_started)
                    if self.deadline-time.monotonic()<required:
                        self.worker_progress['stop_reason']='deadline_budget'
                        self._trace_worker('admission_refused',dict(candidate),minimum_processing_ms=required*1000)
                        return None
                selected=dict(candidate);break
            if selected is None:
                if waiting is not None and self.worker_progress is not None:self.worker_progress['embedding_wait']=waiting
                if conn.total_changes:self._clock_check(conn)
                return None
            return self._claim_selected_job_in_transaction(conn,selected,worker_id,now)

    def _claim_selected_job_in_transaction(self,conn,selected,worker_id,now,track=True):
        # Capture deterministic preflight data under this same snapshot.
        # All source/config/claim predicates are checked again at publication.
        # This removes redundant full offline snapshots, not validation.
        if selected['kind']=='embedding':
            identity=self._provider_identity();current=self._embedding_current(conn,selected,identity)
            target=json.loads(selected['target_json'])
            selected['_embedding_preflight']={'identity':identity,'current':current,
                'existing':self._existing_vector(conn,target,identity) if current else None}
        elif selected['kind']=='continuity_delivery':
            task=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',
                (json.loads(selected['payload_json'])['task_run_id'],)).fetchone()
            selected['_delivery_coordination']=dict(task) if task else {}
        self._clock_check(conn)
        if not track and self.deadline-time.monotonic()<self._worker_admission_seconds(selected['kind'],time.monotonic()-conn.pm_storage_started):
            return None
        lifetime=120000
        if selected['kind']=='embedding':
            # 6.6.6 (W17): an embedding claim outlives its worker's whole budget by at most 30 s.
            # It used to hold the single embedding slot for 120 s whatever the budget, so a
            # short call that could not release its claim blocked every other embedding.
            budget=max(0.0,(self.worker_cleanup_deadline or self.deadline)-time.monotonic())
            lifetime=min(120000,int(budget*1000)+30000)
        selected.update(state='running',claim_owner=worker_id,claim_token=secrets.token_hex(24),claim_generation=selected['claim_generation']+1,
                        claim_expires_at_ms=now+lifetime,attempts=selected['attempts']+1,updated_at_ms=now)
        conn.execute("UPDATE pm_jobs SET state='running',claim_owner=?,claim_token=?,claim_generation=?,claim_expires_at_ms=?,attempts=?,updated_at_ms=? WHERE job_id=?",
                      tuple(selected[k] for k in ('claim_owner','claim_token','claim_generation','claim_expires_at_ms','attempts','updated_at_ms','job_id')))
        # Keep identity even when the commit's observer fails before return.
        if track and self.worker_progress is not None:self.worker_progress['active_claim']=selected
        return selected

    def _job_claim_current(self,conn,job):
        row=conn.execute('SELECT * FROM pm_jobs WHERE job_id=?',(job['job_id'],)).fetchone()
        return bool(row and row['state']=='running' and row['store_epoch']==job['store_epoch'] and row['claim_token']==job['claim_token'] and
                    row['claim_generation']==job['claim_generation'] and row['claim_expires_at_ms']>self.now())

    def _finish_job(self,conn,job,state,result=None,error=None):
        if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
        now=self.now();available=now
        if state=='retry_wait' and waits_for_the_model(error):
            # 8.1.0: without a search model on this computer the vector is owed, not failed: no try is used up, and it is
            # asked for again every ten minutes at most, so it is made once the model is there.
            available=now+600000
            conn.execute('UPDATE pm_jobs SET attempts=? WHERE job_id=?',(max(0,job['attempts']-1),job['job_id']))
        elif state=='retry_wait':
            if job['attempts']>=job['max_attempts']:state='failed'
            else:available=now+min(600,[1,5,30,120][min(job['attempts']-1,3)])*1000+secrets.randbelow(251)
        # Keep bounded previous failures with the job; source receipts remain indefinitely.
        history=[]
        if job.get('result_json'):
            try:history=json.loads(job['result_json']).get('attempt_errors',[])
            except (ValueError,AttributeError):pass
        if error:history=(history+[{'attempt':job['attempts'],'at':self._timestamp(),'error':self._redact_value(error)}])[-5:]
        output=dict(result or {},attempt_errors=history)
        conn.execute('UPDATE pm_jobs SET state=?,available_at_ms=?,last_error_json=?,result_json=?,claim_owner=NULL,claim_token=NULL,claim_expires_at_ms=NULL,updated_at_ms=? WHERE job_id=?',
                     (state,available,canonical(self._redact_value(error)) if error else None,canonical(output),now,job['job_id']))
        return {'job_id':job['job_id'],'receipt_id':job['receipt_id'],'kind':job['kind'],'state':state,
                'attempts':job['attempts'],'available_at_ms':available,'claim_generation':job['claim_generation'],'result':output}

    def _embedding_current(self,conn,job,identity):
        target=json.loads(job['target_json']);head,payload=self._head(conn,target['kind'],target['id'])
        version_ok=bool(head and head['current_version']==target['version'])
        if head and payload and payload.get('authority')=='user_intent':
            # 6.6.0: a request's later versions (plan, progress, completion) keep its
            # summary, and only the summary is embedded; the input hash decides.
            version_ok=head['current_version']>=target['version']
        return bool(self.embedding_config['mode']!='off' and head and payload and head['deleted_at_ms'] is None and version_ok and
                    digest(self._embedding_input(payload).encode())==target['input_sha256'] and target['provider']==identity and
                    metadata(conn)['pm_store_epoch']==job['store_epoch'])


    def _publish_vector(self,conn,values):
        keys=('kind','record_id','record_version','provider_fingerprint','input_sha256')
        existing=conn.execute('SELECT * FROM pm_vectors WHERE '+' AND '.join(key+'=?' for key in keys),tuple(values[key] for key in keys)).fetchone()
        if existing:
            expect(all(existing[key]==values[key] for key in ('dimension','encoding','model_id','model_revision')),
                   'RECOVERY_REQUIRED','Existing vector identity has inconsistent representation metadata.')
            # Valid nondeterministic providers can return different bytes for the
            # same bound input. The first validated publication remains canonical.
            return False
        self._insert(conn,'pm_vectors',values)
        return True

    def _existing_vector(self,conn,target,identity):
        rows=conn.execute('SELECT * FROM pm_vectors WHERE kind=? AND record_id=? AND record_version=? AND input_sha256=?',
                          (target['kind'],target['id'],target['version'],target['input_sha256']))
        for row in rows:
            if row['provider_fingerprint']!=digest(dict(identity,dimension=row['dimension'])):continue
            expect(type(row['dimension']) is int and 0<row['dimension']<=65536 and row['encoding']=='f32le' and
                   row['model_id']==identity['model_id'] and row['model_revision']==identity['model_revision'] and
                   (identity['dimension'] is None or identity['dimension']==row['dimension']) and
                   len(row['vector'])==4*row['dimension'], 'RECOVERY_REQUIRED','Current vector representation is damaged.')
            expect(all(finite_f32(value) for value in struct.unpack('<%df'%row['dimension'],row['vector'])),
                   'RECOVERY_REQUIRED','Current vector contains invalid values.')
            return dict(row)
        return None

    def _resolve_handoff(self):
        self.interface=read_interface(self.directory/'config.yaml')
        module=getattr(self,'_handoff_module',None)
        if module is None:
            module=load_module('pm62_handoff','memory_v62_handoff.py');self._handoff_module=module
        self.handoff_status=module.resolve(self)
        return self.handoff_status

    def _resolve_control_handoff(self):
        # Prototype authority is never a release qualification. Default/off
        # uses no additional file or database observation.
        requested=(self.interface.get('jobs') or {}).get('control_completion_claim_handoff',False)
        status={'requested':requested is True,'effective':False,'reason':'not_requested'}
        if type(requested) is not bool:status['reason']='invalid_requested_value'
        elif requested:
            handoff=self._resolve_handoff()
            fresh=(self.interface.get('jobs') or {}).get('control_completion_claim_handoff',False)
            scope=handoff.get('qualification_scope') or {}
            if type(fresh) is not bool:status['reason']='invalid_requested_value'
            elif not fresh:status.update(requested=False,reason='not_requested')
            elif handoff.get('effective') and scope.get('kind')=='disposable_experiment':
                status.update(effective=True,reason='disposable_experiment',qualification_scope=scope)
            else:status['reason']='prototype_not_qualified'
        self.control_handoff_status=status
        return status

    def _control_handoff_candidate(self,conn,job):
        continuation=getattr(self,'_worker_continuation',None)
        status=getattr(self,'control_handoff_status',{})
        if not continuation or not status.get('effective'):return None,'disabled'
        # API-2 explicit receipt authority must stay installed for this entire
        # transaction. Inline source follow-up and API-1 do not use this path.
        if getattr(getattr(self,'_m2_route_guard',None),'__name__','')!='acceptance_guard':return None,'explicit_authority_required'
        if continuation['remaining']<1:return None,'max_jobs'
        if job.get('_handoff_admitted'):return None,'burst_limit'
        scope=status['qualification_scope'];observed=scope['binding']
        now=self._clock_validate(conn)
        if now>=scope['expires_at_ms']:return None,'permit_expired'
        meta=metadata(conn)
        if (meta.get('pm_storage_profile')!=observed['storage_profile'] or
            meta.get('pm_durability',self.interface.get('durability','FULL'))!=observed['durability'] or
            (self.interface.get('jobs') or {}).get('embedding_parallelism',1)!=observed['worker_limit']):return None,'policy_changed'
        ids=continuation['job_ids'];parameters=[job['receipt_id'],now,now]
        where="receipt_id=? AND ((state IN ('queued','retry_wait') AND available_at_ms<=?) OR (state='running' AND claim_expires_at_ms<=?))"
        if ids is not None:
            if not ids:return None,'no_eligible_job'
            where+=' AND job_id IN ('+','.join('?' for _ in ids)+')';parameters+=list(ids)
        candidate=conn.execute('SELECT * FROM pm_jobs WHERE '+where+' ORDER BY created_at_ms,job_id LIMIT 1',parameters).fetchone()
        if candidate is None:return None,'no_eligible_job'
        opposite={'projection_refresh':'continuity_delivery','continuity_delivery':'projection_refresh'}
        if candidate['kind']!=opposite.get(job['kind']):return None,'other_work_due'
        if (candidate['state']!='queued' or candidate['attempts']!=0 or candidate['max_attempts']<1 or
            candidate['claim_owner'] is not None or candidate['claim_token'] is not None or
            candidate['claim_expires_at_ms'] is not None or candidate['store_epoch']!=job['store_epoch']):return None,'no_eligible_job'
        # Keep older eligible peer work ahead of a fused admission. Ordinary
        # single-job selection remains unchanged, including embedding slots.
        peer=conn.execute("SELECT 1 FROM pm_jobs WHERE receipt_id!=? AND attempts<max_attempts "
            "AND ((state IN ('queued','retry_wait') AND available_at_ms<=?) OR (state='running' AND claim_expires_at_ms<=?)) "
            "AND (created_at_ms<? OR (created_at_ms=? AND job_id<?)) LIMIT 1",
            (job['receipt_id'],now,now,candidate['created_at_ms'],candidate['created_at_ms'],candidate['job_id'])).fetchone()
        if peer:return None,'peer_priority'
        kind=candidate['kind']
        if self.deadline-time.monotonic()<self._worker_admission_seconds(kind,time.monotonic()-conn.pm_storage_started):return None,'deadline_budget'
        self.fault('control_handoff_before_claim',job=job,next_job_id=candidate['job_id'])
        now=self._clock_validate(conn)
        self._assert_store(conn,self.envelope(self.request),task=False)
        fresh=conn.execute('SELECT * FROM pm_jobs WHERE job_id=?',(candidate['job_id'],)).fetchone()
        if fresh is None or dict(fresh)!=dict(candidate):return None,'no_eligible_job'
        if now>=scope['expires_at_ms'] or not getattr(getattr(self,'_handoff_experiment_permit',None),'active',False):return None,'permit_expired'
        meta=metadata(conn)
        if meta.get('pm_storage_profile')!=observed['storage_profile'] or meta.get('pm_durability',self.interface.get('durability','FULL'))!=observed['durability']:return None,'policy_changed'
        if self.deadline-time.monotonic()<self._worker_admission_seconds(kind,time.monotonic()-conn.pm_storage_started):return None,'deadline_budget'
        selected=self._claim_selected_job_in_transaction(conn,dict(candidate),continuation['worker_id'],now,track=False)
        if selected is None:return None,'deadline_budget'
        selected['_handoff_admitted']=True
        return selected,'handed_off'

    def _finish_control_job(self,conn,job,state,result):
        outcome=self._finish_job(conn,job,state,result)
        if outcome['state']!='succeeded' or not getattr(self,'control_handoff_status',{}).get('effective'):return outcome
        transition={'transition_id':str(uuid.uuid4()),'completed':outcome,'next_claim':None,
                    'receipt_id':job['receipt_id'],'current_job_id':job['job_id'],'publication':'tentative',
                    'durable_commits_at_stage':self.committed_planes['durable']}
        self._control_transition=transition
        claim,decision=self._control_handoff_candidate(conn,job)
        transition.update(next_claim=claim,decision=decision)
        self._trace_worker('control_transition_tentative',job,transition_id=transition['transition_id'],
                           next_job_id=claim['job_id'] if claim else None,decision=decision)
        self.fault('control_transition_staged',job=job,transition=transition)
        return outcome

    def _transition_publication(self,transition,error):
        """6.6.8 (F35): committed once the transition's own transaction committed.

        connection() counts a durable commit before any observer or teardown runs, so a later
        error (a fault after commit, a cleanup that hit the exhausted deadline) cannot turn a
        known commit into 'not committed'. 'unknown' stays unknown unless the count proves it."""
        publication=getattr(error,'commit_state','not_committed')
        if publication!='committed' and self.committed_planes['durable']>transition.get('durable_commits_at_stage',float('inf')):
            if self.worker_progress is not None:
                self.worker_progress['teardown_error']={'code':getattr(error,'code','WORKER_ERROR'),
                    'message':self.L.redact_text(str(error))[:150],'job_id':transition['current_job_id']}
            publication='committed'
        return publication

    def _run_control_job(self,job,run):
        self._control_transition=None
        try:
            result=run(job)
            transition=self._control_transition
            if transition:
                transition['publication']='known_committed'
                if self.worker_progress is not None:self.worker_progress['next_claim']=transition['next_claim']
                self._trace_worker('control_transition_published',job,transition_id=transition['transition_id'],
                    next_job_id=transition['next_claim']['job_id'] if transition['next_claim'] else None,decision=transition['decision'])
            return result
        except Exception as error:
            transition=self._control_transition
            if transition is not None and self.worker_progress is not None:
                publication=self._transition_publication(transition,error)
                transition['publication']={'committed':'known_committed','unknown':'unknown'}.get(publication,'known_not_committed')
                if publication=='committed':
                    self.worker_progress['processed'].append(transition['completed'])
                    self.worker_progress['active_claim']=transition['next_claim']
                elif publication=='unknown':
                    self.worker_progress['active_claim']=transition['next_claim'] or job
                    self.worker_progress['unresolved_transition']={
                        'transition_id':transition['transition_id'],'receipt_id':job['receipt_id'],
                        'current_job_id':job['job_id'],'next_job_id':transition['next_claim']['job_id'] if transition['next_claim'] else None,
                        'publication':'unknown','retry_action':'inspect_jobs_status'}
                error.control_transition=True
            raise
        finally:self._control_transition=None

    def _handoff_candidate(self,conn,job):
        c=getattr(self,'_worker_continuation',None)
        if not c or not getattr(self,'handoff_status',{}).get('effective'):return None,'disabled'
        if c['remaining']<1:return None,'max_jobs'
        if job.get('_handoff_admitted'):return None,'burst_limit'
        now=self._clock_validate(conn)
        ids=c['job_ids'];params=[job['receipt_id'],now,now]
        where="receipt_id=? AND ((state IN ('queued','retry_wait') AND available_at_ms<=?) OR (state='running' AND claim_expires_at_ms<=?))"
        if ids is not None:
            if not ids:return None,'no_eligible_job'
            where+=' AND job_id IN ('+','.join('?' for _ in ids)+')';params+=list(ids)
        candidate=conn.execute('SELECT * FROM pm_jobs WHERE '+where+' ORDER BY created_at_ms,job_id LIMIT 1',params).fetchone()
        if not candidate:return None,'no_eligible_job'
        if candidate['kind']!='embedding':return None,'other_work_due'
        if (candidate['state']!='queued' or candidate['attempts']!=0 or candidate['claim_owner'] is not None or
            candidate['claim_token'] is not None or candidate['store_epoch']!=job['store_epoch']):return None,'no_eligible_job'
        if not self._embedding_current(conn,candidate,self._provider_identity()):return None,'no_eligible_job'
        peer=conn.execute("SELECT 1 FROM pm_jobs WHERE kind='embedding' AND receipt_id!=? AND attempts<max_attempts "
             "AND ((state IN ('queued','retry_wait') AND available_at_ms<=?) OR (state='running' AND claim_expires_at_ms<=?)) "
             "AND (created_at_ms<? OR (created_at_ms=? AND job_id<?)) LIMIT 1",
             (job['receipt_id'],now,now,candidate['created_at_ms'],candidate['created_at_ms'],candidate['job_id'])).fetchone()
        if peer:return None,'peer_priority'
        parallel=(self.interface.get('jobs') or {}).get('embedding_parallelism',1);integer(parallel,1,2,'embedding_parallelism')
        running=conn.execute("SELECT COUNT(*) FROM pm_jobs WHERE kind='embedding' AND state='running' AND claim_expires_at_ms>?",(now,)).fetchone()[0]
        if running>=parallel:return None,'slot_unavailable'
        cost=time.monotonic()-conn.pm_storage_started
        if self.deadline-time.monotonic()<self._worker_admission_seconds('embedding',cost):return None,'deadline_budget'
        self.fault('handoff_before_claim',job=job,next_job_id=candidate['job_id'])
        # Repeat after the boundary hook; neither clock nor remaining budget is
        # inferred from the earlier admission snapshot.
        now=self._clock_validate(conn)
        if self.deadline-time.monotonic()<self._worker_admission_seconds('embedding',time.monotonic()-conn.pm_storage_started):return None,'deadline_budget'
        selected=self._claim_selected_job_in_transaction(conn,dict(candidate),c['worker_id'],now,track=False)
        if selected is None:return None,'deadline_budget'
        selected['_handoff_admitted']=True
        return selected,'handed_off'

    def _finish_embedding(self,conn,job,result):
        outcome=self._finish_job(conn,job,'succeeded',result)
        if outcome['state']!='succeeded':return outcome
        # Tentative effects are recorded before context-manager exit. A failed
        # commit must never expose A as completed or execute B's provider.
        transition={'transition_id':str(uuid.uuid4()),'completed':outcome,'next_claim':None,
                    'receipt_id':job['receipt_id'],'current_job_id':job['job_id'],'publication':'tentative',
                    'durable_commits_at_stage':self.committed_planes['durable']}
        self._embedding_transition=transition
        claim,decision=self._handoff_candidate(conn,job)
        transition.update(next_claim=claim,decision=decision)
        self._trace_worker('embedding_transition_tentative',job,transition_id=transition['transition_id'],
                           next_job_id=claim['job_id'] if claim else None,decision=decision)
        self.fault('embedding_transition_staged',job=job,transition=transition)
        return outcome

    def _run_embedding(self,job):
        self._embedding_transition=None
        try:
            result=self._run_embedding_inner(job)
            transition=self._embedding_transition
            if transition:
                transition['publication']='known_committed'
                if self.worker_progress is not None:self.worker_progress['next_claim']=transition['next_claim']
                self._trace_worker('embedding_transition_published',job,transition_id=transition['transition_id'],
                    next_job_id=transition['next_claim']['job_id'] if transition['next_claim'] else None,decision=transition['decision'])
            return result
        except Exception as error:
            transition=self._embedding_transition
            if transition is not None and self.worker_progress is not None:
                publication=self._transition_publication(transition,error)
                transition['publication']={'committed':'known_committed','unknown':'unknown'}.get(publication,'known_not_committed')
                if publication=='committed':
                    self.worker_progress['processed'].append(transition['completed'])
                    self.worker_progress['active_claim']=transition['next_claim']
                elif publication=='unknown':
                    self.worker_progress['active_claim']=transition['next_claim'] or job
                    self.worker_progress['unresolved_transition']={
                        'transition_id':transition['transition_id'],'receipt_id':job['receipt_id'],
                        'current_job_id':job['job_id'],'next_job_id':transition['next_claim']['job_id'] if transition['next_claim'] else None,
                        'publication':'unknown','retry_action':'inspect_jobs_status'}
                error.embedding_transition=True
            raise
        finally:self._embedding_transition=None

    def _run_embedding_inner(self,job):
        target=json.loads(job['target_json']);payload=json.loads(job['payload_json']);identity=self._provider_identity()
        preflight=job.get('_embedding_preflight')
        if preflight is not None:
            current=preflight['current'] and preflight['identity']==identity
            existing=preflight['existing'] if current else None
        else:
            with self.connection() as conn:
                self._assert_store(conn,self.envelope(self.request),task=False)
                current=self._job_claim_current(conn,job) and self._embedding_current(conn,job,identity)
                existing=self._existing_vector(conn,target,identity) if current else None
        if not current:
            with self.connection(write=True) as conn:conn.pm_authorized=True;return self._finish_job(conn,job,'obsolete',{'reason':'source_or_provider_changed'})
        if existing:
            self.interface=read_interface(self.directory/'config.yaml');self.embedding_config=self.L.embed_config(str(self.directory))
            fresh_identity=self._provider_identity()
            self._resolve_handoff()
            with self.connection(write=True) as conn:
                conn.pm_authorized=True;self._assert_store(conn,self.envelope(self.request),task=False);self._clock_check(conn)
                if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
                if not self._embedding_current(conn,job,fresh_identity):return self._finish_job(conn,job,'obsolete',{'reason':'source_or_provider_changed'})
                reused=self._existing_vector(conn,target,fresh_identity)
                if reused:return self._finish_embedding(conn,job,{'record_version':target['version'],'dimension':reused['dimension'],'reused_current_vector':True})
        vector=self._provider_embed([payload['text']],identity)[0]
        self.fault('provider_result_received',job=job)
        # Resolve current provider settings after the external call, before reopening storage.
        self.interface=read_interface(self.directory/'config.yaml');self.embedding_config=self.L.embed_config(str(self.directory));fresh_identity=self._provider_identity()
        packed=struct.pack('<%df'%len(vector),*vector)
        self._resolve_handoff()
        with self.connection(write=True) as conn:
            conn.pm_authorized=True;self._assert_store(conn,self.envelope(self.request),task=False);self._clock_check(conn)
            if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
            if not self._embedding_current(conn,job,fresh_identity):return self._finish_job(conn,job,'obsolete',{'reason':'source_or_provider_changed'})
            self._publish_vector(conn,{'kind':target['kind'],'record_id':target['id'],'record_version':target['version'],
                'provider_fingerprint':digest(dict(identity,dimension=len(vector))),'model_id':identity['model_id'],'model_revision':identity['model_revision'],
                'input_sha256':target['input_sha256'],'dimension':len(vector),'encoding':'f32le','vector':packed,'job_id':job['job_id'],'created_at_ms':self.now()})
            return self._finish_embedding(conn,job,{'record_version':target['version'],'dimension':len(vector),'model_revision_observable':identity['model_revision'] is not None})

    def _reuse_projection(self,job):
        publication=self._guard(str(self.directory/'INDEX.md')+'.publication')
        try:return self._reuse_projection_locked(job)
        finally:self.L._release_io_guard(publication)

    def _reuse_projection_locked(self,job):
        """Finish only this claim from a verified, already-published current INDEX.

        Caller owns the publication guard. No rendering or foreign receipt mutation,
        or retry-delay bypass occurs here. The second database check prevents a
        source/claim change between the read proof and the completion commit.
        """
        target=self.directory/'INDEX.md'
        # File/configuration reads happen outside either database guard.
        config=self.L.index_config(str(self.directory))
        try:content_sha=digest(target.read_bytes())
        except OSError:return None
        def matches(state):return self._projection_matches(state,job,config,content_sha)
        with self.connection() as conn:
            self._assert_store(conn,self.envelope(self.request),task=False)
            if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
            if not matches(self.L._index_projection_state(conn)):return None
        # Recheck after reopening for a real write. The publication guard is
        # retained, but source changes can still occur between snapshots.
        self._resolve_control_handoff()
        with self.connection(write=True,publish_unchanged=False) as conn:
            conn.pm_authorized=True;self._assert_store(conn,self.envelope(self.request),task=False)
            if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
            state=self.L._index_projection_state(conn)
            if matches(state):
                self._clock_check(conn)
                return self._finish_control_job(conn,job,'succeeded',{'published_revision':state['projected_revision'],
                    'config_sha256':config['config_sha256'],'content_sha256':content_sha,'reused_current_projection':True})
        return None

    @staticmethod
    def _projection_matches(state,job,config,content_sha):
        return bool(state and state['source_revision']==state['projected_revision'] and
                    state['projected_revision']>=json.loads(job['payload_json'])['revision'] and
                    state['format_version']==2 and state['generator_version']==VERSION and
                    state['config_sha256']==config['config_sha256'] and state['content_sha256']==content_sha)

    @staticmethod
    def _projection_covers(state,job,config,content_sha):
        """6.6.3: the published INDEX includes this job's revision (effect proof only).

        _projection_matches also demands that INDEX is current. That suits a worker
        deciding whether to render, but not proof that an earlier save reached INDEX:
        an unrelated later change (another chat opening its task) marks INDEX dirty
        without undoing anything, and refused live test 12's completion forever.
        """
        return bool(state and state['projected_revision']>=json.loads(job['payload_json'])['revision'] and
                    state['format_version']==2 and state['generator_version']==VERSION and
                    state['config_sha256']==config['config_sha256'] and state['content_sha256']==content_sha)

    def _coalesce_projection_retry(self,job_ids=None,receipt_id=None):
        """Acknowledge actual published work, without executing an early retry.

        Only this selection's ownerless snapshot-race retries are considered.
        No renderer/provider is invoked; attempts/generation are not advanced.
        Absence of proof leaves every job field and retry time unchanged. A
        new worker claim or source/config change invalidates the observation.
        """
        with self.connection() as conn:
            self._assert_store(conn,self.envelope(self.request),task=False)
            where="kind='projection_refresh' AND state='retry_wait' AND claim_owner IS NULL AND claim_token IS NULL AND claim_expires_at_ms IS NULL"
            parameters=[]
            if job_ids is not None:
                if not job_ids:return None
                where+=' AND job_id IN ('+','.join('?' for _ in job_ids)+')';parameters+=list(job_ids)
            if receipt_id is not None:where+=' AND receipt_id=?';parameters.append(receipt_id)
            # A bounded metadata-only reconciliation, not a global activity queue.
            rows=[dict(row) for row in conn.execute('SELECT * FROM pm_jobs WHERE '+where+' ORDER BY created_at_ms,job_id LIMIT 8',parameters)]
        for job in rows:
            if (json.loads(job['result_json'] or '{}').get('reason')!='projection_snapshot_changed' or
                json.loads(job['target_json'])!={'target':'INDEX.md'} or
                job['store_epoch']!=self.request.get('store_epoch')):continue
            if self.deadline-time.monotonic()<self._worker_admission_seconds('projection_refresh'):return None
            publication=self._guard(str(self.directory/'INDEX.md')+'.publication')
            outcome=None
            try:
                config=self.L.index_config(str(self.directory))
                try:content_sha=digest((self.directory/'INDEX.md').read_bytes())
                except OSError:continue
                def pending(conn):
                    row=conn.execute('SELECT * FROM pm_jobs WHERE job_id=?',(job['job_id'],)).fetchone()
                    return row is not None and dict(row)==job
                with self.connection() as conn:
                    self._assert_store(conn,self.envelope(self.request),task=False)
                    if not pending(conn) or not self._projection_matches(self.L._index_projection_state(conn),job,config,content_sha):continue
                self.fault('projection_retry_proof',job=job)
                # Re-read external proof inputs outside database ownership. The
                # publication guard excludes supported publishers throughout.
                fresh_config=self.L.index_config(str(self.directory))
                try:fresh_sha=digest((self.directory/'INDEX.md').read_bytes())
                except OSError:continue
                if fresh_config['config_sha256']!=config['config_sha256'] or fresh_sha!=content_sha:continue
                with self.connection(write=True,publish_unchanged=False) as conn:
                    conn.pm_authorized=True;self._assert_store(conn,self.envelope(self.request),task=False)
                    state=self.L._index_projection_state(conn)
                    if not pending(conn) or not self._projection_matches(state,job,fresh_config,fresh_sha):continue
                    now=self._clock_check(conn)
                    result={'published_revision':state['projected_revision'],'config_sha256':config['config_sha256'],
                            'content_sha256':content_sha,'reused_current_projection':True,'coalesced_snapshot_retry':True,
                            'scheduled_retry_at_ms':job['available_at_ms'],
                            'attempt_errors':json.loads(job['result_json'] or '{}').get('attempt_errors',[])}
                    conn.execute("UPDATE pm_jobs SET state='succeeded',result_json=?,last_error_json=NULL,updated_at_ms=? WHERE job_id=?",(canonical(result),now,job['job_id']))
                    # Preserve original retry time, attempts and fencing generation:
                    # no new work/claim was admitted and no foreign owner released.
                    outcome={'job_id':job['job_id'],'receipt_id':job['receipt_id'],'kind':job['kind'],'state':'succeeded',
                             'attempts':job['attempts'],'claim_generation':job['claim_generation'],
                             'available_at_ms':job['available_at_ms'],'result':result}
                self._trace_worker('projection_retry_coalesced',job,outcome=outcome)
                return outcome
            except Exception as error:
                if outcome is not None and self.worker_progress is not None:
                    if getattr(error,'commit_state',None)=='committed':
                        self.worker_progress['processed'].append(outcome)
                        self._trace_worker('projection_retry_coalesced',job,outcome=outcome,postcommit_error=True)
                    elif getattr(error,'commit_state',None)=='unknown':
                        self.worker_progress['unresolved_coalescence']={'job_id':job['job_id'],'receipt_id':job['receipt_id'],
                            'claim_generation':job['claim_generation'],'state':'unknown',
                            'recovery':'Inspect jobs_status before further follow-up; never repeat the source save.'}
                raise
            finally:self.L._release_io_guard(publication)
        return None

    def _run_projection(self,job):
        # At most two renders under the same fenced claim. Continuous changes,
        # lack of capacity and real errors retain the existing retry schedule.
        for refresh in range(2):
            reused=self._reuse_projection(job)
            if reused:return reused
            # Capture a coherent SQLite snapshot while guarded; render the in-memory copy after release.
            snapshot=sqlite3.connect(':memory:');snapshot.row_factory=sqlite3.Row
            try:
                with self.connection() as conn:
                    self._assert_store(conn,self.envelope(self.request),task=False)
                    if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
                    revision=self.L._index_projection_state(conn)['source_revision'];conn.backup(snapshot)
                self.fault('projection_render_boundary',revision=revision)
                rendered=self.L.render_index_projection(snapshot,self.db,generated_ts=self._timestamp())
            finally:snapshot.close()
            target=self.directory/'INDEX.md';publication=self._guard(str(target)+'.publication')
            try:
                fresh_config=self.L.index_config(str(self.directory))
                with self.connection() as conn:
                    state=self.L._index_projection_state(conn);current=self._job_claim_current(conn,job)
                if not current:return {'job_id':job['job_id'],'state':'lost_claim'}
                # A peer can publish while this renderer owns no storage. The
                # captured render may now be stale (including the second one),
                # but a verified current file can already satisfy our receipt.
                # Reuse that publication before scheduling a delayed retry or
                # overwriting identical current output. Never infer completion
                # from a peer result, a revision alone, or an unverified file.
                if state['source_revision']==state['projected_revision']:
                    reused=self._reuse_projection_locked(job)
                    if reused:
                        self._trace_worker('projection_coalesced_after_render',job,
                                           rendered_revision=revision,result=reused)
                        return reused
                if state['source_revision']!=revision or fresh_config['config_sha256']!=rendered['config_sha256']:
                    # Source churn is not a provider failure. Once per claim, use a
                    # fresh snapshot (or a peer's current projection) before falling
                    # back to the unchanged persisted retry policy. Never publish
                    # this stale render and never extend the processing deadline.
                    capacity=self._worker_admission_seconds('projection_refresh')
                    if refresh==0 and self.deadline-time.monotonic()>=capacity:
                        self._trace_worker('projection_snapshot_refresh',job,previous_revision=revision,
                                           observed_revision=state['source_revision'])
                        continue
                    # A peer may itself be waiting for this publication guard.
                    # Release it before the final proof-only observation below.
                    # No third render or persisted early retry is introduced.
                    break
                self.fault('projection_rechecked',revision=revision)
                self.L.atomic_write_text(str(target),rendered['text'],mode=0o600)
                self.fault('projection_published',revision=revision)
                self._resolve_control_handoff()
                with self.connection(write=True) as conn:
                    conn.pm_authorized=True;self._assert_store(conn,self.envelope(self.request),task=False)
                    if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
                    conn.execute('''UPDATE index_projection_state SET projected_revision=?,format_version=?,generator_version=?,config_sha256=?,content_sha256=?,generated_ts=?,last_attempt_ts=?,
                        dirty_ts=CASE WHEN source_revision=? THEN NULL ELSE dirty_ts END,dirty_reason=CASE WHEN source_revision=? THEN NULL ELSE dirty_reason END,last_error=NULL,
                        line_count=?,char_count=?,byte_count=?,token_estimate=?,longest_line_chars=?,mandatory_entries=?,optional_entries=?,omitted_optional_entries=?,group_count=?,overflow_mode=? WHERE singleton=1''',
                        (revision,2,VERSION,rendered['config_sha256'],rendered['content_sha256'],rendered['generated_ts'],self._timestamp(),revision,revision,
                         *(rendered[k] for k in ('line_count','char_count','byte_count','token_estimate','longest_line_chars','mandatory_entries','optional_entries','omitted_optional_entries','group_count','overflow_mode'))))
                    return self._finish_control_job(conn,job,'succeeded',{'published_revision':revision,'config_sha256':rendered['config_sha256'],'content_sha256':rendered['content_sha256']})
            finally:self.L._release_io_guard(publication)
        # One bounded scheduling opportunity lets an already-running peer
        # publish, after which an existing valid file can satisfy this claim.
        # This is not an early retry: no render/provider work is repeated.
        # Without proof, the original persisted retry schedule is unchanged.
        capacity=self._worker_admission_seconds('projection_refresh')
        if self.deadline-time.monotonic()>=capacity:
            self.fault('projection_peer_progress',maximum_pause_ms=20)
            pause=min(0.02,max(0.0,self.deadline-time.monotonic()-capacity))
            if pause:
                self._trace_worker('projection_peer_progress',job,pause_ms=pause*1000)
                time.sleep(pause)
            if self.deadline-time.monotonic()>=capacity:
                reused=self._reuse_projection(job)
                if reused:
                    self._trace_worker('projection_coalesced_after_release',job,result=reused)
                    return reused
        with self.connection(write=True) as conn:
            conn.pm_authorized=True
            return self._finish_job(conn,job,'retry_wait',{'reason':'projection_snapshot_changed'})

    def _run_delivery(self,job):
        if getattr(self,'_writer_protocol',1)==2:
            payload=json.loads(job['payload_json'])
            transfer=load_module('pm62_worker_transfer','memory_v62_transfer.py')
            with transfer.delivery_guard(self._m2_foundation,payload):
                return self._run_delivery_locked(job)
        return self._run_delivery_locked(job)

    def _run_delivery_locked(self,job):
        payload=json.loads(job['payload_json']);task_id=payload['task_run_id']
        coordination=job.get('_delivery_coordination')
        if coordination is None:
            with self.connection() as conn:
                self._assert_store(conn,self.envelope(self.request),task=False)
                if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
                row=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(task_id,)).fetchone()
                coordination=dict(row) if row else {}
        with self._coordinate(worktree_id=coordination.get('worktree_id'),task_id=coordination.get('task_id')):
            with self.connection() as conn:
                self._assert_store(conn,self.envelope(self.request),task=False)
                if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
                row=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(task_id,)).fetchone();task=dict(row) if row else None
                lease=conn.execute('SELECT * FROM pm_leases WHERE task_id=?',(task['task_id'],)).fetchone() if task else None
                replaced=lease is not None and lease['owner_task_run_id'] not in (None,task_id)
                accepted_at=self._clock_validate(conn)
                request_obsolete=False
                if getattr(self,'_writer_protocol',1)==2 and task is not None:
                    ref=payload.get('source_acceptance_ref') or payload.get('active_request_ref')
                    if ref is not None:
                        b=conn.execute('SELECT * FROM pm_request_bindings WHERE task_run_id=? AND active_request_id=?',(task_id,ref.get('id'))).fetchone()
                        _,head=self._head(conn,'task',ref.get('id'))
                        request_obsolete=not (b and head and b['selected']==1 and b['binding_revision']==ref.get('binding_revision') and task['input_revision']==ref.get('input_revision') and head['content']['request']['intent_revision']==ref.get('intent_revision'))
                        if request_obsolete and payload.get('reason')=='request_complete' and b and head:
                            # 6.6.7 (F16): a later message classified as changing nothing (for example
                            # "thanks") raises only the binding and input revisions. The finished request
                            # is the same saved record, so its final continuity still applies. A change of
                            # meaning writes a new record version or intent revision and stays obsolete.
                            request_obsolete=not (b['selected']==1 and head['version']==ref.get('record_version')
                                and head['content']['request']['intent_revision']==ref.get('intent_revision')
                                and type(ref.get('binding_revision')) is int and b['binding_revision']>=ref['binding_revision']
                                and type(ref.get('input_revision')) is int and task['input_revision']>=ref['input_revision'])
            self.fault('continuity_delivery_boundary',job=job)
            with self.connection(write=True,semantic=True,plane='continuity') as conn:
                conn.pm_authorized=True;self._assert_continuity(conn)
                previous=conn.execute('SELECT * FROM pm_delivery_inbox WHERE store_epoch=? AND delivery_id=?',(job['store_epoch'],job['job_id'])).fetchone()
                if previous:
                    expect(previous['payload_sha256']==job['input_sha256'],'RECOVERY_REQUIRED','Delivery ID reused with a different payload.');result=json.loads(previous['result_json'])
                else:
                    state=conn.execute('SELECT * FROM pm_task_state WHERE task_run_id=?',(task_id,)).fetchone()
                    ordered=type(payload.get('causal_change_id')) is int and payload['causal_change_id']>=0
                    incoming=(payload['context_generation'],payload.get('causal_change_id',0),0)
                    current=self._causal_order(conn,task) if task else None
                    older_order=bool(current and incoming<=current) or bool(not ordered and state and state['last_checkpoint_id'])
                    obsolete=task is None or replaced or older_order or request_obsolete or payload['context_generation']<task['context_generation'] or (task['status']!='active' and payload['reason']!='task_close') or (state and state['context_generation']>payload['context_generation'])
                    result={'task_run_id':task_id,'context_generation':payload['context_generation'],'state':'obsolete' if obsolete else 'applied'}
                    if older_order:result['reason']='newer_continuity_already_accepted'
                    if replaced:result['reason']='task_owner_replaced'
                    if request_obsolete:result['reason']='request_binding_changed'
                    if obsolete and task and 'checkpoint' in (payload.get('continuity_update') or {}):
                        historical=dict(task,context_generation=payload['context_generation'],scope_json=canonical(payload['scope']))
                        result['historical_checkpoint_id']=self._insert_task_checkpoint(
                            conn,historical,payload['continuity_update']['checkpoint'],'source_delivery',delivery_id=job['job_id'],advance=False)
                    if not obsolete:
                        self._ensure_task_state(conn,task)
                        state=dict(conn.execute('SELECT * FROM pm_task_state WHERE task_run_id=?',(task_id,)).fetchone())
                        now=self._clock_validate(conn,'continuity',accepted_at);set_meta(conn,'pm_last_clock_ms',now,'continuity')
                        newer=payload['context_generation']>state['context_generation']
                        resume_required=bool(payload['baseline_required'] or task['baseline_required']) if newer else bool(state['resume_required'] or payload['baseline_required'] or task['baseline_required'])
                        if not task['baseline_required'] and state['recovered_generation']==payload['context_generation']:resume_required=False
                        conn.execute('UPDATE pm_task_state SET context_generation=?,compaction_generation=MAX(compaction_generation,?),resume_required=?,last_durable_receipt_id=COALESCE(?,last_durable_receipt_id),provisional_revision=provisional_revision+1,updated_at_ms=? WHERE task_run_id=?',
                                     (payload['context_generation'],payload['context_generation'],int(resume_required),payload.get('durable_receipt_id'),now,task_id))
                        update=payload.get('continuity_update') or {}
                        if 'checkpoint' in update:
                            result['checkpoint_id']=self._insert_task_checkpoint(conn,task,update['checkpoint'],'source_delivery',delivery_id=job['job_id'])
                        elif 'checkpoint_id' in update:
                            linked=conn.execute('SELECT c.*,m.task_run_id FROM checkpoints c JOIN pm_checkpoint_meta m ON c.checkpoint_id=m.checkpoint_id WHERE c.checkpoint_id=?',(update['checkpoint_id'],)).fetchone()
                            expect(linked is not None and (linked['host_session_key'],linked['agent_id'],linked['task_run_id'],linked['generation'])==(task['host_session_key'],task['agent_id'],task_id,task['context_generation']),'OWNER_MISMATCH','Delivered checkpoint reference must belong to this task and generation.')
                            conn.execute('UPDATE pm_task_state SET last_checkpoint_id=? WHERE task_run_id=?',(linked['checkpoint_id'],task_id));result['checkpoint_id']=linked['checkpoint_id']
                        if payload.get('promotion_checkpoint_id'):
                            conn.execute("UPDATE checkpoints SET status='promoted',updated_ts=? WHERE checkpoint_id=? AND host_session_key=? AND agent_id=?",(self._timestamp(),payload['promotion_checkpoint_id'],task['host_session_key'],task['agent_id']))
                        self._advance_causal_order(conn,task,payload.get('causal_change_id',0))
                    self._insert(conn,'pm_delivery_inbox',{'store_epoch':job['store_epoch'],'delivery_id':job['job_id'],'task_run_id':task_id,'payload_sha256':job['input_sha256'],'applied_generation':payload['context_generation'],'result_json':canonical(result),'applied_at_ms':self.now()})
            self.fault('continuity_inbox_committed',job=job)
        self._resolve_control_handoff()
        with self.connection(write=True) as conn:
            conn.pm_authorized=True;self._assert_store(conn,self.envelope(self.request),task=False)
            if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
            return self._finish_control_job(conn,job,'obsolete' if result['state']=='obsolete' else 'succeeded',result)

    def _recover_job_claim(self,job,error):
        self._trace_worker('cleanup_attempt',job,error_code=getattr(error,'code','WORKER_ERROR'))
        if getattr(error,'commit_state',None)=='unknown':raise error
        code=getattr(error,'code','WORKER_ERROR');message=self.L.redact_text(str(error))[:250]
        state='blocked' if code=='PROVIDER_DISABLED' else 'failed' if code in {'VALIDATION_ERROR','PROVIDER_INVALID'} else 'retry_wait'
        processing_deadline=self.deadline
        try:
            # The reserve belongs to the original request, not a fresh timeout.
            if self.worker_cleanup_deadline is not None:self.deadline=self.worker_cleanup_deadline
            with self.connection(write=True,publish_unchanged=False) as conn:
                conn.pm_authorized=True;self._assert_store(conn,self.envelope(self.request),task=False)
                if not self._job_claim_current(conn,job):
                    row=conn.execute('SELECT state FROM pm_jobs WHERE job_id=?',(job['job_id'],)).fetchone()
                    return {'job_id':job['job_id'],'kind':job['kind'],'state':'lost_claim','current_state':row['state'] if row else None}
                self._clock_check(conn)
                return self._finish_job(conn,job,state,error={'code':code,'message':message})
        finally:self.deadline=processing_deadline

    def _run_job(self,job):
        try:
            self.fault('job_claimed',job=job)
            if job.get('_handoff_admitted') and job['kind']=='embedding':
                self.remaining()
                self.interface=read_interface(self.directory/'config.yaml');self.embedding_config=self.L.embed_config(str(self.directory))
                self.fault('handoff_provider_boundary',job=job)
                with self.connection() as conn:
                    self._assert_store(conn,self.envelope(self.request),task=False);self._clock_validate(conn)
                    if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
                    identity=self._provider_identity();current=self._embedding_current(conn,job,identity)
                    job['_embedding_preflight']={'identity':identity,'current':current,
                        'existing':self._existing_vector(conn,json.loads(job['target_json']),identity) if current else None}
            if job['kind']=='embedding':return self._run_embedding(job)
            if job.get('_handoff_admitted') and job['kind'] in ('projection_refresh','continuity_delivery'):
                self.remaining();self.fault('control_handoff_work_boundary',job=job)
                with self.connection() as conn:
                    self._assert_store(conn,self.envelope(self.request),task=False);self._clock_validate(conn)
                    if not self._job_claim_current(conn,job):return {'job_id':job['job_id'],'state':'lost_claim'}
            if job['kind']=='projection_refresh':return self._run_control_job(job,self._run_projection)
            if job['kind']=='continuity_delivery':return self._run_control_job(job,self._run_delivery)
            raise PMError('VALIDATION_ERROR','Unsupported optional backup job; mandatory backups are synchronous.')
        except Exception as error:
            if getattr(error,'embedding_transition',False) or getattr(error,'control_transition',False):raise
            if self.worker_progress is not None and self.deadline<=time.monotonic():self.worker_progress['deadline_error']=error
            return self._recover_job_claim(job,error)

    def _job_selection(self):
        receipt=self.request.get('receipt_id');ids=self.request.get('job_ids')
        if receipt is not None:identifier(receipt,'receipt_id')
        if ids is not None:
            expect(isinstance(ids,list) and 1<=len(ids)<=100 and len(set(ids))==len(ids),message='job_ids must contain 1-100 unique IDs.')
            for job_id in ids:uuid_field(job_id,'job_id')
        return receipt,ids

    def _drain_jobs(self,worker,maximum,job_ids=None,receipt_id=None):
        progress={'processed':[],'active_claim':None,'worker_id':worker,'stop_reason':'max_jobs'}
        self.worker_progress=progress
        # Relearn within this invocation. An old contention spike must not deny
        # every later request before it can observe current storage capacity.
        self.worker_storage_cost=0.0
        deadline=self.deadline;previous_cleanup=self.worker_cleanup_deadline
        self.worker_cleanup_deadline=deadline
        error=None
        self._resolve_handoff()
        self._resolve_control_handoff()
        try:
            for _ in range(maximum):
                remaining=max(0,deadline-time.monotonic())
                reserve=min(remaining*.4,max(1.0 if self.profile()=='offline-copy' else .10,self.worker_storage_cost*2))
                self.deadline=deadline-reserve
                if self.deadline-time.monotonic()<self._worker_admission_seconds():
                    if progress.get('active_claim') is not None:raise PMError('STORAGE_BUSY','Remaining original budget cannot process the admitted next claim.')
                    progress['stop_reason']='deadline_budget'
                    self._trace_worker('admission_refused_before_acquisition',receipt_id=receipt_id,reserve_ms=reserve*1000)
                    break
                progress.pop('embedding_wait',None)
                job=progress.get('active_claim') or self._claim_job(worker,job_ids,receipt_id)
                if job is None:
                    if progress['stop_reason']!='deadline_budget':
                        coalesced=self._coalesce_projection_retry(job_ids,receipt_id)
                        if coalesced is not None:
                            progress['processed'].append(coalesced)
                            continue
                        # 6.6.6 (W14, W17): an embedding left waiting is named with its reason.
                        waiting=progress.get('embedding_wait')
                        progress['stop_reason']=waiting['reason'] if waiting else 'no_due_job'
                        if waiting and waiting['reason']=='embedding_model_loading':
                            waiting['warm_up_started']=bool(self._embedding_warm_up_if_cold())
                    break
                self._trace_worker('claim_published',job,reserve_ms=reserve*1000)
                self._trace_worker('processing_started',job)
                self._worker_continuation={'remaining':maximum-_-1,'job_ids':job_ids,'worker_id':worker}
                outcome=self._run_job(job)
                progress['processed'].append(outcome)
                self._trace_worker('processing_returned',job,outcome=outcome)
                progress['active_claim']=progress.pop('next_claim',None)
                if progress.get('deadline_error'):
                    error=progress.pop('deadline_error');progress['stop_reason']='deadline_budget';break
                if self.profile()=='offline-copy' and _+1<maximum:
                    # Cooperative scheduling only, after a whole job has
                    # released all database/coordination ownership. Let another
                    # receipt or its final observer contend before reacquiring
                    # the same rollback-journal store. This consumes the original
                    # budget and neither queues chat activity nor releases claims.
                    pause=min(.02,max(0,self.deadline-time.monotonic()))
                    if pause:
                        self._trace_worker('cooperative_yield',job,yield_ms=pause*1000)
                        self.fault('worker_yield_boundary',job=job)
                        time.sleep(pause)
        except Exception as caught:
            error=caught;progress['stop_reason']='error'
            job=progress['active_claim']
            if job is not None and getattr(caught,'commit_state',None)!='unknown':
                try:
                    outcome=self._recover_job_claim(job,caught)
                    progress['processed'].append(outcome)
                    self._trace_worker('cleanup_returned',job,outcome=outcome)
                    progress['active_claim']=None
                except Exception as cleanup:
                    progress['cleanup_error']={'code':getattr(cleanup,'code','WORKER_ERROR'),'message':self.L.redact_text(str(cleanup))[:150]}
                    if getattr(cleanup,'commit_state',None)=='unknown':error=cleanup
        finally:
            self._trace_worker('drain_stopped',progress.get('active_claim'),stop_reason=progress['stop_reason'],
                               committed_planes=dict(self.committed_planes),error_code=getattr(error,'code',None))
            self.deadline=deadline;self.worker_cleanup_deadline=previous_cleanup
            self._worker_continuation=None
        return progress,error

    def _worker_response(self,response,error=None):
        progress=self.worker_progress or {'processed':[],'active_claim':None,'worker_id':self.request.get('worker_id'),'stop_reason':'error'}
        unknown=error is not None and getattr(error,'commit_state',None)=='unknown'
        planes={plane:True if count or error is not None and getattr(error,'commit_state',None)=='committed' and getattr(error,'plane',None)==plane
                else None if unknown and getattr(error,'plane',None)==plane else False for plane,count in self.committed_planes.items()}
        state='unknown' if unknown else 'committed' if any(planes.values()) else 'not_committed'
        self.mutation_fields(response,state=state)
        response.update(durable_committed=planes['durable'],continuity_committed=planes['continuity'],same_request_retry_safe=None)
        # jobs_run has claim fencing, not a receipt-based replay identity.
        response['data']={'processed':progress['processed'],'worker_state':'stopped','worker_id':progress['worker_id'],
                          'stop_reason':progress['stop_reason'],'committed_control_transactions':dict(self.committed_planes)}
        active=progress.get('active_claim')
        if active:
            response['data']['unresolved_claim']={k:active[k] for k in ('job_id','receipt_id','kind','claim_owner','claim_generation','claim_expires_at_ms','attempts')}
            response['data']['unresolved_claim'].update(state='unknown' if unknown else 'running_or_already_finalized',
                recovery='Inspect jobs_status; a still-running claim can be reclaimed after its recorded expiry.')
        if progress.get('unresolved_transition'):response['data']['unresolved_transition']=progress['unresolved_transition']
        if progress.get('embedding_wait'):response['data']['embedding_wait']=dict(progress['embedding_wait'])
        response['data']['completion_claim_handoff']=getattr(self,'handoff_status',{'requested':False,'effective':False,'reason':'not_evaluated'})
        response['data']['control_completion_claim_handoff']=getattr(self,'control_handoff_status',{'requested':False,'effective':False,'reason':'not_evaluated'})
        if progress.get('unresolved_coalescence'):response['data']['unresolved_coalescence']=progress['unresolved_coalescence']
        if progress.get('cleanup_error'):response['data']['cleanup_error']=progress['cleanup_error']
        if progress.get('teardown_error'):response['data']['teardown_error']=progress['teardown_error']
        if error is not None:
            response.update(ok=False,status='worker_incomplete',error={'code':getattr(error,'code','WORKER_ERROR'),
                'message':self.L.redact_text(str(error))[:300],'retry_action':'inspect_jobs_status','details':getattr(error,'details',{})})
        response['follow_up']={'worker_state':'not_started'}
        return response

    def op_jobs_run(self,response):
        r=self.request;maximum=r.get('max_jobs',10);integer(maximum,1,1000,'max_jobs');worker=r.get('worker_id') or 'worker-'+str(uuid.uuid4());identifier(worker,'worker_id')
        if (self.interface.get('jobs') or {}).get('enabled',True) is False:
            with self.connection() as conn:self._assert_store(conn,response,task=False)
            self.mutation_fields(response,state='not_committed');response.update(status='workers_disabled');response['data']={'processed':[],'worker_state':'unavailable'};return response
        receipt,ids=self._job_selection()
        progress,error=self._drain_jobs(worker,maximum,ids,receipt)
        return self._worker_response(response,error)

    def op_jobs_status(self,response):
        # Prepare source/manifest bytes before the guard. The actual policy
        # observation shares the fresh, authorized inventory snapshot.
        resolve_handoff=load_module('pm62_handoff','memory_v62_handoff.py').prepare(self)
        control_handoff=self._resolve_control_handoff()
        limit=self.request.get('limit',20);integer(limit,1,100,'limit')
        receipt,ids=self._job_selection();include=self.request.get('include_completed',False)
        expect(type(include) is bool,message='include_completed must be boolean.')
        where='1=1';parameters=[]
        if receipt is not None:where+=' AND receipt_id=?';parameters.append(receipt)
        if ids is not None:where+=' AND job_id IN ('+','.join('?' for _ in ids)+')';parameters+=ids
        # This path performs one authority check and one inventory read; its
        # owned raw snapshot needs no structural proof-input view.
        with self.connection() as conn:
            self._assert_store(conn,response,task=False)
            handoff=resolve_handoff(conn)
            counts={r['state']:r['n'] for r in conn.execute('SELECT state,COUNT(*) AS n FROM pm_jobs WHERE '+where+' GROUP BY state',parameters)}
            selected=where if include else where+" AND state NOT IN ('succeeded','obsolete','cancelled')"
            columns='job_id,receipt_id,kind,state,attempts,max_attempts,available_at_ms,claim_expires_at_ms,last_error_json,created_at_ms'
            if include:columns+=',claim_owner,claim_generation,result_json,target_json'
            rows=[dict(r) for r in conn.execute('SELECT '+columns+' FROM pm_jobs WHERE '+selected+' ORDER BY created_at_ms,job_id LIMIT ?',parameters+[limit])]
            response['data']={'counts':counts,'pending':[row for row in rows if row['state'] not in {'succeeded','obsolete','cancelled'}],
                              'worker_state':'running' if conn.execute("SELECT 1 FROM pm_jobs WHERE "+where+" AND state='running' AND claim_expires_at_ms>? LIMIT 1",parameters+[self.now()]).fetchone() else 'not_started',
                              'has_more':sum(counts.values())>len(rows) if include else sum(n for state,n in counts.items() if state not in {'succeeded','obsolete','cancelled'})>len(rows),
                              'jobs_enabled':(self.interface.get('jobs') or {}).get('enabled',True),'embedding_parallelism':(self.interface.get('jobs') or {}).get('embedding_parallelism',1)}
            if include:response['data']['jobs']=rows
        response['data']['completion_claim_handoff']=handoff
        response['data']['control_completion_claim_handoff']=control_handoff
        return response

    def op_jobs_retry(self,response):
        r=self.request;expect(r.get('confirmed') is True,message='Explicit retry confirmation is required.')
        ids=r.get('job_ids');expect(isinstance(ids,list) and 1<=len(ids)<=100,message='job_ids must contain 1-100 IDs.')
        for job_id in ids:uuid_field(job_id,'job_id')
        with self.connection(write=True) as conn:
            conn.pm_authorized=True;replay=self._receipt(conn,'jobs_retry')
            if replay:return replay
            self._assert_store(conn,response,task=False);self._clock_check(conn)
            for job_id in ids:
                row=conn.execute('SELECT * FROM pm_jobs WHERE job_id=?',(job_id,)).fetchone()
                expect(row is not None and row['state'] in {'failed','blocked','retry_wait'},message='Only failed, blocked or waiting jobs can be retried.')
                conn.execute("UPDATE pm_jobs SET state='queued',attempts=0,available_at_ms=?,updated_at_ms=? WHERE job_id=?",(self.now(),self.now(),job_id))
            response['data']={'retried_job_ids':ids};receipt=self._save_receipt(conn,'jobs_retry',response);self._event(conn,receipt,0,'jobs_retried',extra={'job_ids':ids});self._finish_receipt(conn,response)
        return response

    def _wait_for_jobs(self,response):
        requested=response['follow_up'].get('job_ids',[])
        progress,error=self._drain_jobs('inline-'+str(os.getpid()),1000,requested,response['receipt_id'])
        # Retain inline progress even if the last observer exhausts the source
        # request budget. A committed source receipt is never repeated to retry
        # enrichment; follow-up completion still needs a fresh stored inventory.
        worker_result=self._worker_response(self.envelope(self.request),error)
        response['follow_up']['worker_result']={k:worker_result.get(k) for k in (
            'ok','error','commit_state','durable_committed','continuity_committed',
            'retry_safe','same_request_retry_safe','data')}
        try:
            with self.connection() as conn:
                rows=[dict(row) for row in conn.execute('SELECT job_id,kind,state FROM pm_jobs WHERE receipt_id=?',(response['receipt_id'],))]
            response['follow_up'].update(jobs=rows,worker_state='not_started',
                state='complete' if all(row['state'] in {'succeeded','obsolete'} for row in rows) else 'pending')
            if any(row['state']=='failed' for row in rows):
                response['warnings'].append({'code':'FOLLOW_UP_FAILED','message':'Source is saved; one or more requested follow-up jobs failed.'})
        except Exception as observation:
            response['follow_up'].update(state='pending',worker_state='not_started',observation_error={
                'code':getattr(observation,'code','WORKER_ERROR'),'message':'Observe this receipt separately; its source is committed.'})
        if error:response['warnings'].append({'code':getattr(error,'code','WORKER_ERROR'),
            'message':'Source is saved; follow-up remains pending. Inspect its jobs before retrying follow-up.'})

    def op_request_backfill(self,response):
        r=self.request;expect(r.get('confirmed') is True and r.get('provider_permission') is True,message='Backfill requires explicit confirmation and provider permission.')
        refs=self._refs(r.get('refs',[]),200,versions=False);identity=self._provider_identity()
        with self.connection(write=True) as conn:
            conn.pm_authorized=True;replay=self._receipt(conn,'request_backfill')
            if replay:return replay
            self._assert_store(conn,response,task=False)
            heads=refs or [dict(kind=row['kind'],id=row['record_id'],version=row['current_version']) for row in conn.execute('SELECT * FROM pm_records WHERE deleted_at_ms IS NULL ORDER BY kind,record_id LIMIT 200')]
            if getattr(self,'_writer_protocol',1)==2:
                task=conn.execute('SELECT scope_json FROM pm_task_runs WHERE task_run_id=?',(r['task_run_id'],)).fetchone()
                expect(task is not None,'REQUEST_BINDING_REQUIRED','Backfill requires its exact task scope.')
                selected=[]
                for ref in heads:
                    _,payload=self._head(conn,ref['kind'],ref['id'])
                    allowed=payload is not None and payload['authority']!='user_intent' and self._scope_matches(payload['scope'],json.loads(task['scope_json']))
                    if refs:expect(allowed,'SCOPE_MISMATCH','Request intent and records outside this task scope cannot be sent for backfill.')
                    if allowed:selected.append(ref)
                heads=selected
            response['data']={'requested_count':len(heads),'job_ids':[],'bounded':True};receipt=self._save_receipt(conn,'request_backfill',response)
            for ref in heads:
                head,payload=self._head(conn,ref['kind'],ref['id'])
                expect(payload is not None and head['deleted_at_ms'] is None,'STALE_RECORD','Backfill source is missing/deleted.')
                if ref.get('version'):expect(head['current_version']==ref['version'],'STALE_RECORD','Backfill version changed.')
                text=self._embedding_input(payload);target={'kind':ref['kind'],'id':ref['id'],'version':head['current_version'],'input_sha256':digest(text.encode()),'provider':identity}
                response['data']['job_ids'].append(self._enqueue(conn,receipt,'embedding',target,{'text':text},state='blocked' if self.embedding_config['mode']=='off' else 'queued'))
            self._event(conn,receipt,0,'backfill_requested',extra={'count':len(heads)});response['follow_up']={'job_ids':response['data']['job_ids'],'worker_state':'not_started'};self._finish_receipt(conn,response)
        return response

    def _ensure_task_state(self,conn,task):
        old=conn.execute('SELECT * FROM pm_task_state WHERE task_run_id=?',(task['task_run_id'],)).fetchone()
        if old:
            expect((old['host_session_key'],old['agent_id'],old['store_epoch'])==(task['host_session_key'],task['agent_id'],self.request['store_epoch']),
                   'OWNER_MISMATCH','Continuity task binding differs.')
            expect(old['context_generation']<=task['context_generation'],'REBASE_REQUIRED','A newer continuity generation exists.')
            if old['context_generation']<task['context_generation']:
                conn.execute('UPDATE pm_task_state SET context_generation=?,compaction_generation=?,resume_required=1,resume_read_generation=NULL,recovered_generation=NULL,updated_at_ms=? WHERE task_run_id=?',
                             (task['context_generation'],task['context_generation'],self.now(),task['task_run_id']))
        else:
            self._insert(conn,'pm_task_state',{'task_run_id':task['task_run_id'],'host_session_key':task['host_session_key'],'agent_id':task['agent_id'],
                'store_epoch':self.request['store_epoch'],'context_generation':task['context_generation'],'compaction_generation':task['context_generation'],
                'resume_required':1,'provisional_revision':0,'updated_at_ms':self.now()})

    def _workspace_db_hint(self):
        return str(Path(getattr(self,'workspace_root',self.project_root))/'project_memory/memory.sqlite')

    def _workspace_snapshot(self,working_files):
        root=Path(getattr(self,'workspace_root',self.project_root));hint=self._workspace_db_hint()
        def git(*arguments):
            try:
                # 6.6.5 Windows build 3 (W15): never inherit the MCP server's request pipe.
                run=self.L.run_quiet(['git','-C',str(root),*arguments],timeout=5)
                return run.stdout.strip() if run.returncode==0 else None
            except (OSError,self.L.subprocess.SubprocessError):return None
        head=git('rev-parse','HEAD');branch=git('branch','--show-current');status=git('status','--porcelain=v1','--untracked-files=all')
        files=[]
        for item in working_files or []:
            raw=item.get('path') if isinstance(item,dict) else item
            absolute,display=self.L._safe_project_file(hint,raw)
            entry=self._redact_value(copy.deepcopy(item) if isinstance(item,dict) else {'path':str(raw)})
            entry.update(path=display if absolute else raw,workspace_state=('present' if os.path.isfile(absolute) else 'missing') if absolute else 'outside-project-or-invalid',checkpoint_sha256=self.L._full_hash_file(absolute) if absolute else None)
            files.append(entry)
        return {'project_root_sha256':hashlib.sha256(str(root.resolve()).encode()).hexdigest(),
                'git_branch':branch,'git_head':head if head and re.fullmatch(r'[0-9a-fA-F]{40,64}',head) else None,
                'git_dirty_paths':[self.L.redact_text(line[3:]) for line in (status or '').splitlines()[:200]],'working_files':files}

    def _reconcile_workspace(self,payload):
        before=payload.get('_workspace') or {};current=self._workspace_snapshot(payload.get('working_files'))
        previous={item.get('path'):item for item in before.get('working_files',[]) if isinstance(item,dict)}
        changed=[];missing=[];invalid=[]
        for item in current['working_files']:
            if item['workspace_state']=='outside-project-or-invalid':invalid.append(item['path'])
            elif item['workspace_state']=='missing':missing.append(item['path'])
            elif previous.get(item['path'],{}).get('checkpoint_sha256')!=item['checkpoint_sha256']:changed.append(item['path'])
        git_changes=[key for key in ('git_branch','git_head','project_root_sha256') if before.get(key) and before[key]!=current.get(key)]
        return {'required':bool(changed or missing or invalid or git_changes),'changed_files':changed,'missing_files':missing,'invalid_files':invalid,'git_changes':git_changes,'current':current}

    def _checkpoint_payload(self,value):
        allowed=set(self.L.CHECKPOINT_REQUIRED_FIELDS)|set(self.L.CHECKPOINT_OPTIONAL_LIST_FIELDS)|{
            'payload_version','project_id','task_run_id','context_generation','scope','worktree_observation','source_refs','last_durable_step_id','provisional_drafts'}
        expect(isinstance(value,dict) and not(set(value)-allowed),message='Unknown checkpoint payload fields.')
        expect(value.get('payload_version')==2,'UNSUPPORTED_VERSION','New task checkpoints require payload_version=2.')
        for field in ('project_id','task_run_id','context_generation'):
            expect(value.get(field)==self.request.get(field),'OWNER_MISMATCH','Checkpoint binding differs from the request.')
        payload=copy.deepcopy(value);payload['scope']=self._scope(payload.get('scope'),self.request['project_id'])
        payload['source_refs']=self._refs(payload.get('source_refs',[]),field='source_refs')
        for entry in payload.get('working_files',[]):
            if isinstance(entry,dict) and 'path' in entry:entry['path']=self._relative_path(entry['path'])
            elif isinstance(entry,str):self._relative_path(entry)
        # The retained validator captures Git/filesystem observations before opening source storage.
        binding={k:copy.deepcopy(payload[k]) for k in ('project_id','task_run_id','context_generation','scope','source_refs')}
        missing=[field for field in self.L.CHECKPOINT_REQUIRED_FIELDS if field not in payload]
        expect(not missing,message='Checkpoint is missing required fields: '+', '.join(missing))
        for field in ('objective','current_subtask','exact_next_action','last_completed'):
            expect(isinstance(payload[field],str) and payload[field].strip(),message='Checkpoint '+field+' must be nonempty.')
        original_files=copy.deepcopy(payload.get('working_files',[]))
        payload=self.L._normalize_checkpoint_collections(self._redact_value(payload))
        payload['_workspace']=self._workspace_snapshot(original_files)
        payload['working_files']=payload['_workspace']['working_files']
        payload.update(binding)
        expect(len(canonical(payload).encode())<=65536,message='Checkpoint exceeds 64 KiB after redaction and observations.')
        return payload

    def _insert_task_checkpoint(self,conn,task,payload,operation,*,clone_from=None,delivery_id=None,advance=True):
        if advance:self._ensure_task_state(conn,task)
        row=conn.execute('SELECT * FROM pm_task_state WHERE task_run_id=?',(task['task_run_id'],)).fetchone()
        state=dict(row) if row else {}
        actor={k:task[k] for k in ('host_session_key','agent_id','task_run_id')}
        key=digest({'owner':actor,'operation':operation,'operation_id':delivery_id or self.request['operation_id']})
        collision=conn.execute('SELECT * FROM checkpoints WHERE idempotency_key=?',(key,)).fetchone()
        if collision:
            expect((collision['host_session_key'],collision['agent_id'])==(task['host_session_key'],task['agent_id']),
                   'OWNER_MISMATCH','Checkpoint key belongs to a different owner.')
            meta=conn.execute('SELECT task_run_id FROM pm_checkpoint_meta WHERE checkpoint_id=?',(collision['checkpoint_id'],)).fetchone()
            expect(meta is not None and meta['task_run_id']==task['task_run_id'],'OWNER_MISMATCH','Checkpoint key belongs to another task.')
            expect(collision['payload_sha256']==digest(payload),'IDEMPOTENCY_KEY_REUSE','Checkpoint key payload differs.')
            return collision['checkpoint_id']
        checkpoint='CP-'+str(uuid.uuid4());now=self._timestamp()
        self._insert(conn,'checkpoints',{'checkpoint_id':checkpoint,'host_session_key':task['host_session_key'],'agent_id':task['agent_id'],
            'parent_checkpoint_id':state.get('last_checkpoint_id') if advance else None,'generation':task['context_generation'],'trigger':self.request.get('trigger','semantic_change'),
            'status':'provisional','payload_json':canonical(payload),'payload_sha256':digest(payload),'created_ts':now,'updated_ts':now,'idempotency_key':key})
        checkpoint_meta={'checkpoint_id':checkpoint,'task_run_id':task['task_run_id'],'payload_version':payload['payload_version'],
            'context_generation':task['context_generation'],'scope_json':task['scope_json'],
            'owner_provenance_json':canonical({'actor':actor,'origin':'explicit_clone' if clone_from else 'task_checkpoint','cloned_from':clone_from}),
            'imported_legacy':0}
        if payload['payload_version']==3:
            ref=payload['active_request_ref']
            checkpoint_meta.update(active_request_id=ref['id'],intent_revision=ref['intent_revision'],request_record_version=ref['record_version'],input_revision=ref['input_revision'],request_binding_revision=ref['binding_revision'])
        self._insert(conn,'pm_checkpoint_meta',checkpoint_meta)
        if advance:
            recovered=not task['baseline_required'] and state['resume_read_generation']==task['context_generation']
            conn.execute('UPDATE pm_task_state SET last_checkpoint_id=?,provisional_revision=provisional_revision+1,resume_required=?,recovered_generation=?,updated_at_ms=? WHERE task_run_id=?',
                         (checkpoint,0 if recovered else state['resume_required'],task['context_generation'] if recovered else state['recovered_generation'],self.now(),task['task_run_id']))
        return checkpoint

    def _publish_task_projection(self,task):
        directory=self.directory/'runtime/tasks'/task['task_run_id'];directory.mkdir(parents=True,exist_ok=True)
        publication=self._guard(str(directory/'CURRENT')+'.publication')
        try:
            with self.connection(plane='continuity') as conn:
                self._assert_continuity(conn);state=conn.execute('SELECT * FROM pm_task_state WHERE task_run_id=?',(task['task_run_id'],)).fetchone()
                if not state:return
                state=dict(state);checkpoint=conn.execute('SELECT * FROM checkpoints WHERE checkpoint_id=?',(state['last_checkpoint_id'],)).fetchone()
                payload=json.loads(checkpoint['payload_json']) if checkpoint else None
            text='# Task continuity (provisional)\n\n'+('Checkpoint: '+state['last_checkpoint_id']+'\n\n'+payload.get('current_subtask','')+'\n\nNext: '+payload.get('exact_next_action','') if payload else 'No semantic checkpoint yet.')
            if state['resume_required']:text+='\n\nRecovery required. Prepare complete durable context before a source mutation.\n'
            self.L.atomic_write_text(str(directory/'CURRENT.md'),text,mode=0o600)
            self.L.atomic_write_text(str(directory/'current.json'),canonical({'projection_version':1,'authoritative':False,'task_state':state,'checkpoint':payload}),mode=0o600)
        finally:self.L._release_io_guard(publication)

    def op_checkpoint_task(self,response):
        # Replay depends on stable store identity, not later mutable workspace state.
        with self.connection() as conn:self._assert_store(conn,response,task=False)
        with self.connection(plane='continuity') as conn:
            self._assert_continuity(conn);replay=self._receipt(conn,'checkpoint_task',plane='continuity')
            if replay:return replay
        with self.connection() as conn:self._assert_store(conn,response)
        payload=self._checkpoint_payload(self.request.get('payload'))
        task=self._accept_checkpoint(response,payload,'checkpoint_task')
        try:self._publish_task_projection(task)
        except (PMError,sqlite3.Error,OSError):response['warnings'].append({'code':'FOLLOW_UP_FAILED','message':'Checkpoint saved; task projection is stale.'})
        return response

    def _causal_key(self,task):
        return 'pm_continuity_order_'+digest([self.request['store_epoch'],task['task_run_id']])

    def _causal_order(self,conn,task):
        value=metadata(conn,'continuity').get(self._causal_key(task))
        return tuple(json.loads(value)) if value else None

    def _advance_causal_order(self,conn,task,change_id,direct=False):
        # A direct checkpoint accepted after observing change N supersedes queued N.
        # A later source change N+1 may advance continuity when it is delivered.
        value=[task['context_generation'],change_id,int(direct)]
        set_meta(conn,self._causal_key(task),canonical(value),'continuity')

    def _accept_checkpoint(self,response,payload,operation,clone_from=None):
        coordination=self._coordination_task()
        with self._coordinate(worktree_id=coordination['worktree_id'],task_id=coordination['task_id']):
            with self.connection() as conn:
                _,task=self._assert_store(conn,response);self._task_active(task)
                accepted_at=self._clock_validate(conn);lease=self._lease_check(conn,task)
                task_scope=json.loads(task['scope_json'])
                expect(payload['scope']==task_scope,'SCOPE_MISMATCH',"Checkpoint scope must be its task's exact scope; "
                       "details.expected_scope has it. Nothing was saved.",{'expected_scope':task_scope})
                self._validate_dependencies(conn,payload['source_refs'])
                high=conn.execute('SELECT COALESCE(MAX(change_id),0) FROM pm_changes').fetchone()[0]
            self.fault('checkpoint_authority_validated',task=task,operation=operation)
            # Ownership/control operations participate in the same short task guard.
            # The durable read is closed before this independent continuity commit.
            with self.connection(write=True,semantic=True,plane='continuity') as conn:
                conn.pm_authorized=True;self._assert_continuity(conn)
                replay=self._receipt(conn,operation,plane='continuity')
                if replay:response.clear();response.update(replay);return task
                now=self._clock_validate(conn,'continuity',accepted_at)
                if lease:expect(lease['expires_at_ms'] is not None and lease['expires_at_ms']>now,'FENCE_EXPIRED','Lease expired before checkpoint acceptance.')
                set_meta(conn,'pm_last_clock_ms',now,'continuity')
                checkpoint=self._insert_task_checkpoint(conn,task,payload,operation,clone_from=clone_from)
                self._advance_causal_order(conn,task,high,direct=True)
                response['data']={'checkpoint_id':checkpoint,'payload_version':2,'payload_sha256':digest(payload),'context_generation':task['context_generation'],'provisional':True}
                if clone_from:response['data']['cloned_from']=clone_from
                self._save_receipt(conn,operation,response,plane='continuity');self._finish_receipt(conn,response,plane='continuity')
        return task

    def op_resume_task(self,response):
        coordination=self._coordination_task()
        with self._coordinate(worktree_id=coordination['worktree_id'],task_id=coordination['task_id']):
            with self.connection() as conn:
                _,task=self._assert_store(conn,response,binding=False)
            with self.connection(write=True,plane='continuity') as conn:
                conn.pm_authorized=True;self._assert_continuity(conn);self._ensure_task_state(conn,task)
                state=dict(conn.execute('SELECT * FROM pm_task_state WHERE task_run_id=?',(task['task_run_id'],)).fetchone())
                checkpoint=conn.execute('SELECT * FROM checkpoints WHERE checkpoint_id=?',(state['last_checkpoint_id'],)).fetchone()
                payload=json.loads(checkpoint['payload_json']) if checkpoint else None
                if payload:
                    expect(payload.get('payload_version') in {1,2},'UNSUPPORTED_VERSION','Future checkpoint payload is preserved but cannot be interpreted.')
                    expect(digest(payload)==checkpoint['payload_sha256'],'RECOVERY_REQUIRED','Checkpoint checksum mismatch.')
                conn.execute('UPDATE pm_task_state SET resume_read_generation=?,updated_at_ms=? WHERE task_run_id=?',(task['context_generation'],self.now(),task['task_run_id']))
        reconciliation=self._reconcile_workspace(payload) if payload else {'semantic_checkpoint_missing':True}
        response['data']={'task_run_id':task['task_run_id'],'context_generation':task['context_generation'],'checkpoint_id':state['last_checkpoint_id'],
                          'payload':payload,'provisional':True,'baseline_required':bool(task['baseline_required']),'recovery_required':bool(state['resume_required'] or task['baseline_required']),
                          'mutation_ready':False,'reconciliation':reconciliation}
        return response

    def op_rebind_task_checkpoint(self,response):
        r=self.request;expect(r.get('confirmed') is True,message='Checkpoint cloning requires explicit confirmation.');identifier(r.get('checkpoint_id'),'checkpoint_id')
        with self.connection() as conn:self._assert_store(conn,response,task=False)
        with self.connection(plane='continuity') as conn:
            self._assert_continuity(conn);replay=self._receipt(conn,'rebind_task_checkpoint',plane='continuity')
            if replay:return replay
            original=conn.execute('SELECT * FROM checkpoints WHERE checkpoint_id=?',(r['checkpoint_id'],)).fetchone();expect(original is not None,message='Checkpoint not found.')
            original=dict(original);payload=json.loads(original['payload_json']);expect(payload.get('payload_version') in {1,2},'UNSUPPORTED_VERSION','Future payload cannot be rebound.')
            expect(digest(payload)==original['payload_sha256'],'RECOVERY_REQUIRED','Original checkpoint checksum mismatch.')
        with self.connection() as conn:_,task=self._assert_store(conn,response);self._task_active(task)
        payload.pop('_workspace',None);payload.update(payload_version=2,project_id=r['project_id'],task_run_id=task['task_run_id'],context_generation=task['context_generation'],scope=json.loads(task['scope_json']))
        payload=self._checkpoint_payload(payload)
        provenance={'checkpoint_id':original['checkpoint_id'],'payload_sha256':original['payload_sha256'],'host_session_key':original['host_session_key'],'agent_id':original['agent_id']}
        self._accept_checkpoint(response,payload,'rebind_task_checkpoint',clone_from=provenance)
        return response

    def _ack_baseline(self,task):
        if not Path(self.cdb).exists():return
        with self._coordinate(worktree_id=task['worktree_id'],task_id=task['task_id']):
            with self.connection() as conn:
                _,fresh=self._assert_store(conn,self.envelope(self.request))
                expect(fresh['status']=='active' and not fresh['baseline_required'] and fresh['context_generation']==task['context_generation'],
                       'REBASE_REQUIRED','Task changed before continuity baseline acknowledgment.')
            with self.connection(write=True,plane='continuity') as conn:
                conn.pm_authorized=True;self._assert_continuity(conn);self._ensure_task_state(conn,fresh)
                conn.execute('UPDATE pm_task_state SET recovered_generation=?,resume_required=0,updated_at_ms=? WHERE task_run_id=? AND context_generation=?',
                             (fresh['context_generation'],self.now(),fresh['task_run_id'],fresh['context_generation']))

    def op_promote_task_checkpoint(self,response):
        r=self.request;identifier(r.get('checkpoint_id'),'checkpoint_id')
        # An already committed promotion is replayed before opening continuity.
        with self.connection() as conn:
            replay=self._receipt(conn,'promote_task_checkpoint')
            if replay:return replay
        with self.connection(plane='continuity') as conn:
            self._assert_continuity(conn)
            row=conn.execute('SELECT c.*,m.task_run_id FROM checkpoints c JOIN pm_checkpoint_meta m ON m.checkpoint_id=c.checkpoint_id WHERE c.checkpoint_id=?',(r['checkpoint_id'],)).fetchone()
            expect(row is not None,'VALIDATION_ERROR','Unknown checkpoint.')
            expect((row['host_session_key'],row['agent_id'],row['task_run_id'])==(r['host_session_key'],r['agent_id'],r['task_run_id']),
                   'OWNER_MISMATCH','Promote only this task checkpoint, or explicitly clone first.')
            payload=json.loads(row['payload_json']);expect(payload.get('payload_version')==2,'UNSUPPORTED_VERSION','Clone legacy checkpoints into a task before promotion.')
            expect(digest(payload)==row['payload_sha256'],'RECOVERY_REQUIRED','Checkpoint checksum mismatch.')
            promotion={'checkpoint_id':row['checkpoint_id'],'payload_sha256':row['payload_sha256'],'source_refs':self._refs(payload.get('source_refs',[]),field='source_refs')}
        return self._commit_memory(response,'promote_task_checkpoint',promotion)

    def _pending_event_paths(self):
        return sorted((self.directory/'runtime/pending').glob('v61-*.json'))

    def _reconcile_pending(self):
        paths=self._pending_event_paths()
        expect(os.name!='nt' or not paths,'RECOVERY_REQUIRED',
               'Legacy Windows emergency markers require explicit reconciliation; retained files are not retired by the API-1 path.')
        for path in paths[:20]:
            pending=strict_loads(path.read_text(encoding='utf-8'));request=pending.get('request')
            expect(pending.get('pending_version')==1 and isinstance(request,dict) and pending.get('request_sha256')==digest(request),
                   'RECOVERY_REQUIRED','Pending emergency event is invalid; preserve and inspect it.')
            expect(request.get('project_id')==self.request.get('project_id') and request.get('store_epoch')==self.request.get('store_epoch'),
                   'EPOCH_CHANGED','Pending event belongs to a different store epoch; explicit reconciliation is required.')
            other=Core(self.L,self.db,self.explicit_direct,clock=self.clock,allowed_roots=self.allowed_roots)
            result=other.execute('context_reset',request)
            expect(result['ok'] and result.get('durable_committed'),'RECOVERY_REQUIRED','Pending compaction could not be reconciled.',{'event_file':path.name,'error':result.get('error')})
            completed=path.parent/'processed';completed.mkdir(exist_ok=True)
            os.replace(path,completed/path.name)
        expect(not self._pending_event_paths(),'RECOVERY_REQUIRED','More pending recovery events remain; retry reconciliation.')

    def write_pending_reset(self,request):
        expect(os.name!='nt','UNSUPPORTED_VERSION','Windows lifecycle input requires the API-2 notice path.')
        self._check_v8_boundary()
        request=self.validate_request('context_reset',request)
        directory=self.directory/'runtime/pending';directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        path=directory/('v61-'+request['operation_id']+'.json')
        self.L.atomic_write_text(str(path),canonical({'pending_version':1,'request':request,'request_sha256':digest(request)}),mode=0o600)
        return str(path)

    def _cleanup(self,conn,limit):
        now=self.now();removed={}
        context_predicate='(expires_at_ms<? OR revoked_at_ms IS NOT NULL)'
        if getattr(self,'_writer_protocol',1)==2:
            # Expired/revoked tickets still authenticate immutable accepted
            # source manifests. Keeping evidence never renews ticket authority.
            context_predicate+=' AND NOT EXISTS (SELECT 1 FROM pm_commits c WHERE c.context_id=pm_contexts.context_id)'
        contexts=[r[0] for r in conn.execute('SELECT context_id FROM pm_contexts WHERE '+context_predicate+' ORDER BY expires_at_ms LIMIT ?',(now,limit))]
        for context_id in contexts:conn.execute('DELETE FROM pm_contexts WHERE context_id=?',(context_id,))
        removed['contexts']=len(contexts)
        days=(self.interface.get('jobs') or {}).get('terminal_retention_days',30);integer(days,1,3650,'terminal_retention_days')
        job_predicate="state IN ('succeeded','obsolete','cancelled') AND updated_at_ms<?"
        if getattr(self,'_writer_protocol',1)==2:
            job_predicate+=" AND NOT EXISTS (SELECT 1 FROM pm_commits c WHERE c.receipt_id=pm_jobs.receipt_id AND (c.operation_type IN ('commit_memory','promote_task_checkpoint','request_complete') OR EXISTS (SELECT 1 FROM pm_request_bindings b WHERE b.completion_receipt_id=c.receipt_id)))"
        jobs=[r[0] for r in conn.execute('SELECT job_id FROM pm_jobs WHERE '+job_predicate+' ORDER BY updated_at_ms LIMIT ?',(now-days*86400000,limit))]
        for job_id in jobs:conn.execute('DELETE FROM pm_jobs WHERE job_id=?',(job_id,))
        removed['terminal_jobs']=len(jobs)
        days=(self.interface.get('changes') or {}).get('retention_days',7);integer(days,1,3650,'changes.retention_days')
        # Delete only a contiguous prefix of complete operation groups. Receipts/history/inboxes remain.
        groups=conn.execute('SELECT receipt_id,MIN(change_id) AS first,MAX(change_id) AS tail,MAX(created_at_ms) AS newest,COUNT(*) AS n FROM pm_changes GROUP BY receipt_id ORDER BY first LIMIT ?',(limit,)).fetchall()
        floor=int(metadata(conn).get('pm_change_retention_floor',0));count=0
        for group in groups:
            if group['newest']>=now-days*86400000 or count+group['n']>limit:break
            if getattr(self,'_writer_protocol',1)==2 and conn.execute("SELECT 1 FROM pm_commits WHERE receipt_id=? AND operation_type IN ('commit_memory','promote_task_checkpoint','request_complete')",(group['receipt_id'],)).fetchone():
                # Source provenance still requires these exact events. Stop at
                # the protected operation to preserve a contiguous cursor floor.
                break
            conn.execute('DELETE FROM pm_changes WHERE receipt_id=?',(group['receipt_id'],));floor=group['tail'];count+=group['n']
        if count:set_meta(conn,'pm_change_retention_floor',floor)
        removed['change_events']=count;removed['retention_floor']=floor
        return removed

    def _cleanup_continuity(self,limit,protected):
        # Receipt/inbox references and current/parent recovery links outrank age.
        from datetime import datetime,timezone
        cutoff=datetime.fromtimestamp((self.now()-90*86400000)/1000,timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        removed=[]
        with self.connection(write=True,semantic=True,plane='continuity') as conn:
            conn.pm_authorized=True;self._assert_continuity(conn)
            rows=conn.execute("""SELECT c.checkpoint_id FROM checkpoints c LEFT JOIN pm_checkpoint_meta m ON m.checkpoint_id=c.checkpoint_id
                WHERE c.updated_ts<? AND COALESCE(m.imported_legacy,0)=0
                AND NOT EXISTS(SELECT 1 FROM pm_task_state s WHERE s.last_checkpoint_id=c.checkpoint_id)
                AND NOT EXISTS(SELECT 1 FROM agent_state s WHERE s.last_checkpoint_id=c.checkpoint_id)
                AND NOT EXISTS(SELECT 1 FROM checkpoints child WHERE child.parent_checkpoint_id=c.checkpoint_id)
                AND NOT EXISTS(SELECT 1 FROM pm_continuity_receipts r WHERE instr(r.result_json,c.checkpoint_id)>0)
                AND NOT EXISTS(SELECT 1 FROM pm_delivery_inbox r WHERE instr(r.result_json,c.checkpoint_id)>0)
                ORDER BY c.updated_ts LIMIT ?""",(cutoff,limit)).fetchall()
            for row in rows:
                checkpoint=row[0]
                if checkpoint in protected:continue
                conn.execute('DELETE FROM pm_checkpoint_meta WHERE checkpoint_id=?',(checkpoint,))
                conn.execute('DELETE FROM checkpoints WHERE checkpoint_id=?',(checkpoint,));removed.append(checkpoint)
        # 7.2: pruned checkpoints leave checkpoint search too (their own index file); search
        # never shows a checkpoint the store no longer holds, even before the index has caught up.
        try:
            forgotten=load_module('pm720_checkpoint_index','memory_v72_checkpoint_index.py').forget(self.directory,removed)
        except Exception:
            forgotten={'state':'pending','checkpoints_removed':0,'texts_removed':0}
        return {'pruned_checkpoints':len(removed),'retained_receipts_and_inboxes':True,'retention_days':90,
                'checkpoint_search':forgotten}

    def op_maintenance(self,response):
        r=self.request;expect(r.get('confirmed') is True,message='Maintenance requires explicit confirmation.')
        action=r.get('action');expect(action in {'cleanup','reindex_fts','index_policy','index_snapshot','refresh_index','resolve_clock','close_abandoned_request'},message='Unsupported maintenance action; arbitrary SQL/meta mutation is unavailable.')
        limit=r.get('limit',100);integer(limit,1,1000,'limit')
        value=self._redact_value(r.get('value'))
        if action=='index_policy':
            expect(isinstance(value,dict) and not(set(value)-{'kind','id','visibility','group_name'}),message='Invalid index policy.')
            expect(value.get('kind') in {'task','decision','artifact'} and value.get('visibility','auto') in {'auto','pinned','hidden'},message='Unsupported index policy.')
            identifier(value.get('id'),'record id')
        if action=='index_snapshot':expect(isinstance(value,list) and 1<=len(value)<=24 and all(isinstance(x,str) and len(x)<=1000 for x in value),message='Snapshot must contain 1-24 bounded text bullets.')
        with self.connection(write=True,semantic=action in {'index_policy','index_snapshot'},maintenance=action=='reindex_fts') as conn:
            conn.pm_authorized=True;replay=self._receipt(conn,'maintenance')
            if replay:return replay
            self._assert_store(conn,response,task=False)
            if action!='resolve_clock':self._clock_check(conn)
            else:set_meta(conn,'pm_last_clock_ms',self.now())
            state=self.L._index_projection_state(conn)
            if action in {'index_policy','index_snapshot'}:
                integer(r.get('expected_revision'),0,2**53,'expected_revision')
                expect(r['expected_revision']==state['source_revision'],'STALE_RECORD','INDEX source revision changed.')
            if action=='cleanup':
                data=self._cleanup(conn,limit);protected={row[0] for row in conn.execute('SELECT DISTINCT checkpoint_id FROM checkpoint_promotions')}
            elif action=='reindex_fts':
                # Explicit repair may replace only the derived search table, never source history.
                conn.execute('DROP TABLE IF EXISTS mem_fts');conn.execute(self.L.FTS_SCHEMA);set_meta(conn,'pm_fts_capability','available')
                for row in conn.execute('SELECT kind,record_id FROM pm_records').fetchall():self._keyword(conn,self._head(conn,row['kind'],row['record_id'])[1],replace=False)
                data={'keyword_status':'rebuilt'}
            elif action=='index_policy':
                expect(conn.execute('SELECT 1 FROM pm_records WHERE kind=? AND record_id=?',(value['kind'],value['id'])).fetchone(),message='Unknown policy source record.')
                conn.execute('INSERT INTO index_item_policy(kind,ref_id,visibility,group_name,updated_ts) VALUES(?,?,?,?,?) ON CONFLICT(kind,ref_id) DO UPDATE SET visibility=excluded.visibility,group_name=excluded.group_name,updated_ts=excluded.updated_ts',
                             (value['kind'],value['id'],value.get('visibility','auto'),value.get('group_name'),self._timestamp()))
                data={'index_policy':value}
            elif action=='index_snapshot':
                self.L._store_index_snapshot(conn,value,self._timestamp(),source='curated');data={'snapshot_bullets':len(value)}
            elif action=='close_abandoned_request':data=self._close_abandoned_request(conn,value)
            else:data={'action':action}
            response['data']=data;receipt=self._save_receipt(conn,'maintenance',response)
            if action=='close_abandoned_request':
                self._event(conn,receipt,0,'request_closed','task',data['closed_request_id'],data['record_version'],
                            extra={'action':action,'reason':data['reason'],'owner_task_run_id':data['owner_task_run_id']})
            else:self._event(conn,receipt,0,'policy_changed' if action in {'index_policy','index_snapshot'} else 'maintenance',extra={'action':action})
            if action in {'index_policy','index_snapshot','refresh_index','reindex_fts'}:
                self.L._mark_index_dirty(conn,'maintenance:'+action)
                job=self._enqueue(conn,receipt,'projection_refresh',{'target':'INDEX.md'},{'revision':self.L._index_projection_state(conn)['source_revision']})
                response['follow_up']={'job_ids':[job],'worker_state':'not_started'}
            self._finish_receipt(conn,response)
        if action=='cleanup':response['follow_up']['continuity_cleanup']=self._cleanup_continuity(limit,protected)
        return response

    ABANDONED_AFTER_MS=24*3600*1000

    def _close_abandoned_request(self,conn,value):
        """6.6.7 (F25): mark another chat's left request closed, when the person asks.

        Only the chat that started a request can complete or cancel it, so a request whose
        chat never came back stayed "active" in history for good (seen on a Windows VM).
        With the person's explicit word (maintenance `confirmed`), a later chat may close it
        once its owning chat has been idle for 24 hours (or is closed) and holds no lease.
        Nothing about the request is rewritten: the closing receipt names the exact saved
        version, history shows it as closed, and any later save of that request (a new
        version, for example when its chat comes back) shows it as open again.
        """
        expect(isinstance(value,dict) and set(value)<={'request_id','reason'} and isinstance(value.get('request_id'),str),
               message='close_abandoned_request needs value.request_id and may take a short value.reason.')
        rid=value['request_id'];identifier(rid,'request_id');reason=value.get('reason')
        expect(reason is None or (isinstance(reason,str) and len(reason)<=300),message='value.reason must be at most 300 characters.')
        head,payload=self._head(conn,'task',rid)
        expect(payload is not None and payload.get('authority')=='user_intent' and head['deleted_at_ms'] is None,
               'REQUEST_BINDING_REQUIRED','No saved request has this ID.')
        lifecycle=(payload.get('content') or {}).get('request',{}).get('lifecycle')
        expect(lifecycle in {'active','paused','completion_pending'},'STALE_REQUEST','This request is already '+str(lifecycle)+'; nothing to close.')
        prior=conn.execute("SELECT record_version FROM pm_changes WHERE kind='task' AND record_id=? AND action='request_closed' "
                           'ORDER BY change_id DESC LIMIT 1',(rid,)).fetchone()
        expect(prior is None or prior[0]!=payload['version'],'STALE_REQUEST','This request was already closed.')
        binding=conn.execute('SELECT * FROM pm_request_bindings WHERE active_request_id=? AND selected=1 '
                             'ORDER BY binding_revision DESC LIMIT 1',(rid,)).fetchone()
        owner=None
        if binding is not None:
            run=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(binding['task_run_id'],)).fetchone()
            if run is not None:
                owner=run['task_run_id'];now=self.now()
                expect(not (run['host_session_key']==self.request.get('host_session_key') and run['agent_id']==self.request.get('agent_id')),
                       'OWNER_MISMATCH','This chat started the request: cancel it with request_capture mode cancel instead.')
                last=conn.execute('SELECT MAX(committed_at_ms) FROM pm_commits WHERE task_run_id=?',(owner,)).fetchone()[0] or 0
                idle=now-max(run['updated_at_ms'],last)
                lease=conn.execute('SELECT 1 FROM pm_leases WHERE owner_task_run_id=? AND (expires_at_ms IS NULL OR expires_at_ms>?)',(owner,now)).fetchone()
                expect(run['status']!='active' or (idle>=self.ABANDONED_AFTER_MS and lease is None),'REQUEST_IN_USE',
                       'The chat that started this request was active in the last 24 hours. Ask in that chat, or try again later.',
                       details={'idle_hours':max(0,idle)//3600000,'required_idle_hours':self.ABANDONED_AFTER_MS//3600000,'lease_held':lease is not None})
        return {'action':'close_abandoned_request','closed_request_id':rid,'record_version':payload['version'],
                'lifecycle_before':lifecycle,'owner_task_run_id':owner,'reason':reason,
                'request_record_changed':False}

    def op_import_ferry(self,response):
        expect(os.name!='nt','UNSUPPORTED_VERSION','Windows ferry import requires the request-bound API-2 path.')
        r=self.request;expect(r.get('confirmed') is True,message='Ferry import requires explicit confirmation.')
        # Lost acknowledgment can replay after the input has already moved to processed storage.
        with self.connection() as conn:
            replay=self._receipt(conn,'import_ferry')
            if replay:return replay
        expect(isinstance(r.get('path'),str),message='Ferry path is required.')
        path=Path(r['path']).resolve()
        expect(path.is_file() and any(path==base or base in path.parents for base in self.allowed_roots),'SCOPE_MISMATCH','Ferry is outside the adapter allowlist.')
        data=strict_loads(path.read_bytes());legacy=data.get('format_version')!=2;identity=self._provider_identity()
        if legacy:
            expect(r.get('legacy_policy')=='hints','UNSUPPORTED_VERSION','Legacy ferries require explicit legacy_policy=hints; they cannot establish current vectors.')
            # The retained validator performs finite/dimension checks on unversioned legacy input.
            ferry=self.L.read_ferry(str(path))
            expect(all(finite_f32(v) for item in ferry['items'] for v in item['vector']),message='Legacy ferry vector exceeds finite float32 range.')
        else:
            expect(not(set(data)-{'format_version','project_id','store_epoch','job_id','claim_token','claim_generation','kind','id','record_version','input_sha256','provider_fingerprint','model_id','model_revision','dimension','encoding','vector'}),message='Unknown ferry v2 fields.')
            expect(data.get('project_id')==r['project_id'] and data.get('store_epoch')==r['store_epoch'],'EPOCH_CHANGED','Ferry belongs to another project/epoch.')
            uuid_field(data.get('job_id'),'job_id');integer(data.get('claim_generation'),1,2**53,'claim_generation')
            integer(data.get('dimension'),1,65536,'dimension');integer(data.get('record_version'),1,2**53,'record_version')
            vector=data.get('vector');expect(isinstance(vector,list) and len(vector)==data['dimension'] and all(finite_f32(x) for x in vector),message='Invalid ferry vector.')
            expect(data.get('encoding')=='f32le',message='Unsupported ferry encoding.')
            packed=struct.pack('<%df'%len(vector),*vector)
        with self.connection(write=True,semantic=legacy) as conn:
            conn.pm_authorized=True;replay=self._receipt(conn,'import_ferry')
            if replay:return replay
            self._assert_store(conn,response,task=False);self._clock_check(conn)
            if legacy:
                for item in ferry['items']:
                    kind=self._kind(item['kind']);head,_=self._head(conn,kind,item['ref_id']);expect(head is not None,message='Unknown legacy ferry source.')
                    conn.execute('INSERT INTO embeddings(kind,ref_id,model,dim,vec,updated_ts) VALUES(?,?,?,?,?,?) ON CONFLICT(kind,ref_id,model) DO UPDATE SET dim=excluded.dim,vec=excluded.vec,updated_ts=excluded.updated_ts',
                                 (LEGACY.get(kind,(kind,None))[0],item['ref_id'],ferry['model'],ferry['dim'],struct.pack('<%df'%ferry['dim'],*item['vector']),self._timestamp()))
                response['data']={'stored':len(ferry['items']),'authority':'legacy_hints','validated_current_vectors':False}
            else:
                row=conn.execute('SELECT * FROM pm_jobs WHERE job_id=?',(data['job_id'],)).fetchone();expect(row is not None,message='Unknown ferry job.');job=dict(row)
                expect(job['claim_token']==data.get('claim_token') and job['claim_generation']==data['claim_generation'] and self._job_claim_current(conn,job),
                       'FENCE_EXPIRED','Ferry job claim expired or was replaced.')
                target=json.loads(job['target_json']);expect(job['kind']=='embedding' and self._embedding_current(conn,job,identity),'STALE_RECORD','Ferry source or provider is obsolete.')
                expect((self._kind(data.get('kind')),data.get('id'),data['record_version'],data.get('input_sha256'))==(target['kind'],target['id'],target['version'],target['input_sha256']),message='Ferry source binding mismatch.')
                fingerprint=digest(dict(identity,dimension=data['dimension']))
                expect(data.get('provider_fingerprint')==fingerprint and data.get('model_id')==identity['model_id'] and data.get('model_revision')==identity['model_revision'],message='Ferry provider binding mismatch.')
                if identity.get('dimension'):expect(data['dimension']==identity['dimension'],message='Ferry dimension mismatch.')
                self._publish_vector(conn,{'kind':target['kind'],'record_id':target['id'],'record_version':target['version'],'provider_fingerprint':fingerprint,
                    'model_id':identity['model_id'],'model_revision':identity['model_revision'],'input_sha256':target['input_sha256'],'dimension':data['dimension'],
                    'encoding':'f32le','vector':packed,'job_id':job['job_id'],'created_at_ms':self.now()})
                result=self._finish_job(conn,job,'succeeded',{'imported_ferry':True});response['data']={'stored':1,'job_result':result,'validated_current_vectors':True}
            receipt=self._save_receipt(conn,'import_ferry',response);self._event(conn,receipt,0,'ferry_imported',extra={'legacy_hints':legacy});self._finish_receipt(conn,response)
        self.fault('ferry_published')
        try:
            processed=path.parent/'processed';processed.mkdir(exist_ok=True);os.replace(path,processed/(r['operation_id']+'-'+path.name))
        except OSError:response['warnings'].append({'code':'FOLLOW_UP_FAILED','message':'Ferry committed; input remains and can be replayed with the same operation ID.'})
        return response

    def _replace_from_backup(self,path,backup):
        token=None;guard=None
        try:
            guard=self._guard(path)
            token=self._owned_nonce(path)
            from urllib.parse import quote
            with contextlib.closing(sqlite3.connect('file:'+quote(str(backup),safe='/')+'?mode=ro',uri=True)) as source:
                expect(source.execute('PRAGMA integrity_check').fetchone()[0]=='ok','RECOVERY_REQUIRED','Restore input is corrupt.')
                if self.profile()=='local-direct':
                    with contextlib.closing(sqlite3.connect(path,timeout=self.remaining())) as target:
                        # SQLite's backup engine replaces the database transactionally, including live WAL handling.
                        source.backup(target);expect(target.execute('PRAGMA integrity_check').fetchone()[0]=='ok','RECOVERY_REQUIRED','Restored store integrity check failed.')
                else:
                    self.L._check_offline_copy(path);self.L._streamed_atomic_copy(str(backup),path,owner_db_path=path)
        finally:
            if token:self.L.release_lock(path,token)
            self.L._release_io_guard(guard)

    def op_restore_project(self,response):
        expect(os.name!='nt','UNSUPPORTED_VERSION','Windows restore requires the request-bound paired API-2 path.')
        r=self.request;expect(r.get('confirmed') is True and r.get('accept_data_loss') is True,message='Restore requires explicit confirmation and acceptance of possible loss after the backup.')
        expect(isinstance(r.get('reason'),str) and r['reason'].strip(),message='Restore reason is required.')
        restore_path=self.directory/'runtime/restore-v7.json';guard=self._guard(self.db+'.maintenance');continuity_outcome=False
        try:
            journal=strict_loads(restore_path.read_text(encoding='utf-8')) if restore_path.exists() else None
            if journal and journal['operation_id']==r['operation_id']:
                expect(journal['request_sha256']==self._request_hash('restore_project'),'IDEMPOTENCY_KEY_REUSE','Restore operation ID reused with a different request.')
                if journal['stage']==5:
                    result=journal['result'];result['request_id']=r['request_id'];result['replayed']=True;return result
            else:
                expect(journal is None or journal['stage']==5,'RECOVERY_REQUIRED','Finish the pending restore first.')
                with self.connection() as conn:meta,_=self._assert_store(conn,response,task=False)
                backups={}
                for plane,key in [('durable','durable_backup'),('continuity','continuity_backup')]:
                    expect(isinstance(r.get(key),str),message=key+' is required.')
                    path=Path(r[key]).resolve();expect(path.is_file() and any(base in path.parents for base in self.allowed_roots),'SCOPE_MISMATCH','Restore preimage is outside allowed roots.')
                    from urllib.parse import quote
                    with contextlib.closing(sqlite3.connect('file:'+quote(str(path),safe='/')+'?mode=ro',uri=True)) as conn:
                        expect(conn.execute('PRAGMA integrity_check').fetchone()[0]=='ok','RECOVERY_REQUIRED','Restore preimage is corrupt.')
                        old=metadata(conn,plane);expect(old.get('pm_project_id') in {None,r['project_id']},'SCOPE_MISMATCH','Restore preimage belongs to another project.')
                        expect(int(old.get('schema_version',0))<=(7 if plane=='durable' else 2),'UNSUPPORTED_VERSION','Cannot restore an unsupported future store.')
                    backups[plane]={'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
                journal={'operation_id':r['operation_id'],'request_sha256':self._request_hash('restore_project'),'project_id':r['project_id'],'previous_epoch':r['store_epoch'],
                         'new_epoch':str(uuid.uuid4()),'stage':0,'backups':backups,'preserved_current':{},'reason':self.L.redact_text(r['reason'])}
                if restore_path.exists():shutil.copy2(restore_path,str(restore_path)+'.'+journal['operation_id']+'.previous')
                self.L.atomic_write_text(str(restore_path),canonical(journal))
            def stage(number):
                published=dict(journal,stage=number)
                self.L.atomic_write_text(str(restore_path),canonical(published))
                journal.update(published);self.fault('restore_stage_'+str(number))
            if journal['stage']<1:
                for plane,path in [('durable',self.db),('continuity',self.cdb)]:
                    preserved=path+'.before-restore-'+journal['operation_id']+'.bak'
                    if not Path(preserved).exists():self.L._sqlite_snapshot(path,preserved)
                    journal['preserved_current'][plane]=preserved
                stage(1)
            if journal['stage']<2:
                for plane,path in [('durable',self.db),('continuity',self.cdb)]:
                    source=journal['backups'][plane];expect(hashlib.sha256(Path(source['path']).read_bytes()).hexdigest()==source['sha256'],'RECOVERY_REQUIRED','Restore input bytes changed.')
                    self._replace_from_backup(path,source['path']);self.fault('restore_plane_replaced',plane=plane)
                stage(2)
            if journal['stage']<3:
                with self.connection(write=True,maintenance=True) as conn:
                    conn.pm_authorized=True;set_meta(conn,'pm_project_id',journal['project_id']);set_meta(conn,'pm_store_epoch',journal['new_epoch']);set_meta(conn,'pm_store_path',self.db);set_meta(conn,'pm_migration_state','restoring')
                with self.connection(write=True,plane='continuity',maintenance=True) as conn:
                    conn.pm_authorized=True;set_meta(conn,'pm_project_id',journal['project_id'],'continuity');set_meta(conn,'pm_store_epoch',journal['new_epoch'],'continuity');set_meta(conn,'pm_migration_state','restoring','continuity')
                migration=self.directory/'runtime/migration-v7.json'
                if migration.exists():os.replace(migration,str(migration)+'.before-restore-'+journal['operation_id'])
                stage(3)
            if journal['stage']<4:
                # Reuse the explicitly authorized migration path for legacy snapshots; all inputs/preimages remain.
                migration_request={'api_version':1,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid5(uuid.UUID(r['operation_id']),'restore-migration')),
                                   'host_session_key':r['host_session_key'],'agent_id':r['agent_id'],'confirmed':True,'quiesced':True,'deadline_ms':30000}
                other=Core(self.L,self.db,self.explicit_direct,clock=self.clock,allowed_roots=self.allowed_roots)
                migrated=other.execute('migrate_project',migration_request);expect(migrated['ok'],'RECOVERY_REQUIRED','Restore migration remains pending.',{'error':migrated.get('error')})
                stage(4)
            if journal['stage']<5:
                with self.connection(write=True,maintenance=True) as conn:
                    conn.pm_authorized=True;meta=metadata(conn)
                    prior=conn.execute('SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?',(self._owner_key(),r['operation_id'])).fetchone()
                    if prior:
                        expect(prior['request_sha256']==self._request_hash('restore_project'),'IDEMPOTENCY_KEY_REUSE','Restore receipt hash differs.')
                        response=json.loads(prior['result_json']);self.known_result=copy.deepcopy(response)
                        continuity_outcome=response.get('continuity_committed',False)
                    else:
                        conn.execute('DELETE FROM pm_contexts');conn.execute('UPDATE pm_task_runs SET context_generation=context_generation+1,baseline_required=1')
                        conn.execute('UPDATE pm_leases SET owner_task_run_id=NULL,fence=fence+1,expires_at_ms=NULL,updated_at_ms=?',(self.now(),))
                        conn.execute("UPDATE pm_jobs SET state='cancelled',claim_token=NULL,claim_owner=NULL,claim_expires_at_ms=NULL,updated_at_ms=? WHERE store_epoch!=?",(self.now(),journal['new_epoch']))
                        set_meta(conn,'pm_store_epoch',journal['new_epoch']);set_meta(conn,'pm_cursor_secret',secrets.token_hex(32));set_meta(conn,'pm_restore_provenance',canonical({k:v for k,v in journal.items() if k!='result'}))
                        response.update(project_id=journal['project_id'],store_epoch=journal['new_epoch'],status='restored_reconciliation_required')
                        response['data']={'previous_epoch':journal['previous_epoch'],'new_epoch':journal['new_epoch'],'possible_data_loss':True,'reconciliation_required':True,'preserved_current':journal['preserved_current']}
                        receipt=self._save_receipt(conn,'restore_project',response);self._event(conn,receipt,0,'policy_changed',extra={'restore':True,'previous_epoch':journal['previous_epoch']});self._finish_receipt(conn,response)
                self.fault('restore_durable_receipt_committed')
                try:
                    with self.connection(write=True,plane='continuity',maintenance=True) as conn:
                        conn.pm_authorized=True
                        if metadata(conn,'continuity').get('pm_restore_applied_operation')==r['operation_id']:
                            continuity_outcome=True
                        else:
                            conn.execute('UPDATE pm_task_state SET store_epoch=?,context_generation=context_generation+1,compaction_generation=compaction_generation+1,resume_required=1,resume_read_generation=NULL,recovered_generation=NULL,updated_at_ms=?',(journal['new_epoch'],self.now()))
                            set_meta(conn,'pm_store_epoch',journal['new_epoch'],'continuity');set_meta(conn,'pm_restore_applied_operation',r['operation_id'],'continuity')
                    continuity_outcome=True
                except PMError as error:
                    if error.commit_state=='committed':continuity_outcome=True
                    elif error.commit_state=='unknown' and continuity_outcome is not True:continuity_outcome=None
                    raise
                self.known_result['continuity_committed']=continuity_outcome
                response['continuity_committed']=True
                response['data']['paired_restore_complete']=True
                response['data']['restore_stage']=5
                # The source receipt remains the same identity. Persist completed
                # paired progress only after continuity's independent commit.
                with self.connection(write=True,maintenance=True) as conn:
                    conn.pm_authorized=True;self._finish_receipt(conn,response)
                journal['result']=response;stage(5)
            return response
        except (PMError,sqlite3.Error,OSError,ValueError,RuntimeError) as error:
            if self.known_result is not None:self.known_result['continuity_committed']=continuity_outcome
            if journal and 1<=journal.get('stage',0)<5:
                raise PMError('RECOVERY_REQUIRED','Paired restore is incomplete. Reuse the identical restore request to finish recovery; do not start another write.',
                    {'restore_stage':journal['stage'],'operation_id':journal['operation_id'],'outcome_uncertain':getattr(error,'commit_state',None)=='unknown'},commit_state='unknown') from error
            raise
        finally:self.L._release_io_guard(guard)

    def _owned_nonce(self,path):
        # Called only while the per-database OS guard is owned. A dead process cannot retain an OS guard.
        import socket
        lock=self.L._lock_path(path);old=self.L._read_lock_payload(lock)
        if old and old.get('hostname')==socket.gethostname() and type(old.get('pid')) is int and old['pid']>0:
            dead=False
            if os.name=='nt':
                import ctypes
                kernel=ctypes.WinDLL('kernel32',use_last_error=True)
                kernel.OpenProcess.argtypes=[ctypes.c_ulong,ctypes.c_int,ctypes.c_ulong];kernel.OpenProcess.restype=ctypes.c_void_p
                handle=kernel.OpenProcess(0x00100000,False,old['pid'])
                if handle:
                    kernel.WaitForSingleObject.argtypes=[ctypes.c_void_p,ctypes.c_ulong];kernel.CloseHandle.argtypes=[ctypes.c_void_p]
                    dead=kernel.WaitForSingleObject(handle,0)==0;kernel.CloseHandle(handle)
                else:dead=ctypes.get_last_error()==87
            else:
                try:os.kill(old['pid'],0)
                except ProcessLookupError:dead=True
                except PermissionError:pass
            if dead:
                current=self.L._read_lock_payload(lock)
                if current and current.get('nonce')==old.get('nonce'):
                    try:os.unlink(lock)
                    except FileNotFoundError:pass
        token=self.L.acquire_lock(path)
        expect(bool(token),'STORAGE_BUSY','Another operation owns the nonce; preserve it until that operation exits or is explicitly recovered.')
        return token

    def _sync_hook_binding(self,task_run_id):
        with self.connection() as conn:
            meta=metadata(conn);task=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(task_run_id,)).fetchone()
            if task is None:return
            owner={k:task[k] for k in ('host_session_key','agent_id')}
            rows=[{**{k:r[k] for k in ('task_run_id','context_generation','status')},'project_id':meta['pm_project_id'],'store_epoch':meta['pm_store_epoch']} for r in conn.execute('SELECT * FROM pm_task_runs WHERE host_session_key=? AND agent_id=? ORDER BY created_at_ms',(owner['host_session_key'],owner['agent_id']))]
        directory=self.directory/'runtime/bindings';directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.L.atomic_write_text(str(directory/(digest(owner)+'.json')),canonical({'binding_version':1,'owner':owner,'runs':rows}),mode=0o600)

    def op_hook_event(self,response):
        expect(os.name!='nt','UNSUPPORTED_VERSION','Windows lifecycle events require the API-2 adapter.')
        r=self.request;name=r.get('event_name');expect(name in {'SessionStart','SubagentStart','UserPromptSubmit','PostToolUse','PostToolBatch','PreCompact','PostCompact'},message='Unsupported native event.')
        integer(r.get('count',1),0,1000,'count');settings=self.L.continuity_config(str(self.directory))
        if not settings['enabled']:response['data']={'continuity_enabled':False};return response
        with self.connection() as conn:
            _,task=self._assert_store(conn,response)
            latest=conn.execute("SELECT receipt_id FROM pm_commits WHERE task_run_id=? AND operation_type IN ('commit_memory','promote_task_checkpoint') ORDER BY committed_at_ms DESC,receipt_id DESC LIMIT 1",(task['task_run_id'],)).fetchone()
            durable_marker=latest[0] if latest else None
        with self.connection(write=True,plane='continuity') as conn:
            conn.pm_authorized=True;self._assert_continuity(conn);self._ensure_task_state(conn,task)
            state=dict(conn.execute('SELECT * FROM pm_task_state WHERE task_run_id=?',(task['task_run_id'],)).fetchone())
            key='pm_hook_'+task['task_run_id'];previous=metadata(conn,'continuity').get(key)
            counters=json.loads(previous) if previous else {'gap':0,'checkpoint':None,'durable_receipt':None,'notice':None,'last_events':[],'pending_compaction':None}
            event_key=digest({'name':name,'event_id':r.get('event_id')}) if r.get('event_id') is not None else None
            duplicate=event_key in counters['last_events'] if event_key else False
            if not duplicate and event_key:counters['last_events']=(counters['last_events']+[event_key])[-32:]
            if counters['checkpoint']!=state['last_checkpoint_id'] or counters['durable_receipt']!=durable_marker:
                counters.update(gap=0,checkpoint=state['last_checkpoint_id'],durable_receipt=durable_marker,notice=None)
            elif name in {'PostToolUse','PostToolBatch'} and not duplicate:counters['gap']+=r.get('count',1)
            if name=='PreCompact' and r.get('trigger')=='manual' and settings['block_manual_compact_without_checkpoint'] and (not state['last_checkpoint_id'] or counters['gap']>0):
                response['data']={'manual_block_recommended':True,'message':'Manual compaction requires a current semantic checkpoint.'};return response
            reset=not duplicate and name in {'SessionStart','SubagentStart','PreCompact','PostCompact'}
            # A matched pre/post pair uses one durable reset, even when the host gives phases different record IDs.
            if name=='PostCompact' and counters.get('pending_compaction') is not None:
                reset=False;counters['pending_compaction']=None
            elif name=='PreCompact' and not duplicate:counters['pending_compaction']=r.get('event_id') or r['operation_id']
            due=counters['gap']>=settings['max_tool_calls_without_checkpoint']
            recovery=bool(task['baseline_required'] or state['resume_required'])
            notice=('recovery' if recovery else 'checkpoint' if due else None)
            emit=notice and counters['notice']!=[notice,task['context_generation'],state['last_checkpoint_id']]
            if emit:counters['notice']=[notice,task['context_generation'],state['last_checkpoint_id']]
            pending_path=None
            if reset:
                request={k:v for k,v in r.items() if k in COMMON};request.update(operation_id=r['operation_id'],reason='compaction' if name in {'PreCompact','PostCompact'} else 'host_restart',previous_context_generation=task['context_generation'])
                if r.get('observed_host_generation') is not None:request['observed_host_generation']=r['observed_host_generation']
                # Persist reset intent before dedupe metadata. A crash cannot hide a context loss.
                pending_path=Path(self.write_pending_reset(request))
            set_meta(conn,key,canonical(counters),'continuity')
            set_meta(conn,'pm_native_adapter_'+digest({'owner':self._actor()}),canonical({'last_event':name,'observed_at':self._timestamp(),'mode':'native_hooks','automatic_compaction_certified':False}),'continuity')
        self.fault('hook_bookkeeping_committed',reset=reset)
        if reset:
            result=Core(self.L,self.db,self.explicit_direct,clock=self.clock,allowed_roots=self.allowed_roots).execute('context_reset',request)
            if not result['ok']:return result
            if pending_path and pending_path.exists():
                processed=pending_path.parent/'processed';processed.mkdir(exist_ok=True);os.replace(pending_path,processed/pending_path.name)
            generation=result['data']['context_generation'];self._sync_hook_binding(task['task_run_id'])
            response['data']={'context_generation':generation,'resume_required':True,'checkpoint_due':due,'message':'PROJECT MEMORY RECOVERY REQUIRED. Run resume_task, reconcile its provisional checkpoint, then prepare a complete durable baseline before saving.'}
        else:
            response['data']={'context_generation':task['context_generation'],'resume_required':recovery,'checkpoint_due':due,'deduplicated_event':duplicate,
                'message':('PROJECT MEMORY RECOVERY REQUIRED. Resume this explicit task and prepare a complete durable baseline.' if recovery else 'PROJECT MEMORY CHECKPOINT DUE. Save a semantic task checkpoint before broad work.') if emit else None}
        return response
