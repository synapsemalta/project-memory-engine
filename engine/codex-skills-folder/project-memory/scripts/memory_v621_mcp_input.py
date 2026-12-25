# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Native MCP form confirmation, scoped to one real host request.

The MCP session and metadata come from the SDK RequestContext, never tool JSON.
The host presents the form and returns the human's response. This is explicit
human coverage, not an automatic observation of the host's input queue. No approval
is cached across calls, host restarts, chats or generations.
"""
import asyncio
import copy
import hashlib
import json
import time
from pathlib import Path

class NativeConfirmationError(ValueError):
    """Protocol observations are not assertions about what a human saw or did."""
    def __init__(self, code, message, **observations):
        super().__init__(message)
        self.diagnostic = {'code':code,'ui_displayed':'unknown',
            'human_decline_observed':False,'current_input_confirmed':False,**observations}

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def require(test,message):
    if not test: raise ValueError(message)


def host_identity(meta):
    if hasattr(meta, 'model_dump'):
        meta = meta.model_dump(by_alias=True, exclude_none=True)
    require(type(meta) is dict, 'Native MCP request metadata is unavailable.')
    native = meta.get('x-codex-turn-metadata')
    if isinstance(native, str):
        require(len(native) <= 8192, 'Native metadata exceeds its bound.')
        native = json.loads(native)
    require(type(native) is dict, 'Native Codex request metadata is unavailable.')
    thread, turn = native.get('thread_id'), native.get('turn_id')
    require(all(isinstance(x, str) and 0 < len(x) <= 200 for x in (thread, turn)),
            'Native chat and turn identity are required.')
    return {'thread_id': thread, 'turn_id': turn}


def coverage_basis(challenge, identity):
    require(challenge['host_session_key'] == 'codex:' + identity['thread_id'],
            'Native MCP chat differs from the bound memory chat.')
    # The exact agent/task/worktree are presented in the form. Native turn metadata
    # does not assert an agent identity and is never treated as doing so.
    keys = ('project_id', 'store_epoch', 'host_session_key', 'agent_id', 'task_run_id',
            'worktree_id', 'context_generation', 'input_revision', 'binding_revision',
            'selected_request_ref', 'saved_request', 'snapshot_sha256', 'invocation_nonce')
    basis = {key: copy.deepcopy(challenge[key]) for key in keys}
    return {'format': 1, 'mode': 'mcp_form_explicit', 'native_identity': identity,
            'basis': basis, 'coverage': 'human_confirms_latest_input_and_saved_request'}


def validate_coverage(coverage, challenge):
    require(type(coverage) is dict and set(coverage) ==
            {'format', 'mode', 'native_identity', 'basis', 'coverage'}, 'Incomplete native form coverage.')
    identity = coverage['native_identity']
    require(type(identity) is dict and set(identity) == {'thread_id', 'turn_id'} and
            all(isinstance(x, str) and 0 < len(x) <= 200 for x in identity.values()),
            'Invalid native form identity.')
    require(canonical(coverage) == canonical(coverage_basis(challenge, identity)),
            'Native form coverage changed scope, request, snapshot or invocation.')
    return digest(coverage)


def registration(context, loop):
    """Called once on the MCP event loop; attest runs in a worker thread."""
    try:
        identity = host_identity(context.meta)
    except (ValueError, TypeError, AttributeError) as error:
        raise NativeConfirmationError('native_metadata_unavailable',
            'Native chat/turn metadata is missing or invalid; no form was requested.',form_request_sent=False) from error
    session = context.session
    params = session.client_params
    caps = params.capabilities.elicitation if params else None
    if caps is None:
        raise NativeConfirmationError('native_form_capability_missing',
            'This host session did not advertise MCP elicitation; no form was requested.',form_request_sent=False)
    raw = caps.model_dump(exclude_none=True) if hasattr(caps, 'model_dump') else caps
    if not (type(raw) is dict and ('form' in raw or not raw)):
        raise NativeConfirmationError('native_form_capability_missing',
            'This host session did not advertise form elicitation; no form was requested.',form_request_sent=False)
    if not callable(getattr(session, 'elicit_form', None)):
        raise NativeConfirmationError('native_form_sdk_unavailable',
            'The MCP session cannot request a form.',form_request_sent=False)
    state = None
    async def ask(view, milliseconds):
        saved=view['basis']['saved_request']
        allowance = ('5 minutes' if milliseconds == 300000 else
                     str(max(1, round(milliseconds / 1000))) + ' seconds')
        lines=['Confirm the current request for project memory.',
               'You have up to ' + allowance + ' to review and respond. '
               'If this expires, the chat will report that confirmation was not received.',
               '', saved['objective']]
        dates=saved.get('date_scope')
        if dates:lines.extend(['', 'Dates: '+json.dumps(dates,ensure_ascii=False)])
        lines.extend(['', 'Required outputs: '+', '.join(saved.get('required_outputs',[])),
            'Completion checks: '+json.dumps(saved.get('completion_conditions',[]),ensure_ascii=False),
            'Task: '+str(saved.get('scope',{}).get('task_id',''))+'; worktree: '+str(saved.get('scope',{}).get('worktree_id','')),
            '', 'Confirm that this includes all your latest instructions, including any newer or queued message. '
            'This confirms memory context. External actions still require their own authorization. '
            'Decline or cancel to leave memory unverified and continue independently authorized work.'])
        message='\n'.join(lines)
        require(len(message.encode()) <= 48000, 'Native confirmation view exceeds its bound.')
        schema = {'type': 'object', 'properties': {'current': {'type': 'boolean',
            'title': 'This saved request is current and includes all my latest instructions'}}, 'required': ['current']}
        return await asyncio.wait_for(session.elicit_form(message, schema,
            related_request_id=context.request_id), timeout=milliseconds / 1000)

    def attest(challenge):
        nonlocal state
        require(host_identity(context.meta) == identity and context.session is session,
                'Native MCP request identity changed.')
        view = coverage_basis(challenge, identity)
        revision = validate_coverage(view, challenge)
        if challenge['phase'] == 'initial':
            require(state is None, 'Native form approval cannot be replayed.')
            milliseconds = challenge.get('human_wait_ms', challenge['remaining_ms'])
            require(type(milliseconds) is int and 1 <= milliseconds <= 300000,
                    'Native confirmation wait budget is invalid.')
            observed.diagnostic={'code':'native_form_requested','form_request_sent':True,
                'ui_displayed':'unknown','human_decline_observed':False,'current_input_confirmed':False,
                'confirmation_timeout_ms':milliseconds}
            started=time.monotonic()
            future = asyncio.run_coroutine_threadsafe(ask(view, milliseconds), loop)
            try:
                result = future.result(timeout=milliseconds / 1000)
                # A thread can regain execution after its timeout while the
                # future has just become ready. Never accept that late result.
                if time.monotonic() - started >= milliseconds / 1000:
                    raise TimeoutError('Native confirmation arrived after expiry.')
            except TimeoutError as error:
                future.cancel()
                raise NativeConfirmationError('native_form_timeout',
                    'The host did not return an accepted response within the confirmation time limit. '
                    'Display and human action are unknown; a late click cannot confirm this expired request.',
                    form_request_sent=True,confirmation_timeout_ms=milliseconds,
                    elapsed_ms=round((time.monotonic()-started)*1000)) from error
            except BaseException:
                future.cancel()
                raise
            finally:
                observed.native_form_wait_receipt = {
                    'invocation_nonce': challenge['invocation_nonce'],
                    'started': started, 'finished': time.monotonic()}
            action=getattr(result,'action',None);content=getattr(result,'content',None)
            observations={'form_request_sent':True,'host_action':action,
                          'confirmation_timeout_ms':milliseconds,
                          'elapsed_ms':round((time.monotonic()-started)*1000)}
            if action in ('decline','cancel'):
                raise NativeConfirmationError('native_form_'+action,
                    'The host returned '+action+'. MCP does not establish whether a form was displayed or a human chose this response. '
                    'Check the host form capability, approval policy and transport diagnostics; do not infer a human refusal.',**observations)
            if action!='accept' or type(content) is not dict or set(content)!={'current'} or type(content.get('current')) is not bool:
                raise NativeConfirmationError('native_form_incomplete',
                    'The host response did not contain the exact required confirmation; no approval was granted.',**observations)
            if content['current'] is not True:
                raise NativeConfirmationError('native_form_not_confirmed',
                    'The host accepted the form with current=false; memory remains unverified.',**observations)
            observed.diagnostic={'code':'native_form_accepted','ui_displayed':'unknown',
                'human_decline_observed':False,'current_input_confirmed':True,**observations}
            state = revision
        else:
            require(challenge['phase'] == 'final' and state == revision,
                    'Native form confirmation is stale or absent.')
        return {'challenge_sha256': digest(challenge), 'current_input_confirmed': True,
                'coverage_revision': revision, 'host_coverage': view}
    def observed(challenge):
        try: return attest(challenge)
        except Exception as error:
            if isinstance(error,NativeConfirmationError):observed.diagnostic=error.diagnostic
            else:
                protocol_code=getattr(getattr(error,'error',None),'code',None)
                observed.diagnostic={'code':'native_form_unsupported_request' if protocol_code in (-32601,-32602) else 'native_form_transport_or_binding_error',
                    'form_request_sent':getattr(observed,'diagnostic',{}).get('form_request_sent',False),
                    'ui_displayed':'unknown','human_decline_observed':False,'current_input_confirmed':False,
                    'exception_type':type(error).__name__,'protocol_error_code':protocol_code}
            observed.failure_reason = type(error).__name__ + (': ' + str(error)[:300] if isinstance(error, ValueError) else '')
            raise
    return {'adapter_id': 'codex-mcp-form-v1', 'source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'coverage': 'mcp_form_explicit', 'attest': observed}


def deferred(result):
    if not result.get('ok') and (result.get('error') or {}).get('code') in {
            'REQUEST_RECOVERY_INCOMPLETE', 'REQUEST_CAPTURE_PENDING', 'REQUEST_BINDING_REQUIRED'}:
        result.setdefault('data', {}).update(memory_state='deferred_unverified',
            memory_confirmation='unverified', terminal_fallback_automatic=False,
            independent_work_policy='Continue clear current-user-authorized work under host policy; do not claim this memory operation succeeded.')
    return result
