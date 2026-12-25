# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded API2-only transport values; no engine or host-identity authority."""
from __future__ import annotations
import json
import re
import uuid

MAX_REQUEST_BYTES=2*1024*1024
MAX_RESPONSE_BYTES=2*1024*1024


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


READING_FIRST=('ok','status','error')
DATA_FIRST=('required','required_view','budget_note')


def reading_order(value):
    """7.7.1: a reply in the order the AI reads it, what matters first: ok, status and error, then data with the
    rules that always apply (required) and the notes about them, then everything else sorted as canonical() sorts it.
    A host that cuts a long reply keeps the rules. Only the order of keys changes."""
    def ordered(v):
        if isinstance(v,dict):return {k:ordered(v[k]) for k in sorted(v)}
        if isinstance(v,list):return [ordered(x) for x in v]
        return v
    if not isinstance(value,dict):return ordered(value)
    out={key:ordered(value[key]) for key in READING_FIRST if key in value}
    data=value.get('data')
    if isinstance(data,dict):
        inner={key:ordered(data[key]) for key in DATA_FIRST if key in data}
        inner.update((key,ordered(data[key])) for key in sorted(data) if key not in inner)
        out['data']=inner
    elif 'data' in value:out['data']=ordered(data)
    out.update((key,ordered(value[key])) for key in sorted(value) if key not in out)
    return out


def reply_text(value):
    """7.7.1: the text of a tool reply, in reading order (same content and length as canonical())."""
    return json.dumps(reading_order(value),separators=(',',':'),ensure_ascii=False,allow_nan=False)


def identifier(value):
    try:return str(uuid.UUID(value))==value if isinstance(value,str) else False
    except ValueError:return False


# 6.6.4: reads that may leave out the transport values (search included: a
# Cowork chat's first search was refused for its missing request ID).
FILLED_READS=frozenset({'discover','status','health_status','search_memory'})


def with_transport_id(operation,request):
    """Reads may omit the transport correlation ID and the API version.

    The request ID is a transport correlation value only, never an effect or
    operation ID. This connector speaks API 2 only, so a missing api_version can
    only mean 2; a different explicit version is kept and refused. Anything that
    saves must carry its own values.
    """
    if operation in FILLED_READS and type(request) is dict:
        filled=dict(request)
        if 'api_version' not in filled:filled['api_version']=2
        if 'request_id' not in filled:filled['request_id']=str(uuid.uuid4())
        return filled
    return request


def validate_call(operation,request):
    if not isinstance(operation,str) or not re.fullmatch('[a-z][a-z0-9_]{0,63}',operation):
        raise ValueError('A typed API2 operation is required.')
    if type(request) is not dict or type(request.get('api_version')) is not int or request['api_version']!=2:
        raise ValueError('Only API2 requests are supported.')
    if not identifier(request.get('request_id')):
        raise ValueError('The original API2 request UUID is required.')
    if 'operation_id' in request and not identifier(request['operation_id']):
        raise ValueError('The original operation UUID is invalid.')
    if len(canonical(request).encode())>MAX_REQUEST_BYTES:
        raise ValueError('The request exceeds the transport allowance.')


# 6.6.7 (F38): a first Cowork search failed on fields nobody named. Search may leave out the
# project, epoch and worktree values (taken from a fresh discover); refusals say what is missing.
SEARCH_IDENTITY=('project_id','store_epoch','worktree_id','expected_worktree_sha256')
SEARCH_CHAT_REASON=('memory_search_saved needs host_session_key: "cowork:" plus an ID for this chat '
                    '(and query: what to look for).')
SEARCH_SCOPE_REASON=('Call memory_discover first and pass project_id, store_epoch, and from its registered_worktrees '
                     'entry for this folder worktree_id and expected_worktree_sha256 (its observation_sha256).')


def store_identity(discovered):
    """(project_id, store_epoch) of a fresh discover, or None.

    6.7.1 (F66): a real discover names them only per store (data.stores.durable.pm_project_id and
    pm_store_epoch); its top-level project_id and store_epoch are null. F38's filling read the top
    level only (its test engine set it), so every Cowork search without them was refused."""
    if type(discovered) is not dict or discovered.get('ok') is not True:return None
    data=discovered.get('data') if type(discovered.get('data')) is dict else {}
    stores=data.get('stores') if type(data.get('stores')) is dict else {}
    durable=stores.get('durable') if type(stores.get('durable')) is dict else {}
    continuity=stores.get('continuity') if type(stores.get('continuity')) is dict else {}
    found=[]
    for name in ('project_id','store_epoch'):
        top=discovered.get(name);own=durable.get('pm_'+name);other=continuity.get('pm_'+name)
        value=top if isinstance(top,str) and top else own
        if not isinstance(value,str) or not value:return None
        # Two stores that disagree are never guessed between; the engine refuses them anyway.
        if any(isinstance(x,str) and x and x!=value for x in (own,other)):return None
        found.append(value)
    return tuple(found)


def search_identity(discovered,project_root):
    """The project/epoch/worktree values of a fresh discover for this exact root, or None."""
    import os
    store=store_identity(discovered)
    if store is None:return None
    data=discovered.get('data') if type(discovered.get('data')) is dict else {}
    trees=[t for t in data.get('registered_worktrees') or [] if type(t) is dict]
    def same(a,b):
        try:return os.path.normcase(os.path.abspath(str(a)))==os.path.normcase(os.path.abspath(str(b)))
        except (TypeError,ValueError):return False
    chosen=[t for t in trees if same(t.get('canonical_root'),project_root)] or (trees if len(trees)==1 else [])
    if len(chosen)!=1:return None
    values={'project_id':store[0],'store_epoch':store[1],
            'worktree_id':chosen[0].get('worktree_id'),'expected_worktree_sha256':chosen[0].get('observation_sha256')}
    return values if all(isinstance(v,str) and v for v in values.values()) else None


