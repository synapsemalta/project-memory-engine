# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Final API-2 read boundary, including metadata and early refusals.

Known-task memory content stays inside the shared allowance. A protocol error
cannot fit zero bytes: its small, content-free diagnostic is explicitly recorded
outside that allowance when necessary. Missing identity never bills another task.
No response or bookkeeping field grants source authority or proves host receipt.
"""

from memory_v65_features import feature_enabled
import copy
import re
import uuid
from memory_v65_recovery_budget import (DIAGNOSTIC_MESSAGE,DIAGNOSTIC_RETRY,PENDING_CONTROL_MESSAGE,PENDING_CONTROL_RETRY,
                                        WAY_OUT_MESSAGE,WAY_OUT_RETRY,CAPTURE_PENDING_MESSAGE,CAPTURE_PENDING_RETRY,
                                        DELIVERY_REASONS,DELIVERY_RETRY)

READS={'discover','status','recovery_package','prepare_context','resume_task','search_memory',
       'expand_records','memory_changes','request_status','notice_status','task_binding_status',
       'operation_status','jobs_status','watch_status','health_status','consolidation_queue','consolidation_status','task_lease_status'}
DIAGNOSTIC_LIMIT=2048
METADATA_DEFAULT=16000
# 6.6.0: pure status reads during an open recovery are capped (configurable) so
# they cannot spend the allowance meant for recovered memory. In one QA recovery a
# 13.9 KB health read used half the allowance and the baseline no longer fitted.
STATUS_READS={'health_status','watch_status','jobs_status','operation_status','task_binding_status',
              'task_lease_status','consolidation_status'}
STATUS_CAP_MESSAGE=('Status reads are limited to {} bytes while a recovery is open, so they cannot use the '
                    'recovery allowance; no status content returned. Finish recovery first (prepare_context), '
                    'then read status normally.')
# 6.5.7: fixed guidance that names only engine fields or operations. It is kept
# on bounded read refusals (any other text stays omitted) so an agent learns
# what to send instead of a generic "inspect before retrying".
GUIDANCE=(
    (re.compile(r'(?:active_request_id|active_request_ref\.id|structured_request\.active_request_id) must be "REQ-" '
                r'followed by a lowercase UUID, for example REQ-6f1c2a9e-4b7d-4c3e-9a1f-0e2d5b8c7a64\. Copy the '
                r'current request ID exactly; make a new one only for a new request\. Nothing was read or saved\.'),
     'correct_field_before_retrying'),
    (re.compile(r'[a-z_]{1,64} runs inside a task: add task_run_id and context_generation \(from the capture notice '
                r'or recovery card\) and retry; nothing was run or saved\.'),'add_task_binding_before_retrying'),
    (re.compile(r'[a-z_]{1,64} needs the current active_request_ref \(id, intent_revision, record_version, '
                r'binding_revision, input_revision\) from the latest capture, prepare or plan result\. Add it and '
                r'retry; nothing was run or saved\.'),'add_request_reference_before_retrying'),
    (re.compile(r'[a-z_]{1,64} needs task_run_id and context_generation, or an explicit confirmed: true\. Nothing '
                r'was run or saved\.'),'add_task_binding_before_retrying'),
    (re.compile(r'task_open needs identity_binding \(mode, host, source_ref\) for this chat\. Add it and retry; '
                r'nothing was saved\.'),'correct_field_before_retrying'),
    (re.compile(r'This operation is not available in this interface\. Nothing was run or saved\.'),
     'use_a_supported_operation'),
    (re.compile(r"Scope project mismatch: scope\.project_id must equal this request's project_id\. Send the "
                r"complete scope object \(project_id, level, task_id, worktree_id, branch_ref, observed_commit, "
                r"path_prefixes, topic_keys\); a checkpoint repeats its task's scope exactly\."),
     'correct_scope_before_retrying'),
)
# 6.6.3: fixed fence templates from memory_v61 Core._fence_refusal (numbers and a UTC
# clock time only), so a bound chat learns which part of the task fence failed.
GUIDANCE+=(
    (re.compile(r'This task is under a lease \(fence \d{1,15}, yours until \d{2}:\d{2}:\d{2} UTC\)\. Send it as a new '
                r'call \(new operation_id\) with task_fence \d{1,15}; nothing was saved\.'),'repeat_with_task_fence'),
    (re.compile(r'This call carries task_fence \d{1,15}, but the task lease is at fence \d{1,15}\. Prepare again '
                r'and use the current fence; nothing was saved\.'),'prepare_again_with_current_task_fence'),
    (re.compile(r'(?:This task lease \(fence \d{1,15}\) was released|The task lease \(fence \d{1,15}\) expired at '
                r'\d{2}:\d{2}:\d{2} UTC)\. Claim it again \(task_lease action claim, expected_fence \d{1,15}\), '
                r'prepare again and pass the new task_fence; nothing was saved\.'),'claim_task_lease_then_prepare'),
    (re.compile(r'Another chat holds this task lease \(fence \d{1,15}\) until \d{2}:\d{2}:\d{2} UTC\. Check '
                r'task_lease_status and wait; nothing was saved\.'),'wait_for_task_lease'),
)
FENCE_RETRY={'task_fence_missing':'repeat_with_task_fence','task_fence_stale':'prepare_again_with_current_task_fence',
             'task_lease_released':'claim_task_lease_then_prepare','task_lease_expired':'claim_task_lease_then_prepare',
             'task_lease_other_owner':'wait_for_task_lease'}
# 6.7.5: fixed texts of memory_v67_location (a moved-out memory, or one copied from another
# folder or computer). They name no path or content; a test keeps them equal to that module's texts.
MOVE_TEXTS=(
    ("This project's memory was moved to another computer on {date} (Move out in Project Memory "
     "Setup). This computer can still read it but won't save to it, so nothing was saved. To use it "
     "here again, choose Undo the move on the Move tab of Project Memory Setup on this computer.",
     'undo_the_move_in_setup_or_work_on_the_computer_it_moved_to'),
    ("This project's memory was copied here from another folder or computer without being moved in, so "
     "it can't save here and nothing was saved. Open Project Memory Setup on this computer, go to the "
     "Move tab and use Move in (with the move file, or Use this copy here).",'move_in_with_project_memory_setup'),
    ("This project's memory came from another computer (a copied folder or a cloned disk) without "
     "being moved in, so it can't save here and nothing was saved. Open Project Memory Setup on "
     "this computer, go to the Move tab and use Move in (with the move file, or Use this copy here).",
     'move_in_with_project_memory_setup'),
)
GUIDANCE+=tuple((re.compile(re.escape(text).replace(re.escape('{date}'),r'(?:\d{1,2} [A-Z][a-z]{2} \d{4}|an earlier date)')),action)
                for text,action in MOVE_TEXTS)
GUIDANCE_CODES={'VALIDATION_ERROR','MILESTONE_UNAVAILABLE','SCOPE_MISMATCH','FENCE_EXPIRED','MOVED_OUT'}
# 6.7.3 (F68): a status read too big for its budget keeps its fixed text and the integer budget that fits.
STATUS_BUDGET_TEXTS={'Required status context exceeds budget. Retry with the budget in retry_with, or name one request '
                     'with active_request_id.',
                     'Required status context exceeds the largest status budget (65,536 bytes). Name one request with '
                     'active_request_id.',
                     # 7.7.0: the request control's own size refusal names a budget too (memory_v62_requests._bound).
                     'Complete intent/result exceeds response budget.'}
UNVALIDATED={'VALIDATION_ERROR','UNSAFE_NOTICE_METADATA','IDENTITY_REQUIRED','OWNER_MISMATCH',
             'SCOPE_MISMATCH','EPOCH_CHANGED','EPOCH_MISMATCH','REBASE_REQUIRED','REQUEST_BINDING_REQUIRED',
             'MILESTONE_UNAVAILABLE','UNSUPPORTED_VERSION'}
# 7.7.0: a refusal of the request's own shape or scope (the codes above) keeps its own code, message and details:
# they describe what the caller sent, never memory content. Before, every one became "Memory read did not provide a
# complete recovery response" with its details removed, so a chat told "budget.max_bytes is 2,048 to 65,536" saw a
# recovery error with nothing it could do. UNSAFE_NOTICE_METADATA keeps the fixed diagnostic: its message may name
# what was screened. These replies stay small: details are trimmed to short values past OWN_REFUSAL_BYTES.
OWN_REFUSAL_CODES=UNVALIDATED-{'UNSAFE_NOTICE_METADATA'}
OWN_REFUSAL_BYTES=3584
OWN_REFUSAL_LIMIT=4096
# 7.7.0: the recovery wording is for a chat whose recovery is open. These final states mean none is (or none applies
# to this call), so a diagnostic there says plainly that the read did not complete.
NOT_IN_RECOVERY_STATES={'request_scope_or_shape_not_validated','recovery_schema_unavailable','exact_identity_unavailable',
                        'exact_binding_unavailable','no_open_recovery','recovery_accounting_closed'}
PLAIN_MESSAGE='Memory read did not provide a complete response. Inspect the exact scope and outcome before retrying.'
PLAIN_RETRY='inspect_exact_scope_before_retrying'


def native_finalize(foundation,result,limit):
    callback=getattr(foundation.c,'recovery_response_finalize',None)
    if callback is None or foundation.pm65_native_finalized:return result
    foundation.pm65_native_finalized=True
    return callback(result,maximum_bytes=limit)


def _limit(request,default):
    budget=request.get('budget') if isinstance(request,dict) else None
    if not isinstance(budget,dict):return default
    values=[]
    for name in ('max_bytes','max_tokens'):
        value=budget.get(name)
        if type(value) is int and 2048<=value<=1048576:values.append(value)
    return min(values) if values else default


def _granted(control):
    """6.7.4: the room a typed read gave its must-haves past the budget sent (0 when none).
    Only a read's own control sets it, sized and noted in data.budget_note; never above 262,144
    (7.5.0: 393,216, the hard maximum of a catch-up size the watcher raised, memory_v75_watch_limits)."""
    smart=getattr(control,'smart_budget',None)
    value=smart.get('granted_max_bytes') if isinstance(smart,dict) else None
    return value if type(value) is int and 2048<=value<=393216 else 0


def _identifier(value):
    return value if type(value) is str and len(value.encode())<=256 else None


def _uuid_reference(value):
    if type(value) is not str:return None
    raw=value
    for prefix in ('RCPT-','CTX-'):
        if raw.startswith(prefix):raw=raw[len(prefix):];break
    try:return value if str(uuid.UUID(raw))==raw else None
    except (ValueError,TypeError,AttributeError):return None


def diagnostic(result,code=None,*,state='not_recorded',framing_bytes=600):
    # Only outcome/identity pointers survive; no saved request, checkpoint body,
    # required policy or large error detail is presented as a partial baseline.
    error=result.get('error') or {};data=result.get('data') or {}
    details={};cause=(error.get('details') or {}).get('cause')
    if type(cause) is str and re.fullmatch('[A-Za-z_][A-Za-z0-9_]{0,95}',cause):details['cause']=cause
    message, retry = (PLAIN_MESSAGE, PLAIN_RETRY) if state in NOT_IN_RECOVERY_STATES else (DIAGNOSTIC_MESSAGE, DIAGNOSTIC_RETRY)
    if (code or error.get('code')) == 'REQUEST_CAPTURE_PENDING':
        message, retry = CAPTURE_PENDING_MESSAGE, CAPTURE_PENDING_RETRY
    reason=(error.get('details') or {}).get('reason')
    if (code or error.get('code')) == 'RECOVERY_DELIVERY_INCOMPLETE' and reason in DELIVERY_REASONS:
        # 7.7.0: why delivery failed, as a closed code with its fixed text (the cause stays the error class).
        details['reason']=reason;message=DELIVERY_REASONS[reason];retry=DELIVERY_RETRY
    if (code or error.get('code')) == 'VALIDATION_ERROR' and error.get('message') == 'request_id must be a UUID.':
        # Preserve this fixed protocol diagnostic, never arbitrary exception text
        # that could contain private request, checkpoint or configuration data.
        message = 'request_id must be a UUID. Supply a valid transport request ID.'
        retry = 'correct_request_id_before_retrying'
        details['field'] = 'request_id'
    if (code or error.get('code')) == 'VALIDATION_ERROR' and error.get('message') == 'Unknown API-2 request fields.':
        # Fixed text plus key names the caller itself sent (identifier-shaped only).
        fields=[k for k in ((error.get('details') or {}).get('fields') or [])
                if type(k) is str and re.fullmatch('[A-Za-z_][A-Za-z0-9_]{0,63}',k)][:16]
        message=('This operation does not accept '+(', '.join(fields) if fields else 'some of the supplied fields')+
                 ('. Remove it' if len(fields)==1 else '. Remove them')+' and retry; nothing was read or saved.')
        retry='remove_unknown_fields_before_retrying'
        if fields:details['fields']=fields
    raw=error.get('message')
    if (code or error.get('code')) == 'VALIDATION_ERROR' and type(raw) is str:
        # Fixed field-shape templates only (the field name is the engine's own
        # literal); any other text stays omitted.
        shaped=(re.fullmatch(r'([A-Za-z_][A-Za-z0-9_./ -]{0,63}) has invalid length or type\.',raw) or
                re.fullmatch(r'(?:Invalid|Missing) ([A-Za-z_][A-Za-z0-9_.]{0,63})(?:; this operation requires it\.)?',raw))
        if shaped:
            details['field']=shaped.group(1)
            message=shaped.group(1)+' is missing or invalid. Supply it and retry; nothing was read or saved.'
            retry='correct_field_before_retrying'
        elif raw=='Unknown retrieval intent.':
            details['field']='intent'
            message='Unknown retrieval intent. Use auto, exact, conceptual, history or implementation; nothing was read or saved.'
            retry='correct_field_before_retrying'
    if (code or error.get('code')) in GUIDANCE_CODES and type(raw) is str and len(raw)<=300:
        for pattern,action in GUIDANCE:
            if pattern.fullmatch(raw):
                message,retry=raw,action;break
    if ((code or error.get('code')) == 'REBASE_REQUIRED' and
            raw == 'Task context generation changed; call request_status without context_generation to read the current one.'):
        details['field']='context_generation';message=raw;retry='read_current_generation_before_retrying'
    sized=error.get('details') or {}
    if (code or error.get('code'))=='CONTEXT_INCOMPLETE' and raw in STATUS_BUDGET_TEXTS:
        message,retry=raw,'repeat_status_with_retry_with_budget_or_name_one_request'
        fits=((sized.get('retry_with') or {}).get('budget') or {}).get('max_bytes')
        if type(fits) is int and 2048<=fits<=65536:details['retry_with']={'budget':{'max_bytes':fits}}
        if type(sized.get('needed_bytes')) is int:details['needed_bytes']=sized['needed_bytes']
    if (code or error.get('code'))=='CONTEXT_INCOMPLETE' and sized.get('search_budget') is True:
        # 6.6.2: a search too big for its budget keeps its sizes (integers only, no
        # memory content) and the budget to retry with, rebuilt from fixed text.
        numbers={k:sized.get(k) for k in ('budget_bytes','needed_bytes','required_items','required_bytes','max_budget_bytes')}
        retry_with=((sized.get('retry_with') or {}).get('budget') or {}).get('max_bytes')
        if all(type(x) is int and 0<=x<2**31 for x in numbers.values()):
            details.update(search_budget=True,**numbers)
            if type(retry_with) is int and 2048<=retry_with<=65536 and sized.get('index_view') is True:
                # 6.7.1 (F64): the knowledge cannot be returned in full; the index of it needs this budget.
                details['retry_with']={'budget':{'max_bytes':retry_with}};details['index_view']=True
                message=(f"The always-included project knowledge ({numbers['required_items']} items, about "
                         f"{numbers['required_bytes']} bytes) is more than any search can return in full, so a search "
                         "lists every item by ID and summary instead. That list needs about "
                         f"{numbers['needed_bytes']} bytes, more than this search's {numbers['budget_bytes']}-byte budget. "
                         f"Nothing was returned. Retry the same search with budget.max_bytes {retry_with}.")
                retry='repeat_search_with_retry_with_budget'
            elif type(retry_with) is int and 2048<=retry_with<=65536:
                details['retry_with']={'budget':{'max_bytes':retry_with}}
                message=(f"The always-included project knowledge ({numbers['required_items']} items) needs about "
                         f"{numbers['needed_bytes']} bytes, more than this search's {numbers['budget_bytes']}-byte budget. "
                         f"Nothing was returned. Retry the same search with budget.max_bytes {retry_with}.")
                retry='repeat_search_with_retry_with_budget'
            elif sized.get('index_view') is True:
                details['index_view']=True
                message=(f"The always-included project knowledge ({numbers['required_items']} items, about "
                         f"{numbers['required_bytes']} bytes) is too large for a search even as a list of IDs (about "
                         f"{numbers['needed_bytes']} bytes, more than the 65536-byte maximum). Nothing was returned. "
                         "Report this: the project's always-included knowledge needs trimming.")
                retry='report_oversized_required_knowledge'
            else:
                message=(f"The always-included project knowledge ({numbers['required_items']} items) needs about "
                         f"{numbers['needed_bytes']} bytes, more than the 65536-byte maximum for a search. Nothing was "
                         "returned. Report this: the project's always-included knowledge needs trimming.")
                retry='report_oversized_required_knowledge'
    way_out=error.get('details') or {}
    if way_out.get('next_operation')=='recovery_end' and _uuid_reference(way_out.get('episode_id')):
        # Fixed text only: an exhausted allowance still names the explicit way forward.
        details.update(next_operation='recovery_end',episode_id=way_out['episode_id'])
        message,retry=WAY_OUT_MESSAGE,WAY_OUT_RETRY
    out={k:_uuid_reference(result.get(k)) for k in ('request_id','operation_id','project_id','store_epoch')}
    out.update(api_version=2,ok=False,status='bounded_memory_read_diagnostic',
        error={'code':_identifier(code or error.get('code')) or 'MEMORY_READ_FAILED',
            'message':message,'retry_action':retry,'details':details},
        warnings=[],commit_state=result.get('commit_state','not_committed'),
        durable_committed=result.get('durable_committed',False),
        continuity_committed=result.get('continuity_committed',False),retry_safe=False,same_request_retry_safe=False,
        data={'mutation_ready':False,'required_complete':False,'recovery_complete':False,
            'current_input_confirmed':False,
            'effect_executed':False,'completion_state':'unverified',
            'external_action_authorized':False,'memory_content_returned':False,'error_details_omitted':True,
            'recovery_accounting_incomplete':True,
            'recovery_accounting':{'state':state,'diagnostic_max_bytes':DIAGNOSTIC_LIMIT,
                'framing_bytes':framing_bytes,'host_delivery_confirmed':False}})
    for key in ('receipt_id',):
        if _uuid_reference(result.get(key)):out[key]=result[key]
    context=data.get('historical_context_id') or data.get('context_id')
    if _uuid_reference(context):out['data']['historical_context_id']=context
    return out


def _recorded_flags(result):
    # Preserve uncertainty about a real child effect, even though diagnostic
    # bookkeeping will commit. Never turn an unknown source outcome into success.
    if result.get('continuity_committed') is not None:result['continuity_committed']=True
    if result.get('commit_state')!='unknown':result['commit_state']='committed'
    result['retry_safe']=False


def _count_diagnostic(conn,control,key,rid,result,size,*,outside):
    row=conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()
    state=control.v.strict_loads(row[0]);previous=state.get('recovery_diagnostics') or {}
    if previous.get('recovery_id')!=rid:previous={}
    framing=result['data']['recovery_accounting']['framing_bytes']
    summary={'recovery_id':rid,'responses':previous.get('responses',0)+1,
        'total_payload_and_framing_bytes':previous.get('total_payload_and_framing_bytes',0)+size+framing,
        'outside_allowance_bytes':previous.get('outside_allowance_bytes',0)+(size+framing if outside else 0),
        'last_error_code':result['error']['code'],'last_observed_ms':control.c.now(),
        'host_delivery_confirmed':False}
    for key_name in ('responses','total_payload_and_framing_bytes','outside_allowance_bytes'):
        if type(summary[key_name]) is not int or summary[key_name]<0:raise ValueError('Invalid diagnostic counters.')
    state['recovery_diagnostics']=summary
    conn.execute('UPDATE pm65_watch SET state_json=?,updated_ms=? WHERE watch_key=?',
                 (control.v.canonical(state),control.c.now(),key))


def _small(value,depth=0):
    """A detail value worth keeping in a trimmed refusal: short text, a number, a flag, or a short list of them."""
    if value is None or type(value) in (bool,int,float):return True
    if type(value) is str:return len(value)<=200
    if type(value) is list and depth==0:return len(value)<=16 and all(_small(x,1) for x in value)
    return False


def own_refusal(foundation,result,state):
    """7.7.0: a refusal of the request's own shape or scope, with its own code, message, retry action and details
    (bounded: details are trimmed to short values, then dropped, before the reply could pass OWN_REFUSAL_BYTES)."""
    error=result.get('error') or {}
    out=diagnostic(result,state=state)
    # The fixed guidance's next step (correct_field_before_retrying, add_task_binding_before_retrying, ...) is kept;
    # the message is the refusal's own, never replaced by a vaguer text.
    guided=out['error']['retry_action'] not in (DIAGNOSTIC_RETRY,PLAIN_RETRY)
    message=error.get('message')
    # A fixed text that only adds to the refusal is kept: one that starts with its message (the next step appended),
    # or the one that names the unknown fields the bare "Unknown API-2 request fields." leaves to details.
    added=guided and (out['error']['message'].startswith(message or '\0') or message=='Unknown API-2 request fields.')
    if type(message) is str and message and len(message)<=300 and not added:out['error']['message']=message
    details=error.get('details') if isinstance(error.get('details'),dict) else {}
    retry=error.get('retry_action')
    if not guided and ('field' in details or 'fields' in details):
        out['error']['retry_action']='correct_field_before_retrying'
    elif not guided and type(retry) is str and re.fullmatch('[a-z_;, ]{1,128}',retry):
        out['error']['retry_action']=retry
    out['data']['error_details_omitted']=False
    for kept in (details,{k:v for k,v in details.items() if type(k) is str and _small(v)},{}):
        out['error']['details']=copy.deepcopy(kept)
        if len(foundation.v.canonical(out).encode())<=OWN_REFUSAL_BYTES:break
        out['data']['error_details_omitted']=True
    return out


def _unrouted(foundation,result,state,*,own=False):
    control=getattr(foundation,'request_control',None)
    default=getattr(control,'limit',METADATA_DEFAULT)
    limit=max(_limit(foundation.request,default),_granted(control))
    out=copy.deepcopy(result)
    if not out.get('ok') and own:out=own_refusal(foundation,out,state);limit=min(limit,OWN_REFUSAL_LIMIT)
    elif not out.get('ok'):out=diagnostic(out,state=state);limit=min(limit,DIAGNOSTIC_LIMIT)
    else:out.setdefault('data',{})['recovery_accounting']={'state':state,'task_charged':False,
        'combined_recovery_budget_verified':False,'identity_was_guessed':False}
    observed=out
    try:out=native_finalize(foundation,out,limit);observed=out
    except Exception:
        out=own_refusal(foundation,{**result,'error':{**(result.get('error') or {}),'details':{}}},state) if own \
            else diagnostic(result,'CONTEXT_INCOMPLETE',state=state)
    if len(foundation.v.canonical(out).encode())>limit:
        out=diagnostic(result,'CONTEXT_INCOMPLETE',state=state)
    if not out.get('ok') and result.get('ok') and foundation.operation in {'discover','status'}:
        # Large old stores can exceed even a bootstrap budget. Keep exact paired
        # identities available without dumping internal routing metadata.
        stores=result.get('data',{}).get('stores',{});identity={}
        for plane in ('durable','continuity'):
            meta=stores.get(plane)
            if isinstance(meta,dict):identity[plane]={k:meta[k] for k in
                ('schema_version','pm_project_id','pm_store_epoch') if k in meta}
        out['data']['bootstrap_stores']=identity;out['data']['metadata_response_complete']=False
        native=observed.get('data',{}).get('native_session_observation')
        if isinstance(native,dict):
            extra={'host_session_key':native.get('host_session_key'),'turn_id':native.get('turn_id')}
            candidate=copy.deepcopy(out);candidate['data']['native_session_observation']=extra
            if len(foundation.v.canonical(candidate).encode())<=limit:out=candidate
        matches=[item for item in result.get('data',{}).get('registered_worktrees',[])
                 if item.get('canonical_root')==str(foundation.c.project_root)]
        if len(matches)==1:
            candidate=copy.deepcopy(out);candidate['data']['selected_root_worktree']={k:matches[0][k] for k in
                ('worktree_id','branch_ref','observed_commit','observation_sha256')}
            if len(foundation.v.canonical(candidate).encode())<=limit:out=candidate
    if len(foundation.v.canonical(out).encode())>limit:
        out=diagnostic(result,'CONTEXT_INCOMPLETE',state=state)
    return out


def _ordinary(foundation,result):
    """No recovery episode: retain the typed operation's bounded control data.

