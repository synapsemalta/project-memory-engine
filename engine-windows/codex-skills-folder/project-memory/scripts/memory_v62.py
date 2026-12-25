# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""API-2 request protection and dispatch for the M2 completion candidate.

No live setup on import. Each bound control validates its request/owner, stored
migration state and original deadline. Runtime availability is distinct from
native qualification; the later speed experiment remains disabled.
"""
from __future__ import annotations

# Preserve the supported absolute-file API entrypoint. Its caller need not
# add this engine directory to process-wide Python import paths first.
import importlib.util as _runtime_import
from pathlib import Path as _RuntimePath
_runtime_path = _RuntimePath(__file__).with_name('memory_v65_runtime.py')
_runtime_spec = _runtime_import.spec_from_file_location('pm650_sibling_runtime', _runtime_path)
_runtime = _runtime_import.module_from_spec(_runtime_spec)
_runtime_spec.loader.exec_module(_runtime)
_runtime.prepare(_runtime_path.parent)
from memory_v65_features import feature_enabled
import contextlib
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import uuid
from urllib.parse import quote

VERSION = '8.3.1'
# 6.7.4: the engine's real version (it said "6.6 engine" from 6.6.0 to 6.7.3).
MILESTONE = f'Project Memory {VERSION} engine'
API_VERSION, DURABLE_VERSION, CONTINUITY_VERSION, CHECKPOINT_VERSION = 2, 8, 3, 3
MAX_NOTICE_BYTES, MAX_PENDING = 16384, 64
# 6.6.8: the chat's newest recorded message is read before a new notice is written, for at
# most this long; stranded notices are imported after it, at most ORPHAN_BATCH per call and
# only while ORPHAN_RESERVE_SECONDS of the call's time stay free for its own work.
LATEST_READ_SECONDS, ORPHAN_BATCH, ORPHAN_RESERVE_SECONDS = 0.25, 8, 2.0
EVENT_RE = re.compile(r'^EVT-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
AVAILABLE = {'search_memory', 'discover', 'status', 'migrate_project', 'request_notice', 'notice_status', 'notice_bind', 'notice_resolve_epoch'}

# 6.5.7: a refused call names what it is missing instead of a generic refusal.
REQUEST_BOUND = frozenset({'request_plan_action','request_progress','commit_memory'})
TASK_BOUND = frozenset({'request_capture','request_select','request_status','task_bind','task_binding_status',
    'request_plan_action','request_progress','commit_memory','resume_task','prepare_context','context_reset',
    'checkpoint_task','rebind_task_checkpoint','request_complete','expand_records','memory_changes',
    'promote_task_checkpoint','request_transfer','task_lease','task_lease_status','consolidation_retire',
    'consolidation_begin','consolidation_plan','consolidation_repair','consolidation_follow_up','consolidation_end',
    'consolidation_queue','consolidation_disposition','consolidation_status','consolidation_prior',
    'consolidation_review_prior','recovery_package','recovery_end','hook_event','watch_status','jobs_run',
    'jobs_status','jobs_retry','operation_status','task_claim','task_renew','task_release','task_close'})
# Reads that find this task's selected request themselves (6.5.8).
REF_TOLERANT_READS = frozenset({'resume_task','consolidation_status'})
CONFIRMED_ADMIN = frozenset({'register_worktree','restore_project','maintenance','request_backfill','import_ferry'})


def unavailable_message(operation,request):
    name=operation if isinstance(operation,str) and re.fullmatch('[a-z_]{1,64}',operation) else 'This operation'
    bound=bool(request.get('task_run_id'))
    if operation=='task_open' and 'identity_binding' not in request:
        return 'task_open needs identity_binding (mode, host, source_ref) for this chat. Add it and retry; nothing was saved.'
    if operation in REQUEST_BOUND and bound and 'active_request_ref' not in request:
        return (name+' needs the current active_request_ref (id, intent_revision, record_version, binding_revision, '
                'input_revision) from the latest capture, prepare or plan result. Add it and retry; nothing was run or saved.')
    if operation in TASK_BOUND and not bound:
        return (name+' runs inside a task: add task_run_id and context_generation (from the capture notice or '
                'recovery card) and retry; nothing was run or saved.')
    if operation in CONFIRMED_ADMIN and not bound:
        return (name+' needs task_run_id and context_generation, or an explicit confirmed: true. Nothing was run or saved.')
    return 'This operation is not available in this interface. Nothing was run or saved.'

COMMON = {'api_version','request_id','operation_id','project_id','store_epoch','host_session_key','agent_id','deadline_ms'}
FIELDS = {
 'discover':set(), 'status':set(),
 'migrate_project':{'confirmed','quiesced','dry_run','storage_profile'},
 'request_notice':{'notice'},
 'notice_status':{'event_id'},
 'notice_bind':{'event_id','expected_envelope_sha256','task_run_id','confirmed'},
 'notice_resolve_epoch':{'event_id','expected_envelope_sha256','confirmed','reason','restore_receipt_id','task_run_id'},
}

class IngressEvidence:
    """Internal capability, never decoded from model JSON. Native hosts unqualified.

    The command-hook adapter supplies this capability outside model JSON.
    Actual per-message host contracts still need separate U08 qualification.
    """
    __slots__ = ('host','namespace','message_id','stable_per_message')
    def __init__(self, host, namespace, message_id=None, *, stable_per_message=False):
        self.host, self.namespace = host, namespace
        self.message_id, self.stable_per_message = message_id, stable_per_message

def housekeeping_budget_ms(configured,elapsed_ms,*,cap=4000):
    """6.6.7 (F43): the configured housekeeping time, or as long as the saving call itself
    took on a slower machine, never more than `cap` (or the configured value if higher)."""
    if type(elapsed_ms) is not int or elapsed_ms<=configured:return configured
    return max(configured,min(cap,elapsed_ms))


class Foundation:
    def __init__(self, core, api):
        self.c = core
        self.v = SimpleNamespace(**{k:api[k] for k in (
            'PMError','expect','canonical','digest','read_interface','strict_loads','uuid_field','identifier','integer','metadata','set_meta','table_exists','load_module','read_phase','phase_inputs','module_bundle')})
        self.request = {}
        self.notice_persisted = False
        self.notice_imported = False
        self.event_id = None
        self.ingress = None
        self.file_publication_unknown = False
        self.operation = None
        self.migration_known = {'durable':False,'continuity':False}
        self.migration_receipt = None
        self.archive_state = 'not_attempted'
        self.control_receipt = None
        self.control_pending_receipt = None
        self.control_replayed = False
        self.control_lookup_complete = False
        self.request_control = None

    def _names_selected_request(self):
        """True only when active_request_ref names this task run's selected request."""
        ref,run=self.request.get('active_request_ref'),self.request.get('task_run_id')
        if type(ref) is not dict or type(ref.get('id')) is not str or type(run) is not str:return False
        try:
            with self.c.connection(maintenance=True) as conn:
                row=conn.execute('SELECT active_request_id FROM pm_request_bindings WHERE task_run_id=? AND selected=1',
                                 (run,)).fetchone()
        except Exception:
            return False
        return row is not None and row[0]==ref['id']

    def fail(self, code, message, **details):
        raise self.v.PMError(code,message,details)

    def _need(self, condition, code, message):
        if not condition:self.fail(code,message)

    def _file_sha(self,path):
        h=hashlib.sha256()
        with Path(path).open('rb') as f:
            for data in iter(lambda:f.read(1048576),b''):h.update(data)
        return h.hexdigest()

    def _safe_path(self,path):
        path=Path(path)
        self._need('..' not in path.parts,'SCOPE_MISMATCH','Parent traversal in persistence path.')
        self._need(path==self.c.directory or self.c.directory in path.parents,'SCOPE_MISMATCH','Path escapes project memory.')
        for node in [path,*path.parents]:
            self._need(not node.is_symlink(),'SCOPE_MISMATCH','Symlink in persistence path.')
            if node==self.c.directory:break
        if os.name=='nt':
            self.c.L._windows_fs().validate_prefix(path)
        return path

    def _private_dir(self,path):
        path=self._safe_path(path)
        if os.name=='nt':
            self.c.L._windows_fs().private_directory(path)
            self._sync_chain(path)
            return path
        missing=[];node=path
        while not node.exists():missing.append(node);node=node.parent
        for node in reversed(missing):
            node.mkdir(mode=0o700,exist_ok=True)
            self._sync_dir(node.parent)
        self._sync_chain(path)
        return path

    def _sync_chain(self, path):
        path=self._safe_path(path)
        if os.name=='nt':
            self.c.L._windows_fs().sync_chain(path,self.c.directory.parent)
            return
        while True:
            self.c.remaining()
            self._sync_dir(path)
            if path==self.c.directory:break
            path=path.parent

    def _sync_dir(self,path):
        if os.name=='nt':
            self.c.L._windows_fs().sync_directory(path)
            return
        fd=os.open(str(path),os.O_RDONLY|getattr(os,'O_DIRECTORY',0))
        try:os.fsync(fd)
        finally:os.close(fd)

    def _write_json(self,path,body,*,exclusive=False,purpose='protected_json'):
        """Atomic file with whole-envelope checksum; no live-db sidecar deletion."""
        path=self._safe_path(path);self._private_dir(path.parent)
        wrapped=copy.deepcopy(body);wrapped['integrity_sha256']=self.v.digest(body)
        raw=self.v.canonical(wrapped).encode('utf-8')+b'\n'
        if os.name=='nt':
            published=False
            if purpose=='notice':
                self.notice_persisted=None;self.file_publication_unknown=True
            try:
                fs=self.c.L._windows_fs()
                fs.write_bytes(path,raw,exclusive=exclusive,purpose=purpose)
                published=True
                # 6.7.1 (W32): inside an operation the publication has already flushed every
                # folder up to the project folder; flushing them again only costs time on Windows.
                if getattr(fs,'scope_anchor',lambda:None)()!=self.c.directory.parent:
                    self._sync_chain(path.parent)
            except Exception as error:
                state=getattr(error,'publication','unknown' if published else 'not_published')
                if purpose=='notice':
                    self.notice_persisted=None if state=='unknown' else state=='durable'
                    self.file_publication_unknown=state=='unknown'
                if isinstance(error,(FileExistsError,self.v.PMError)):raise
                self.fail('PLATFORM_DURABILITY_UNAVAILABLE','Windows publication did not complete.',
                          publication=state,purpose=purpose,
                          event_id=body.get('immutable',{}).get('event_id'))
            if purpose=='notice':
                self.notice_persisted=True;self.file_publication_unknown=False
            return wrapped
        fd,tmp=tempfile.mkstemp(prefix='.'+path.name+'.',suffix='.tmp',dir=path.parent)
        published=False
        try:
            os.fchmod(fd,0o600)
            with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
            self.c.remaining()
            if exclusive:os.link(tmp,path)  # atomic no-overwrite on the tested filesystem
            else:os.replace(tmp,path)
            published=True
            self._sync_dir(path.parent)
        except Exception:
            if published and '/pending/intents/' in str(path):
                self.notice_persisted=None;self.file_publication_unknown=True
            raise
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
        return wrapped

    def _ensure_notice_durable(self, path):
        """Readback is identity evidence, not proof of previous directory sync."""
        self.notice_persisted=None;self.file_publication_unknown=True
        path=self._safe_path(path)
        self._need(path.is_file(),'RECOVERY_REQUIRED','Notice file is missing.')
        self.c.remaining()
        if os.name=='nt':
            self.c.L._windows_fs().ensure_durable(path,self.c.directory.parent)
            self.notice_persisted=True;self.file_publication_unknown=False
            return
        fd=os.open(str(path),os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
        try:os.fsync(fd)
        finally:os.close(fd)
        self._sync_chain(path.parent)
        self.notice_persisted=True;self.file_publication_unknown=False

    def _metadata_is_screened(self, value, *, opaque_digest=False):
        """Check original bytes; exempt only numeric matches in opaque spans.

        A UUID can resemble an IBAN/card number, but a credential prefix around
        it is still a credential. Exempt by match span and exact generic pattern,
        never by shortening the input before the credential patterns run. New
        redactor patterns are not automatically eligible for this exception.
        """
        spans=[m.span() for m in re.finditer(
            r'(?i)(?<![a-z0-9])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![a-z0-9])', value)]
        # Only an authenticated adapter's coverage revision opts into digest
        # spans. Ordinary request text, JSON, paths and identifiers do not.
        if opaque_digest:
            spans.extend(m.span() for m in re.finditer(
                r'(?<![A-Za-z0-9])[0-9a-f]{64}(?![A-Za-z0-9])', value))
        numeric_patterns={r'\b[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){11,30}\b',
                          r'(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)'}
        # 6.6.7 (F39): an IBAN-shaped match whose check digits fail is not a bank number,
        # as content redaction judges (memory_db._CHECKED_PATTERNS); "TASK-PM666-STATUS-
        # 20261019" was refused here. A run of 13-19 digits stays refused in identities and
        # paths whatever its card check digits: metadata is screened more strictly than
        # content on purpose (6.6.2), and test folders are named without digit runs.
        iban=r'\b[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){11,30}\b'
        checked=getattr(self.c.L,'_CHECKED_PATTERNS',{})
        for pattern in self.c.L._SECRET_VALUE_PATTERNS:
            for match in pattern.finditer(value):
                exempt=(pattern.pattern in numeric_patterns and
                        any(a<=match.start() and match.end()<=b for a,b in spans))
                check=checked.get(pattern.pattern) if pattern.pattern==iban else None
                if not exempt and check is not None and not check(match.group(0)):exempt=True
                if not exempt:return False
        return True

    def _privacy_identifier(self, value, field):
        self.v.identifier(value, field)
        opaque=bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:@/+-]*', value))
        if not (opaque and self._metadata_is_screened(value)):
            # 6.6.7 (F39): name the field (never its value) so the caller can fix it.
            self.fail('UNSAFE_NOTICE_METADATA','Identity metadata '+str(field)[:64]+' must be opaque and must not contain recognized sensitive values.',
                      field=str(field)[:64],reason='not_opaque' if not opaque else 'sensitive_value_shape')
        return value

    def _privacy_path(self, value):
        self._need(not any(ord(c)<32 for c in value) and self._metadata_is_screened(value),
                   'UNSAFE_NOTICE_METADATA','Path metadata contains a recognized sensitive value; use a safe project path.')

    def _read_json(self,path,limit=4*1024*1024):
        path=self._safe_path(path)
        self._need(path.is_file() and path.stat().st_size<=limit,'RECOVERY_REQUIRED','Missing or oversized protected file.')
        try:
            raw=path.read_bytes();obj=self.v.strict_loads(raw)
            expected=obj.pop('integrity_sha256',None)
            self._need(isinstance(expected,str) and self.v.digest(obj)==expected,'RECOVERY_REQUIRED','Protected-file checksum mismatch.')
            return obj
        except (ValueError,UnicodeError) as e:self.fail('RECOVERY_REQUIRED','Invalid protected-file JSON.')

    @contextlib.contextmanager
    def _guard(self,path):
        self._safe_path(Path(path))
        state=self.c._guard(str(path));key='pm62_boundary_owner';owner=object()
        if state.get(key) is not None:
            self.c.L._release_io_guard(state);self.fail('STORAGE_BUSY','Boundary already owned by another operation.')
        state[key]=owner
        try:yield
        finally:
            if state.get(key) is owner:state.pop(key,None)
            self.c.L._release_io_guard(state)

    def _owner(self):
        return self.v.digest({'host_session_key':self.request['host_session_key'],'agent_id':self.request['agent_id']})

    def _assert_operation_unreserved(self, conn):
        """A future source-operation UUID cannot be consumed by another control.

        Call only after authenticating any existing same-operation receipt.
        Reservations are unique across owners within this project/store epoch,
        matching the existing action reservation domain. External string keys
        are a different namespace and are not interpreted as operation UUIDs.
        Read-only callers and notice delivery without control receipts consume
        no operation ID. Earlier migration schemas may not have this table.
        """
        operation_id=self.request.get('operation_id')
        if operation_id is None:return
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pm_request_actions'").fetchone() is None:return
        found=conn.execute('SELECT 1 FROM pm_request_actions WHERE project_id=? AND store_epoch=? AND operation_id=? LIMIT 1',
            (self.request.get('project_id'),self.request.get('store_epoch'),operation_id)).fetchone()
        self._need(found is None,'IDEMPOTENCY_KEY_REUSE',
                   'Operation UUID is reserved for a future effect; this control cannot consume it.')

    def _owner_guard(self, *, planned=False):
        control=getattr(self,'request_control',None)
        if control is not None and (control.f is not self or control.r is not self.request):control=None
        return self.v.load_module('pm62_transfer_guard','memory_v62_transfer.py').owner_guard(self,planned=planned,control=control)

    def _base_response(self):
        return {'api_version':2,'request_id':self.request.get('request_id'),'operation_id':self.request.get('operation_id'),
                'project_id':self.request.get('project_id'),'store_epoch':self.request.get('store_epoch'),
                'ok':True,'status':'foundation_only','data':{'software_version':VERSION,'milestone':MILESTONE,
                'mutation_ready':False,'request_recovery_available':False,'speed_enabled':False},
                'error':None,'warnings':[],'commit_state':'not_committed','durable_committed':False,
                'continuity_committed':False,'retry_safe':True,'same_request_retry_safe':False,
                'notice_persisted':False,'notice_imported':False}

    def _outcomes(self,response,error=None):
        # jobs_run summarizes several separately committed/fenced transactions.
        # Its scoped worker outcome can remain unknown after a known prefix.
        # Generic source/control normalization must not erase that distinction.
        worker_outcome=({key:response.get(key) for key in ('commit_state','durable_committed','continuity_committed')}
            if self.operation=='jobs_run' and self.c.worker_progress is not None
            and response.get('data',{}).get('worker_state')=='stopped' else None)
        counts=self.c.committed_planes
        control=self.operation in {'notice_bind','notice_resolve_epoch'}
        # An unavailable lookup is not evidence that an earlier control failed.
        unobserved_control=(control and error is not None and self.control_receipt is None
            and not self.control_lookup_complete
            and getattr(error,'code','IO_ERROR') in {'IO_ERROR','STORAGE_BUSY','COMMIT_UNKNOWN','FOLLOW_UP_FAILED'})
        uncertain=getattr(error,'commit_state',None)=='unknown' or unobserved_control
        unknown_plane=getattr(error,'plane','durable') if uncertain else None
        known_control=control and self.control_receipt is not None
        for plane in ('durable','continuity'):
            response[plane+'_committed']=None if unknown_plane==plane else bool(counts.get(plane,0) or (self.operation=='migrate_project' and self.migration_known[plane]) or (known_control and plane=='durable'))
        response['commit_state']='unknown' if uncertain else 'committed' if any(counts.values()) or known_control or (self.operation=='migrate_project' and any(self.migration_known.values())) else 'not_committed'
        response['notice_persisted']=self.notice_persisted
        response['notice_imported']=self.notice_imported
        response['data']['notice_archive_state']=self.archive_state
        if self.operation=='migrate_project':
            response['data']['known_migration_effects']=dict(self.migration_known)
            if self.migration_receipt is not None:
                response['receipt_id']=self.migration_receipt['receipt_id']
                response['data']['receipt_id']=self.migration_receipt['receipt_id']
                response['data']['persisted_operation_result']=self.v.strict_loads(self.migration_receipt['result_json'])
                response['replayed']=not any(counts.values())
        if known_control:
            response['receipt_id']=self.control_receipt['receipt_id']
            response['data']['receipt_id']=self.control_receipt['receipt_id']
            response['data']['persisted_receipt']=copy.deepcopy(self.control_receipt)
            response['data']['persisted_operation_result']=self.v.strict_loads(self.control_receipt['result_json'])
            response['replayed']=self.control_replayed
        elif unobserved_control:
            response['data']['control_outcome_observation']='unavailable'
        response['data']['notice_file_publication']='unknown' if self.file_publication_unknown else 'known' if self.notice_persisted else 'not_persisted'
        response['retry_safe']=response['commit_state']=='not_committed' and self.notice_persisted is False and not self.file_publication_unknown
        response['same_request_retry_safe']=self.operation in {'migrate_project','request_notice','notice_bind','notice_resolve_epoch'}
        response['data']['mutation_ready']=False
        response['data']['speed_enabled']=False
        response['data']['request_recovery_available']=False
        if self.operation in {'prepare_context','context_reset'}:
            response['data'].update(context_prepared=False,required_complete=False,current_input_confirmed=False,
                mutation_ready=False,recovery_complete=False,completion_state='unverified',effect_executed=False,external_action_authorized=False)
        if self.request_control is not None:
            response=self.request_control.decorate(response,error)
        if worker_outcome is not None:
            response.update(worker_outcome,retry_safe=False,same_request_retry_safe=False)
        return response

    def _response_boundary(self,response):
        if getattr(self.c,'pm65_recovery_internal',False):return response
        raw=self.c.L.read_config_block(str(self.c.directory),'continuity')
        if not feature_enabled(self.c, 'v65_recovery_enabled', raw):return response
        module=self.v.load_module('pm65_response_accounting','memory_v65_response_accounting.py')
        return module.finish(self,response)

    def execute(self,operation,request,*,ingress=None):
        if os.name=='nt' and self.c.L._windows_fs_context.get() is None:
            with self.c.L._windows_operation(self.c.directory,self.c.remaining,self.c.fault):
                # 6.6.4: the same path as below inside the storage context, housekeeping and
                # (6.6.6) the completion follow-up included.
                return self.execute(operation,request,ingress=ingress)
        with self.v.module_bundle():
            started=time.monotonic()
            self._completion_follow_up(operation,request)
            response=self._execute(operation,request,ingress=ingress)
        # 6.6.7 (F43): how long this call took is the machine's own speed measure.
        self._call_elapsed_ms=int((time.monotonic()-started)*1000)
        try:self._housekeeping(operation,request,response)
        except Exception:  # best effort: never changes this call's outcome
            if os.environ.get('PROJECT_MEMORY_HOUSEKEEPING_DEBUG')=='1':
                import traceback;traceback.print_exc()
        # 7.5.0: the watcher's refusal counter and size events (memory_v75_watch_facts); never changes this call.
        try:
            if os.environ.get('PROJECT_MEMORY_WATCH','').strip().lower() not in ('0','false','off','no'):
                facts=self.v.load_module('pm750_watch_facts','memory_v75_watch_facts.py')
                facts.record_call(self.c,operation,request,response)
                # 7.6.0: Cowork has no hooks, so its facts are written at the end of its memory calls
                # (at most every 2 seconds, as after a hook).
                key=(request or {}).get('host_session_key') if isinstance(request,dict) else None
                if isinstance(key,str) and key.startswith('cowork:') and operation not in facts.SKIP_OPERATIONS:
                    facts.write_after_hook(self.c,'cowork_call',key)
        except Exception:
            pass
        return response

    HOUSEKEEPING_SKIP=frozenset({'hook_event','request_notice','jobs_run','jobs_retry','jobs_status','migrate_project',
                                 'restore_project','import_ferry','maintenance','request_backfill','register_worktree',
                                 # Reads, including context preparation and accounted recovery reads
                                 # (their "committed" is a ticket or a recovery-ledger charge, not a save).
                                 'discover','status','recovery_package','prepare_context','resume_task','search_memory',
                                 'expand_records','memory_changes','request_status','notice_status','task_binding_status',
                                 'operation_status','watch_status','health_status','consolidation_queue',
                                 'consolidation_status','consolidation_prior','task_lease_status'})
    HOUSEKEEPING_KINDS=('projection_refresh','continuity_delivery')

    def _housekeeping(self,operation,request,response):
        """6.6.0: after a call that saved something, run a few due INDEX/continuity jobs.

        Bounded by count and time, outside hooks and internal calls, in a separate
        core so this call's state and accounted response stay exactly as they were.
        Reads never trigger it (a durable save is required); embeddings keep their
        own follow-up path. 6.6.4: it also marks INDEX jobs of any chat done once
        they have waited 10 minutes and the published INDEX includes them (their one
        effect exists; nothing is run): memory_v65_auto_bind.retire_covered_projections.
        """
        c=self.c
        if (os.environ.get('PROJECT_MEMORY_HOOK_PROCESS')=='1' or os.environ.get('PROJECT_MEMORY_HOUSEKEEPING')=='0' or
                getattr(c,'pm65_recovery_internal',False) or
                operation in self.HOUSEKEEPING_SKIP or not isinstance(response,dict) or response.get('ok') is not True or
                response.get('commit_state')!='committed' or response.get('durable_committed') is not True or
                response.get('replayed') is True or not isinstance(request,dict)):
            # An exact replay changes nothing, housekeeping included.
            return
        identity=('project_id','store_epoch','host_session_key','agent_id','task_run_id')
        # API-2 workers may only run jobs from this exact task's own receipts.
        if not all(isinstance(request.get(k),str) for k in identity) or type(request.get('context_generation')) is not int:return
        if operation=='request_complete' and isinstance(response.get('receipt_id'),str):
            # 6.6.6 (F26): the completion's own INDEX and continuity jobs, with time enough
            # for a slow PC, so the completion is verified without another jobs_run.
            self._completion_follow_up(operation,request,completed=response['receipt_id'])
        from memory_v65_config import parse
        policy,_=parse(c.L.read_config_block(str(c.directory),'continuity'),
                       keys=('housekeeping_max_jobs','housekeeping_deadline_ms','automatic_run_idle_hours','manual_run_idle_days',
                             'housekeeping_sweep_minutes'))
        if policy['housekeeping_max_jobs']<=0 and policy['automatic_run_idle_hours']<=0 and policy['manual_run_idle_days']<=0:return
        # 6.6.7 (F43): on a slow PC a save left its own INDEX/continuity jobs no time, and the
        # configured second was not enough either, so they waited minutes for the next call
        # (Windows VM, 19 Oct 2026). Housekeeping gets as long as this call took, up to 4 s.
        budget_ms=housekeeping_budget_ms(policy['housekeeping_deadline_ms'],getattr(self,'_call_elapsed_ms',0))
        child=self._internal_core(budget_ms/1000)
        automatic=self.v.load_module('pm650_auto_binding','memory_v65_auto_bind.py')
        self._store_sweeps(child,request,policy,automatic)
        if policy['housekeeping_max_jobs']<=0:return
        with child.connection(maintenance=True) as conn:
            now=child.now()
            stale=automatic.covered_projection_waiting(conn,request['store_epoch'],now)
            # 6.6.8 (G3): a claim left 'running' by a stopped worker is taken over once it has
            # expired (jobs_run does the same); before, it stayed 'running' until jobs_run.
            due="((j.state IN ('queued','retry_wait') AND j.available_at_ms<=?) OR (j.state='running' AND j.claim_expires_at_ms<=?))"
            ids=[row[0] for row in conn.execute(
                "SELECT j.job_id FROM pm_jobs j JOIN pm_commits c ON c.receipt_id=j.receipt_id "
                "WHERE j.kind IN (?,?) AND "+due+" "
                "AND j.store_epoch=? AND c.task_run_id=? ORDER BY j.created_at_ms,j.job_id LIMIT ?",
                self.HOUSEKEEPING_KINDS+(now,now,request['store_epoch'],request['task_run_id'],policy['housekeeping_max_jobs'])).fetchall()]
            summary=[]
            if child.embedding_config.get('mode')!='off':
                # 6.6.0: plus one request-summary embedding of this task, so captured
                # requests become findable by meaning (other embeddings keep their path).
                # 7.1: it runs first (below), in its own jobs run.
                summary=[row[0] for row in conn.execute(
                    "SELECT j.job_id FROM pm_jobs j JOIN pm_commits c ON c.receipt_id=j.receipt_id "
                    "WHERE j.kind='embedding' AND "+due+" "
                    "AND j.store_epoch=? AND c.task_run_id=? AND j.target_json LIKE ? ORDER BY j.created_at_ms,j.job_id LIMIT 1",
                    (now,now,request['store_epoch'],request['task_run_id'],'%"id":"REQ-%')).fetchall()]
        if stale:
            # 6.6.4: INDEX jobs of any chat, left waiting at least 10 minutes, whose
            # revision the published INDEX already includes, are marked done (the
            # effect exists; nothing is run). Recorded under this caller's receipt.
            try:
                retired=automatic.retire_covered_projections(child,self.v,request)
                if retired:ids=[i for i in ids if i not in set(retired['job_ids'])]
                if retired and os.environ.get('PROJECT_MEMORY_HOUSEKEEPING_DEBUG')=='1':
                    import sys;print('housekeeping retired covered INDEX jobs',json.dumps(retired),file=sys.stderr)
            except Exception:
                if os.environ.get('PROJECT_MEMORY_HOUSEKEEPING_DEBUG')=='1':
                    import traceback;traceback.print_exc()
        # 7.1: the request summary first, so a search right after a capture finds it by meaning; then
        # the INDEX and continuity jobs with the time left. Both runs end by the same time.
        ends=child.deadline
        for batch in (summary,ids):
            left=ends-time.monotonic()
            if not batch or left<=0.1:continue
            job={k:request[k] for k in identity+('context_generation',)}
            job.update(api_version=2,request_id=str(uuid.uuid4()),operation_id=str(uuid.uuid4()),job_ids=batch,
                       max_jobs=len(batch),deadline_ms=max(100,int(left*1000)),worker_id='housekeeping-'+str(uuid.uuid4()))
            result=child.execute('jobs_run',job)
            if os.environ.get('PROJECT_MEMORY_HOUSEKEEPING_DEBUG')=='1':
                import sys;print('housekeeping',batch,json.dumps(result)[:1500],file=sys.stderr)

    def _internal_core(self,seconds):
        """A separate core with the storage contract an API-2 call sets up, for bounded
        internal reads and maintenance writes (housekeeping; 6.6.8 F61 background chores)."""
        c=self.c
        child=type(c)(c.L,c.db,c.explicit_direct,clock=c.clock,allowed_roots=c.allowed_roots,
            approval_attestor=c.approval_attestor,fault_hook=c.fault_hook,provider=c.provider)
        child.pm65_recovery_internal=True
        child._supported_durable_schema=8;child._supported_continuity_schema=3;child._writer_protocol=2
        child.request={};child.deadline=time.monotonic()+seconds
        return child

    # 6.6.8 (F49): a step that returns this many items hit its limit; the next sweep is due soon.
    SWEEP_LIMITS={'close_idle':('closed_task_run_ids',24),'close_idle_manual':('closed_task_run_ids',16),
                  'retire_settled_deliveries':('job_ids',64)}

    def _store_sweeps(self,child,request,policy,automatic):
        """The store-wide tidy-up after a save (6.6.0, 6.6.7 F42), shared with the background
        chores (6.6.8 F61): untouched automatic shells (helper chats, abandoned one-prompt chats)
        are closed after the idle window, then runs older chats opened themselves and left, then
        deliveries that running would only mark obsolete, all recorded under the caller's receipt.

        6.6.8 (F49): it scans other chats' runs and deliveries and changes something about once
        a day, so it runs at most once per housekeeping_sweep_minutes per store and epoch (one
        runtime stamp, one stat, shared by every process; 0 = after every save), not after
        every save. A step that hit its limit or failed makes the next sweep due in about 30 s.
        Best effort: a failure leaves things as they were. Returns counts only."""
        done={'swept':False,'closed_runs':0,'retired_jobs':0,'again_soon':False,'error_code':None}
        minutes=policy['housekeeping_sweep_minutes']
        if not automatic.sweep_due(child,request,minutes):return done
        steps=[]
        if policy['automatic_run_idle_hours']>0:
            steps.append(('close_idle',lambda:automatic.close_idle(child,self.v,request,policy['automatic_run_idle_hours'])))
        steps.append(('close_idle_manual',lambda:automatic.close_idle_manual(child,self.v,request,policy['manual_run_idle_days'])))
        if policy['housekeeping_max_jobs']>0:
            steps.append(('retire_settled_deliveries',lambda:automatic.retire_settled_deliveries(child,self.v,request)))
        for name,step in steps:
            try:
                result=step()
            except Exception as error:
                done['again_soon']=True;done['error_code']=str(getattr(error,'code',type(error).__name__))[:64]
                if os.environ.get('PROJECT_MEMORY_HOUSEKEEPING_DEBUG')=='1':
                    import traceback;traceback.print_exc()
                continue
            if not result:continue
            field,limit=self.SWEEP_LIMITS[name]
            count=len(result.get(field) or [])
            if count>=limit:done['again_soon']=True
            if name=='retire_settled_deliveries':done['retired_jobs']+=count
            else:
                done['closed_runs']+=count;done['retired_jobs']+=int(result.get('retired_jobs') or 0)
            if os.environ.get('PROJECT_MEMORY_HOUSEKEEPING_DEBUG')=='1':
                import sys;print('housekeeping',name,json.dumps(result)[:1500],file=sys.stderr)
        automatic.mark_swept(child,request,minutes,again_soon=done['again_soon'])
        done['swept']=True
        return done

    # 6.6.8 (F61): the identity background chores act under; receipts name it as their owner.
    BACKGROUND_OWNER={'host_session_key':'background:project-memory','agent_id':'root'}

    def background_drain(self,job_ids,*,maximum,seconds):
        """6.6.8 (F61): run these due jobs of any chat through the guarded worker, for the
        background chores only (memory_v65_background). Never an API operation.

        Quiet projects piled up hundreds of waiting jobs because only the owning chat's next
        save ran them (jobs_run is owner-scoped). This repeats _execute's storage setup under
        the background identity, without the task ownership route (the jobs are other chats'),
        and then Core._drain_jobs runs exactly the selected IDs: claims with their generations
        and expiry, the delivery owner's input guard and pending-input refusal (delivery_guard),
        INDEX publication guards and attempt accounting all stay as they are. No task lease,
        request, context or fused claim handoff (no route guard) is involved. The caller
        chooses the IDs (memory_v65_background). Returns (progress, error)."""
        c=self.c
        context=getattr(c.L,'_windows_fs_context',None)
        if os.name=='nt' and context is not None and context.get() is None and hasattr(c.L,'_windows_operation'):
            # The engine's own Windows storage context (deadlines, fault routing) when none is
            # active yet, as every API call has it (memory_v65_vector_fill.storage); none elsewhere.
            with c.L._windows_operation(c.directory,c.remaining,c.fault):
                return self._background_drain(job_ids,maximum,seconds)
        return self._background_drain(job_ids,maximum,seconds)

    def _background_drain(self,job_ids,maximum,seconds):
        c=self.c
        self.operation='jobs_run';self.ingress=None;self.request_control=None;self.pm65_managed_outcome=None
        self.notice_persisted=False;self.notice_imported=False;self.event_id=None;self.file_publication_unknown=False
        self.control_receipt=None;self.control_pending_receipt=None;self.control_replayed=False;self.control_lookup_complete=False
        c.metrics={};c.known_result=None;c.committed_planes={'durable':0,'continuity':0};c._redaction_counts={}
        started=time.monotonic()
        c.worker_progress=None;c.deadline=started+seconds
        c.last_worker_trace=[];c.worker_trace_started=started
        keys=('_supported_durable_schema','_supported_continuity_schema','_writer_protocol','_m2_foundation','_m2_route_guard')
        prior={k:c.__dict__.get(k) for k in keys}
        c._supported_durable_schema=8;c._supported_continuity_schema=3;c._writer_protocol=2;c._m2_foundation=self
        c.__dict__.pop('_m2_route_guard',None)
        try:
            self._need(any(c.project_root==p or p in c.project_root.parents for p in c.allowed_roots),'SCOPE_MISMATCH','Project root not allowed.')
            self._safe_path(c.directory)
            with c.connection(maintenance=True) as conn:meta=self.v.metadata(conn)
            self.request={'api_version':2,'request_id':str(uuid.uuid4()),'project_id':meta.get('pm_project_id'),
                          'store_epoch':meta.get('pm_store_epoch'),**self.BACKGROUND_OWNER,'deadline_ms':int(seconds*1000)}
            c.request=self.request
            restore_journal=c.directory/'runtime/restore-v8.json'
            if restore_journal.exists():
                self._need(self._read_json(restore_journal).get('stage')==6,'RECOVERY_REQUIRED','Finish the identical paired restore before ordinary operations.')
            with c.connection(maintenance=True) as conn:self._store_check(conn)
            if not job_ids:return {'processed':[],'active_claim':None,'stop_reason':'no_due_job'},None
            return c._drain_jobs('background-'+str(uuid.uuid4()),maximum,list(job_ids))
        finally:
            for k,value in prior.items():
                if value is None:c.__dict__.pop(k,None)
                else:setattr(c,k,value)
            self.request_control=None

    def _completion_follow_up(self,operation,request,completed=None):
        """6.6.6 (F26; W14 and W17): request_complete finishes its own follow-up work.

        A completion is refused while a named source save's follow-up jobs (INDEX,
        continuity, search vectors) still wait, and they wait whenever the save's own call
        had too little time left (a cold search model takes seconds to load) or the
        embedding slot was held. So before the completion is checked, the due jobs of the
        source receipts it names, plus this task's request-summary embedding, run in a
        separate core with their own budget (continuity completion_follow_up_seconds,
        default 20; 0 = off), exactly as an explicit jobs_run would, waiting briefly for a
        retry time, a held embedding slot or a loading model. After a completion is saved
        (completed=its receipt), its own INDEX and continuity jobs run the same way (at most
        10 s) so it is verified without another call. Best effort and never visible in this
        call's answer: the completion's own checks are unchanged, nothing here can make it
        succeed without its evidence, and any failure leaves the jobs for jobs_run.
        """
        c=self.c
        if (operation!='request_complete' or os.environ.get('PROJECT_MEMORY_HOOK_PROCESS')=='1' or
                os.environ.get('PROJECT_MEMORY_HOUSEKEEPING')=='0' or getattr(c,'pm65_recovery_internal',False) or
                not isinstance(request,dict)):
            return None
        identity=('project_id','store_epoch','host_session_key','agent_id','task_run_id')
        if not all(isinstance(request.get(k),str) for k in identity) or type(request.get('context_generation')) is not int:return None
        try:
            from memory_v65_config import parse
            policy,_=parse(c.L.read_config_block(str(c.directory),'continuity'),keys=('completion_follow_up_seconds',))
            budget=policy['completion_follow_up_seconds']
            if budget<=0:return None
            if completed is None:
                # The receipts it names, or (the usual call names none) every save of this task.
                named=request.get('source_receipt_ids')
                receipts=sorted({r for r in named if isinstance(r,str)})[:100] if isinstance(named,list) and named else None
                summary=self._run_follow_up(request,receipts,include_request_summary=True,budget=budget)
            else:
                summary=self._run_follow_up(request,[completed],include_request_summary=False,budget=min(10,budget))
            if os.environ.get('PROJECT_MEMORY_HOUSEKEEPING_DEBUG')=='1':
                import sys;print('completion follow-up',json.dumps(summary)[:1500],file=sys.stderr)
            return summary
        except Exception:  # best effort: never changes this call's outcome
            if os.environ.get('PROJECT_MEMORY_HOUSEKEEPING_DEBUG')=='1':
                import traceback;traceback.print_exc()
            return None

    def _run_follow_up(self,request,receipts,*,include_request_summary,budget):
        """Run this task's due jobs of the given receipts (None: all of its receipts) in a
        separate core (6.6.6).

        Repeats bounded jobs_run calls until nothing is left, the budget is spent, or
        nothing can move (a frozen clock, exhausted attempts, a failed job). Between runs
        it waits at most one second at a time for a retry time, a released embedding slot
        or a model that is loading in the background.
        """
        c=self.c
        identity=('project_id','store_epoch','host_session_key','agent_id','task_run_id')
        child=type(c)(c.L,c.db,c.explicit_direct,clock=c.clock,allowed_roots=c.allowed_roots,
            approval_attestor=c.approval_attestor,fault_hook=c.fault_hook,provider=c.provider)
        child.pm65_recovery_internal=True
        ends=time.monotonic()+budget
        summary={'runs':0,'processed':0,'waits':0,'pending':0,'stop_reason':None}
        clauses=[];selector=[]
        if receipts is None:
            clauses.append('1=1')      # every receipt of this task (the join below keeps it to this task)
        elif receipts:
            clauses.append('j.receipt_id IN ('+','.join('?' for _ in receipts)+')');selector+=list(receipts)
        if include_request_summary and receipts is not None:
            clauses.append("(j.kind='embedding' AND j.target_json LIKE ?)");selector.append('%"id":"REQ-%')
        if not clauses:return summary

        def pending():
            # The same storage contract an API-2 call sets up, for one bounded read.
            child._supported_durable_schema=8;child._supported_continuity_schema=3;child._writer_protocol=2
            child.request={};child.deadline=time.monotonic()+5
            with child.connection(maintenance=True) as conn:
                rows=[dict(row) for row in conn.execute(
                    "SELECT j.job_id,j.kind,j.state,j.available_at_ms,j.claim_expires_at_ms,j.attempts,j.max_attempts "
                    "FROM pm_jobs j JOIN pm_commits c ON c.receipt_id=j.receipt_id WHERE j.store_epoch=? AND c.task_run_id=? "
                    "AND ("+' OR '.join(clauses)+") AND j.state IN ('queued','retry_wait','running') "
                    "ORDER BY j.created_at_ms,j.job_id LIMIT 100",[request['store_epoch'],request['task_run_id']]+selector)]
                return [row for row in rows if row['attempts']<row['max_attempts'] or row['state']=='running'],child.now()

        last_clock=None;gave_up=set()
        while True:
            rows,now=pending()
            # A job that failed during this follow-up waits for jobs_run: an unavailable
            # provider must not spend the whole budget (and the job's attempts) on retries.
            rows=[row for row in rows if row['job_id'] not in gave_up]
            summary['pending']=len(rows)
            left=ends-time.monotonic()
            if not rows or left<=0.5:break
            due=[row['job_id'] for row in rows if row['state'] in ('queued','retry_wait') and row['available_at_ms']<=now
                 or row['state']=='running' and (row['claim_expires_at_ms'] or 0)<=now]
            if due:
                job={k:request[k] for k in identity+('context_generation',)}
                job.update(api_version=2,request_id=str(uuid.uuid4()),operation_id=str(uuid.uuid4()),job_ids=due,
                           max_jobs=len(due),deadline_ms=max(100,min(30000,int(left*1000))),
                           worker_id='completion-'+str(uuid.uuid4()))
                result=child.execute('jobs_run',job)
                summary['runs']+=1
                data=(result or {}).get('data') or {}
                ran=[item for item in data.get('processed') or [] if isinstance(item,dict)]
                summary['processed']+=len(ran);summary['stop_reason']=data.get('stop_reason')
                gave_up|={item.get('job_id') for item in ran if item.get('state') in ('retry_wait','failed','blocked')}
                if any(item.get('state') in ('succeeded','obsolete') for item in ran):
                    last_clock=None
                    continue
                if (result or {}).get('ok') is not True and not data.get('embedding_wait'):break
            # Nothing could run just now: wait for the soonest retry time or claim expiry,
            # or poll for a released slot or a loaded model, never more than 1 s at a time.
            if last_clock is not None and now==last_clock:break
            last_clock=now
            retry=[row['available_at_ms'] for row in rows if row['state']=='retry_wait' and row['available_at_ms']>now]
            held=[row['claim_expires_at_ms'] for row in rows if row['state']=='running' and (row['claim_expires_at_ms'] or 0)>now]
            waiting=any(row['state']=='queued' for row in rows)
            if not held and not waiting and (not retry or min(retry)-now>(ends-time.monotonic()-0.5)*1000):break
            upcoming=retry+held
            pause=min(1.0,max(0.05,(min(upcoming)-now)/1000)) if upcoming else 1.0
            pause=min(pause,ends-time.monotonic()-0.5)
            if pause<=0:break
            summary['waits']+=1
            time.sleep(pause)
        return summary

    def _execute(self,operation,request,*,ingress=None):
        administrative = operation in {'migrate_project', 'restore_project', 'import_ferry'}
        if administrative: self.c._close_direct_readers()
        self.operation=operation;self.ingress=ingress;self.request_control=None;self.pm65_managed_outcome=None
        self.pm65_accounted_sha256=None;self.pm65_native_finalized=False;self.pm65_route_observation=None
        self.notice_persisted=False;self.notice_imported=False;self.event_id=None;self.file_publication_unknown=False
        self.migration_known={'durable':False,'continuity':False};self.migration_receipt=None;self.archive_state='not_attempted'
        self.control_receipt=None;self.control_pending_receipt=None;self.control_replayed=False;self.control_lookup_complete=False
        self.request={}
        self.c.metrics={};self.c.known_result=None;self.c.committed_planes={'durable':0,'continuity':0};self.c._redaction_counts={}
        self.c._turn=None
        started=time.monotonic()
        self.c.worker_progress=None;self.c.deadline=started+5
        self.c.last_worker_trace=[];self.c.worker_trace_started=started
        prior={k:getattr(self.c,k,None) for k in ('_supported_durable_schema','_supported_continuity_schema','_writer_protocol','_m2_foundation')}
        self.c._supported_durable_schema=8;self.c._supported_continuity_schema=3;self.c._writer_protocol=2;self.c._m2_foundation=self
        response=self._base_response()
        try:
            self.request=self.v.strict_loads(self.v.canonical(request));self.c.request=self.request
            self._need(type(self.request.get('api_version')) is int and self.request['api_version']==2,'UNSUPPORTED_VERSION','API 2 required.')
            self.v.uuid_field(self.request.get('request_id'),'request_id')
            self.v.integer(self.request.get('deadline_ms',5000),1,30000,'deadline_ms')
            self.c.deadline=started+self.request.get('deadline_ms',5000)/1000
            response=self._base_response()
            capture_module=self.v.load_module('pm62_request_capture','memory_v62_requests.py')
            recovery_module=None
            control_factory=None
            allowed=FIELDS.get(operation)
            if operation in {'discover','status'}:
                raw=self.c.L.read_config_block(str(self.c.directory),'continuity')
                if feature_enabled(self.c, 'v65_recovery_enabled', raw):
                    allowed=allowed|{'task_run_id','context_generation','budget'}
            bound=bool(self.request.get('task_run_id'))
            if operation == 'search_memory':
                recovery_module=self.v.load_module('pm62_recovery','memory_v62_recovery.py')
                target=self.v.load_module('pm62_search','memory_v62_search.py')
                allowed=target.FIELDS;control_factory=target.control_class(capture_module,recovery_module)
            elif operation in capture_module.OPERATIONS and bound:
                allowed=capture_module.FIELDS[operation]
                control_factory=capture_module.RequestControl
            elif operation in {'task_bind','task_binding_status'} and bound:
                target=self.v.load_module('pm621_binding','memory_v621_binding.py')
                allowed=target.FIELDS;control_factory=target.control_class(capture_module)
            elif operation=='task_open' and 'identity_binding' in self.request:
                target=self.v.load_module('pm62_bootstrap','memory_v62_bootstrap.py')
                allowed=target.FIELDS;control_factory=target.control_class(capture_module)
            elif operation in {'request_plan_action','request_progress'} and bound and 'active_request_ref' in self.request:
                target=self.v.load_module('pm62_actions','memory_v62_actions.py')
                allowed=target.FIELDS[operation];control_factory=target.control_class(capture_module)
            elif operation=='commit_memory' and bound and 'active_request_ref' in self.request:
                target=self.v.load_module('pm62_commit','memory_v62_commit.py')
                allowed=target.FIELDS[operation];control_factory=target.control_class(capture_module, self.v.load_module('pm62_commit_actions','memory_v62_actions.py'))
            elif operation in {'resume_task','prepare_context','context_reset','checkpoint_task','rebind_task_checkpoint','request_complete','expand_records','memory_changes'} and bound:
                recovery_module=self.v.load_module('pm62_recovery','memory_v62_recovery.py')
                if operation=='resume_task':
                    allowed=recovery_module.FIELDS;control_factory=recovery_module.control_class(capture_module)
                else:
                    name=('completion' if operation=='request_complete' else 'checkpoint' if operation in {'checkpoint_task','rebind_task_checkpoint'} else 'reads' if operation in {'expand_records','memory_changes'} else 'context')
                    target=self.v.load_module('pm62_'+name,'memory_v62_'+name+'.py')
                    allowed=target.FIELDS[operation];control_factory=target.control_class(capture_module,recovery_module)
            elif operation=='promote_task_checkpoint' and bound:
                target=self.v.load_module('pm62_promotion','memory_v62_promotion.py')
                allowed=target.FIELDS[operation];control_factory=target.control_class(capture_module)
            elif operation=='request_transfer' and bound:
                target=self.v.load_module('pm62_request_transfer','memory_v62_transfer.py')
                recovery_module=self.v.load_module('pm62_recovery','memory_v62_recovery.py')
                allowed=target.FIELDS[operation];control_factory=target.control_class(capture_module,recovery_module)
            elif operation in {'task_lease','task_lease_status'} and bound:
                recovery_module=self.v.load_module('pm62_recovery','memory_v62_recovery.py')
                target=self.v.load_module('pm65_lease','memory_v65_lease.py')
                allowed=target.FIELDS[operation];control_factory=target.control_class(capture_module,recovery_module)
            elif operation=='consolidation_retire' and bound:
                recovery_module=self.v.load_module('pm62_recovery','memory_v62_recovery.py')
                target=self.v.load_module('pm65_consolidation_retire','memory_v65_consolidation_retire.py')
                allowed=target.FIELDS;control_factory=target.control_class(capture_module,recovery_module)
            elif operation in {'consolidation_begin','consolidation_plan','consolidation_repair','consolidation_follow_up','consolidation_end'} and bound:
                recovery_module=self.v.load_module('pm62_recovery','memory_v62_recovery.py')
                target=self.v.load_module('pm65_consolidation_control','memory_v65_consolidation_control.py')
                allowed=target.FIELDS[operation];control_factory=target.control_class(capture_module,recovery_module)
            elif operation in {'consolidation_queue','consolidation_disposition','consolidation_status','consolidation_prior','consolidation_review_prior'} and bound:
                recovery_module=self.v.load_module('pm62_recovery','memory_v62_recovery.py')
                target=self.v.load_module('pm65_'+operation,'memory_v65_'+operation+'.py')
                allowed=target.FIELDS;control_factory=target.control_class(capture_module,recovery_module)
            elif operation in {'recovery_package','recovery_end'} and bound:
                recovery_module=self.v.load_module('pm62_recovery','memory_v62_recovery.py')
                target=self.v.load_module('pm65_'+operation,'memory_v65_'+operation+'.py')
                allowed=target.FIELDS;control_factory=target.control_class(capture_module,recovery_module)
            elif operation=='health_status':
                target=self.v.load_module('pm65_health_control','memory_v65_health_control.py')
                allowed=target.FIELDS;control_factory=target.control_class(capture_module)
            elif operation in {'hook_event','watch_status'} and bound:
                target=self.v.load_module('pm62_hook_control','memory_v62_hook_control.py')
                allowed=target.FIELDS[operation];control_factory=target.control_class(capture_module)
            elif operation in {'restore_project','import_ferry'} and bound:
                target=self.v.load_module('pm62_admin','memory_v62_admin.py')
                allowed=target.FIELDS[operation];control_factory=target.control_class(capture_module)
            elif operation not in AVAILABLE and (bound or operation in {'register_worktree','restore_project','maintenance','request_backfill','import_ferry'} and self.request.get('confirmed') is True):
                target=self.v.load_module('pm62_routes','memory_v62_routes.py')
                if operation in target.FIELDS:
                    allowed=target.FIELDS[operation];control_factory=target.control_class(capture_module)
            if allowed is None:
                self.fail('MILESTONE_UNAVAILABLE',unavailable_message(operation,self.request))
            if 'recovery_episode_id' in self.request:
                tagged=self.v.load_module('pm65_recovery_tag','memory_v65_recovery_tag.py')
                guarded=self.v.load_module('pm65_recovery_read_guard','memory_v65_recovery_guard.py')
                tagged.validate_request(self,guarded.READS)
                allowed=allowed|{'recovery_episode_id','active_request_ref','task_run_id','context_generation'}
            if ('active_request_ref' in self.request and 'active_request_ref' not in allowed and bound
                    and operation in REF_TOLERANT_READS and self._names_selected_request()):
                # 6.5.8 (LIVE-TEST-7 and 8): agents attach the current request
                # reference to reads that find the selected request themselves.
                # One naming this task's own selected request changes nothing,
                # so it is set aside instead of refused; any other stays refused.
                self.request={k:v for k,v in self.request.items() if k!='active_request_ref'}
            unknown=sorted(set(self.request)-COMMON-allowed)
            if unknown:
                # Name the offending keys (never their values) so a caller can fix its request.
                self.fail('VALIDATION_ERROR','Unknown API-2 request fields.',
                          fields=[k for k in unknown if re.fullmatch('[A-Za-z_][A-Za-z0-9_]{0,63}',k)][:16])
            self._need(any(self.c.project_root==p or p in self.c.project_root.parents for p in self.c.allowed_roots),'SCOPE_MISMATCH','Project root not allowed.')
            self._safe_path(self.c.directory)
            if operation not in {'discover','status'}:
                for key in ('host_session_key','agent_id'):self.v.identifier(self.request.get(key),key)
                if operation not in {'search_memory','notice_status','request_notice','request_status','resume_task','prepare_context','expand_records','memory_changes','operation_status','jobs_status','task_binding_status','watch_status','health_status','recovery_package','consolidation_queue','consolidation_status','consolidation_prior','task_lease_status'}:self.v.uuid_field(self.request.get('operation_id'),'operation_id')
            if operation.startswith('notice_') or operation=='request_notice':
                for key in ('host_session_key','agent_id','project_id'):
                    self._privacy_identifier(self.request.get(key),key)
                if self.request.get('store_epoch') is not None:self._privacy_identifier(self.request['store_epoch'],'store_epoch')
                self._privacy_path(self.c.db)
            if operation not in {'migrate_project','discover','status'}:
                for key in ('project_id',):self.v.identifier(self.request.get(key),key)
                if self.request.get('store_epoch') is not None:self.v.identifier(self.request['store_epoch'],'store_epoch')
            restore_journal=self.c.directory/'runtime/restore-v8.json'
            if operation not in {'discover','status','restore_project','request_notice','notice_status'} and not (operation=='hook_event' and self.request.get('event_name')=='UserPromptSubmit') and restore_journal.exists():
                self._need(self._read_json(restore_journal).get('stage')==6,'RECOVERY_REQUIRED','Finish the identical paired restore before ordinary operations.')
            if control_factory is not None:
                guarded=self.v.load_module('pm65_recovery_read_guard','memory_v65_recovery_guard.py')
                managed=guarded.maybe_execute(self,operation,control_factory)
                if managed is not None:return self._response_boundary(managed)
                self.request_control=control_factory(self)
                response=self.request_control.invoke(response)
            else:
                response=getattr(self,'op_'+operation)(response)
            return self._response_boundary(self._outcomes(response))
        except Exception as error:
            if self.pm65_managed_outcome is not None:
                failed=self.v.load_module('pm65_read_failure','memory_v65_recovery_guard.py').failed_outcome(self,error)
                return self._response_boundary(failed)
            code=getattr(error,'code','IO_ERROR')
            if code=='UNSAFE_NOTICE_METADATA':
                response['project_id']=None;response['store_epoch']=None
            retry='inspect_same_operation_and_pending_notice' if self.operation!='migrate_project' else 'resume_identical_migration'
            if code=='FENCE_EXPIRED':
                # 6.6.3: name the next call for each kind of fence refusal.
                cause=(getattr(error,'details',None) or {}).get('cause')
                retry=self.v.load_module('pm65_response_accounting','memory_v65_response_accounting.py').FENCE_RETRY.get(cause,retry)
            response.update(ok=False,status='foundation_incomplete',error={'code':code,
                'message':self.c.L.redact_text(str(error))[:300],
                'retry_action':retry,
                'details':getattr(error,'details',{})})
            if code=='STORAGE_BUSY':
                # 6.6.8 (F57): a busy store says what happens next, in one plain line.
                response['error'].update(retry_action='retry_same_operation_shortly',next_step=(
                    'The store is busy right now (another write, or a slow computer). Try the same call again in a '
                    'moment with the same operation_id; an automatic checkpoint you were asked for is asked for again by itself.'))
            if self.event_id:response['data']['event_id']=self.event_id
            if self.operation=='migrate_project':
                journal=self.c.directory/'runtime/migration-v8.json'
                try:response['data']['persisted_stage']=self._read_json(journal)['stage'] if journal.exists() else None
                except Exception:response['data']['persisted_stage']=None
                response['data']['paired_foundation_complete']=False
            return self._response_boundary(self._outcomes(response,error))
        finally:
            # Keep only SQLite's idle read-only handles, with no transaction or
            # authority. A failed call discards them; every successful next use
            # acquires the guard and reads current policy/identity again.
            if administrative or not response.get('ok'): self.c._close_direct_readers()
            for k,value in prior.items():
                if value is None:self.c.__dict__.pop(k,None)
                else:setattr(self.c,k,value)
            # Response decoration is finished. Per-call controls point back to
            # this facade; release that cycle so dropping a Core immediately
            # closes its idle SQLite handles without waiting for cyclic GC.
            self.request_control = None
            self.pm65_managed_outcome = None

    def _observe_pair(self):
        pair={}
        for plane,path in [('durable',self.c.db),('continuity',self.c.cdb)]:
            if not Path(path).exists():pair[plane]=None;continue
            with self.c.connection(plane=plane,maintenance=True) as conn:pair[plane]=self.v.metadata(conn,plane)
        return pair

    def _store_file(self,conn,path):
        """Fresh filesystem observation with an evaluation-owned body."""
        inputs=self.v.phase_inputs(conn)
        if inputs is None:return self._read_json(path)
        path=self._safe_path(path)
        self._need(path.is_file() and path.stat().st_size<=4*1024*1024,'RECOVERY_REQUIRED','Missing or oversized protected file.')
        try:
            raw=path.read_bytes()
            inputs.check()
            parsed=self.v.strict_loads(raw)
            if not isinstance(parsed,dict):
                # Preserve the original pop/type refusal for malformed JSON.
                parsed=copy.deepcopy(parsed);parsed.pop('integrity_sha256',None)
            expected=parsed.get('integrity_sha256')
            inputs.check()
            parsed.pop('integrity_sha256',None)
            body=parsed
            checksum_matches=False
            if isinstance(expected,str):
                inputs.check()
                checksum_matches=self.v.digest(body)==expected
            self._need(isinstance(expected,str) and checksum_matches,
                       'RECOVERY_REQUIRED','Protected-file checksum mismatch.')
            return body
        except (ValueError,UnicodeError):self.fail('RECOVERY_REQUIRED','Invalid protected-file JSON.')

    @contextlib.contextmanager
    def _store_operands(self,conn,path):
        """Fresh file read; share only reached checksum/field operands."""
        inputs=self.v.phase_inputs(conn)
        if inputs is None:
            yield self._read_json(path)
            return
        path=self._safe_path(path)
        self._need(path.is_file() and path.stat().st_size<=4*1024*1024,'RECOVERY_REQUIRED','Missing or oversized protected file.')
        try:
            raw=path.read_bytes()
            inputs.check()
            with inputs.operands(('protected-strict-object',self._store_operands.__wrapped__.__code__),raw,self.v.strict_loads, share_document=True) as values:
                expected=values.get('integrity_sha256')
                inputs.check()
                checksum_matches=False
                if isinstance(expected,str):
                    inputs.check()
                    checksum=values.facet(('body-sha256',self.v.digest),lambda:self.v.digest(
                        {key:value for key,value in values.value().items() if key!='integrity_sha256'}))
                    checksum_matches=checksum==expected
                self._need(isinstance(expected,str) and checksum_matches,
                           'RECOVERY_REQUIRED','Protected-file checksum mismatch.')
                yield values
        except (ValueError,UnicodeError):self.fail('RECOVERY_REQUIRED','Invalid protected-file JSON.')

    def _store_check(self,conn,*,allow_unknown=False,epoch_override=None,meta=None):
        restore_journal=self.c.directory/'runtime/restore-v8.json'
        if restore_journal.exists():
            with self._store_operands(conn,restore_journal) as restore:
                self._need(restore.get('stage')==6,'RECOVERY_REQUIRED','Finish the identical paired restore before ordinary operations.')
        meta=self.v.metadata(conn) if meta is None else meta
        self._need(meta.get('schema_version')=='8' and meta.get('pm_request_foundation')=='milestone1','MIGRATION_REQUIRED','Milestone-1 request foundation is not prepared.')
        if meta.get('pm_store_path')!=self.c.db:
            # 6.7.5: say what happened and what fixes it: Move in, in Project Memory Setup.
            self.fail('SCOPE_MISMATCH',self.v.load_module('pm67_location','memory_v67_location.py').COPIED_TEXT,
                      reason='memory_copied',next_step='move_in_with_project_memory_setup')
        self._need(meta.get('pm_project_id')==self.request.get('project_id'),'SCOPE_MISMATCH','Project identity mismatch.')
        expected_epoch=epoch_override or self.request.get('store_epoch')
        self._need((allow_unknown and expected_epoch is None) or meta.get('pm_store_epoch')==expected_epoch,'EPOCH_CHANGED','Explicit current store epoch required.')
        with self._store_operands(conn,self.c.directory/'runtime/migration-v8.json') as journal:
            self._need(journal['stage']==6 and journal['store_epoch']==meta['pm_store_epoch'],'RECOVERY_REQUIRED','Paired migration must finish first.')
            self._need(meta.get('pm_migration_state')=='foundation_only' and meta.get('pm_migration_v8_id')==journal['migration_id'],'RECOVERY_REQUIRED','Foundation state and journal disagree.')
        return meta

    def op_discover(self,response):
        from memory_v65_discovery import public_pair
        pair=self._observe_pair()
        response['data']['stores']=public_pair(pair,self._need)
        response['data']['store_metadata_scope']='public_discovery_fields'
        durable=pair.get('durable')
        if isinstance(durable,dict) and durable.get('pm_store_path'):
            # 6.7.5: here, moved_out (read-only after Move out), copied or other_computer.
            response['data']['memory_location']=self.v.load_module('pm67_location','memory_v67_location.py').location(durable,self.c.db)
        grant=getattr(self.c,'standing_grant',None)
        if isinstance(grant,dict):
            # Registered only by a trusted host-side connector (Cowork, or from 6.6.2 the
            # project's Claude Code server) from Setup's host-side state.
            grants=self.v.load_module('pm651_standing_grant','memory_v651_standing_grant.py')
            mode=grants.active_mode(self.c);name=grants.HOSTS[mode][1]
            response['data'][mode]={'active':True,'granted_ms':grant.get('granted_ms'),
                'scope':f'This project, {name} chats only: saves need no form. Accepting or changing operative knowledge still needs approval.'}
        try:
            # 7.0: the reply sizes in force here; the catch-up size is the person's control-panel setting.
            parse=self.v.load_module('pm700_discover_config','memory_v65_config.py').parse
            raw=self.c.L.read_config_block(str(self.c.directory),'continuity')
            catch_up=min(262144,parse(raw,keys=('catch_up_max_bytes',))[0]['catch_up_max_bytes'])
        except Exception:
            catch_up=262144
        response['data']['budgets']={'prepare_context_suggested_bytes':131072,'catch_up_max_bytes':catch_up,
                                     'search_must_haves_max_bytes':65536}
        try:
            # 7.0: where the person's settings come from: 'set' (Setup's settings.json), 'not_set' (config.yaml, as
            # before 7.0), 'unreadable' (defaults; the person fixes it in the control panel) or 'none' (no Setup here).
            people=self.v.load_module('pm700_discover_settings','memory_v70_settings.py')
            entry=people.entry_for(str(self.c.directory.parent)) if people.settings_file() is not None else None
            response['data']['person_settings']=('none' if people.settings_file() is None else 'unreadable' if entry is people.FAILED
                                                 else 'set' if isinstance(entry,dict) else 'not_set')
        except Exception:
            response['data']['person_settings']='unreadable'
        response['data'].update(supported_api=2,durable_schema_target=8,continuity_schema_target=3,new_checkpoint_payload=3,index_format=2,
            available_operations=sorted(AVAILABLE|{'consolidation_review_prior','consolidation_prior','consolidation_retire','task_lease_status','task_lease','consolidation_status','consolidation_begin','consolidation_plan','consolidation_repair','consolidation_follow_up','consolidation_end','consolidation_disposition','consolidation_queue','recovery_package','recovery_end','health_status','watch_status','task_binding_status','task_bind','task_open','request_capture','request_select','request_status','request_transfer','request_plan_action','request_progress','request_complete','commit_memory','resume_task','prepare_context','context_reset','expand_records','memory_changes','checkpoint_task','rebind_task_checkpoint','promote_task_checkpoint','operation_status','jobs_run','jobs_status','jobs_retry','task_claim','task_renew','task_release','task_close','register_worktree','maintenance','request_backfill','import_ferry','restore_project','hook_event'}),capture_coverage='unqualified',native_task_binding_available=True,host_input_bridge_available=True,host_input_provider_registered=isinstance(getattr(self.c,'recovery_input_attestor',None),dict) and getattr(self.c,'recovery_input_attestor',{}).get('coverage')=='host_current_input',notice_format=1,
            bound_capture_operations=['request_capture','request_select','request_status'],
            bound_capture_requires_existing_task_run=True,
            task_bootstrap_available=True,task_bootstrap_requires_explicit_identity=True,
            bound_recovery_operations=['resume_task','prepare_context','context_reset'],durable_intent_inspection_available=True,
            durable_inspection_context_available=True,durable_context_reset_available=True,mutation_context_available=True,
            full_request_recovery_available=True,request_recovery_requires_current_input_confirmation=True,
            source_writes_require_request_action_and_current_context=True,
            authorization_scope='project_memory_records_and_recovered_intent',
            external_authorization_source='current_user_instruction_and_host_policy',
            completion_requires_fresh_evidence_and_final_stored_inventory=True,
            speed_experiment_implemented=False,native_host_qualified=False,
            storage_profiles_qualified_for_release=False,trusted_input_confirmation_interface_available=True,
            supported_saved_evidence_reconciliation_available=True,native_input_confirmation_qualified=False)
        if pair['durable'] and pair['durable'].get('schema_version')=='8':
            with self.c.connection(maintenance=True) as conn:
                rows=conn.execute("SELECT * FROM pm_worktrees WHERE active=1 ORDER BY worktree_id LIMIT 65").fetchall()
                self._need(len(rows)<=64,'CONTEXT_INCOMPLETE','Worktree registration listing exceeds its bounded limit.')
                items=[]
                for row in rows:
                    self._privacy_path(row['canonical_root'])
                    for key in ('worktree_id','branch_ref','observed_commit','repository_identity'):
                        if row[key] is not None:self._privacy_identifier(row[key],key)
                    item={k:row[k] for k in ('worktree_id','canonical_root','branch_ref','observed_commit','repository_identity')}
                    item['observation_sha256']=self.c._worktree_fingerprint(row);items.append(item)
                self._need(len(self.v.canonical(items).encode())<=12000,'CONTEXT_INCOMPLETE','Worktree discovery response exceeds bounded budget.')
                response['data']['registered_worktrees']=items
                response['data']['registered_worktrees_complete']=True
        response['status']='not_initialized' if pair['durable'] is None else 'foundation_only' if pair['durable'].get('schema_version')=='8' else 'migration_required'
        return response
    op_status=op_discover

    def _fingerprint(self,conn,columns=None):
        if columns is None:
            names=[x[0] for x in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT IN ('meta','continuity_meta')")]
            columns={name:[x[1] for x in conn.execute('PRAGMA table_info("'+name.replace('"','""')+'")')] for name in names}
        result={}
        for name,cols in columns.items():
            sql='SELECT '+','.join('"'+x.replace('"','""')+'"' for x in cols)+' FROM "'+name.replace('"','""')+'"'
            values=[[{'blob_hex':v.hex()} if isinstance(v,bytes) else v for v in row] for row in conn.execute(sql)]
            result[name]={'columns':cols,'rows':len(values),'sha256':self.v.digest(sorted(values,key=self.v.canonical))}
        return result

    def _migration_identity(self,pair):
        d,c=pair['durable'],pair['continuity']
        self._need(d is not None and c is not None,'MIGRATION_INPUT_UNSUPPORTED','Milestone 1 requires an existing complete R7 7/2 pair.')
        self._need(d.get('pm_store_path')==self.c.db,'SCOPE_MISMATCH','Copied store is not an authorized migration source.')
        self._need(d.get('pm_project_id')==c.get('pm_project_id') and d.get('pm_store_epoch')==c.get('pm_store_epoch'),'RECOVERY_REQUIRED','Paired store identity mismatch.')
        for meta in (d,c):self._need(meta.get('pm_storage_profile')==self.c.profile(),'STORAGE_PROFILE_MISMATCH','Preserve original storage profile.')
        for key in ('project_id','store_epoch'):
            self._need(self.request.get(key)==d.get('pm_'+key),'EPOCH_CHANGED' if key=='store_epoch' else 'SCOPE_MISMATCH','Migration requires observed exact '+key+'.')
        return d,c

    def _validate_preimages(self, journal):
        """Never recreate a recorded preimage from the current installation."""
        self._need(set(journal.get('backups',{}))=={'durable','continuity'} and
                   isinstance(journal.get('files'),dict), 'RECOVERY_REQUIRED','Incomplete migration preimage inventory.')
        folder=self._safe_path(self.c.directory/'runtime/migrations'/journal['migration_id']/'files')
        expected=[(self.c.directory / row['path'], row['sha256']) for row in journal['backups'].values()]
        for name,checksum in journal['files'].items():
            rel=Path(name)
            self._need(not rel.is_absolute() and '..' not in rel.parts,'RECOVERY_REQUIRED','Unsafe preimage name.')
            expected.append((folder/rel,checksum))
        for path,checksum in expected:
            path=self._safe_path(path)
            self._need(path.is_file(),'RECOVERY_REQUIRED','Required migration preimage is missing; restore the exact original preimage.')
            self._need(self._file_sha(path)==checksum,'RECOVERY_REQUIRED','Required migration preimage hash mismatch.')

    def _remember_migration_outcomes(self, journal):
        """Read already-committed effects from both stores, under exact binding."""
        for plane,version in (('durable','8'),('continuity','3')):
            with self.c.connection(plane=plane,maintenance=True) as conn:
                meta=self.v.metadata(conn,plane)
                matches=(meta.get('pm_migration_v8_id')==journal['migration_id'] and
                         meta.get('pm_project_id')==journal['project_id'] and
                         meta.get('pm_store_epoch')==journal['store_epoch'] and meta.get('schema_version')==version)
                if matches:self.migration_known[plane]=True
                if plane=='durable' and matches:
                    row=conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(journal['receipt_id'],)).fetchone()
                    if row is not None:
                        self._check_migration_receipt(row,journal)
                        self.migration_receipt=dict(row)

    def _check_migration_receipt(self,row,journal):
        self._need(row['operation_type']=='migrate_project_v8' and row['operation_id']==journal['operation_id'] and
                   row['owner_key']==self._owner() and row['store_epoch']==journal['store_epoch'] and
                   row['request_sha256']==journal['request_sha256'], 'RECOVERY_REQUIRED','Migration receipt identity mismatch.')

    @contextlib.contextmanager
    def _migration_write(self, plane, journal):
        # Capture the exact receipt before leaving, but expose it only if the
        # connection reports known publication, including after-commit errors.
        receipt=None
        try:
            with self.c.connection(plane=plane,write=True,maintenance=True) as conn:
                yield conn
                if plane=='durable':
                    row=conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(journal['receipt_id'],)).fetchone()
                    if row is not None:
                        self._check_migration_receipt(row,journal);receipt=dict(row)
        except Exception as error:
            if getattr(error,'commit_state',None)=='committed':
                self.migration_known[plane]=True
                if receipt is not None:self.migration_receipt=receipt
            raise
        self.migration_known[plane]=True
        if receipt is not None:self.migration_receipt=receipt

    def op_migrate_project(self,response):
        if 'storage_profile' in self.request:self._need(self.request['storage_profile']==self.c.profile(),'STORAGE_PROFILE_MISMATCH','Migration cannot silently change the storage profile.')
        pair=self._observe_pair();d,c=self._migration_identity(pair)
        journal_path=self.c.directory/'runtime/migration-v8.json'
        if self.request.get('dry_run',not self.request.get('confirmed')):
            response['status']='migration_dry_run';response['data'].update(stores=pair,requires_quiescence=True,request_operations_blocked=True)
            return response
        self._need(self.request.get('confirmed') is True and self.request.get('quiesced') is True,'CONFIRMATION_REQUIRED','Explicit migration and quiescence confirmation required.')
        semantic={k:self.request.get(k) for k in ('operation_id','project_id','store_epoch','host_session_key','agent_id','storage_profile','confirmed','quiesced')}
        identity_hash=self.v.digest(semantic)
        with self._guard(Path(self.c.db+'.maintenance')):
            pair=self._observe_pair();d,c=self._migration_identity(pair)
            if journal_path.exists():
                journal=self._read_json(journal_path)
                self._need(journal['request_sha256']==identity_hash,'IDEMPOTENCY_KEY_REUSE','Resume the exact original migration operation and identity.')
                self._need(journal['store_path']==self.c.db and journal['store_epoch']==d['pm_store_epoch'],'EPOCH_CHANGED','Migration journal belongs to another store/epoch.')
            else:
                self._need(d.get('schema_version')=='7' and c.get('schema_version')=='2','MIGRATION_INPUT_UNSUPPORTED','Only R7 7/2 input is implemented in this milestone.')
                self._need(d.get('pm_migration_state')=='ready' and c.get('pm_migration_state')=='ready','RECOVERY_REQUIRED','Finish prior migration before v8 foundation.')
                for old,done in [('migration-v7.json',7),('restore-v7.json',5)]:
                    path=self.c.directory/'runtime'/old
                    if path.exists():self._need(self.v.strict_loads(path.read_bytes()).get('stage')==done,'RECOVERY_REQUIRED','Finish prior maintenance before migration.')
                before={}
                for plane in ('durable','continuity'):
                    with self.c.connection(plane=plane,maintenance=True) as conn:before[plane]=self._fingerprint(conn)
                migration_id=str(uuid.uuid4())
                journal={'format_version':1,'migration_id':migration_id,'operation_id':self.request['operation_id'],'request_sha256':identity_hash,
                    'store_path':self.c.db,'project_id':d['pm_project_id'],'store_epoch':d['pm_store_epoch'],'stage':0,
                    'before':before,'metadata_before':pair,'profile':self.c.profile(),'backups':{},'files':{},
                    'receipt_id':'RCPT-'+str(uuid.uuid5(uuid.UUID(migration_id),'foundation-migration'))}
                self._write_json(journal_path,journal,exclusive=True)
            def stage(n):
                newer={**journal,'stage':n}
                self.c.fault('m1_before_journal',stage=n)
                self._write_json(journal_path,newer)
                journal.update(newer)
                self.c.fault('m1_after_stage',stage=n)
            self._remember_migration_outcomes(journal)
            if journal['stage']<1:
                for plane,path in [('durable',self.c.db),('continuity',self.c.cdb)]:
                    dest=Path(path+('.pre-v8-' if plane=='durable' else '.pre-v3-')+journal['migration_id']+'.bak')
                    with self.c.connection(plane=plane,maintenance=True) as conn:
                        if not dest.exists():
                            if os.name=='nt':
                                try:self.c.L._sqlite_snapshot_locked(path,str(dest),exclusive=True)
                                except FileExistsError:pass  # Verify the immutable winner below.
                            else:self.c.L._sqlite_snapshot_locked(path,str(dest))
                        backup_path=quote(str(dest),safe='/') if os.name=='nt' else str(dest)
                        with contextlib.closing(sqlite3.connect('file:'+backup_path+'?mode=ro',uri=True)) as backup:
                            self._need(backup.execute('PRAGMA integrity_check').fetchone()[0]=='ok','RECOVERY_REQUIRED','Preimage integrity failed.')
                            cols={k:v['columns'] for k,v in journal['before'][plane].items()}
                            self._need(self._fingerprint(backup,cols)==journal['before'][plane],'RECOVERY_REQUIRED','Existing preimage differs; never overwrite it.')
                        if os.name=='nt':
                            self.c.L._windows_fs().ensure_durable(dest,self.c.directory.parent)
                    journal['backups'][plane]={'path':str(dest.relative_to(self.c.directory)),'sha256':self._file_sha(dest)}
                folder=self._private_dir(self.c.directory/'runtime/migrations'/journal['migration_id']/'files')
                for path in [self.c.directory/'config.yaml',*(self.c.directory/'scripts').glob('*.py')]:
                    if path.is_file():
                        name=path.relative_to(self.c.directory);target=self._safe_path(folder/name);self._private_dir(target.parent)
                        if not target.exists():
                            if os.name=='nt':
                                try:self.c.L._windows_fs().copy_file(path,target,exclusive=True)
                                except FileExistsError:pass
                            else:
                                with target.open('xb') as f:f.write(path.read_bytes());f.flush();os.fsync(f.fileno())
                                target.chmod(path.stat().st_mode & 0o777);self._sync_dir(target.parent)
                        self._need(target.read_bytes()==path.read_bytes(),'RECOVERY_REQUIRED','Preimage executable/configuration mismatch.')
                        if os.name=='nt':
                            self.c.L._windows_fs().ensure_durable(target,self.c.directory.parent)
                        journal['files'][str(name)]=self._file_sha(target)
                stage(1)
            # Mandatory immutable preimages must still exist and match on EVERY resume.
            self._validate_preimages(journal)
            schema=self.v.load_module('pm62_schema','memory_v62_schema.py')
            for plane,number in [('durable',2),('continuity',3)]:
                if journal['stage']>=number:continue
                self._validate_preimages(journal)
                with self._migration_write(plane,journal) as conn:
                    conn.pm_authorized=True
                    if plane=='durable':self.c._sql_script(conn,schema.DURABLE_SQL)
                    columns=schema.DURABLE_COLUMNS if plane=='durable' else schema.CONTINUITY_COLUMNS
                    for table,fields in columns.items():
                        existing={row[1] for row in conn.execute('PRAGMA table_info('+table+')')}
                        for name,definition in fields.items():
                            if name not in existing:conn.execute('ALTER TABLE '+table+' ADD COLUMN '+name+' '+definition)
                    for key,val in {'schema_version':8 if plane=='durable' else 3,'pm_min_writer_version':VERSION,'pm_min_writer_api':2,
                                    'pm_migration_state':'preparing','pm_request_foundation':'milestone1','pm_migration_v8_id':journal['migration_id'],
                                    'pm_request_operations':'unavailable','pm_completion_claim_handoff_effective':'false'}.items():self.v.set_meta(conn,key,val,plane)
                    self.c._install_guards(conn,plane)
                    # Old engines may know R7's writer flag; the new API capability
                    # is a separate gate, including maintenance paths.
                    tables=[row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND (name LIKE 'pm_%' OR name IN ('meta','continuity_meta','steps','tasks','decisions','artifacts','sessions','files','checkpoints','host_sessions','agent_state','emergency_snapshots','compaction_events','embeddings','index_snapshot','index_item_policy','index_projection_state','checkpoint_promotions'))")]
                    for table in tables:
                        for op in ('INSERT','UPDATE','DELETE'):
                            conn.execute(f"CREATE TRIGGER IF NOT EXISTS pm62_guard_{table}_{op.lower()} BEFORE {op} ON {table} WHEN pm_writer_api_version() != 2 BEGIN SELECT RAISE(ABORT,'PM_API2_WRITER_REQUIRED'); END")
                stage(number)
            self._validate_preimages(journal)
            if journal['stage']<4:
                for plane in ('durable','continuity'):
                    with self.c.connection(plane=plane,maintenance=True) as conn:
                        cols={k:v['columns'] for k,v in journal['before'][plane].items()}
                        self._need(self._fingerprint(conn,cols)==journal['before'][plane],'RECOVERY_REQUIRED','Historical row/byte preservation failed.')
                        self._need(conn.execute('PRAGMA integrity_check').fetchone()[0]=='ok','RECOVERY_REQUIRED','Migrated database integrity failed.')
                stage(4)
            if journal['stage']<5:
                for plane in ('continuity','durable'):
                    self._validate_preimages(journal)
                    with self._migration_write(plane,journal) as conn:
                        conn.pm_authorized=True
                        self.v.set_meta(conn,'pm_migration_state','foundation_only',plane)
                        if plane=='durable' and not conn.execute('SELECT 1 FROM pm_commits WHERE receipt_id=?',(journal['receipt_id'],)).fetchone():
                            self.c._insert(conn,'pm_commits',{'receipt_id':journal['receipt_id'],'owner_key':self._owner(),
                                'operation_id':self.request['operation_id'],'operation_type':'migrate_project_v8','task_run_id':None,
                                'store_epoch':journal['store_epoch'],'request_sha256':identity_hash,'context_id':None,
                                'validation_manifest_json':self.v.canonical({'migration_id':journal['migration_id'],'backups':journal['backups']}),
                                'result_json':self.v.canonical({'foundation_only':True,'request_operations_available':False}),
                                'committed_at_ms':self.c.now()})
                stage(5)
            self._validate_preimages(journal)
            if journal['stage']<6:stage(6)
            else:
                # Journal visibility after an earlier failed directory sync is
                # not a durability certificate. Reestablish it on exact replay.
                self._sync_chain(journal_path.parent)
            self._validate_preimages(journal)
            self._remember_migration_outcomes(journal)
            for plane,expected in (('durable','8'),('continuity','3')):
                with self.c.connection(plane=plane,maintenance=True) as conn:
                    current=self.v.metadata(conn,plane)
                    self._need(current.get('schema_version')==expected and current.get('pm_migration_state')=='foundation_only' and current.get('pm_migration_v8_id')==journal['migration_id'],'RECOVERY_REQUIRED','Persisted pair no longer matches completed foundation.')
            response['data'].update(paired_foundation_complete=True,persisted_stage=6,migration_id=journal['migration_id'],
                durable_schema=8,continuity_schema=3,receipt_id=journal['receipt_id'],backups=journal['backups'],historical_preservation_checked=True)
            response.update(status='foundation_migrated',project_id=journal['project_id'],store_epoch=journal['store_epoch'])
            return response

    def _event_id(self,value):
        self._need(isinstance(value,str) and EVENT_RE.fullmatch(value),'VALIDATION_ERROR','A lowercase EVT-UUID is required.')
        return value

    def _notice_paths(self,event_id):
        event_id=self._event_id(event_id)
        return tuple(self._safe_path(self.c.directory/'runtime'/state/'intents'/'owners'/self._owner()/(event_id+'.json'))
                     for state in ('pending','processed'))

    def _legacy_notice_paths(self,event_id):
        event_id=self._event_id(event_id)
        return tuple(self._safe_path(self.c.directory/'runtime'/state/'intents'/(event_id+'.json'))
                     for state in ('pending','processed'))

    def _validate_notice_body(self,body,event_id,*,require_owner=True):
        self._need(isinstance(body,dict) and set(body)=={'format_version','immutable','immutable_sha256','first_observation'},'RECOVERY_REQUIRED','Unknown notice envelope fields.')
        self._need(body['format_version']==1 and body['immutable_sha256']==self.v.digest(body['immutable']),'RECOVERY_REQUIRED','Immutable notice checksum mismatch.')
        i,o=body['immutable'],body['first_observation']
        ik={'event_id','project_id','ingress_owner_key','host','host_session_key','agent_id','identity_namespace','native_event_id','event_kind','predecessor_event_id','host_order_token'}
        ok={'store_path','store_epoch','observed_at_ms','task_run_id','worktree_id','context_generation','turn_id','content_available','redacted'}
        self._need(isinstance(i,dict) and isinstance(o,dict) and set(i)==ik and set(o)==ok,'RECOVERY_REQUIRED','Notice field contract mismatch.')
        self._event_id(i['event_id'])
        self._need(i['event_id']==event_id,'RECOVERY_REQUIRED','Notice filename and identity differ.')
        for key in ('project_id','host','host_session_key','agent_id','identity_namespace'):
            self._privacy_identifier(i[key],key)
        for key in ('native_event_id','host_order_token'):
            if i[key] is not None:self._privacy_identifier(i[key],key)
        if i['predecessor_event_id'] is not None:self._event_id(i['predecessor_event_id'])
        self._need(i['event_kind'] in {'user_message','user_correction','user_cancellation'},'RECOVERY_REQUIRED','Unknown event kind.')
        computed=self.v.digest({k:i[k] for k in ('host_session_key','agent_id')})
        self._need(i['ingress_owner_key']==computed,'RECOVERY_REQUIRED','Notice owner routing mismatch.')
        for key in ('store_epoch','task_run_id','worktree_id','turn_id'):
            if o[key] is not None:self._privacy_identifier(o[key],key)
        self._need(isinstance(o['store_path'],str),'RECOVERY_REQUIRED','Invalid store path.')
        self._privacy_path(o['store_path'])
        self._need(type(o['observed_at_ms']) is int and o['observed_at_ms']>=0 and type(o['content_available']) is bool and o['redacted'] is True,'RECOVERY_REQUIRED','Unscreened or invalid observation.')
        if o['context_generation'] is not None:self.v.integer(o['context_generation'],0,2**53,'context_generation')
        if require_owner:
            self._need(i['ingress_owner_key']==self._owner(),'INPUT_IDENTITY_CONFLICT','Notice identity/owner mismatch.')
        self._need(i['project_id']==self.request['project_id'] and o['store_path']==self.c.db,'SCOPE_MISMATCH','Notice belongs to another store.')
        return body

    def _lookup_notice(self,event_id):
        paths=(*self._notice_paths(event_id),*self._legacy_notice_paths(event_id));bodies=[]
        for path in paths:
            if path.exists():bodies.append((path,self._validate_notice_body(self._read_json(path,MAX_NOTICE_BYTES),event_id)))
        self._need(bool(bodies),'NOTICE_NOT_FOUND','No saved envelope for this event.')
        self._need(all(body==bodies[0][1] for _,body in bodies),'INPUT_IDENTITY_CONFLICT','Pending/archive envelope conflict.')
        return bodies[0]

    def _bounded_pending_paths(self,folder,*,legacy=False):
        folder=self._safe_path(folder);paths=[]
        if not folder.exists():return paths
        self._need(folder.is_dir(),'RECOVERY_REQUIRED','Pending owner namespace is not a directory.')
        for path in folder.iterdir():
            if legacy and path.name=='owners':
                self._safe_path(path);self._need(path.is_dir(),'RECOVERY_REQUIRED','Invalid owner namespace root.')
                continue
            # Private atomic-write scratch is not an acknowledged notice, but
            # every entry still consumes scan budget, including unexpected ones.
            paths.append(path)
            self._need(len(paths)<=MAX_PENDING,'REQUEST_RECOVERY_INCOMPLETE','Pending namespace scan exceeds 64; no implicit truncation.')
        result=[]
        for path in paths:
            self._safe_path(path)
            self._need(path.is_file(),'RECOVERY_REQUIRED','Unexpected pending entry.')
            if path.name.startswith('.'):
                self._need(path.name.startswith('.EVT-') and path.name.endswith('.tmp'),'RECOVERY_REQUIRED','Unrecognized pending scratch entry.')
                continue
            self._need(path.suffix=='.json','RECOVERY_REQUIRED','Unexpected pending entry.')
            self._event_id(path.stem);result.append(path)
        return result

    def _pending_for_owner(self):
        root=self.c.directory/'runtime/pending/intents'
        own=self._bounded_pending_paths(root/'owners'/self._owner())
        selected=list(own)
        for path in self._bounded_pending_paths(root,legacy=True):
            # A corrupt unassigned historical flat envelope has unknown scope.
            # It is not ignored, and cannot be routed by an unchecked owner field.
            body=self._validate_notice_body(self._read_json(path,MAX_NOTICE_BYTES),path.stem,require_owner=False)
            if body['immutable']['ingress_owner_key']==self._owner():selected.append(path)
        ids=set()
        for path in selected:
            self._lookup_notice(path.stem);ids.add(path.stem)
        self._need(len(ids)<=MAX_PENDING,'REQUEST_RECOVERY_INCOMPLETE','Owner pending notice capacity exceeded.')
        return selected

    def _check_pending_count(self):
        return self._pending_for_owner()

    def _make_notice(self,chained_predecessor=None):
        n=self.request.get('notice');self._need(isinstance(n,dict),'VALIDATION_ERROR','notice must be an object.')
        self._need(not(set(n)-{'event_id','event_kind','predecessor_event_id','host_order_token','observation'}),'VALIDATION_ERROR','Raw prompts, transcripts and unknown notice fields are forbidden.')
        obs=n.get('observation',{});self._need(isinstance(obs,dict) and not(set(obs)-{'task_run_id','worktree_id','context_generation','turn_id','content_available'}),'VALIDATION_ERROR','Unknown observation fields.')
        for key in ('task_run_id','worktree_id','turn_id'):
            if obs.get(key) is not None:self._privacy_identifier(obs[key],key)
        if obs.get('context_generation') is not None:self.v.integer(obs['context_generation'],0,2**53,'context_generation')
        self._need(type(obs.get('content_available',False)) is bool,'VALIDATION_ERROR','content_available must be boolean.')
        kind=n.get('event_kind','user_message');self._need(kind in {'user_message','user_correction','user_cancellation'},'VALIDATION_ERROR','Unknown event kind.')
        owner=self._owner();native=None;host='portable';namespace='portable-explicit-v1'
        if self.ingress is not None:
            self._need(isinstance(self.ingress,IngressEvidence),'VALIDATION_ERROR','Invalid internal ingress evidence.')
            host=self.ingress.host;namespace=self.ingress.namespace
            for key,val in [('host',host),('namespace',namespace)]:self._privacy_identifier(val,key)
            if self.ingress.stable_per_message:
                self._privacy_identifier(self.ingress.message_id,'message_id');native=self.ingress.message_id
        event_id=('EVT-'+str(uuid.uuid5(uuid.NAMESPACE_URL,self.v.canonical([self.request['project_id'],owner,host,namespace,native])))) if native is not None else self._event_id(n.get('event_id'))
        if native is not None and n.get('event_id') is not None:self._need(n['event_id']==event_id,'INPUT_IDENTITY_CONFLICT','Stable per-message identity selects another event ID.')
        predecessor=n.get('predecessor_event_id');order=n.get('host_order_token')
        if predecessor is None and chained_predecessor is not None:
            # 6.6.8 (F55): the engine chains each chat's messages itself (see op_request_notice).
            predecessor=chained_predecessor
        if predecessor is not None:self._event_id(predecessor)
        if order is not None:self._privacy_identifier(order,'host_order_token')
        i={'event_id':event_id,'project_id':self.request['project_id'],'ingress_owner_key':owner,'host':host,
           'host_session_key':self.request['host_session_key'],'agent_id':self.request['agent_id'],
           'identity_namespace':namespace,'native_event_id':native,'event_kind':kind,
           'predecessor_event_id':predecessor,'host_order_token':order}
        o={'store_path':self.c.db,'store_epoch':self.request.get('store_epoch'),'observed_at_ms':self.c.now(),
           'task_run_id':obs.get('task_run_id'),'worktree_id':obs.get('worktree_id'),'context_generation':obs.get('context_generation'),
           'turn_id':obs.get('turn_id'),'content_available':obs.get('content_available',False),'redacted':True}
        self._privacy_path(o['store_path'])
        body={'format_version':1,'immutable':i,'immutable_sha256':self.v.digest(i),'first_observation':o}
        self._need(len(self.v.canonical(body).encode())+100<=MAX_NOTICE_BYTES,'VALIDATION_ERROR','Notice too large.')
        return body

    def _retirement_identity(self,conn,event_id,restore_control=None):
        """Authenticate the exact recovery representation, never a caller proof."""
        meta=self._store_check(conn,allow_unknown=True)
        _,envelope=self._lookup_notice(event_id)
        imported_event=event_id
        resolution=None
        if restore_control is not None:
            receipt=conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(restore_control,)).fetchone()
            self._need(receipt is not None and receipt['owner_key']==self._owner()
                and receipt['operation_type']=='notice_resolve_epoch'
                and receipt['operation_id']==self.request.get('operation_id')
                and receipt['store_epoch']==meta['pm_store_epoch']
                and receipt['task_run_id']==self.request.get('task_run_id'),
                'RECOVERY_REQUIRED','Retirement requires the exact current restore-recapture receipt.')
            result=self.v.strict_loads(receipt['result_json'])
            validation=self.v.strict_loads(receipt['validation_manifest_json'])
            resolution=result.get('epoch_resolution',{})
            self._need(resolution.get('kind')=='restored_epoch_recapture_barrier'
                and resolution.get('resolution_operation_id')==receipt['operation_id']
                and validation.get('event_id')==result.get('event_id')
                and validation.get('envelope_sha256')==resolution.get('original_envelope_sha256'),
                'RECOVERY_REQUIRED','Restore-recapture receipt identity changed.')
            original=self._validate_notice_body(resolution.get('original_envelope'),result.get('event_id'))
            self._need(self.v.digest(original)==resolution.get('original_envelope_sha256')
                and event_id in {result.get('event_id'),result.get('recapture_event_id')},
                'RECOVERY_REQUIRED','Retirement is not covered by this recapture.')
            if event_id==result['event_id']:
                self._need(envelope==original,'INPUT_IDENTITY_CONFLICT','Original envelope differs from recapture.')
            else:
                self._need(self.v.digest(envelope)==result.get('recapture_envelope_sha256'),
                           'INPUT_IDENTITY_CONFLICT','Recapture envelope differs from its receipt.')
            restored=conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',
                                 (resolution.get('restore_receipt_id'),)).fetchone()
            self._need(restored is not None and restored['operation_type']=='restore_project'
                and restored['store_epoch']==meta['pm_store_epoch']
                and restored['operation_id']==resolution.get('restore_operation_id'),
                'RECOVERY_REQUIRED','The completed restore receipt is unavailable.')
            imported_event=result['recapture_event_id']
        row=conn.execute('SELECT * FROM pm_input_events WHERE event_id=?',(imported_event,)).fetchone()
        self._need(row is not None and row['project_id']==meta['pm_project_id']
            and row['store_epoch']==meta['pm_store_epoch'] and row['ingress_owner_key']==self._owner(),
            'RECOVERY_REQUIRED','The current store has no matching imported notice.')
        stored=self._validate_notice_body(self.v.strict_loads(row['metadata_json']),imported_event)
        self._need(row['envelope_sha256']==self.v.digest(stored)
            and row['event_sha256']==stored['immutable_sha256'],
            'RECOVERY_REQUIRED','Imported notice integrity changed.')
        if restore_control is None:
            self._need(stored==envelope,'INPUT_IDENTITY_CONFLICT','Imported and retained envelopes differ.')
        else:
            self._need(row['task_run_id']==self.request.get('task_run_id')
                and self.v.strict_loads(row['epoch_resolution_json'])==resolution,
                'RECOVERY_REQUIRED','The replacement recovery barrier differs.')
        return (meta['pm_project_id'],meta['pm_store_epoch'],imported_event,
                row['envelope_sha256'],self.v.digest(envelope),restore_control)

    @contextlib.contextmanager
    def _windows_retirement(self,event_id,restore_control=None):
        # No proof survives this lexical guard. A concurrent restore must not
        # replace the store between validation, synchronization and removal.
        guard=self.c._guard(self.c.db)
        try:
            if self.c.profile()=='local-direct':
                with self.c.connection(write=True,maintenance=True,publish_unchanged=False,
                        durability_floor='FULL',checkpoint_barrier=True) as conn:
                    conn.pm_authorized=True
                    proof=self._retirement_identity(conn,event_id,restore_control)
                    self._need(not conn.in_transaction,'RECOVERY_REQUIRED',
                               'Retirement synchronization requires autocommit.')
                    self.c.remaining()
                    # Also cover historical/no-write replay. Merely selecting
                    # FULL does not retroactively synchronize a NORMAL commit.
                    result=conn.execute('PRAGMA main.wal_checkpoint(FULL)').fetchone()
                    self._need(result is not None and len(result)==3
                        and result[0]==0 and result[1]>=0 and result[2]==result[1],
                        'STORAGE_BUSY','Notice import synchronization is incomplete; retain its pending marker.')
                    self.c.fault('win_notice_retirement_synchronized',event_id=event_id)
                    self._need(self._retirement_identity(conn,event_id,restore_control)==proof,
                               'REBASE_REQUIRED','Notice retirement evidence changed.')
                    yield proof
            else:
                with self.c.connection(maintenance=True) as conn:
                    proof=self._retirement_identity(conn,event_id,restore_control)
                self.c.L._windows_fs().ensure_durable(self.c.db,self.c.directory.parent)
                self.c.fault('win_notice_retirement_synchronized',event_id=event_id)
                with self.c.connection(maintenance=True) as conn:
                    self._need(self._retirement_identity(conn,event_id,restore_control)==proof,
                               'REBASE_REQUIRED','Offline retirement evidence changed.')
                    yield proof
        finally:
            self.c.L._release_io_guard(guard)

    def _archive_notice(self,event_id,*,restore_control=None):
        if os.name=='nt':
            if restore_control is None and not any(path.exists() for path in
                    (self._notice_paths(event_id)[0],self._legacy_notice_paths(event_id)[0])):
                # 7.3.0 Windows build (W27): its pending marker is gone, so this notice was retired when it was
                # imported, after its own FULL checkpoint; only its durability is re-established here. A second
                # retirement (a write connection and a FULL checkpoint per notice) took a capture of 64 past its
                # 30 s deadline on Windows (a hosted test run).
                return self._archive_notice_files(event_id)
            with self._windows_retirement(event_id,restore_control):
                return self._archive_notice_files(event_id)
        return self._archive_notice_files(event_id)

    def _archive_notice_files(self,event_id):
        pending,processed=self._notice_paths(event_id)
        legacy_pending,legacy_processed=self._legacy_notice_paths(event_id)
        source=pending if pending.exists() else legacy_pending if legacy_pending.exists() else None
        archived=processed if processed.exists() else legacy_processed if legacy_processed.exists() else processed
        self.archive_state='unknown'
        if source is None:
            self._need(archived.is_file(),'RECOVERY_REQUIRED','Imported notice has no retained envelope.')
            self._ensure_notice_durable(archived)
            # Reestablish a possibly unflushed earlier removal as well.
            for folder in (pending.parent,legacy_pending.parent):
                if folder.exists():self._sync_chain(folder)
            self.archive_state='complete';return
        self._private_dir(archived.parent)
        if os.name=='nt':
            self.c.L._windows_fs().archive(source,archived,self.c.directory.parent)
            self.archive_state='complete'
            self.c.fault('m1_notice_archived',event_id=event_id)
            return
        if archived.exists():self._need(archived.read_bytes()==source.read_bytes(),'INPUT_IDENTITY_CONFLICT','Archive mismatch.')
        else:os.link(source,archived)
        self._ensure_notice_durable(archived)
        source.unlink();self._sync_chain(source.parent)
        self.archive_state='complete'
        self.c.fault('m1_notice_archived',event_id=event_id)

    @contextlib.contextmanager
    def _notice_control_write(self, *, epoch_override=None, durability_floor=None):
        # A receipt read in this transaction is historical evidence; an inserted
        # receipt is only tentative until the existing publication boundary.
        try:
            with self.c.connection(write=True,maintenance=True,publish_unchanged=False,
                                   durability_floor=durability_floor) as conn:
                self._store_check(conn,epoch_override=epoch_override);conn.pm_authorized=True
                yield conn
        except Exception as error:
            if getattr(error,'commit_state',None)=='committed' and self.control_pending_receipt is not None:
                self.control_receipt=self.control_pending_receipt
            raise
        else:
            if self.control_pending_receipt is not None:self.control_receipt=self.control_pending_receipt

    @contextlib.contextmanager
    def _notice_import_transaction(self,epoch):
        try:
            with self._notice_control_write(epoch_override=epoch,
                    durability_floor='FULL' if os.name=='nt' else None) as conn:
                yield conn
        except Exception as error:
            if getattr(error,'commit_state',None)=='committed':self.notice_imported=True
            elif getattr(error,'commit_state',None)=='unknown':self.notice_imported=None
            raise

    def _control_hash(self):
        return self.v.digest({'operation':self.operation,'request':{k:v for k,v in self.request.items() if k not in {'request_id','deadline_ms'}}})

    def _control_replay(self,conn):
        operation_id=self.request.get('operation_id')
        self.v.uuid_field(operation_id,'operation_id')
        row=conn.execute('SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?',(self._owner(),operation_id)).fetchone()
        if row:
            self._need(row['operation_type']==self.operation and row['request_sha256']==self._control_hash(),'IDEMPOTENCY_KEY_REUSE','Control operation ID belongs to different content.')
            self._need(row['store_epoch']==self.request['store_epoch'] and row['task_run_id']==self.request.get('task_run_id'),
                       'EPOCH_CHANGED','Control receipt epoch or task scope differs.')
            validation=self.v.strict_loads(row['validation_manifest_json'])
            self._need(validation=={'event_id':self.event_id,'envelope_sha256':self.request.get('expected_envelope_sha256')},
                       'INPUT_IDENTITY_CONFLICT','Control receipt belongs to another notice envelope.')
            result=self.v.strict_loads(row['result_json'])
            self._need(isinstance(result,dict) and result.get('event_id')==self.event_id,
                       'RECOVERY_REQUIRED','Control receipt result disagrees with its notice.')
        if row is None:self._assert_operation_unreserved(conn)
        self.control_lookup_complete=True
        return dict(row) if row else None

    def _accept_control_replay(self,row):
        # Called only after the imported notice and applicable task scope pass.
        self.control_receipt=row;self.control_replayed=True

    def _control_store(self,conn,result=None):
        self._need(self._control_replay(conn) is None,'RECOVERY_REQUIRED','Unexpected control receipt insertion replay.')
        receipt_id='RCPT-'+str(uuid.uuid5(uuid.NAMESPACE_URL,self._owner()+self.request['operation_id']))
        self.c._insert(conn,'pm_commits',{'receipt_id':receipt_id,'owner_key':self._owner(),
            'operation_id':self.request['operation_id'],'operation_type':self.operation,
            'task_run_id':self.request.get('task_run_id'),'store_epoch':self.request['store_epoch'],
            'request_sha256':self._control_hash(),'context_id':None,
            'validation_manifest_json':self.v.canonical({'event_id':self.event_id,'envelope_sha256':self.request.get('expected_envelope_sha256')}),
            'result_json':self.v.canonical(result if result is not None else {'event_id':self.event_id,'capture_state':'pending','mutation_ready':False}),
            'committed_at_ms':self.c.now()})
        self.control_pending_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt_id,)).fetchone())

    def _import_notice(self,body,*,epoch_resolution=None):
        i,o=body['immutable'],body['first_observation'];self.event_id=i['event_id']
        # Unknown first epoch is NEVER replaced in the original envelope.
        if o['store_epoch'] is None and epoch_resolution is None:
            with self.c.connection(maintenance=True) as conn:
                observed=self._store_check(conn,allow_unknown=True)
                row=conn.execute('SELECT * FROM pm_input_events WHERE event_id=?',(self.event_id,)).fetchone()
                if row is None:self.fail('NOTICE_EPOCH_UNRESOLVED','Explicit recorded epoch reconciliation is required.')
                self._need(row['store_epoch']==observed['pm_store_epoch'],'EPOCH_CHANGED','Resolved event belongs to an earlier epoch.')
                epoch_resolution=json.loads(row['epoch_resolution_json']) if row['epoch_resolution_json'] else None
                self._need(epoch_resolution is not None,'NOTICE_EPOCH_UNRESOLVED','Saved event lacks explicit epoch resolution.')
        expected_epoch=o['store_epoch'] or (epoch_resolution or {}).get('store_epoch')
        self._need(expected_epoch==(self.request.get('store_epoch') or (epoch_resolution or {}).get('store_epoch')),'EPOCH_CHANGED','Notice epoch differs; never import it silently after restore.')
        with self._notice_import_transaction(expected_epoch) as conn:
            saved_control=self._control_replay(conn) if self.operation=='notice_resolve_epoch' else None
            previous=conn.execute('SELECT * FROM pm_input_events WHERE event_id=?',(self.event_id,)).fetchone()
            self._need(saved_control is None or previous is not None,'RECOVERY_REQUIRED','Control receipt has no imported notice effect.')
            if previous:
                self._need(previous['event_sha256']==body['immutable_sha256'] and previous['envelope_sha256']==self.v.digest(body)
                           and previous['store_epoch']==expected_epoch,'INPUT_IDENTITY_CONFLICT','Imported notice identity/envelope mismatch.')
                replayed=True
            else:
                if i['native_event_id'] is not None:
                    collision=conn.execute('SELECT event_id FROM pm_input_events WHERE ingress_owner_key=? AND identity_namespace=? AND native_event_id=?',
                        (i['ingress_owner_key'],i['identity_namespace'],i['native_event_id'])).fetchone()
                    self._need(collision is None,'INPUT_IDENTITY_CONFLICT','Stable input identity already imported under another event.')
                runs=list(conn.execute("SELECT task_run_id FROM pm_task_runs WHERE host_session_key=? AND agent_id=? AND status IN ('active','paused')",(i['host_session_key'],i['agent_id'])))
                affected=[row[0] for row in runs]
                hint=o['task_run_id'];bound=hint if hint in affected else None
                if hint is not None:
                    hinted=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(hint,)).fetchone()
                    self._need(hinted is None or (hinted['host_session_key']==i['host_session_key'] and hinted['agent_id']==i['agent_id']),'IDENTITY_REQUIRED','Task hint belongs to another ingress owner.')
                    if bound:affected=[bound]
                if bound and o['worktree_id'] is not None:
                    self._need(hinted['worktree_id']==o['worktree_id'],'SCOPE_MISMATCH','Worktree hint disagrees with bound run.')
                seq=conn.execute('SELECT COALESCE(MAX(arrival_seq),0)+1 FROM pm_input_events').fetchone()[0]
                self.c._insert(conn,'pm_input_events',{'event_id':self.event_id,'project_id':i['project_id'],'store_epoch':expected_epoch,
                    'host':i['host'],'host_session_key':i['host_session_key'],'agent_id':i['agent_id'],'ingress_owner_key':i['ingress_owner_key'],
                    'task_run_id':bound,'worktree_id':o['worktree_id'] if bound else None,'native_event_id':i['native_event_id'],
                    'identity_namespace':i['identity_namespace'],'host_order_token':i['host_order_token'],'predecessor_event_id':i['predecessor_event_id'],
                    'arrival_seq':seq,'state':'pending','event_sha256':body['immutable_sha256'],'metadata_json':self.v.canonical(body),
                    'envelope_sha256':self.v.digest(body),'content_available':int(o['content_available']),'redacted':1,
                    'observed_at_ms':o['observed_at_ms'],'affected_runs_json':self.v.canonical(affected),
                    'epoch_resolution_json':self.v.canonical(epoch_resolution) if epoch_resolution else None})
                for run in affected:conn.execute('UPDATE pm_task_runs SET input_revision=input_revision+1 WHERE task_run_id=?',(run,))
                replayed=False
                self.c.fault('m1_notice_before_commit',event_id=self.event_id)
            if self.operation=='notice_resolve_epoch':
                if saved_control is not None:self._accept_control_replay(saved_control)
                else:self._control_store(conn)
        self.notice_imported=True
        self.c.fault('m1_notice_imported',event_id=self.event_id)
        self._archive_notice(self.event_id)
        return replayed

    def _chat_latest_event(self,selected,task_hint=None,epoch=None):
        """6.6.8 (F55): the newest message already recorded for this exact chat and agent.

        Read under the owner guard, so two hooks of one chat cannot both name the same
        predecessor. Pending notice files not yet imported (storage was busy) count too.
        Content-free: event IDs and arrival times only. None when nothing is known or the
        store cannot be read now; the order of such a message is then worked out from
        arrival time at capture and flagged (F60). Also None when that newest message
        belongs to another task run or store epoch (the chat moved to another task): a
        link across tasks proves nothing about this task's order, and an older engine still
        serving the connection would refuse it (6.6.8 review)."""
        owner=self._owner();best=None
        # This read comes before the message's own notice file is written, so it may never
        # cost the message itself (6.6.8 review): at most a short wait, then the pending files
        # alone decide (an order worked out at capture from arrival times is flagged, F60).
        deadline=self.c.deadline
        self.c.deadline=min(deadline,time.monotonic()+LATEST_READ_SECONDS)
        try:
            with self.c.connection(maintenance=True) as conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pm_input_events'").fetchone() is not None:
                    # Newest by when the hook saw it, not by import order: a message imported late
                    # (written while storage was busy) must not become the newest one.
                    row=conn.execute('SELECT event_id,observed_at_ms,task_run_id,store_epoch FROM pm_input_events WHERE ingress_owner_key=? ORDER BY observed_at_ms DESC,arrival_seq DESC LIMIT 1',(owner,)).fetchone()
                    if row is not None:best=(int(row['observed_at_ms'] or 0),row['event_id'],row['task_run_id'],row['store_epoch'])
        except (self.v.PMError,OSError,ValueError,sqlite3.Error):
            best=None
        finally:
            self.c.deadline=deadline
        for path in selected:
            try:
                saved=self._read_json(path,MAX_NOTICE_BYTES)
                first=(saved or {}).get('first_observation') or {}
                at=int(first.get('observed_at_ms') or 0)
                event=((saved or {}).get('immutable') or {}).get('event_id')
            except (self.v.PMError,OSError,ValueError,TypeError):
                continue
            if isinstance(event,str) and event!=self.event_id and (best is None or at>best[0]):
                best=(at,event,first.get('task_run_id'),first.get('store_epoch'))
        if best is None or best[2]!=task_hint or best[3]!=epoch:
            return None
        return best[1]

    def _import_orphan_notices(self,selected=None,*,reserve=ORPHAN_RESERVE_SECONDS):
        """6.6.8: a notice file written while storage was busy, or just before a hook was
        stopped, is imported now (under the owner guard, oldest first) instead of blocking
        this chat's capture until someone repairs it. Files with an unknown first epoch
        still need explicit reconciliation and are left alone. At most ORPHAN_BATCH per call,
        and only while `reserve` seconds of this call's time stay free (the caller's own work
        comes after); the rest wait for the next prompt, status or capture. Returns how many."""
        try:
            selected=self._pending_for_owner() if selected is None else selected
        except (self.v.PMError,OSError,ValueError):
            return 0
        if not selected or self.c.deadline-time.monotonic()<=reserve:
            return 0
        keep={k:getattr(self,k,None) for k in ('event_id','notice_imported','archive_state','notice_persisted','file_publication_unknown')}
        try:
            with self.c.connection(maintenance=True) as conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pm_input_events'").fetchone() is None:
                    return 0
                present={p.stem for p in selected
                         if conn.execute('SELECT 1 FROM pm_input_events WHERE event_id=?',(p.stem,)).fetchone() is not None}
        except (self.v.PMError,OSError,ValueError,sqlite3.Error):
            return 0
        orphans=[]
        for path in selected:
            if path.stem in present or path.stem==keep['event_id']:
                continue
            try:
                _,body=self._lookup_notice(path.stem)
            except (self.v.PMError,OSError,ValueError):
                continue
            if body['first_observation'].get('store_epoch') is None:
                continue
            orphans.append((int(body['first_observation'].get('observed_at_ms') or 0),path.stem,body))
        imported=0
        for _,_,body in sorted(orphans,key=lambda item:(item[0],item[1]))[:ORPHAN_BATCH]:
            if self.c.deadline-time.monotonic()<=reserve:
                break
            try:
                self._import_notice(body);imported+=1
            except (self.v.PMError,OSError,ValueError,sqlite3.Error):
                continue
            finally:
                for key,value in keep.items():setattr(self,key,value)
        return imported

    def _recorded_predecessor(self):
        """6.6.8 (F55): the predecessor this exact event's retained notice recorded, so a retry
        rebuilds the identical notice. (Without a retained notice an imported event cannot be
        replayed anyway: that ends in RECOVERY_REQUIRED, with or without this.)"""
        _,saved=self._lookup_notice(self.event_id)
        return (saved.get('immutable') or {}).get('predecessor_event_id')

    def op_request_notice(self,response):
        body=self._make_notice();self.event_id=body['immutable']['event_id']
        with self._owner_guard():
            selected=self._check_pending_count();pending,processed=self._notice_paths(self.event_id)
            exists=any(p.exists() for p in (*self._notice_paths(self.event_id),*self._legacy_notice_paths(self.event_id)))
            if body['immutable']['predecessor_event_id'] is None:
                # 6.6.8 (F55): chain this message to the chat's previous one, so several
                # waiting messages have a recorded order and capture never stops on order.
                # An exact retry keeps the predecessor its first delivery recorded. Nothing
                # before the notice file below may cost this message (a short read at most).
                first=body['first_observation']
                chained=self._recorded_predecessor() if exists else self._chat_latest_event(selected,first.get('task_run_id'),first.get('store_epoch'))
                if chained is not None and chained!=self.event_id:
                    body=self._make_notice(chained_predecessor=chained)
            if exists:
                saved_path,saved=self._lookup_notice(self.event_id)
                self._need(saved['immutable']==body['immutable'],'INPUT_IDENTITY_CONFLICT','Immutable input changed under one event identity.')
                body=saved
                self._ensure_notice_durable(saved_path)
            else:
                self._need(len({p.stem for p in selected})<MAX_PENDING,'REQUEST_RECOVERY_INCOMPLETE','Owner pending notice capacity reached.')
                self.c.fault('m1_before_notice_publish',event_id=self.event_id)
                self.notice_persisted=None;self.file_publication_unknown=True
                self._write_json(pending,body,exclusive=True,purpose='notice')
                self.notice_persisted=True;self.file_publication_unknown=False
            self.c.fault('m1_notice_persisted',event_id=self.event_id)
            # 6.6.8: this chat's notices written earlier but never imported (storage busy, hook
            # stopped) go in first, oldest first, as time allows; then this one.
            self._import_orphan_notices(selected)
            replayed=self._import_notice(body)
        response['status']='notice_pending_capture';response['data'].update(event_id=self.event_id,event_sha256=body['immutable_sha256'],envelope_sha256=self.v.digest(body),capture_state='pending',replayed=replayed)
        return response

    def op_notice_resolve_epoch(self,response):
        if self.request.get('reason')=='operator_reconciled_restored_epoch':
            return self.v.load_module('pm62_restore_notice','memory_v62_restore_notice.py').resolve(self,response)
        self._need(not ({'restore_receipt_id','task_run_id'} & set(self.request)),'VALIDATION_ERROR','Restore-specific fields require explicit restored-epoch reconciliation.')
        self._need(self.request.get('confirmed') is True,'CONFIRMATION_REQUIRED','Explicit unknown-epoch reconciliation confirmation required.')
        self._need(self.request.get('reason') in {'same_store_after_outage','operator_reconciled_unknown_epoch'},'VALIDATION_ERROR','A recorded reconciliation reason is required.')
        self.event_id=self._event_id(self.request.get('event_id'))
        with self._owner_guard():
            notice_path,body=self._lookup_notice(self.event_id);self._ensure_notice_durable(notice_path)
            self._need(self.request.get('expected_envelope_sha256')==self.v.digest(body),'INPUT_IDENTITY_CONFLICT','Confirm the exact original envelope.')
            self._need(body['first_observation']['store_epoch'] is None,'EPOCH_CHANGED','This operation cannot rebind a known old epoch.')
            resolution={'operation_id':self.request['operation_id'],'project_id':self.request['project_id'],'store_epoch':self.request['store_epoch'],
                        'reason':self.request['reason'],'actor':self._owner(),'confirmed':True}
            replay=self._import_notice(body,epoch_resolution=resolution)
        response['status']='notice_pending_capture';response['data'].update(event_id=self.event_id,capture_state='pending',replayed=replay)
        return response

    def op_notice_bind(self,response):
        self._need(self.request.get('confirmed') is True,'CONFIRMATION_REQUIRED','Explicit notice/run binding required.')
        self.event_id=self._event_id(self.request.get('event_id'));run=self.request.get('task_run_id');self._privacy_identifier(run,'task_run_id')
        with self._owner_guard():
            notice_path,body=self._lookup_notice(self.event_id);self._ensure_notice_durable(notice_path)
            self._need(self.request.get('expected_envelope_sha256')==self.v.digest(body),'INPUT_IDENTITY_CONFLICT','Original envelope changed.')
            with self._notice_control_write() as conn:
                saved_control=self._control_replay(conn)
                event=conn.execute('SELECT * FROM pm_input_events WHERE event_id=?',(self.event_id,)).fetchone()
                self._need(event is not None,'NOTICE_NOT_FOUND','Import/reconcile notice before binding.')
                self._need(event['store_epoch']==self.request['store_epoch'] and event['envelope_sha256']==self.v.digest(body),'EPOCH_CHANGED','Notice binding domain or envelope differs.')
                target=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(run,)).fetchone()
                self._need(target is not None and target['host_session_key']==self.request['host_session_key'] and target['agent_id']==self.request['agent_id'],'IDENTITY_REQUIRED','Run belongs to another owner or is absent.')
                self._need(event['task_run_id'] in {None,run},'INPUT_IDENTITY_CONFLICT','Notice already bound to another run.')
                affected=json.loads(event['affected_runs_json'])
                self.notice_imported=True
                if saved_control is not None:
                    self._need(event['task_run_id']==run and run in affected,
                               'RECOVERY_REQUIRED','Saved binding receipt disagrees with the imported notice.')
                    self._accept_control_replay(saved_control)
                else:
                    if run not in affected:
                        affected.append(run);conn.execute('UPDATE pm_task_runs SET input_revision=input_revision+1 WHERE task_run_id=?',(run,))
                    if event['task_run_id'] is None:
                        conn.execute('UPDATE pm_input_events SET task_run_id=?,worktree_id=?,affected_runs_json=?,binding_observation_json=? WHERE event_id=?',
                             (run,target['worktree_id'],self.v.canonical(affected),self.v.canonical({'operation_id':self.request['operation_id'],'run':run,'envelope_sha256':self.v.digest(body)}),self.event_id))
                    self._control_store(conn)
        response['status']='notice_pending_capture';response['data'].update(event_id=self.event_id,task_run_id=run,capture_state='pending')
        return response

    def op_notice_status(self,response):
        with self._owner_guard():
            selected=self._check_pending_count()
            items=[];event_id=self.request.get('event_id')
            if event_id:
                _,body=self._lookup_notice(self._event_id(event_id));items=[body]
            else:
                items=[self._lookup_notice(event)[1] for event in sorted({p.stem for p in selected})]
            with self.c.connection(maintenance=True) as conn:
                self._store_check(conn)
                if event_id:rows=conn.execute('SELECT * FROM pm_input_events WHERE event_id=? AND ingress_owner_key=?',(event_id,self._owner())).fetchall()
                else:rows=conn.execute("SELECT * FROM pm_input_events WHERE ingress_owner_key=? AND state IN ('pending','ambiguous') ORDER BY arrival_seq LIMIT 65",(self._owner(),)).fetchall()
                self._need(len(rows)<=MAX_PENDING,'REQUEST_RECOVERY_INCOMPLETE','More than 64 unresolved notices; recovery must continue explicitly.')
                known={b['immutable']['event_id'] for b in items}
                for row in rows:
                    _,body=self._lookup_notice(row['event_id'])
                    self._need(self.v.digest(body)==row['envelope_sha256'],'RECOVERY_REQUIRED','Imported notice envelope mismatch.')
                    if row['event_id'] not in known:items.append(body);known.add(row['event_id'])
            self._need(len(items)<=MAX_PENDING,'REQUEST_RECOVERY_INCOMPLETE','Incomplete bounded notice enumeration.')
        response['status']='capture_pending' if items else 'no_noticed_input'
        response['data'].update(pending_capture_count=len(items),event_ids=[b['immutable']['event_id'] for b in items],
              capture_coverage='portable-explicit-or-unqualified-adapter',raw_prompt_retained=False,
              recovery_complete=False,has_more=False)
        return response
