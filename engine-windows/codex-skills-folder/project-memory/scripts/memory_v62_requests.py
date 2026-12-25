# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Fresh M2 capture/steering slice. No action, completion or recovery permission.

All persistence uses the reviewed Foundation and Core storage paths. This module
has no import-time mutation and no provider/host installation functionality.
"""
from __future__ import annotations
import contextlib
import copy
from datetime import date
import json
import math
import os
from pathlib import Path
import re
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

OPERATIONS = {'request_capture', 'request_select', 'request_status'}
STALE_GENERATION = 'Task context generation changed; call request_status without context_generation to read the current one.'
FIELDS = {
    'request_capture': {'task_run_id', 'context_generation', 'task_fence', 'mode',
        'expected_input_revision', 'expected_binding_revision', 'active_request_ref',
        'pending_event_ids', 'pending_set_sha256', 'capture_provenance', 'classify_subset',
        'structured_request', 'select_new', 'reason', 'budget'},
    'request_select': {'task_run_id', 'context_generation', 'task_fence',
        'active_request_ref', 'expected_input_revision', 'expected_binding_revision',
        'selected', 'budget'},
    # context_generation is optional here (agents carry it from the recovery
    # card); when present it must be the task's current generation.
    'request_status': {'task_run_id', 'active_request_id', 'context_generation', 'budget'},
}
MODES = {'new', 'additional', 'replace', 'revise', 'pause', 'resume', 'cancel', 'no_request_change'}
# 6.7.3 (F68): refusals list the modes in this order, the usual one for a follow-up first.
MODE_ORDER = ('revise', 'new', 'additional', 'replace', 'no_request_change', 'pause', 'resume', 'cancel')
# Error messages are cut at 300 characters, so the full guidance travels in error.details.how.
HOW = {'revise': 'A message that changes the job you are on: its active_request_ref and the full updated '
                 'structured_request (same active_request_id and workflow_id).',
       'additional': 'Other work alongside the open request: a new structured_request and select_new (true makes '
                     'the new request the selected one, false keeps the current one selected).',
       'replace': 'Other work that ends the open request: its active_request_ref, a new structured_request and select_new.',
       'no_request_change': 'A message that changes nothing: a reason, no structured_request.'}
MAX_REQUEST_BYTES = 16384

# 7.7.0: one request revised for every new message grows until a status reply cannot list it. Status and capture
# then suggest a new request (mode additional) for the next separate piece of work: after this many revisions, when
# the request body nears its size limit (three quarters of MAX_REQUEST_BYTES), or when its status entry (body and
# actions) takes half of the largest status reply. Advice only: what a message means is still the chat's call.
NEW_REQUEST_AFTER_REVISIONS = 10
NEW_REQUEST_NEAR_BYTES = 12288
NEW_REQUEST_STATUS_BYTES = 32768
NEW_REQUEST_TEXT = ('This request has grown long (revised many times, or near its size limit). When the next message '
                    'starts a separate piece of work, capture it as a new request: mode additional with select_new true '
                    '(this request stays saved). A follow-up to this same job is still mode revise.')
# 7.7.0: a status whose request list is bigger than one reply lists the waiting input and every request's reference
# first, then full requests in this order (the selected one first).
STATUS_LIFECYCLE_ORDER = {'active': 0, 'paused': 1, 'completion_pending': 2}
STATUS_CUT_TEXT = ('The request list needs about {needed:,} bytes, more than one status reply can hold ({limit:,}), so it '
                   'is cut short (has_more): the waiting input and every request\'s reference come first, then {full} of '
                   '{total} requests in full. Capture with the pending_event_ids above; read one request in full with '
                   'active_request_id. For a separate piece of work, start a new request (mode additional) instead of '
                   'revising a long one.')


def new_request_hint(request, entry_bytes=None):
    """7.7.0: {'suggest_new_request': True, reason, ...} when a request has been revised many times or nears a size
    limit, else None. Numbers and a fixed text only (no request content)."""
    if not isinstance(request, dict):
        return None
    version = request.get('intent_revision')
    revisions = version - 1 if type(version) is int and version >= 1 else None   # the first capture is version 1
    size = len(json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode())
    if revisions is not None and revisions >= NEW_REQUEST_AFTER_REVISIONS:
        reason = 'revised_many_times'
    elif size >= NEW_REQUEST_NEAR_BYTES:
        reason = 'near_size_limit'
    elif type(entry_bytes) is int and entry_bytes >= NEW_REQUEST_STATUS_BYTES:
        reason = 'status_entry_large'
    else:
        return None
    hint = {'suggest_new_request': True, 'reason': reason, 'revisions': revisions, 'request_bytes': size,
            'message': NEW_REQUEST_TEXT}
    if type(entry_bytes) is int:
        hint['status_entry_bytes'] = entry_bytes
    return hint

# 6.7.4: the smart budget. A read's must-haves (the always-applies rules and the current
# request) are never refused for size alone: they come in full past the budget the caller sent, up to
# the operation's ceiling, and data.budget_note says so. Optional extras never use room past the
# budget. Guarded reads inside an open recovery keep the recovery allowance's own limits.
SMART_BUDGET_CEILING = {'prepare_context': 262144, 'resume_task': 262144,
                        'search_memory': 65536, 'request_status': 65536,
                        # 7.7.1: a search's always-applies rules in full (up to 131,072 bytes) plus the room kept for
                        # its results, and the list of them past that (memory_v62_search).
                        'search_rules_full': 139264, 'search_rules_list': 65536}
SMART_BUDGET_STEP = {'prepare_context': 16384, 'resume_task': 16384, 'search_memory': 1024, 'request_status': 16384,
                     'search_rules_full': 1024, 'search_rules_list': 1024}
SMART_BUDGET_TEXT = {
    'prepare_context': ("This project's must-haves (the always-applies rules and the current request) need about "
                        "{granted:,} bytes, more than this reply's budget of {asked:,}. They came in full anyway "
                        "(must-haves can use up to {ceiling:,} bytes); optional search results only use room within "
                        "the budget, so none came. Next time send a budget of {suggest:,}."),
    'resume_task': ("This task's saved requests need about {granted:,} bytes, more than this reply's budget of "
                    "{asked:,}. They came in full anyway (up to {ceiling:,} bytes). Next time send a budget of "
                    "{suggest:,}."),
    'search_memory': ("This project's always-applies rules need about {granted:,} bytes in this search, more than "
                      "its budget of {asked:,}, so the reply is that size instead of a refusal (a search can use up "
                      "to {ceiling:,} bytes). Next time send a budget of {suggest:,}."),
    'search_rules_full': ("Every decision and rule that always applies here came in full, so this reply is about "
                          "{granted:,} bytes, past this search's budget of {asked:,}. They always come in full while "
                          "they fit (a search with them can use up to {ceiling:,} bytes); the budget you send is for "
                          "the search results."),
    'search_rules_list': ("This project's always-applies decisions and rules are more than one search carries in full, "
                          "so each is listed with the start of its summary (the ones matching this search in full) "
                          "and this reply can use up to {granted:,} bytes, past this search's budget of {asked:,}. "
                          "prepare_context gives every one in full."),
    'request_status': ("This task's request status needs about {granted:,} bytes, more than this reply's budget of "
                       "{asked:,}, so it came in full anyway (status can use up to {ceiling:,} bytes). Next time "
                       "send a budget of {suggest:,}, or name one request with active_request_id."),
}


def smart_budget_ceiling(control, operation=None):
    """7.0: this read's ceiling. prepare_context and resume_task follow the catch-up size the person
    set in the control panel (continuity.catch_up_max_bytes, 65,536-262,144); search and status
    keep theirs. A setting that can't be read gives the 6.7.4 ceiling. 7.5.0: with no value of the
    person's, the watcher may have raised it (327,680, then 393,216 at most: memory_v75_watch_limits)."""
    operation = operation or control.f.operation
    ceiling = SMART_BUDGET_CEILING[operation]
    if operation in ('prepare_context', 'resume_task'):
        try:
            raw = control.c.L.read_config_block(str(control.c.directory), 'continuity')
            values, _ = _sibling_config().parse(raw, keys=('catch_up_max_bytes',))
            ceiling = min(ceiling, values['catch_up_max_bytes'])
            ceiling = _sibling_limits().catch_up_ceiling(control.c.directory.parent, raw, ceiling)
        except Exception:
            pass
    return ceiling


_CONFIG_MODULE = []
_LIMITS_MODULE = []