REQUEST_CAPTURE_PENDING can legitimately include the exact pending IDs/hash needed
to capture input. Replacing that response with an empty recovery diagnostic would
strand bootstrap. This does not change any capture or source-authority predicate.
"""
    # A preparation delegated after explicit recovery-end has no outer control
    # object. Retain prepare_context's validated default instead of applying the
    # metadata-read default to an already prepared complete baseline.
    default=1048576 if foundation.operation=='prepare_context' else METADATA_DEFAULT
    limit=_limit(foundation.request,getattr(foundation.request_control,'limit',default))
    limit=max(limit,_granted(foundation.request_control))
    try:out=native_finalize(foundation,copy.deepcopy(result),limit)
    except Exception:return _unrouted(foundation,diagnostic(result,'CONTEXT_INCOMPLETE'),'no_open_recovery')
    if len(foundation.v.canonical(out).encode())>limit:
        return _unrouted(foundation,diagnostic(result,'CONTEXT_INCOMPLETE'),'no_open_recovery')
    return out


def _deliver(foundation,result,selected):
    from memory_v65_lifecycle import locked
    from memory_v65_schema import ensure
    from memory_v65_recovery_package import current_allowance
    from memory_v65_required_fit import admit
    from memory_v65_recovery_budget import Allowance,payload_limit,overhead
    from memory_v65_recovery_store import open_recovery,update_allowance,reserve,account,inspect,account_control_diagnostic
    control,key,eid=selected;c,v=foundation.c,foundation.v;generation=control.r['context_generation']
    prepared_ref=None;tagged='recovery_episode_id' in foundation.request
    pending=None
    if foundation.operation=='request_status' and not tagged:
        from memory_v65_pending_control import valid
        observed_pending=getattr(foundation,'pm65_pending_control',None)
        if (valid(observed_pending) and result.get('data',{}).get('pending_input')==observed_pending
                and (result.get('error') or {}).get('code')=='REQUEST_CAPTURE_PENDING'):
            if (observed_pending['task_run_id']!=control.r['task_run_id'] or
                    observed_pending['context_generation']!=generation or observed_pending['episode_id']!=eid):
                return _unrouted(foundation,diagnostic(result,'REBASE_REQUIRED'),'request_scope_not_current')
            pending=copy.deepcopy(observed_pending)
    from memory_v65_recovery_tag import current as tagged_current,admission
    with control.f._guard(c.directory/'runtime/coordination'/('recovery-delivery-'+key)):
        with locked(control):
            # A reset may occur after final routing but before this lock.
            # Validate the same generation again before opening any ledger.
            with c.connection(maintenance=True) as conn:control._read_task(conn)
            if tagged:tagged_current(control)
            with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                c._assert_continuity(conn);conn.pm_authorized=True
                # Exact scope was authenticated above. This already-authorized
                # accounting transaction also upgrades older extension ledgers
                # before configured framing can be reserved or charged.
                ensure(conn)
                state=v.strict_loads(conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()[0])
                observed=current_allowance(control,state,eid,invocation=foundation)
                budget=open_recovery(conn,key,eid,generation,observed,now_ms=c.now());rid=budget['recovery_id']
                if tagged:prepared_ref=admission(conn,control,key,eid,generation)
                if prepared_ref is not None:
                    observed,_=admit(control,observed,foundation.operation,prepared=True,
                        previous=Allowance(**budget['allowance']))
                if budget['state']=='open' or prepared_ref is not None:
                    budget=update_allowance(conn,key,rid,generation,observed,
                        expected_revision=budget['allowance_revision'],now_ms=c.now(),prepared_ref=prepared_ref)
                available=payload_limit(Allowance(**budget['allowance']),budget['charged_bytes'],budget['reserved_bytes'])
        if budget['state']!='open' and prepared_ref is None:return _unrouted(foundation,result,'recovery_accounting_closed')
        framing=overhead('tool',Allowance(**budget['allowance']))
        did=str(uuid.uuid4());limit=_limit(foundation.request,1048576)
        capped=None
        if foundation.operation in STATUS_READS:
            from memory_v65_config import parse
            capped=parse(c.L.read_config_block(str(c.directory),'continuity'),
                         keys=('status_read_max_bytes_during_recovery',))[0]['status_read_max_bytes_during_recovery']
            limit=min(limit,capped)
        out=copy.deepcopy(result)
        if out.get('ok'):
            out.setdefault('data',{})['recovery_budget']={'recovery_id':rid,'delivery_id':did,
                'max_bytes':budget['allowance']['max_bytes'],'charged_before_bytes':budget['charged_bytes'],
                'payload_limit':min(limit,available),'framing_bytes':framing,
                'accounting_scope':'scoped_API2_reads','unrouted_calls_verified':False}
            _recorded_flags(out)
            if len(v.canonical(out).encode())<=min(limit,available):
                try:out=native_finalize(foundation,out,min(limit,available))
                except Exception:out=diagnostic(result,'RECOVERY_DELIVERY_INCOMPLETE',framing_bytes=framing)
            if out.get('ok') and len(v.canonical(out).encode())>min(limit,available):
                over_cap=capped is not None and len(v.canonical(out).encode())>capped
                out=diagnostic(result,'RECOVERY_BUDGET_EXCEEDED',framing_bytes=framing)
                if over_cap:
                    out['error'].update(message=STATUS_CAP_MESSAGE.format(capped),retry_action='finish_recovery_then_read_status')
        else:
            out=diagnostic(result,framing_bytes=framing)
            if pending is not None:
                from memory_v65_pending_control import CONTROL_MAX_BYTES
                out['data']['pending_input']=copy.deepcopy(pending)
                out['data']['recovery_accounting']['diagnostic_max_bytes']=CONTROL_MAX_BYTES
                out['error'].update(message=PENDING_CONTROL_MESSAGE,retry_action=PENDING_CONTROL_RETRY)
        is_diagnostic=not out.get('ok');outside=False
        if is_diagnostic:
            # Pending-input control metadata has its own content-free ceiling;
            # every other diagnostic keeps the 2,048-byte limit.
            from memory_v65_pending_control import CONTROL_MAX_BYTES
            limit=min(limit,CONTROL_MAX_BYTES if pending is not None else DIAGNOSTIC_LIMIT)
            if 'recovery_accounting' not in out.get('data',{}):out=diagnostic(out,framing_bytes=framing)
            out['data']['recovery_accounting'].update(state='charged_to_recovery',recovery_id=rid,delivery_id=did)
            out['data']['recovery_accounting_incomplete']=False
            _recorded_flags(out)
            try:out=native_finalize(foundation,out,limit)
            except Exception:out=diagnostic(result,'RECOVERY_DELIVERY_INCOMPLETE',framing_bytes=framing)
            if len(v.canonical(out).encode())>limit or out['data']['recovery_accounting'].get('state')=='not_recorded':
                code='CONTEXT_INCOMPLETE' if pending is not None else (out.get('error') or {}).get('code')
                pending=None
                out=diagnostic(result,code,framing_bytes=framing)
                out['data']['recovery_accounting'].update(state='charged_to_recovery',recovery_id=rid,delivery_id=did)
                out['data']['recovery_accounting_incomplete']=False;_recorded_flags(out)
            if len(v.canonical(out).encode())>available:
                out=diagnostic(result,(out.get('error') or {}).get('code'),state='outside_allowance_control_diagnostic',framing_bytes=framing)
                out['data']['recovery_accounting'].update(recovery_id=rid,delivery_id=did,
                    memory_content_budget_enforced=True,combined_traffic_within_allowance=False)
                out['data']['recovery_accounting_incomplete']=False
                _recorded_flags(out);outside=True
                if pending is not None:
                    out['data']['pending_input']=pending
                    out['data']['recovery_accounting']['diagnostic_max_bytes']=limit
                    out['error'].update(message=PENDING_CONTROL_MESSAGE,retry_action=PENDING_CONTROL_RETRY)
                    if len(v.canonical(out).encode())>limit:
                        # The complete set is indivisible; no partial IDs/hash.
                        del out['data']['pending_input']
                        out['error'].update(code='CONTEXT_INCOMPLETE',message=DIAGNOSTIC_MESSAGE,retry_action=DIAGNOSTIC_RETRY)
        encoded=v.canonical(out);size=len(encoded.encode())
        if size>limit:raise ValueError('Bounded diagnostic identity does not fit its response ceiling.')
        c.fault('pm65_response_composed',recovery_id=rid,delivery_id=did)
        with locked(control):
            with c.connection(maintenance=True) as conn:control._read_task(conn)
            if tagged:tagged_current(control)
            with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                c._assert_continuity(conn);conn.pm_authorized=True
                current=inspect(conn,key,rid,generation)
                if current['state']!='open' and prepared_ref is None:raise ValueError('Recovery ended before diagnostic accounting.')
                if not outside:
                    reserve(conn,key,rid,generation,did,foundation.operation,kind='tool',payload_bytes=size,now_ms=c.now(),prepared_ref=prepared_ref)
                    account(conn,key,rid,generation,did,encoded,content_refs=[],now_ms=c.now(),prepared_ref=prepared_ref)
                else:account_control_diagnostic(conn,key,rid,generation,did,foundation.operation,encoded,now_ms=c.now(),prepared_ref=prepared_ref)
                if is_diagnostic:
                    _count_diagnostic(conn,control,key,rid,out,size,outside=outside)
                    c.fault('pm65_diagnostic_written',recovery_id=rid,delivery_id=did)
        foundation.pm65_accounted_sha256=v.digest(out)
        return out


def finish(foundation,result):
    c,v,r=foundation.c,foundation.v,foundation.request
    if (foundation.operation not in READS or getattr(c,'pm65_recovery_internal',False)
            or getattr(c,'pm65_hook_card',None) is not None):return result
    try:
        raw=c.L.read_config_block(str(c.directory),'continuity')
        if not feature_enabled(c, 'v65_recovery_enabled', raw):return result
        if foundation.pm65_accounted_sha256==v.digest(result):return result
        if not result.get('ok') and (result.get('error') or {}).get('code') in UNVALIDATED:
            return _unrouted(foundation,result,'request_scope_or_shape_not_validated',
                             own=(result.get('error') or {}).get('code') in OWN_REFUSAL_CODES)
        if foundation.operation in {'discover','status'}:
            try:
                budget=r.get('budget',{})
                foundation._need(type(budget) is dict and not(set(budget)-{'max_bytes','max_tokens'}),
                                 'VALIDATION_ERROR','Unsupported metadata response budget.')
                for name in budget:v.integer(budget[name],2048,1048576,'budget.'+name)
                if 'task_run_id' in r:foundation._privacy_identifier(r['task_run_id'],'task_run_id')
                if 'context_generation' in r:v.integer(r['context_generation'],0,2**53,'context_generation')
            except Exception as error:
                code=getattr(error,'code','VALIDATION_ERROR')
                if code in OWN_REFUSAL_CODES and hasattr(error,'code'):
                    # 7.7.0: this check's own refusal (a budget or identifier of the wrong shape), as sent.
                    refused={k:result.get(k) for k in ('api_version','request_id','operation_id','project_id','store_epoch')}
                    refused.update(ok=False,data={},error={'code':code,'message':c.L.redact_text(str(error))[:300],
                        'retry_action':'correct_field_before_retrying','details':getattr(error,'details',None) or {}})
                    return _unrouted(foundation,refused,'request_scope_or_shape_not_validated',own=True)
                return _unrouted(foundation,diagnostic(result,code),'request_scope_or_shape_not_validated')
            # Discovery must work before schema-8 task bindings exist. Keep its
            # bounded public migration diagnostics; never try to authenticate a
            # recovery task against an older or absent pair. A partial/new pair
            # still follows the ordinary guards below and can fail closed.
            stores=result.get('data',{}).get('stores',{})
            durable,continuity=stores.get('durable'),stores.get('continuity')
            absent=durable is None and continuity is None and result.get('status')=='not_initialized'
            legacy=(isinstance(durable,dict) and durable.get('schema_version') in {'6','7'} and
                (continuity is None or continuity.get('schema_version') in {'1','2'}) and
                result.get('status')=='migration_required')
            if result.get('ok') and (absent or legacy):
                return _unrouted(foundation,result,'recovery_schema_unavailable')
        from memory_v65_recovery_guard import _route
        from memory_v65_watch import watch_key
        complete=isinstance(r,dict) and all(type(r.get(k)) is str and r[k] for k in
            ('project_id','store_epoch','host_session_key','agent_id'))
        if not complete:return _unrouted(foundation,result,'exact_identity_unavailable')
        selected=_route(foundation,watch_key)
        if selected is None:
            if getattr(foundation,'pm65_route_observation',None)=='identity_missing':
                return _unrouted(foundation,result,'exact_binding_unavailable')
            return _ordinary(foundation,result)
        control,_,eid=selected
        if (('episode_id' in r and r['episode_id']!=eid) or
                ('context_generation' in r and r['context_generation']!=control.r['context_generation'])):
            return _unrouted(foundation,result,'request_scope_not_current')
        if getattr(c,'recovery_transport','canonical')=='unqualified_mcp':
            return _unrouted(foundation,diagnostic(result,'CAPABILITY_UNAVAILABLE'),
                             'native_response_framing_unqualified')
        return _deliver(foundation,result,selected)
    except Exception as error:
        # A failed scope/storage check is never permission to pick another task.
        out=diagnostic(result,state='accounting_unavailable')
        if getattr(error,'commit_state',None)=='unknown':
            out['commit_state']='unknown';out['continuity_committed']=None
        elif c.committed_planes.get('continuity',0):_recorded_flags(out)
        out['data']['recovery_accounting']['cause']=_identifier(getattr(error,'code',type(error).__name__))
        if len(v.canonical(out).encode())>DIAGNOSTIC_LIMIT:
            for key in ('project_id','store_epoch'):out[key]=None
            out['data']['identity_fields_omitted']=True
        # Mark finalization consumed even after a transport exception. The outer
        # native adapter must not append unbounded diagnostics to this refusal.
        try:out=native_finalize(foundation,out,DIAGNOSTIC_LIMIT)
        except Exception:pass
        if len(v.canonical(out).encode())>DIAGNOSTIC_LIMIT:
            out=diagnostic(result,state='accounting_unavailable')
            out['project_id']=None;out['store_epoch']=None
        return out