# 6.7.1 (F63): one call records a message in a chat without hooks (memory_note_message).
EVENT_ID=re.compile(r'EVT-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
NOTE_REASON=('memory_note_message needs host_session_key: "cowork:" plus an ID for this chat, and no_change: true or '
             'false. To link the message to this chat\'s task pass task_run_id and context_generation (open the task '
             'first with memory_task_open); no_change true also needs a reason (at most 500 characters). event_id is '
             'optional: a fresh EVT-<uuid> for each new message, the same one only to send the same call again.')
NOTE_NAMESPACE=uuid.UUID('9c7f1e64-6f1d-4b8a-8d63-671f63a0be11')


def note_ids(event_id,step):
    """(request_id, operation_id) of one step of memory_note_message, fixed by the message's event ID,
    so the same call sent again replays each step instead of recording the message twice."""
    return (str(uuid.uuid5(NOTE_NAMESPACE,event_id+':'+step+':request')),
            str(uuid.uuid5(NOTE_NAMESPACE,event_id+':'+step+':operation')))


# 6.7.1 (F65): the connector's own background run of a project's chores. Only the dispatcher
# builds it (never a model-supplied call); its worker runs the approved engine's own kick.
BACKGROUND_OPERATION='background_chores'
BACKGROUND_DEADLINE_MS=120000


def background_request(operation):
    return {'deadline_ms':BACKGROUND_DEADLINE_MS,
            'reason':'cowork:'+(re.sub(r'[^A-Za-z0-9_.-]','_',operation)[:33] if isinstance(operation,str) and operation else 'call')}


def valid_background_request(request):
    return (type(request) is dict and set(request)=={'deadline_ms','reason'} and
            type(request['deadline_ms']) is int and request['deadline_ms']==BACKGROUND_DEADLINE_MS and
            type(request['reason']) is str and re.fullmatch(r'cowork:[A-Za-z0-9_.-]{1,33}',request['reason']) is not None)


# 7.6.0: a server that Codex started itself once took a codex: chat key here. This
# connection is Cowork's: another app's chat uses that app's own Project Memory connection.
HOST_KEY_REASON=('This connection serves Cowork chats: host_session_key starts with "cowork:". A Codex or Claude Code '
    'chat uses its own app\'s Project Memory connection.')
# 7.7.0: the same connector in its OpenClaw mode serves OpenClaw chats only; the capture notice names the key.
OPENCLAW_KEY_REASON=('This connection serves OpenClaw chats: use the host_session_key the capture notice names '
    '("openclaw:..."), with agent_id root.')
OPENCLAW_TURN_ON=('Turn on "OpenClaw may save without asking" for this project in Project Memory Setup '
                  '(OpenClaw saving), then prepare a fresh context.')
TRANSPORT_REASONS={'A typed API2 operation is required.','Only API2 requests are supported.',
    'The original API2 request UUID is required.','The original operation UUID is invalid.',
    'The request exceeds the transport allowance.',SEARCH_CHAT_REASON,SEARCH_SCOPE_REASON,NOTE_REASON,HOST_KEY_REASON,
    OPENCLAW_KEY_REASON}


OTHER_APPS=('codex:','claude-code:')


def foreign_chat(request):
    """True when a request names a chat of another app that has its own Project Memory connection (Codex, Claude
    Code). Other keys are left as they were."""
    key=request.get('host_session_key') if type(request) is dict else None
    return isinstance(key,str) and key.startswith(OTHER_APPS)


def not_openclaw_chat(request):
    """7.7.0: True when a request names a chat that is not OpenClaw's (OpenClaw's memory connection). A request that
    names no chat (discover, health) is left as it is."""
    key=request.get('host_session_key') if type(request) is dict else None
    return key is not None and not (isinstance(key,str) and key.startswith('openclaw:') and len(key)>len('openclaw:'))


def failure(code,request=None,*,unknown=False,reason=None):
    request=request if type(request) is dict else {}
    return {'api_version':2,'ok':False,'status':'cowork_transport_unavailable',
        'request_id':request.get('request_id') if identifier(request.get('request_id')) else None,
        'operation_id':request.get('operation_id') if identifier(request.get('operation_id')) else None,
        'commit_state':'unknown' if unknown else 'not_committed',
        'durable_committed':None if unknown else False,'continuity_committed':None if unknown else False,
        'retry_safe':False,'same_request_retry_safe':False,
        'error':{'code':code,'message':('The worker result is incomplete. Inspect the original operation before retrying.'
            if unknown else 'The host-side request was refused before engine execution.'+
            (' '+reason if reason in TRANSPORT_REASONS else '')),
            'retry_action':'inspect_same_operation' if unknown else 'review_configuration_or_request'},
        'data':{'mutation_ready':False,'recovery_complete':False,'current_input_confirmed':False,
                'native_host_qualified':False}}


def encode_result(result,request):
    try:
        if type(result) is not dict or type(result.get('ok')) is not bool:
            raise ValueError('Invalid engine reply.')
        raw=canonical(result).encode()
        if len(raw)>MAX_RESPONSE_BYTES:raise ValueError('Oversized reply.')
        return raw
    except (ValueError,TypeError,UnicodeError,RecursionError):
        out=failure('WORKER_REPLY_INCOMPLETE',request,unknown=True)
        if type(result) is dict:
            for key in ('commit_state','receipt_id','durable_committed','continuity_committed','replayed'):
                value=result.get(key)
                if type(value) in (bool,str) and (not isinstance(value,str) or len(value)<=100):out[key]=value
        return canonical(out).encode()