def _sibling_config():
    """This engine copy's own memory_v65_config (never another copy found on sys.path)."""
    if not _CONFIG_MODULE:
        import importlib.util
        from pathlib import Path as _Path
        spec = importlib.util.spec_from_file_location('pm700_requests_config', _Path(__file__).with_name('memory_v65_config.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _CONFIG_MODULE.append(module)
    return _CONFIG_MODULE[0]


def _sibling_limits():
    """7.5.0: this engine copy's own memory_v75_watch_limits."""
    if not _LIMITS_MODULE:
        import importlib.util
        from pathlib import Path as _Path
        spec = importlib.util.spec_from_file_location('pm750_requests_limits', _Path(__file__).with_name('memory_v75_watch_limits.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _LIMITS_MODULE.append(module)
    return _LIMITS_MODULE[0]


def smart_budget_allowed(control):
    """6.7.4: may this read give its must-haves room past its budget? Not inside a guarded recovery read."""
    c = control.c
    return (control.f.operation in SMART_BUDGET_CEILING and getattr(c, 'pm65_recovery_preview', None) is None
            and not getattr(c, 'pm65_recovery_internal', False) and getattr(c, 'pm65_hook_card', None) is None)


def smart_budget_note(operation, asked, granted, requested_tokens=None, ceiling=None):
    """data.budget_note for a reply that went past its budget. Smaller numbers never lengthen the text,
    so a note built with granted at the ceiling bounds the size of the real one."""
    ceiling = SMART_BUDGET_CEILING[operation] if ceiling is None else ceiling
    step = SMART_BUDGET_STEP[operation]
    suggest = min(ceiling, -(-granted // step) * step)
    if operation.startswith('search_'):
        suggest = min(suggest, 65536)       # 7.7.1: a search is sent at most 65,536 bytes of budget
    note = {'past_requested_budget': True, 'requested_max_bytes': asked, 'granted_max_bytes': granted,
            'ceiling_bytes': ceiling, 'suggested_max_bytes': suggest,
            'message': SMART_BUDGET_TEXT[operation].format(asked=asked, granted=granted, ceiling=ceiling,
                                                           suggest=suggest)}
    if requested_tokens is not None:
        note['requested_max_tokens'] = requested_tokens
    return note


def json_equal(left, right):
    """Exact JSON kinds recursively; bool is never a number.

    Preserve object-key-order independence, array order and the existing JSON
    numeric-value comparison (1 and 1.0). Identity/revision fields additionally
    require actual integers at their validation boundary. Never coerce inputs
    or use this comparison as a replacement for immutable byte/digest checks.
    """
    if type(left) in (int, float) and type(right) in (int, float):
        if any(type(x) is float and not math.isfinite(x) for x in (left, right)):
            return False
        return left == right
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    if type(left) is list:
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right))
    return type(left) in (str, bool, type(None)) and left == right


REQUEST_ID_FORMAT = (' must be "REQ-" followed by a lowercase UUID, for example '
    'REQ-6f1c2a9e-4b7d-4c3e-9a1f-0e2d5b8c7a64. Copy the current request ID exactly; make a new one only '
    'for a new request. Nothing was read or saved.')

class RequestControl:
    _json_equal = staticmethod(json_equal)
    def __init__(self, foundation):
        self.f = foundation
        self.c = foundation.c
        self.v = foundation.v
        self.r = foundation.request
        self.receipt = None
        self.tentative_receipt = None
        self.replayed = False
        self.lookup_complete = False
        self.result = None
        self.snapshot = None
        self.limit = 16000
        self.smart_budget = None   # 6.7.4: set (with self.limit raised) when must-haves went past the budget
        self.pending = []

    def need(self, condition, code, message):
        self.f._need(condition, code, message)

    def _dependency(self,conn,name,filename):
        # Pure dependency functions belong to this uninterrupted owning phase.
        # Outside it, and at a later phase, load_module observes source afresh.
        inputs=self.v.phase_inputs(conn)
        prepare=lambda:self.v.load_module(name,filename)
        return inputs._dependency(filename,prepare) if inputs is not None else prepare()

    def _one(self,conn,sql,args):
        # Explicit views share rows and keep execute()'s existing deadline cut.
        # Raw callers keep the exact original SQL path; do not add a preflight.
        inputs=getattr(conn,'read_inputs',None)
        return inputs._one(sql,args) if inputs is not None else conn.execute(sql,args).fetchone()

    def _fixed_rows(self,conn,sql,args):
        inputs=getattr(conn,'read_inputs',None)
        return inputs._fixed_rows(sql,args) if inputs is not None else conn.execute(sql,args).fetchall()

    def _acquired_rows(self,conn,sql,args):
        # Original fetchall cut. The query bank owns only bounded raw prefixes;
        # an unlimited corrupt/multi-owner set is scratch, never installed in
        # complete_sets. Cardinality and ownership checks stay in the caller.
        inputs=getattr(conn,'read_inputs',None)
        if inputs is None:return conn.execute(sql,args).fetchall()
        inputs.check()
        return inputs.queries.all(sql,args)

    def _json_owned(self,conn,raw,*,strict=True):
        decoder=self.v.strict_loads if strict else json.loads
        inputs=getattr(conn,'read_inputs',None)
        return inputs._json_owned(('owned-object',strict),raw,decoder) if inputs is not None else decoder(raw)

    def _int(self, value, field, minimum=0):
        return self.v.integer(value, minimum, 2**53, field)

    def _reqid(self, value, field='active_request_id'):
        # One message for every malformed request ID (6.5.7): callers previously
        # met three different refusals in turn while guessing the format.
        try:
            ok = isinstance(value, str) and value.startswith('REQ-') and value == 'REQ-' + str(uuid.UUID(value[4:]))
        except (TypeError, ValueError, AttributeError):
            ok = False
        self.need(ok, 'VALIDATION_ERROR', field + REQUEST_ID_FORMAT)
        return value

    def _text(self, value, field, maximum=2000, empty=False, *, opaque_digest=False):
        self.need(isinstance(value, str) and (empty or bool(value.strip())) and len(value) <= maximum,
                  'VALIDATION_ERROR', field + ' has invalid length or type.')
        self.need(not any(ord(c) < 32 and c not in '\n\t' for c in value), 'VALIDATION_ERROR', field + ' has control characters.')
        screened = (self.f._metadata_is_screened(value, opaque_digest=True) if opaque_digest
                    else self.f._metadata_is_screened(value))
        self.need(screened, 'UNSAFE_REQUEST_CONTENT',
                  'Request contains a recognized sensitive value; provide safe structured meaning.')
        return value

    def _safe_json(self, value, depth=0):
        self.need(depth <= 12, 'VALIDATION_ERROR', 'Request JSON nesting exceeds limit.')
        if isinstance(value, str): self._text(value, 'request text', 4000, empty=True)
        elif isinstance(value, dict):
            self.need(len(value) <= 64, 'VALIDATION_ERROR', 'Request object exceeds limit.')
            for k, v in value.items():
                self._text(k, 'request field', 128)
                self.need(not self.c.L._SECRET_KEY_RE.search(k), 'UNSAFE_REQUEST_CONTENT',
                          'Sensitive-key request content must not be persisted.')
                self._safe_json(v, depth+1)
        elif isinstance(value, list):
            self.need(len(value) <= 64, 'VALIDATION_ERROR', 'Request list exceeds limit.')
            for item in value: self._safe_json(item, depth+1)
        else:
            self.need(value is None or type(value) in (bool, int, float), 'VALIDATION_ERROR', 'Unsupported request value.')

    def validate(self):
        for name in ('host_session_key','agent_id','project_id','store_epoch','task_run_id'):
            self.f._privacy_identifier(self.r.get(name), name)
        self.f._privacy_path(self.c.db)
        budget = self.r.get('budget', {})
        self.need(isinstance(budget, dict) and not (set(budget)-{'max_bytes'}), 'VALIDATION_ERROR', 'Unsupported budget fields.')
        # Reads default to 16 KB; saves default to the full 64 KB so a complete
        # receipt (e.g. a consolidation promotion) is not refused for size.
        self.limit = budget.get('max_bytes', 16000 if self.f.operation == 'request_status' else 65536)
        self.v.integer(self.limit, 2048, 65536, 'budget.max_bytes')
        self.need(len(self.v.canonical(self.r).encode()) <= 65536, 'VALIDATION_ERROR', 'Capture request envelope too large.')
        if self.f.operation == 'request_status':
            if self.r.get('active_request_id') is not None: self._reqid(self.r['active_request_id'])
            if 'context_generation' in self.r: self._int(self.r['context_generation'], 'context_generation')
            return
        self.v.uuid_field(self.r.get('operation_id'), 'operation_id')
        for k in ('context_generation','expected_input_revision','expected_binding_revision'): self._int(self.r.get(k), k)
        if self.r.get('task_fence') is not None: self._int(self.r['task_fence'], 'task_fence', 1)
        if self.f.operation == 'request_select':
            if type(self.r.get('selected')) is not bool:
                self.f.fail('VALIDATION_ERROR','Explicit selected boolean required: add "selected": true to select this request.',
                            field='selected')
            return
        if self.r.get('mode') not in MODES:
            # 6.7.3 (F68): name the modes (a Codex chat once guessed two).
            self.f.fail('VALIDATION_ERROR', 'Unknown capture mode. Use one of: ' + ', '.join(MODE_ORDER) + '. A follow-up '
                        'to the request you are working on is revise (see details.how).',
                        fields=['mode'], modes=list(MODE_ORDER), how=HOW)
        ids = self.r.get('pending_event_ids')
        self.need(isinstance(ids, list) and 1 <= len(ids) <= 64 and len(set(ids)) == len(ids),
                  'VALIDATION_ERROR', 'Capture requires 1-64 distinct exact event IDs.')
        for event_id in ids: self.f._event_id(event_id)
        self.need(isinstance(self.r.get('pending_set_sha256'), str) and
                  re.fullmatch(r'[0-9a-f]{64}', self.r['pending_set_sha256']), 'VALIDATION_ERROR', 'Expected pending-set digest.')
        p = self.r.get('capture_provenance')
        self.need(isinstance(p, dict) and not (set(p)-{'mode','source_ref','ordered_event_ids','confirmed'}),
                  'VALIDATION_ERROR', 'Explicit capture provenance required.')
        self.need(p.get('mode') in {'agent_interpretation','portable_user_confirmation'},
                  'VALIDATION_ERROR', 'No native attestation is supplied by this capture interface.')
        self.f._privacy_identifier(p.get('source_ref'), 'capture provenance reference')
        if p['mode'] == 'portable_user_confirmation':
            self.need(p.get('confirmed') is True, 'CONFIRMATION_REQUIRED', 'Portable confirmation must be explicit.')
        else:
            # 6.6.8 (F55/F60): an agent never claims a person's confirmation, but it may pass
            # the recorded order back; the capture checks it against the store.
            self.need('confirmed' not in p, 'VALIDATION_ERROR', 'Agent interpretation cannot claim a confirmation.')
        subset=self.r.get('classify_subset',False)
        self.need(type(subset) is bool and (not subset or self.r['mode']=='no_request_change'),
                  'VALIDATION_ERROR','Subset classification is only for explicit no_request_change; semantic changes require the full pending set.')
        order = p.get('ordered_event_ids')
        if len(ids) > 1 and not subset:
            # 6.6.8 (F55/F60): several waiting messages are captured together. Their order
            # is the one the hooks recorded (each message names the one before it); when a
            # link is missing the arrival order is used and the capture is flagged. Saving
            # never stops on order alone. A person's explicit order still decides.
            if p['mode']=='portable_user_confirmation' or order is not None:
                self.need(isinstance(order,list) and len(order)==len(ids) and len(set(order))==len(order) and set(order)==set(ids),
                          'INPUT_ORDER_AMBIGUOUS' if p['mode']=='portable_user_confirmation' else 'VALIDATION_ERROR',
                          'ordered_event_ids must name each waiting message exactly once.' if p['mode']=='portable_user_confirmation'
                          else 'ordered_event_ids must name each waiting message exactly once (or leave it out).')
        elif 'ordered_event_ids' in p:
            self.need(order==ids,'INPUT_ORDER_AMBIGUOUS','Ordering must name the exact captured event.')
        mode = self.r['mode']
        if mode in {'new','additional','replace','revise'}:
            self.snapshot = self._structured(self.r.get('structured_request'))
        else:
            self.need('structured_request' not in self.r, 'VALIDATION_ERROR', 'This steering mode cannot replace content.')
            self._text(self.r.get('reason'), 'steering/classification reason', 500)
        if mode in {'additional','replace'}:
            if type(self.r.get('select_new')) is not bool:
                # 6.7.3 (F68): name the field (a Codex chat once tried foreground and selection).
                self.f.fail('VALIDATION_ERROR', 'Modes additional and replace need select_new (true or false): true makes the '
                            'new request the selected one, false keeps the current one selected. A change to the request '
                            'you are working on is mode revise instead.', fields=['select_new'], how=HOW)
        else:
            self.need('select_new' not in self.r, 'VALIDATION_ERROR', 'select_new is only for additional/replace.')

    def _structured(self, value):
        fields = {'request_format','active_request_id','workflow_id','objective','date_scope',
                  'scope','required_outputs','completion_conditions','progress'}
        self.need(isinstance(value, dict) and not (set(value)-fields) and fields-{'progress'} <= set(value),
                  'VALIDATION_ERROR', 'Incomplete or unknown structured request fields.')
        value = copy.deepcopy(value)
        self._safe_json(value)
        self.need(type(value['request_format']) is int and value['request_format']==1,'UNSUPPORTED_VERSION','Request format 1 required.')
        self._reqid(value['active_request_id'], 'structured_request.active_request_id')
        self.f._privacy_identifier(value['workflow_id'],'workflow_id')
        self._text(value['objective'],'objective',2000)
        ds=value['date_scope']
        if ds is not None:
            self.need(isinstance(ds,dict) and set(ds)=={'start','end','end_inclusive','timezone','source_wording','resolution'},
                      'REQUEST_CLARIFICATION_REQUIRED','Provide explicit date bounds, timezone, wording and resolution, or null for date-free work.')
            try:
                self.need(all(isinstance(ds[k],str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}',ds[k]) for k in ('start','end')),
                          'REQUEST_CLARIFICATION_REQUIRED','Dates require an explicit year.')
                start,end=date.fromisoformat(ds['start']),date.fromisoformat(ds['end'])
                ZoneInfo(ds['timezone'])
            except (ValueError,TypeError,ZoneInfoNotFoundError,KeyError):
                self.f.fail('REQUEST_CLARIFICATION_REQUIRED','Date or timezone is unresolved.')
            self.need(start<=end and type(ds['end_inclusive']) is bool and ds['resolution'] in {'explicit','user_confirmed','explicit_fixture'},
                      'REQUEST_CLARIFICATION_REQUIRED','Date semantics need clarification.')
            self._text(ds['source_wording'],'source date wording',500)
        scope=value['scope']
        self.need(isinstance(scope,dict) and set(scope)=={'task_id','worktree_id','branch_ref'}, 'SCOPE_MISMATCH','Exact task/worktree/branch scope required.')
        for key,v in scope.items():
            if v is not None: self.f._privacy_identifier(v,'scope.'+key)
            else:self.need(key=='branch_ref','SCOPE_MISMATCH','Task and worktree must be explicit.')
        outputs=value['required_outputs']
        self.need(isinstance(outputs,list) and len(outputs)<=32 and all(isinstance(x,str) for x in outputs)
                  and len(set(outputs))==len(outputs),'VALIDATION_ERROR','At most 32 unique required output IDs.')
        for x in outputs:self.f._privacy_identifier(x,'output_id')
        conditions=value['completion_conditions']
        self.need(isinstance(conditions,list) and 1<=len(conditions)<=32,'VALIDATION_ERROR','At least one explicit completion condition is required.')
        ids=set()
        for condition in conditions:
            self.need(isinstance(condition,dict) and not (set(condition)-{'condition_id','validator','output_id','expected'}),
                      'VALIDATION_ERROR','Unknown completion-condition field.')
            cid=self.f._privacy_identifier(condition.get('condition_id'),'condition_id')
            self.need(cid not in ids,'VALIDATION_ERROR','Duplicate completion condition.');ids.add(cid)
            validator=condition.get('validator')
            self.need(validator in {'manifest_fields_equal','artifact_verified','record_version','receipt_complete','action_reconciled','user_acceptance'},
                      'VALIDATION_ERROR','Unregistered completion validator; no executable expressions allowed.')
            if validator in {'manifest_fields_equal','artifact_verified'}:
                self.need(condition.get('output_id') in outputs,'VALIDATION_ERROR','Condition references an undeclared output.')
            elif condition.get('output_id') is not None:
                self.need(condition['output_id'] in outputs,'VALIDATION_ERROR','Unknown output ID.')
            if validator=='manifest_fields_equal':
                self.need(isinstance(condition.get('expected'),dict) and bool(condition['expected']), 'VALIDATION_ERROR','Manifest condition requires explicit expected fields.')
        progress=value.get('progress',{'completed_stages':[],'remaining_stages':outputs,
            'next_action':'Prepare the declared outputs after request recovery and context validation.','evidence_refs':[],'action_ids':[]})
        self.need(isinstance(progress,dict) and set(progress)=={'completed_stages','remaining_stages','next_action','evidence_refs','action_ids'},
                  'VALIDATION_ERROR','Unknown progress fields.')
        self.need(progress['completed_stages']==[] and progress['evidence_refs']==[] and progress['action_ids']==[],
                  'MILESTONE_UNAVAILABLE','Capture cannot adopt progress or effects; use exact request_plan_action/request_progress evidence.')
        self.need(isinstance(progress['remaining_stages'],list) and len(progress['remaining_stages'])<=32 and
                  all(isinstance(x,str) for x in progress['remaining_stages']), 'VALIDATION_ERROR','Invalid remaining stages.')
        self._text(progress['next_action'],'next_action',2000)
        value['progress']=copy.deepcopy(progress)
        self.need(len(self.v.canonical(value).encode())<=MAX_REQUEST_BYTES,'CONTEXT_INCOMPLETE','Required intent exceeds 16 KiB; split explicitly rather than truncate.')
        return value

    def _task(self, conn, *, mutable=False, meta=None, task_row=None):
        # Reobserve protected files even when the same SQL inputs are supplied.
        meta=self.f._store_check(conn,meta=meta)
        inputs=self.v.phase_inputs(conn)
        row=task_row if task_row is not None else (inputs._task(self.r['task_run_id']) if inputs is not None else conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(self.r['task_run_id'],)).fetchone())
        return self._task_rows(conn,row,meta,mutable=mutable,inputs=inputs)

    def _fence_optional(self):
        # 8.0.0: filing a waiting message as changing nothing writes no shared task state (the request stays as it
        # is), so it follows the checkpoint's lease rule (Core._lease_check, owner_optional).
        return self.f.operation=='request_capture' and self.r.get('mode')=='no_request_change'

    def _fence_required(self):
        # A chat's own host lifecycle bookkeeping (hook observations and the
        # compaction/restart reset they reserve) only lowers authority: it
        # counts events and forces a fresh context. It writes no shared task
        # state, so it must not need the agent's live task fence. A released or
        # held lease would otherwise refuse every hook and lose compactions.
        # Only the in-process hook child carries this marker; a public
        # context_reset call still honours the fence and a foreign lease.
        if self.f.operation=='hook_event':return False
        return not (self.f.operation=='context_reset' and getattr(self.c,'pm_hook_lifecycle_reset',False) is True)

    def _task_rows(self,conn,row,meta,*,mutable,inputs):
        self.need(row is not None,'REQUEST_BINDING_REQUIRED','This slice requires a pre-existing explicit task run.')
        task=dict(row)
        self.need((task['host_session_key'],task['agent_id'])==(self.r['host_session_key'],self.r['agent_id']),
                  'OWNER_MISMATCH','Task run belongs to another owner.')
        if mutable:
            self.need(task['status'] in {'active','paused'},'OWNER_MISMATCH','Closed task run.')
            self.need(task['context_generation']==self.r['context_generation'],'REBASE_REQUIRED','Task context generation changed.')
            worktree=inputs._worktree(task['worktree_id']) if inputs is not None else conn.execute('SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1',(task['worktree_id'],)).fetchone()
            self.need(worktree is not None,'SCOPE_MISMATCH','Registered worktree unavailable.')
            self.need(str(Path(worktree['canonical_root']).resolve())==worktree['canonical_root'],'SCOPE_MISMATCH','Worktree path changed.')
            self.c._scope_worktree(json.loads(task['scope_json']),worktree)
            self.need(meta.get('pm_run_worktree_'+self.v.digest(task['task_run_id']))==self.c._worktree_fingerprint(worktree),
                      'REBASE_REQUIRED','Worktree observation changed.')
            self.c._clock_validate(conn)
            if self._fence_required():self.c._lease_check(conn,task,owner_optional=self._fence_optional())
            if self.snapshot is not None:
                scope=self.snapshot['scope']
                self.need(scope=={'task_id':task['task_id'],'worktree_id':task['worktree_id'],'branch_ref':worktree['branch_ref']},
                          'SCOPE_MISMATCH','Captured scope must match the validated task/worktree observation.')
        return task

    def _bindings(self,conn):
        inputs=self.v.phase_inputs(conn)
        rows=inputs._binding_rows(self.r['task_run_id']) if inputs is not None else conn.execute('SELECT * FROM pm_request_bindings WHERE task_run_id=? ORDER BY active_request_id LIMIT 65',(self.r['task_run_id'],)).fetchall()
        self.need(len(rows)<=64,'REQUEST_RECOVERY_INCOMPLETE','Request binding list exceeds bounded capture slice.')
        transfer=self._dependency(conn,'pm62_request_transfer','memory_v62_transfer.py')
        for row in rows:self.need(transfer.binding_authorized(self,conn,row),'OWNER_MISMATCH','Request binding owner differs without an authenticated transfer.')
        return [dict(row) for row in rows]

    def _pending_rows(self,conn):
        original=self._dependency(conn,'pm62_pending_transfer','memory_v62_transfer.py').pending_origins(self,conn)
        self.need(not original,'REQUEST_CAPTURE_PENDING','An original transfer owner has newer unresolved input; classify it before dependent work.')
        # 6.6.8: oldest first (arrival order), so status and capture name them in the order sent.
        rows=self._acquired_rows(conn,"SELECT * FROM pm_input_events WHERE ingress_owner_key=? AND state IN ('pending','ambiguous') AND (task_run_id=? OR task_run_id IS NULL) ORDER BY arrival_seq LIMIT 65", (self.f._owner(),self.r['task_run_id']))
        self.pending_more=len(rows)>64
        if self.pending_more and getattr(self,'page_pending',False):
            # 6.6.8: more than 64 waiting messages (a long read-only chat) used to dead-end every
            # capture. Status and capture now see the oldest 64; classifying them as a subset
            # (no_request_change, classify_subset) clears the way, page by page.
            return [dict(row) for row in rows[:64]]
        self.need(len(rows)<=64,'REQUEST_RECOVERY_INCOMPLETE','More than 64 messages are waiting. Read them with request_status and '
                  'classify the oldest 64 with mode no_request_change and classify_subset true, then capture the rest.')
        return [dict(row) for row in rows]

    def _pending_hash(self,rows):
        return self.v.digest([{'event_id':x['event_id'],'envelope_sha256':x['envelope_sha256'],
            'event_sha256':x['event_sha256'],'state':x['state'],'task_run_id':x['task_run_id']} for x in sorted(rows,key=lambda r:r['event_id'])])

    def _inspect_notices(self,conn=None):
        if conn is None:
            with self.c.connection(maintenance=True) as owned:
                with self.v.read_phase(self.c,owned) as view:
                    return self._inspect_notices(view)
        disk=self.f._pending_for_owner()
        self._task(conn)
        rows=self._pending_rows(conn)
        imported={x['event_id']:x for x in rows}
        all_disk={p.stem:self._one(conn,'SELECT * FROM pm_input_events WHERE event_id=?', (p.stem,)) for p in disk}
        for path in disk:
            _,body=self.f._lookup_notice(path.stem)
            hint=body['first_observation']['task_run_id']
            if hint not in {None,self.r['task_run_id']}:continue
            self.need(all_disk[path.stem] is not None,'REQUEST_CAPTURE_PENDING','A noticed input is not imported; reconcile the exact notice first.')
        for row in rows:
            _,body=self.f._lookup_notice(row['event_id'])
            self.need(self.v.digest(body)==row['envelope_sha256'] and body['immutable_sha256']==row['event_sha256'] and row['store_epoch']==self.r['store_epoch'],
                      'RECOVERY_REQUIRED','Imported input does not match its immutable envelope/epoch.')
        self.pending=rows
        return rows

    def _receipt_hash(self):
        return self.v.digest({'operation':self.f.operation,'request':{k:v for k,v in self.r.items() if k not in {'request_id','deadline_ms','budget'}}})

    def _replay(self, conn):
        row=self._one(conn,'SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?', (self.f._owner(),self.r['operation_id']))
        if row is not None:
            self.need(row['operation_type']==self.f.operation and row['request_sha256']==self._receipt_hash(),
                      'IDEMPOTENCY_KEY_REUSE','Operation ID already belongs to different content.')
            self.need(row['task_run_id']==self.r['task_run_id'] and row['store_epoch']==self.r['store_epoch'],
                      'EPOCH_CHANGED','Receipt task or epoch differs.')
            validation=json.loads(row['validation_manifest_json']); result=json.loads(row['result_json'])
            self.need(validation.get('project_id')==self.r['project_id'] and validation.get('owner')==self.f._owner(),
                      'RECOVERY_REQUIRED','Receipt validation binding differs.')
            for ref in result.get('changed_requests',[]):
                head,payload=self.c._head(conn,'task',ref['id'],ref['record_version'])
                self.need(payload is not None and payload.get('content',{}).get('request',{}).get('active_request_id')==ref['id'],
                          'RECOVERY_REQUIRED','Historical receipt source revision is missing.')
            self.receipt=dict(row);self.result=result;self.replayed=True
        if row is None:self.f._assert_operation_unreserved(conn)
        self.lookup_complete=True
        return self.receipt

    def _binding_revision(self,rows): return max((x['binding_revision'] for x in rows),default=0)

    def _ref(self,binding,payload,input_revision):
        return {'id':binding['active_request_id'],'intent_revision':payload['content']['request']['intent_revision'],
                'record_version':payload['version'],'binding_revision':binding['binding_revision'],'input_revision':input_revision}

    def _target(self,conn,bindings,task):
        ref=self.r.get('active_request_ref')
        self.need(isinstance(ref,dict) and set(ref)=={'id','intent_revision','record_version','binding_revision','input_revision'},
                  'REQUEST_BINDING_REQUIRED','Exact active_request_ref required.')
        self._reqid(ref['id'], 'active_request_ref.id')
        for k in ('intent_revision','record_version','binding_revision'):self._int(ref[k],k,1)
        self._int(ref['input_revision'],'input_revision')
        target=next((b for b in bindings if b['active_request_id']==ref['id']),None)
        self.need(target is not None,'REQUEST_BINDING_REQUIRED','Request is not bound to this task run.')
        _,payload=self.c._head(conn,'task',ref['id'])
        self.need(payload is not None and isinstance(payload.get('content',{}).get('request'),dict),'RECOVERY_REQUIRED','Request head missing.')
        self.need(payload['provenance'].get('current_run')==task['task_run_id'],'OWNER_MISMATCH','This request was explicitly transferred; historical ownership cannot mutate current intent.')
        self.need(ref==self._ref(target,payload,task['input_revision']),'STALE_REQUEST','Request, input or binding revision changed.')
        return target,payload

    def _origin(self):
        origin={'capture_event_ids':list(self.r['pending_event_ids']), 'mode':self.r['capture_provenance']['mode'],
            'capture_actor':{'host_session_key':self.r['host_session_key'],'agent_id':self.r['agent_id']},
            'source_ref':self.r['capture_provenance']['source_ref'], 'trust':'caller_recorded_not_host_attested',
            'confirmed_order':self.r['capture_provenance'].get('ordered_event_ids')
                if self.r['capture_provenance']['mode']=='portable_user_confirmation' else None}
        basis=getattr(self,'order_basis',None)
        if basis and basis['basis'] not in ('single','classified_subset'):
            # 6.6.8 (F55/F60): how the order of several messages was known.
            origin.update(order_basis=basis['basis'],message_order=list(basis['order']),order_flagged=basis['flagged'])
        return origin

    def _capture_order(self,conn,rows,subset):
        """6.6.8 (F55/F60): the order of the waiting messages this capture records.

        Every message a hook records names the chat's previous message (its predecessor).
        When those links form one unbroken chain the capture uses it ('recorded_chain'),
        even if a message was imported late (written while storage was busy). A link to a
        message of this chat that was already captured or classified in between is not a
        gap. Older messages from 6.6.7 or earlier, a message recorded while the store could
        not be read, or a predecessor this store never saw leave a gap: the capture then
        uses arrival order and is flagged ('arrival_inferred'), so a gap never stops saving.
        A person's explicit order decides ('person_confirmed'),
        flagged when it contradicts a recorded link. Never content, never a refusal."""
        p=self.r['capture_provenance']
        arrival=sorted(rows,key=lambda x:x['arrival_seq'])
        ids=[x['event_id'] for x in arrival]
        if subset:
            return {'basis':'classified_subset','order':ids,'flagged':False,'links_missing':0}
        if not arrival:
            return {'basis':'single','order':[],'flagged':False,'links_missing':0}
        owner=arrival[0]['ingress_owner_key']
        def known(event_id):
            row=conn.execute('SELECT ingress_owner_key,state,arrival_seq FROM pm_input_events WHERE event_id=?',(event_id,)).fetchone()
            return dict(row) if row is not None and row['ingress_owner_key']==owner and row['state'] in ('captured','classified') else None
        inside={x['event_id']:x for x in arrival}
        def linked(pred):
            # 6.7.2 (F63 follow-up): a link through this chat's messages classified on their own in
            # between (memory_note_message classifies each no-change message as it comes) still
            # joins the chain: A, then B (no change, classified), then C is A -> C. Only
            # 'classified' messages are passed through; a captured one ends the chain there.
            hops=0
            while pred is not None and pred not in inside and hops<64:
                row=conn.execute('SELECT ingress_owner_key,state,predecessor_event_id FROM pm_input_events WHERE event_id=?',(pred,)).fetchone()
                if row is None or row['ingress_owner_key']!=owner or row['state']!='classified':break
                pred=row['predecessor_event_id'];hops+=1
            return pred
        link={x['event_id']:linked(x['predecessor_event_id']) for x in arrival}
        successors={}
        for x in arrival:
            if link[x['event_id']] in inside:
                successors.setdefault(link[x['event_id']],[]).append(x['event_id'])
        heads=[x for x in arrival if link[x['event_id']] not in inside]
        chain=None
        if len(heads)==1 and all(len(v)==1 for v in successors.values()):
            walk=[heads[0]['event_id']]
            while walk[-1] in successors and len(walk)<=len(arrival):
                walk.append(successors[walk[-1]][0])
            if len(walk)==len(arrival) and set(walk)==set(ids):
                chain=walk
        order=chain or ids
        missing=0
        head=inside[order[0]]
        # A first message with no link (the chat's first, the first of a new task, or recorded
        # while the store could not be read) proves nothing missing; a link to a message this
        # chat has not resolved does: the message just before these was never recorded here
        # (6.6.8 review).
        head_gap=head['predecessor_event_id'] is not None and known(head['predecessor_event_id']) is None
        missing+=int(head_gap)
        if chain is None:
            for i in range(1,len(order)):
                previous,row=inside[order[i-1]],inside[order[i]]
                pred=row['predecessor_event_id']
                if pred==previous['event_id']:continue
                between=known(pred) if pred is not None and pred not in inside else None
                if between is not None and previous['arrival_seq']<between['arrival_seq']<row['arrival_seq']:
                    continue   # the message in between was captured or classified separately
                missing+=1
        if p['mode']=='portable_user_confirmation':
            if len(order)==1:
                return {'basis':'single','order':order,'flagged':False,'links_missing':0}
            confirmed=list(p.get('ordered_event_ids') or order)
            position={event:i for i,event in enumerate(confirmed)}
            contradicted=sum(1 for x in arrival if x['predecessor_event_id'] in position
                             and position[x['predecessor_event_id']]>position[x['event_id']])
            return {'basis':'person_confirmed','order':confirmed,'flagged':contradicted>0,'links_missing':contradicted}
        supplied=p.get('ordered_event_ids')
        if supplied is not None and len(order)>1:
            self.need(list(supplied)==order,'VALIDATION_ERROR','These messages are in this order: '+', '.join(order)+
                      '. Leave ordered_event_ids out, or send it in that order.')
        if len(order)==1:
            # One message has only one order (6.6.8 review: it was flagged as "several").
            return {'basis':'single','order':order,'flagged':False,'links_missing':0}
        if chain is not None:
            # In their recorded order; flagged when the message just before them was never recorded.
            return {'basis':'recorded_chain','order':order,'flagged':head_gap,'links_missing':missing,
                    'gap':'earlier_message_unrecorded' if head_gap else None}
        return {'basis':'arrival_inferred','order':order,'flagged':missing>0,'links_missing':missing,
                'gap':'order_unrecorded' if missing else None}

    def _payload(self,task,content,old=None):
        return {'kind':'task','id':content['active_request_id'],'version':old['version']+1 if old else 1,
            'status':content['lifecycle'],'authority':'user_intent','scope':json.loads(task['scope_json']),
            'content':{'summary':content['objective'],'request':content},
            'provenance':{'origin':'captured_user_intent','capture':self._origin(),
                          'creating_run':old['provenance']['creating_run'] if old else task['task_run_id'],
                          'current_run':task['task_run_id'],'project_id':self.r['project_id'],'store_epoch':self.r['store_epoch'],
                          'external_action_authorized':False},
            'evidence_refs':[],'supersedes':[],'created_at':self.c._timestamp()}

    def _write_payload(self,conn,payload):
        self.c._write_version(conn,payload,self.c._actor(),self.r['operation_id'],importing=True)
        # Only the safe summary is discoverable through generic lexical/projection paths.
        public=copy.deepcopy(payload);public['content']={'summary':payload['content']['summary']}
        self.c._mirror(conn,public);self.c._keyword(conn,public)
        # 6.6.0: only a vector of the current summary survives (requests embed their
        # summary alone, version to version); any other request vector is removed.
        summary=self.v.digest(self.c._embedding_input(payload).encode())
        conn.execute('DELETE FROM pm_vectors WHERE kind=? AND record_id=? AND input_sha256!=?',('task',payload['id'],summary))
        self.c.fault('m2_capture_source_written',record_id=payload['id'],version=payload['version'])

    def _embed_summaries(self,conn,receipt,payloads):
        """6.6.0: queue one summary embedding per changed request (summary only)."""
        self.c.embedding_config=self.c.L.embed_config(str(self.c.directory))
        if self.c.embedding_config['mode']=='off' or (self.c.interface.get('jobs') or {}).get('enabled',True) is False:
            return []      # no parked work when embeddings are off; keyword search still finds the summary
        provider=copy.deepcopy(self.c._provider_identity());jobs=[]
        for payload in payloads:
            if payload['status'] in {'deleted','superseded'}:continue
            text=self.c._embedding_input(payload)
            target={'kind':'task','id':payload['id'],'version':payload['version'],
                    'input_sha256':self.v.digest(text.encode()),'provider':provider}
            jobs.append(self.c._enqueue(conn,receipt,'embedding',target,{'text':text}))
        return jobs

    def _store_receipt(self,conn,result,validation):
        receipt_id='RCPT-'+str(uuid.uuid4())
        self.c._insert(conn,'pm_commits',{'receipt_id':receipt_id,'owner_key':self.f._owner(),
            'operation_id':self.r['operation_id'],'operation_type':self.f.operation,'task_run_id':self.r['task_run_id'],
            'store_epoch':self.r['store_epoch'],'request_sha256':self._receipt_hash(),'context_id':None,
            'validation_manifest_json':self.v.canonical(validation),'result_json':self.v.canonical(result),'committed_at_ms':self.c.now()})
        return receipt_id

    def _capture_transaction(self,conn,task,bindings):
        if task['request_mode']=='restored_unbound':
            self.need(self.r.get('mode') in {'new','additional','revise','replace'} and isinstance(self.r.get('structured_request'),dict),
                      'REQUEST_CAPTURE_PENDING','Restored intent requires explicit new semantic capture in this epoch.')
        mode=self.r['mode'];rows=self._pending_rows(conn)
        self.need(rows==self.pending,'REQUEST_CAPTURE_PENDING','Input state changed before capture acceptance.')
        selected=set(self.r['pending_event_ids']);all_ids={x['event_id'] for x in rows}
        subset=self.r.get('classify_subset',False)
        self.need(subset or not getattr(self,'pending_more',False),'REQUEST_CAPTURE_PENDING',
                  'More than 64 messages are waiting: classify the oldest 64 first (mode no_request_change, '
                  'classify_subset true), then capture the rest.')
        self.need((selected <= all_ids if subset else selected == all_ids) and
                  self.r['pending_set_sha256']==self._pending_hash(rows), 'REQUEST_CAPTURE_PENDING','Capture requires an exact unchanged pending set; only no-change classification can select a subset.')
        if subset: rows=[x for x in rows if x['event_id'] in selected]
        unbound=[x for x in rows if x['task_run_id'] is None]
        if unbound:
            # 6.6.8: still fail closed (a message is never assigned to a task by guessing), but
            # name the exact next step so the agent can bind it and carry on.
            first=unbound[0]
            self.f.fail('REQUEST_BINDING_REQUIRED','Message '+first['event_id']+' was recorded without a task (its folder or '
                'chat could not be matched). Bind it to this task with memory_call notice_bind {"event_id", '
                '"expected_envelope_sha256", "task_run_id", "operation_id", "confirmed": true} (an explicit link, not a human '
                'confirmation), then read request_status and capture again.',
                unbound_event_ids=[x['event_id'] for x in unbound][:8],
                expected_envelope_sha256={x['event_id']:x['envelope_sha256'] for x in unbound[:8]},
                task_run_id=task['task_run_id'])
        self.need(all(x['task_run_id']==task['task_run_id'] for x in rows),'REQUEST_BINDING_REQUIRED','Bind unassigned notices explicitly before capture.')
        self.need(all(x['state']=='pending' for x in rows),'INPUT_ORDER_AMBIGUOUS','Ambiguous notices require explicit reconciliation.')
        self.order_basis=self._capture_order(conn,rows,subset)
        revision=self._binding_revision(bindings)
        self.need(task['input_revision']==self.r['expected_input_revision'] and revision==self.r['expected_binding_revision'],
                  'STALE_REQUEST','Input or binding CAS changed.')
        target=old=None
        if mode in {'replace','revise','pause','resume','cancel'}:target,old=self._target(conn,bindings,task)
        elif self.r.get('active_request_ref') is not None:
            # 7.6.0: say which field to drop (a Claude Code chat once sent it with no_request_change).
            self.f.fail('VALIDATION_ERROR',f'Mode {mode} takes no active_request_ref: send the same call without it '
                        '(only replace, revise, pause, resume and cancel name an existing request).',
                        field='active_request_ref',mode=mode)
        changed=[];new_payload=None;nextrev=revision+1
        if old is not None:
            previous=old['content']['request']
            self.need(previous['lifecycle'] not in {'cancelled','superseded','completed'},
                      'REQUEST_'+previous['lifecycle'].upper(),'Terminal intent cannot be revived by steering.')
        if mode in {'new','additional','replace'}:
            unfinished=[b for b in bindings if b['binding_state'] in {'active','paused'}]
            if mode=='new' and unfinished:
                # 6.7.3 (F68): a follow-up while a request is open is usually revise; this refusal only
                # named additional/replace, and a Codex chat once gave up saving. Name every
                # option and the open requests' references (the selected one first).
                shown=[]
                for b in sorted(unfinished,key=lambda b:(-int(b['selected']),b['active_request_id']))[:8]:
                    _,payload=self.c._head(conn,'task',b['active_request_id'])
                    request=payload['content']['request'] if payload is not None else {}
                    shown.append({'active_request_ref':self._ref(b,payload,task['input_revision']) if payload is not None else None,
                                  'workflow_id':request.get('workflow_id'),'lifecycle':request.get('lifecycle'),
                                  'selected':bool(b['selected'])})
                self.f.fail('REQUEST_CLARIFICATION_REQUIRED','A request is already open (open_requests). A follow-up to '
                            'that job: mode revise with its active_request_ref. Other work: additional or replace, with '
                            'select_new. A message that changes nothing: no_request_change. See details.how.',
                            open_requests=shown,modes=list(MODE_ORDER),how=HOW)
            new=copy.deepcopy(self.snapshot);rid=new['active_request_id']
            self.need(conn.execute("SELECT 1 FROM pm_records WHERE kind='task' AND record_id=?",(rid,)).fetchone() is None,
                      'STALE_REQUEST','New request ID already exists; replay the original operation or choose an explicit new objective.')
            self.need(len(bindings)<64,'CONTEXT_INCOMPLETE','Too many request bindings for this bounded slice.')
            selected=(mode=='new' or self.r.get('select_new') is True)
            if selected:
                conn.execute('UPDATE pm_request_bindings SET selected=0,binding_revision=? WHERE task_run_id=? AND selected=1',(nextrev,task['task_run_id']))
            new.update(intent_revision=1,origin=self._origin(),lifecycle='active',supersedes_request_id=old['id'] if old else None)
            new_payload=self._payload(task,new);changed.append(new_payload)
            self.c._insert(conn,'pm_request_bindings',{'task_run_id':task['task_run_id'],'active_request_id':rid,'request_record_id':rid,
                'ingress_owner_key':self.f._owner(),'task_id':task['task_id'],'worktree_id':task['worktree_id'],
                'binding_state':'active','selected':int(selected),'binding_revision':nextrev,
                'capture_input_revision':task['input_revision'],'originating_run':task['task_run_id']})
            if old:
                retired=copy.deepcopy(old['content']['request']);retired.update(intent_revision=retired['intent_revision']+1,lifecycle='superseded',origin=self._origin())
                changed.append(self._payload(task,retired,old))
                conn.execute("UPDATE pm_request_bindings SET selected=0,binding_state='history',binding_revision=? WHERE task_run_id=? AND active_request_id=?",(nextrev,task['task_run_id'],old['id']))
        elif mode in {'revise','pause','resume','cancel'}:
            previous=old['content']['request']
            if mode=='revise':
                updated=copy.deepcopy(self.snapshot)
                if not (updated['active_request_id']==old['id'] and updated['workflow_id']==previous['workflow_id']):
                    # 7.6.0: the values to keep, and the modes for other work.
                    self.f.fail('REQUEST_CLARIFICATION_REQUIRED','A revise keeps the request\'s active_request_id and '
                                'workflow_id (details.keep). Other work: mode additional (with select_new) or replace.',
                                keep={'active_request_id':old['id'],'workflow_id':previous['workflow_id']},
                                modes=['additional','replace'])
                updated.update(lifecycle='active' if previous['lifecycle']=='completion_pending' else previous['lifecycle'],supersedes_request_id=previous.get('supersedes_request_id'))
            else:
                self.need(mode!='pause' or previous['lifecycle']=='active','REQUEST_PAUSED','Only active requests may pause.')
                if mode=='resume' and previous['lifecycle']!='paused':
                    self.f.fail('REQUEST_CLARIFICATION_REQUIRED','Only paused requests may resume; this one is '
                                f"{previous['lifecycle']} (details.lifecycle). An active one needs no resume.",
                                lifecycle=previous['lifecycle'])
                updated=copy.deepcopy(previous);updated['lifecycle']={'pause':'paused','resume':'active','cancel':'cancelled'}[mode]
            updated.update(intent_revision=previous['intent_revision']+1,origin=self._origin())
            new_payload=self._payload(task,updated,old);changed.append(new_payload)
            state={'active':'active','paused':'paused','cancelled':'terminal'}[updated['lifecycle']]
            conn.execute('UPDATE pm_request_bindings SET binding_revision=?,binding_state=?,selected=? WHERE task_run_id=? AND active_request_id=?',
                         (nextrev,state,0 if mode=='cancel' else target['selected'],task['task_run_id'],old['id']))
            conn.execute('UPDATE pm_request_bindings SET completion_receipt_id=NULL,completion_record_version=NULL WHERE task_run_id=? AND active_request_id=?',(task['task_run_id'],old['id']))
        # Classifying a message changes input knowledge, not completion of any task.
        # 6.6.7 (F16): so a finished request stays finished. Before 6.6.7 every
        # no-change message reopened it (live tests 12b and 13: finished work listed as
        # active). Completion checks accept the later input/binding revisions of an
        # unchanged request (memory_v62_completion.completion_ref_holds); an explicit
        # request_select or a revise/replace capture still reopens or supersedes it.
        if mode=='no_request_change':
            conn.execute('UPDATE pm_request_bindings SET binding_revision=?,capture_input_revision=? WHERE task_run_id=?',
                         (nextrev,task['input_revision'],task['task_run_id']))
        for payload in changed:
            self.need(len(self.v.canonical(payload['content']['request']).encode())<=MAX_REQUEST_BYTES,'CONTEXT_INCOMPLETE','Captured intent exceeds its complete size limit.')
            self._write_payload(conn,payload)
        conn.execute("UPDATE pm_task_runs SET request_mode='enforced',request_recovered_generation=NULL,request_recovery_hash=NULL WHERE task_run_id=?",(task['task_run_id'],))
        conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE task_run_id=? AND revoked_at_ms IS NULL',(self.c.now(),task['task_run_id']))
        conn.execute('UPDATE pm_request_bindings SET capture_input_revision=? WHERE task_run_id=?',(task['input_revision'],task['task_run_id']))
        now_bindings=self._bindings(conn)
        changed_refs=[]
        for payload in changed:
            binding=next(b for b in now_bindings if b['active_request_id']==payload['id'])
            changed_refs.append(self._ref(binding,payload,task['input_revision']))
        selected=next((b for b in now_bindings if b['selected']),None)
        basis=getattr(self,'order_basis',None) or {'basis':'single','flagged':False}
        result={'capture_state':'classified' if mode=='no_request_change' else 'captured','mode':mode,
            'task_run_id':task['task_run_id'],'event_ids':list(self.r['pending_event_ids']),
            'order_basis':basis['basis'],'order_flagged':bool(basis['flagged']),
            'changed_requests':changed_refs,'input_revision':task['input_revision'],
            'binding_revision':self._binding_revision(now_bindings),
            'selected_request_id':selected['active_request_id'] if selected else None,
            'projection_job_ids':[],'mutation_ready':False,'request_recovery_available':False,
            'completion_state':'unverified','external_action_authorized':False}
        if mode=='revise' and new_payload is not None:
            hint=new_request_hint(new_payload['content']['request'])
            if hint is not None:
                # 7.7.0: this request has grown long; the next separate piece of work is better a new request.
                result['new_request_hint']=hint
        validation={'project_id':self.r['project_id'],'owner':self.f._owner(),'pending_set_sha256':self.r['pending_set_sha256'],
            'input_revision':task['input_revision'],'prior_binding_revision':revision,'capture_provenance':self.r['capture_provenance'],
            'order_basis':basis['basis'],'message_order':list(basis.get('order') or [])}
        if basis['flagged']:
            result['order_note']={
                'earlier_message_unrecorded':'These messages were saved in the order the hooks recorded, but the message '
                    'just before them was never recorded here (its hook may have been stopped). This capture is flagged '
                    '(order_flagged).',
                'order_unrecorded':'Several messages were waiting and the hooks did not record their full order, so they '
                    'were saved in the order they arrived. This capture is flagged (order_flagged).',
            }.get(basis.get('gap'),'The person\'s order was used; it differs from the order the hooks recorded. This '
                'capture is flagged (order_flagged).')
        native = getattr(self.c, 'native_request_identity', None)
        if native is not None:
            self.need(type(native) is dict and set(native) == {'thread_id','turn_id'}
                      and self.r['host_session_key'] == 'codex:' + native['thread_id'],
                      'REQUEST_BINDING_REQUIRED','Native capture belongs to another chat.')
            validation['native_capture_identity'] = copy.deepcopy(native)
        receipt=self._store_receipt(conn,result,validation)
        for ordinal,payload in enumerate(changed):
            self.c._event(conn,receipt,ordinal,'request_'+mode,'task',payload['id'],payload['version'],after=payload['scope'])
        if changed:
            self.c._enqueue(conn,receipt,'projection_refresh',{'target':'INDEX.md'},
                {'revision':self.c.L._index_projection_state(conn)['source_revision']})
            result['projection_job_ids']=[x[0] for x in conn.execute('SELECT job_id FROM pm_jobs WHERE receipt_id=?',(receipt,))]
            # 6.6.0: a new or changed request summary is queued for semantic search
            # (summary only), unless that exact summary is already embedded or queued.
            fresh=[]
            for payload in changed:
                summary=self.v.digest(self.c._embedding_input(payload).encode())
                if (conn.execute("SELECT 1 FROM pm_vectors WHERE kind='task' AND record_id=? AND input_sha256=? LIMIT 1",
                                 (payload['id'],summary)).fetchone() is None and
                        conn.execute("SELECT 1 FROM pm_jobs WHERE kind='embedding' AND state IN ('queued','retry_wait','running','blocked') "
                                     "AND target_json LIKE ? LIMIT 1",('%"input_sha256":"'+summary+'"%',)).fetchone() is None):
                    fresh.append(payload)
            if fresh:self._embed_summaries(conn,receipt,fresh)
        for row in rows:
            conn.execute('UPDATE pm_input_events SET state=?,resolution_operation=?,resolution_receipt=?,resolved_request_refs_json=? WHERE event_id=?',
                ('classified' if mode=='no_request_change' else 'captured',self.r['operation_id'],receipt,self.v.canonical(changed_refs),row['event_id']))
        self.c.fault('m2_capture_events_classified',receipt_id=receipt)
        conn.execute('UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(self.v.canonical(result),receipt))
        self.result=result;self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt,)).fetchone())
        self._check_response_budget(self.tentative_receipt,new_payload['content']['request'] if new_payload else None)
        self.snapshot=new_payload['content']['request'] if new_payload else None
        self.c.fault('m2_capture_before_commit',receipt_id=receipt)

    def _reopen_completion(self,conn,task,binding,payload,reason):
        """Explicit binding control reopens a candidate without erasing history."""
        if payload['content']['request']['lifecycle']!='completion_pending':return None
        receipt=conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(binding['completion_receipt_id'],)).fetchone()
        self.need(receipt is not None and receipt['operation_type']=='request_complete' and receipt['task_run_id']==task['task_run_id']
            and receipt['owner_key']==self.f._owner() and receipt['store_epoch']==self.r['store_epoch'],
            'REQUEST_RECOVERY_INCOMPLETE','Completion candidate has no authenticated original receipt.')
        vm=self.v.strict_loads(receipt['validation_manifest_json']);old=self.v.strict_loads(receipt['result_json']);ref=old.get('active_request_ref',{})
        self.need(vm.get('project_id')==self.r['project_id'] and vm.get('owner')==receipt['owner_key']
            and ref.get('id')==payload['id'] and ref.get('record_version')==payload['version']==binding['completion_record_version']
            and ref.get('intent_revision')==payload['content']['request']['intent_revision']
            and self._json_equal(payload['provenance'].get('completion_observation'),vm.get('completion_observation')),
            'REQUEST_RECOVERY_INCOMPLETE','Completion candidate differs from immutable historical evidence.')
        new=copy.deepcopy(payload);new['version']+=1;new['created_at']=self.c._timestamp();new['status']='active'
        new['content']['request']['lifecycle']='active'
        new['provenance']['completion_reopen_observation']={'operation_id':self.r['operation_id'],'reason':reason,
            'previous_completion_receipt_id':receipt['receipt_id'],'previous_record_version':payload['version']}
        conn.execute('UPDATE pm_request_bindings SET completion_receipt_id=NULL,completion_record_version=NULL WHERE task_run_id=? AND active_request_id=?',
            (task['task_run_id'],payload['id']))
        try:  # 7.5.0 (W6): the watcher hears that a finished request reopened, and how
            self.v.load_module('pm750_watch_facts','memory_v75_watch_facts.py').note_lifecycle(self.c,self.r,'request_reopened',reason)
        except Exception:
            pass
        return new

    def _select_transaction(self,conn,task,bindings):
        self.need(task['request_mode']!='restored_unbound','REQUEST_CAPTURE_PENDING','Capture current meaning after restore before selecting a request.')
        self.need(not self._pending_rows(conn) and not self.pending,'REQUEST_CAPTURE_PENDING','Classify newer input before foreground selection.')
        self.need(task['input_revision']==self.r['expected_input_revision'] and self._binding_revision(bindings)==self.r['expected_binding_revision'],
                  'STALE_REQUEST','Input or selection changed.')
        target,payload=self._target(conn,bindings,task)
        reopened=self._reopen_completion(conn,task,target,payload,'request_select')
        if reopened is not None:payload=reopened;self._write_payload(conn,payload)
        self.need(payload['content']['request']['lifecycle'] in {'active','paused'},'STALE_REQUEST','Terminal requests cannot be selected as active work.')
        revision=self._binding_revision(bindings)+1
        if self.r['selected']:
            conn.execute('UPDATE pm_request_bindings SET selected=0,binding_revision=? WHERE task_run_id=? AND selected=1',(revision,task['task_run_id']))
        conn.execute('UPDATE pm_request_bindings SET selected=?,binding_revision=? WHERE task_run_id=? AND active_request_id=?',
            (int(self.r['selected']),revision,task['task_run_id'],target['active_request_id']))
        conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE task_run_id=? AND revoked_at_ms IS NULL',(self.c.now(),task['task_run_id']))
        conn.execute('UPDATE pm_task_runs SET request_recovered_generation=NULL,request_recovery_hash=NULL WHERE task_run_id=?',(task['task_run_id'],))
        changed_refs=[self._ref(dict(target,binding_revision=revision),payload,task['input_revision'])] if reopened is not None else []
        result={'capture_state':'unchanged','task_run_id':task['task_run_id'],'changed_requests':changed_refs,
            'input_revision':task['input_revision'],'binding_revision':revision,'selected':self.r['selected'],
            'active_request_id':target['active_request_id'],'mutation_ready':False,'request_recovery_available':False,
            'completion_state':'unverified','external_action_authorized':False}
        receipt=self._store_receipt(conn,result,{'project_id':self.r['project_id'],'owner':self.f._owner(),'selected_ref':self.r['active_request_ref']})
        self.c._event(conn,receipt,0,'request_select',extra={'active_request_id':target['active_request_id'],'selected':self.r['selected']})
        if reopened is not None:
            self.c._event(conn,receipt,1,'request_completion_reopened','task',payload['id'],payload['version'],after=payload['scope'])
            self.c._enqueue(conn,receipt,'projection_refresh',{'target':'INDEX.md'},{'revision':self.c.L._index_projection_state(conn)['source_revision']})
            result['projection_job_ids']=[j[0] for j in conn.execute('SELECT job_id FROM pm_jobs WHERE receipt_id=?',(receipt,))]
            conn.execute('UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(self.v.canonical(result),receipt))
        self.result=result;self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt,)).fetchone())
        self._check_response_budget(self.tentative_receipt,None)

    def _check_response_budget(self,receipt,snapshot):
        # Conservative whole-response bound, leaving room for bounded failure flags.
        size=len(self.v.canonical({'data':{'persisted_receipt':receipt,'persisted_operation_result':json.loads(receipt['result_json']),
                 'captured_request_snapshot':snapshot}}).encode())+1800
        self.need(size<=self.limit,'CONTEXT_INCOMPLETE','Complete result does not fit budget; nothing was saved. Retry the identical '
                  'operation (same operation_id) with a larger budget.max_bytes, up to 65536; the budget is not part of its identity.')

    def invoke(self,response):
        self.validate()
        self.page_pending=True   # 6.6.8: status and capture page past 64 waiting messages
        if self.f.operation=='request_status':
            with self.f._owner_guard():
                self.f._import_orphan_notices()   # 6.6.8: never leave an unimported notice blocking
                response=self._status(response)
            return self._completion_status(response)
        with self.f._owner_guard():
            if self.f.operation=='request_capture':
                self.f._import_orphan_notices()
            # Exact replay is read-only and precedes mutable generation/pending checks.
            with self.c.connection(maintenance=True) as conn:
                stable=self._task(conn)
                if self._replay(conn):
                    self.c.fault('m2_historical_receipt_authenticated',receipt_id=self.receipt['receipt_id'])
                    return response
            self._inspect_notices()
            if self.f.operation=='request_capture':
                # 7.3.0 Windows build (W27): more than 64 waiting messages are refused before any notice is
                # archived (archiving 64 first took Windows past the 30 s deadline: STORAGE_BUSY, a dead end).
                self.need(self.r.get('classify_subset',False) or not getattr(self,'pending_more',False),
                          'REQUEST_CAPTURE_PENDING','More than 64 messages are waiting: classify the oldest 64 first '
                          '(mode no_request_change, classify_subset true), then capture the rest.')
                # Archive only already imported metadata, never change identity or capture meaning here.
                # W27: in one flush batch, so a folder flushed once and unchanged since is not flushed per notice.
                fs=self.c.L._windows_fs() if os.name=='nt' else None
                with (fs.flush_batch() if hasattr(fs,'flush_batch') else contextlib.nullcontext()):
                    for row in self.pending:
                        self.f._archive_notice(row['event_id'])
            with self.c._coordinate(task_id=stable['task_id'],worktree_id=stable['worktree_id']):
                try:
                    with self.c.connection(write=True,semantic=True,maintenance=True,publish_unchanged=False) as conn:
                        task=self._task(conn,mutable=True);conn.pm_authorized=True
                        if self._replay(conn): return response
                        bindings=self._bindings(conn)
                        if self.f.operation=='request_capture': self._capture_transaction(conn,task,bindings)
                        else:self._select_transaction(conn,task,bindings)
                        self.c._clock_check(conn)
                except Exception as error:
                    if getattr(error,'commit_state',None)=='committed' and self.tentative_receipt:
                        self.receipt=self.tentative_receipt
                    raise
                else:self.receipt=self.tentative_receipt
            self.c.fault('m2_capture_after_commit',receipt_id=self.receipt['receipt_id'])
        return response

    def _status(self,response):
        with self.c.connection(maintenance=True) as owned:
            with self.v.read_phase(self.c,owned) as conn:
                self._inspect_notices(conn)
                return self._status_inputs(response,conn)

    def _status_inputs(self,response,conn):
        task=self._task(conn);bindings=self._bindings(conn);pending=self._pending_rows(conn)
        if 'context_generation' in self.r:
            self.need(self.r['context_generation']==task['context_generation'],'REBASE_REQUIRED',STALE_GENERATION)
        records=[]
        for b in bindings:
            if self.r.get('active_request_id') is not None and b['active_request_id']!=self.r['active_request_id']:continue
            _,payload=self.c._head(conn,'task',b['active_request_id'])
            self.need(payload is not None,'RECOVERY_REQUIRED','Request head unavailable.')
            historical=self.v.load_module('pm62_status_transfer','memory_v62_transfer.py').historical_binding(self,conn,b,payload)
            if historical is not None:
                records.append(historical);continue
            records.append({'ref':self._ref(b,payload,task['input_revision']),'selected':bool(b['selected']),
                'lifecycle':payload['content']['request']['lifecycle'],'request':payload['content']['request'],
                'actions':self.v.load_module('pm62_action_status','memory_v62_actions.py').status_actions(self,conn,b['active_request_id'],payload['content']['request']['intent_revision'])})
        self.need(self.r.get('active_request_id') is None or len(records)==1,'REQUEST_BINDING_REQUIRED','Unknown request for this task.')
        response['status']='request_capture_pending' if pending else 'request_captured' if records else 'request_not_captured'
        response['data'].update(task_run_id=task['task_run_id'],context_generation=task['context_generation'],input_revision=task['input_revision'],
            binding_revision=self._binding_revision(bindings),pending_event_ids=[x['event_id'] for x in pending],
            pending_set_sha256=self._pending_hash(pending),requests=records,
            selected_request_id=next((b['active_request_id'] for b in bindings if b['selected']),None),
            selected_request_is_current=not bool(pending) and any(b['selected'] for b in bindings),completion_state='unverified',
            capture_coverage='explicit-portable; real-host capture unqualified',recovery_complete=False,has_more=False,
            more_pending=bool(getattr(self,'pending_more',False)))
        if pending:
            more=bool(getattr(self,'pending_more',False))
            response.update(ok=False,error={'code':'REQUEST_CAPTURE_PENDING','message':'Capture or clarify newer input before dependent work.'
                + (' More than 64 messages are waiting: these are the oldest 64; classify them with mode no_request_change and '
                   'classify_subset true, then read status again.' if more else ''),
                'retry_action':'capture_or_clarify','details':{'more_pending':True} if more else {}})
            if getattr(self.c,'pm65_recovery_project',None) is not None:
                # Capture needs the exact pending set and request references,
                # not another delivery of intent that preparation must include.
                # This is a control view only; it never recovers intent.
                self._control_status(response)
        selected=next((r for r in records if r.get('selected')),None)
        hint=new_request_hint((selected or {}).get('request'),
                              len(self.v.canonical(selected).encode()) if selected is not None else None)
        if hint is not None:
            # 7.7.0: the selected request has grown long: say so where the next capture is decided.
            response['data']['new_request_hint']=hint
        needed=len(self.v.canonical(response).encode())+900
        if needed>self.limit and smart_budget_allowed(self):
            # 6.7.4: the status comes in full past the budget, up to the largest status
            # budget, and says so; measured with the longest note, then the real one (never longer).
            ceiling=SMART_BUDGET_CEILING['request_status']
            response['data']['budget_note']=smart_budget_note('request_status',self.limit,ceiling)
            bound=len(self.v.canonical(response).encode())+900
            if bound<=ceiling:
                response['data']['budget_note']=smart_budget_note('request_status',self.limit,bound)
                self.smart_budget=copy.deepcopy(response['data']['budget_note'])
                self.limit=needed=bound
            else:
                del response['data']['budget_note']
        if needed>self.limit and smart_budget_allowed(self):
            # 7.7.0: a request list bigger than one reply no longer blocks the chat (a long chat whose one
            # request was revised for every message needed 73,312 bytes and could not capture or save again).
            # The waiting input and every request's reference come first; the list is cut short (has_more).
            # A guarded recovery read keeps its control view and its own limits (below).
            target=SMART_BUDGET_CEILING['request_status']
            cut=self._cut_requests(response,target,needed)
            if cut is not None:
                if cut>self.limit:
                    note={'past_requested_budget':True,'requested_max_bytes':self.limit,'granted_max_bytes':cut,
                          'ceiling_bytes':target,'suggested_max_bytes':target,
                          'message':response['data']['request_list']['message']}
                    self.smart_budget=note
                    self.limit=cut
                return response
            needed=self._cut_floor(response)
        if needed>self.limit:
            # 6.7.3 (F68): say which budget fits, never more than status accepts (7.7.0).
            fits=-(-needed//16384)*16384
            if fits<=SMART_BUDGET_CEILING['request_status']:
                self.f.fail('CONTEXT_INCOMPLETE','Required status context exceeds budget. Retry with the budget in retry_with, '
                            'or name one request with active_request_id.',needed_bytes=needed,
                            retry_with={'budget':{'max_bytes':max(fits,min(self.limit,SMART_BUDGET_CEILING['request_status']))}})
            self.f.fail('CONTEXT_INCOMPLETE','Required status context exceeds the largest status budget (65,536 bytes). '
                        'Name one request with active_request_id.',needed_bytes=needed)
        return response

    def _status_entry(self,item,form):
        """One request in a cut status: 'full', 'no_actions' (body without its action list) or 'ref' (reference only)."""
        if form=='full':return item
        out={k:copy.deepcopy(item[k]) for k in ('ref','selected','lifecycle','historical_only','transferred_to_task_run_id',
                                                 'payload_sha256') if k in item}
        actions=item.get('actions') if isinstance(item.get('actions'),list) else []
        if form=='no_actions' and isinstance(item.get('request'),dict):
            out['request']=item['request']
        elif isinstance(item.get('request'),dict):
            out['workflow_id']=item['request'].get('workflow_id')
            out['request_omitted']=True
        out['actions_count']=len(actions)
        out['actions_omitted']=bool(actions)
        return out

    def _cut_requests(self,response,target,needed):
        """7.7.0: fit the status into target bytes by cutting its request list short. Returns the reply bound
        (bytes, with the usual 900 bytes of room) or None when even the waiting input and the selected request's
        reference do not fit. Every request keeps at least its reference while they fit; the rest are counted."""
        data=response['data'];full=data.get('requests') or []
        if not isinstance(full,list) or not full:return None
        order=sorted(range(len(full)),key=lambda i:(not full[i].get('selected'),
                                                    STATUS_LIFECYCLE_ORDER.get(full[i].get('lifecycle'),3),i))
        forms={i:'ref' for i in order};listed=list(order)
        def build():
            entries=[self._status_entry(full[i],forms[i]) for i in listed]
            in_full=sum(1 for i in listed if forms[i]=='full')
            data['requests']=entries
            data.update(has_more=True,requests_complete=False,requests_total=len(full),requests_listed=len(listed),
                        requests_in_full=in_full,
                        request_list={'complete':False,'total':len(full),'listed':len(listed),'in_full':in_full,
                                      'needed_bytes':needed,
                                      'message':STATUS_CUT_TEXT.format(needed=needed,limit=target,full=in_full,total=len(full))})
            return len(self.v.canonical(response).encode())+900
        bound=build()
        while bound>target and len(listed)>1:
            listed.pop();bound=build()        # the least important reference goes first; the selected one stays
        if bound>target:
            data['requests']=full
            for key in ('has_more','requests_complete','requests_total','requests_listed','requests_in_full','request_list'):
                data.pop(key,None)
            data['has_more']=False
            return None
        for i in list(listed):
            for form in ('full','no_actions'):
                previous=forms[i];forms[i]=form
                trial=build()
                if trial<=target:bound=trial;break
                forms[i]=previous
        bound=build()
        return bound

    def _cut_floor(self,response):
        """The smallest status reply: the waiting input and the selected request's reference (7.7.0)."""
        trial=copy.deepcopy(response)
        requests=trial['data'].get('requests') or []
        trial['data']['requests']=[self._status_entry(r,'ref') for r in requests if r.get('selected')][:1]
        return len(self.v.canonical(trial).encode())+900

    def _control_status(self,response):
        data=response['data']
        if not isinstance(data.get('requests'),list):return
        keys=('ref','selected','lifecycle','historical_only','transferred_to_task_run_id','payload_sha256')
        data['requests']=[{k:copy.deepcopy(item[k]) for k in keys if k in item}
                          for item in data['requests']]
        data.update(response_format='request-control-v1',request_bodies_omitted=True,
            action_bodies_omitted=True,required_complete=False,mutation_ready=False,
            recovery_complete=False,request_recovery_available=False)

    def _completion_status(self,response):
        pending=[r for r in response['data']['requests'] if r['selected'] and r['lifecycle']=='completion_pending']
        if not pending or response['data']['pending_event_ids']:return response
        # Heavy artifact/host observations must be outside the ingress guard.
        module=self.v.load_module('pm62_status_recovery','memory_v62_recovery.py')
        request_module=self.v.load_module('pm62_status_requests','memory_v62_requests.py')
        inspector=module.control_class(request_module)(self.f)
        inspector.r={**self.r,'context_generation':response['data']['context_generation']}
        inspected=copy.deepcopy(response)
        try:
            inspected=inspector.invoke(inspected)
            inspected=inspector.decorate(inspected)
            fields=('completion_state','completion_verified','effective_state','completion_receipt_id','final_jobs','final_stored_check','reason','consolidation')
            for key in fields:
                if key in inspected['data']:response['data'][key]=copy.deepcopy(inspected['data'][key])
            selected=inspected['data'].get('selected_request',{})
            for key in fields:
                if key in selected:pending[0][key]=copy.deepcopy(selected[key])
            if not inspected['ok']:
                response.update(ok=False,status=inspected['status'],error=inspected['error'])
        except Exception as error:
            response['data'].update(completion_state='unverified',completion_verified=False,final_stored_check=False)
            if getattr(error,'code',None)=='CONTEXT_INCOMPLETE':
                # 7.7.0: the completion check reads the request's whole inventory, which can outgrow any status
                # reply (it once suggested 81,920 bytes, a budget status refuses). The status still comes, with
                # its waiting input; the check is left unverified and says where it can be made.
                response['data']['completion_check']={'checked':False,'reason':'request_too_large_for_status',
                    'message':'This request is too large for the completion check inside a status reply. '
                              'resume_task checks it (up to 1,048,576 bytes).'}
                return response
            raise
        return response

    def decorate(self,response,error=None):
        response['data'].update(mutation_ready=False,speed_enabled=False,request_recovery_available=False,
            milestone_boundary='capture_and_steering_only')
        if self.f.operation=='request_status':
            if (response.get('error') or {}).get('code')=='CONTEXT_INCOMPLETE':
                # An estimated-size refusal can still fit the actual limit.
                # Do not deliver and bill its refused full request/action body.
                self._control_status(response)
            return self._bound(response)
        unknown=getattr(error,'commit_state',None)=='unknown'
        if self.receipt is not None:
            response['receipt_id']=self.receipt['receipt_id'];response['replayed']=self.replayed
            response['data'].update(persisted_receipt=copy.deepcopy(self.receipt),
                persisted_operation_result=json.loads(self.receipt['result_json']),historical_commit_known=True,
                current_transaction_outcome='unknown' if unknown else 'not_written' if self.replayed else 'known_committed',
                applies_to_current_input='not_revalidated_on_replay' if self.replayed else True)
            if self.snapshot is not None and not self.replayed:
                response['data']['captured_request_snapshot']=self.snapshot
            response['durable_committed']=True;response['commit_state']='committed'
            response['status']='request_control_committed' if error is None else 'request_control_committed_observation_failed'
        else:
            if unknown or (error is not None and not self.lookup_complete and getattr(error,'code','IO_ERROR') in {'IO_ERROR','STORAGE_BUSY','COMMIT_UNKNOWN'}):
                response['durable_committed']=None;response['commit_state']='unknown'
            if error is not None:
                # Tentative in-transaction source/result is not committed evidence.
                response['data'].pop('captured_request_snapshot',None)
                response['status']='request_capture_incomplete'
        response['retry_safe']=False
        response['same_request_retry_safe']=True
        if response.get('error'):response['error']['retry_action']='inspect_or_retry_identical_operation; never repeat a source effect with a new ID'
        return self._bound(response)

    def _bound(self,response):
        size=len(self.v.canonical(response).encode())
        if size <= self.limit: return response
        # No clipped intent is presented as complete. Preserve known receipt identity,
        # not an oversized historical body; identical replay with larger budget is safe.
        # 7.7.0: name a budget that holds it, never more than these operations accept (65,536).
        fits=-(-size//16384)*16384
        details={'retry_with':{'budget':{'max_bytes':max(fits,self.limit)}}} if fits<=SMART_BUDGET_CEILING['request_status'] else {}
        response.update(ok=False,status='context_incomplete',warnings=[],
            error={'code':'CONTEXT_INCOMPLETE','message':'Complete intent/result exceeds response budget.',
                   'retry_action':'repeat_identical_operation_with_larger_budget_or_inspect_exact_request', 'details':details})
        response['data']={'mutation_ready':False,'request_recovery_available':False,'speed_enabled':False,
            'required_complete':False,'minimum_required_bytes':size,
            'persisted_operation_result_omitted':self.receipt is not None,
            'receipt_id':self.receipt['receipt_id'] if self.receipt is not None else None,
            'historical_commit_known':self.receipt is not None}
        return response
