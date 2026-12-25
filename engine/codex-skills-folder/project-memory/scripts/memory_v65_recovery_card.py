# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Accounted hook card, authorized only by a private command-path capability."""

from memory_v65_features import feature_enabled
import copy
import json
from dataclasses import dataclass
from typing import Optional
import uuid
from memory_v65_recovery_budget import Allowance,RecoveryBudgetExceeded,payload_limit
from memory_v65_recovery_store import account,open_recovery,reserve,update_allowance
from memory_v65_lifecycle import locked
from memory_v65_watch import watch_key


@dataclass(frozen=True)
class HookCard:
    project_id: str
    store_epoch: str
    host_session_key: str
    agent_id: str
    task_run_id: str
    episode_id: str
    event_id: str
    pending_input_event_id: Optional[str] = None


def input_notice(event_id):
    return ('PROJECT MEMORY CAPTURE REQUIRED\nPending input notice '+event_id+
        '. Inspect the complete pending set and capture or classify the actual instructions '
        'before dependent memory writes. Leave notices pending for read-only work.\n')


def _notices(control,state,recovery_id):
    value=state.get('recovery_input_notices')
    if value is None:return []
    control.need(type(value) is dict and set(value)=={'recovery_id','event_ids'} and
        type(value['event_ids']) is list and len(value['event_ids'])<=64 and
        len(set(value['event_ids']))==len(value['event_ids']),
        'RECOVERY_REQUIRED','Invalid recovery input-notice bookkeeping.')
    for event_id in value['event_ids']:control.f._event_id(event_id)
    if value['recovery_id']!=recovery_id:return []
    return list(value['event_ids'])


def lease_line(lease,task_run_id):
    """The task lease as this run can act on it after compaction (ids only)."""
    if not lease or not lease.get('fence'):return ''
    fence=str(lease['fence']);owner=lease.get('owner_task_run_id')
    if owner==task_run_id:return 'Task lease: yours, fence '+fence+'.\n'       # 8.3.0: also when its time ran out
    if owner is None or not lease.get('live'):
        return ('Task lease: '+('released' if owner is None else 'expired')+', fence '+fence+'; claim (expected_fence='+fence+
                ', expected_owner_task_run_id='+('null' if owner is None else owner)+') before capture/saves.\n')
    return 'Task lease: another run holds it; writes stay fenced.\n'


def render(request,checkpoint,maximum_bytes,*,pending_event_id=None,active_request_ref=None,lease=None):
    """Never truncate a next action and pretend it is complete."""
    prefix=('PROJECT MEMORY RECOVERY\n'
        'Project '+request['project_id']+'; epoch '+request['store_epoch']+'\n'
        'Chat '+request['host_session_key']+'; agent '+request['agent_id']+'\n'
        'Task '+request['task_run_id']+'; generation '+str(request['context_generation'])+'\n'
        'Episode '+request['episode_id']+'\n'
        'Checkpoint '+str(checkpoint.get('checkpoint_id'))+'; SHA256 '+str(checkpoint.get('payload_sha256'))+'\n')
    if active_request_ref is not None:
        prefix+='Active request: '+json.dumps(active_request_ref,sort_keys=True,separators=(',',':'))+'\n'
        suffix=('\nInput unchanged: memory_prepare_context once, before other reads, with this active_request_ref/task/generation, '
            'query=<task words>, input_mode=current_request, response_format=compact, max_records=0. '
            'Capture pending input first; then take revisions from its persisted_operation_result. '
            'On refusal, only do what it names; no read retries. This card grants no write authority.')
    else:
        suffix=('\nNo selected request reference is available. Inspect the exact pending input and binding; '
            'do not guess a request reference. memory_recovery_package provides provisional inspection only. '
            'This card grants no write authority.')
    action=(checkpoint.get('working_details') or {}).get('exact_next_action')
    # A next action saved before the request was revised is not offered as the next step.
    # 6.6.4: without one the card says so plainly (it read as a fault: "CARD INCOMPLETE").
    complete=(checkpoint.get('support_eligible') is True and not checkpoint.get('intent_revised_since_checkpoint')
              and isinstance(action,str))
    middle='Next action (provisional): '+action if complete else 'No saved next action (request complete or changed); inspect pending input and the package.'
    prefix+=lease_line(lease,request['task_run_id'])
    prefix=(input_notice(pending_event_id) if pending_event_id else '')+prefix
    text=prefix+middle+suffix
    if len(text.encode('utf-8'))>maximum_bytes and complete:
        complete=False;middle='CARD INCOMPLETE: next action continues in the complete recovery read.'
        text=prefix+middle+suffix
    if len(text.encode('utf-8'))>maximum_bytes:
        raise RecoveryBudgetExceeded(minimum_required_bytes=len(text.encode('utf-8'))+200,
                                    remaining_bytes=maximum_bytes+200,reason='card_core_does_not_fit')
    return text,complete


def invoke(control,response):
    from memory_v65_recovery_package import observed_allowance
    c,v,r=control.c,control.v,control.r;origin=getattr(c,'pm65_hook_card',None)
    control.need(isinstance(origin,HookCard) and all(getattr(origin,k)==r[k] for k in (
        'project_id','store_epoch','host_session_key','agent_id','task_run_id','episode_id')),
        'OWNER_MISMATCH','A private exact command-path card capability is required.')
    if origin.pending_input_event_id is not None:control.f._event_id(origin.pending_input_event_id)
    key=watch_key(control);generation=r['context_generation'];eid=r['episode_id']
    with control.f._guard(c.directory/'runtime/coordination'/('recovery-delivery-'+key)):
        with locked(control):
            with c.connection(maintenance=True) as conn:control._read_task(conn)
            with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                c._assert_continuity(conn);conn.pm_authorized=True
                state=v.strict_loads(conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()[0])
                current=observed_allowance(state,eid,c.now(),core=c)
                budget=open_recovery(conn,key,eid,generation,current,now_ms=c.now());rid=budget['recovery_id']
                if budget['state']!='open':
                    response['data'].update(card_message=None,card_status='recovery_closed');return response
                did=str(uuid.uuid5(uuid.NAMESPACE_URL,'pm650-hook-card:'+rid))
                old=conn.execute('SELECT state FROM pm65_recovery_deliveries WHERE delivery_id=?',(did,)).fetchone()
                seen=_notices(control,state,rid)
                if old is not None and (origin.pending_input_event_id is None or origin.pending_input_event_id in seen):
                    response['data'].update(card_message=None,card_status='already_'+old[0],card_delivery_id=did)
                    return response
                budget=update_allowance(conn,key,rid,generation,current,
                    expected_revision=budget['allowance_revision'],now_ms=c.now())
                limit=payload_limit(Allowance(**budget['allowance']),budget['charged_bytes'],budget['reserved_bytes'],kind='card')
        snapshot,signature=control._inspection();cp=snapshot.get('checkpoint') or {}
        pending=origin.pending_input_event_id if origin.pending_input_event_id in snapshot.get('pending_event_ids',[]) else None
        notice_only=old is not None
        if notice_only:
            if pending is None:
                response['data'].update(card_message=None,card_status='already_'+old[0],card_delivery_id=did)
                return response
            did=str(uuid.uuid5(uuid.NAMESPACE_URL,'pm650-hook-input-notice:'+rid+':'+pending))
            with locked(control):
                with c.connection(plane='continuity',maintenance=True) as conn:
                    c._assert_continuity(conn)
                    prior=conn.execute('SELECT state FROM pm65_recovery_deliveries WHERE delivery_id=?',(did,)).fetchone()
            if prior is not None:
                response['data'].update(card_message=None,card_status='already_'+old[0],
                    notice_status='already_'+prior[0],notice_delivery_id=did)
                return response
            text=input_notice(pending);complete=False;refs=[]
            if len(text.encode())>limit:
                raise RecoveryBudgetExceeded(minimum_required_bytes=len(text.encode())+200,
                    remaining_bytes=limit+200,reason='input_notice_does_not_fit')
        else:
            selected=snapshot.get('selected_request') or {}
            with c.connection(maintenance=True) as conn:
                row=(conn.execute('SELECT l.fence,l.owner_task_run_id,l.expires_at_ms FROM pm_leases l JOIN pm_task_runs t '
                    'ON t.task_id=l.task_id WHERE t.task_run_id=?',(r['task_run_id'],)).fetchone()
                    if v.table_exists(conn,'pm_leases') else None)
            lease=None if row is None else {'fence':row[0],'owner_task_run_id':row[1],
                'live':row[2] is not None and row[2]>c.now()}
            text,complete=render(r,cp,limit,pending_event_id=pending,active_request_ref=selected.get('ref'),lease=lease)
            refs=[control._ref_field(cp,'exact_next_action',cp['working_details']['exact_next_action'])] if complete else []
        c.fault('pm65_card_composed',recovery_id=rid,delivery_id=did)
        fresh,latest=control._inspection()
        control.need(signature==latest and fresh.get('checkpoint')==cp,'STALE_DURING_RECOVERY','Input or checkpoint changed while building the card.')
        with locked(control):
            with c.connection(maintenance=True) as conn:control._read_task(conn)
            with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                c._assert_continuity(conn);conn.pm_authorized=True
                reserve(conn,key,rid,generation,did,'hook_input_notice' if notice_only else 'hook_recovery_card',kind='card',
                        payload_bytes=len(text.encode('utf-8')),now_ms=c.now())
        c.fault('pm65_card_reserved',recovery_id=rid,delivery_id=did)
        with locked(control):
            with c.connection(maintenance=True) as conn:control._read_task(conn)
            with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                c._assert_continuity(conn);conn.pm_authorized=True
                account(conn,key,rid,generation,did,text,content_refs=refs,now_ms=c.now())
                if pending:
                    state=v.strict_loads(conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()[0])
                    notices=_notices(control,state,rid)
                    if pending not in notices:notices.append(pending)
                    state['recovery_input_notices']={'recovery_id':rid,'event_ids':notices[-64:]}
                    conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?',(v.canonical(state),key))
        c.fault('pm65_card_accounted',recovery_id=rid,delivery_id=did)
        response['status']='recovery_input_notice' if notice_only else 'recovery_card'
        response['data'].update(card_message=text,card_complete=complete,
            card_status='input_notice_accounted' if notice_only else 'accounted_before_output',
            card_delivery_id=did,recovery_id=rid,card_payload_bytes=len(text.encode('utf-8')),
            card_framing_bytes=200,card_contains_input_notice=pending is not None,host_delivery_confirmed=False)
        response.update(commit_state='committed',continuity_committed=True,retry_safe=False)
        return response


def for_hook(control,lifecycle):
    """Only the command front door can request a model-visible card."""
    from memory_v65_capabilities import command_path_origin
    c,r=control.c,control.r;raw=c.L.read_config_block(str(c.directory),'continuity')
    if not feature_enabled(c, 'v65_recovery_enabled', raw):return lifecycle
    if not lifecycle.get('recovery_due'):return lifecycle
    lifecycle=copy.deepcopy(lifecycle);lifecycle['message']=None
    ended=lifecycle.get('recovery_accounting_end') or {}
    episode=lifecycle.get('recovery_episode') or {}
    if (ended.get('state')=='ended' and ended.get('context_generation')==lifecycle['context_generation']
            and ended.get('episode_id')==episode.get('episode_id')):
        lifecycle['recovery_card']={'card_status':'accounting_ended','recovery_id':ended['recovery_id']}
        return lifecycle
    lifecycle['recovery_output_managed']=True
    event=r['v65_event'];allowed=event['event'] in {'PostToolUse','PostToolBatch','UserPromptSubmit'} or (
        event['event']=='SessionStart' and event.get('source') in {'compact','startup','resume','clear','fork'})
    if not allowed or not command_path_origin(control,event):return lifecycle
    if lifecycle.get('episode_pending') or lifecycle.get('reset_pending'):return lifecycle
    episode=lifecycle.get('recovery_episode') or {}
    if not episode.get('reset_receipt_id'):return lifecycle
    keys=('project_id','store_epoch','host_session_key','agent_id','task_run_id')
    request={k:r[k] for k in keys}
    request.update(api_version=2,request_id=str(uuid.uuid4()),
        context_generation=lifecycle['context_generation'],episode_id=episode['episode_id'])
    notice=getattr(control,'prompt_notice',None) if event['event']=='UserPromptSubmit' else None
    pending_event_id=(notice or {}).get('data',{}).get('event_id')
    # A local operation ID is only an internal invocation reference. The card is
    # deduplicated by recovery episode, never by an invented host event identity.
    origin=HookCard(**{k:r[k] for k in keys},episode_id=episode['episode_id'],event_id=r.get('event_id') or r['operation_id'],
        pending_input_event_id=pending_event_id)
    result=control._child('recovery_package',request,recovery_card=origin);control.delegated=None
    data=result.get('data',{});lifecycle['message']=data.get('card_message') if result.get('ok') else None
    lifecycle['recovery_card']={k:value for k,value in data.items() if k.startswith(('card_','notice_')) and k!='card_message'}
    if not result.get('ok'):lifecycle['recovery_card']['error']=(result.get('error') or {}).get('code')
    # Keep failures and uncertain reservations inspectable at the next entry
    # point, even when no model-visible text can fit the remaining allowance.
    with locked(control):
        with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
            c._assert_continuity(conn);conn.pm_authorized=True;key=watch_key(control)
            state=control.v.strict_loads(conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()[0])
            latest=state.get('episode_cursor',{}).get('latest_episode') or {}
            if latest.get('episode_id')==episode['episode_id']:
                state['recovery_card']={**lifecycle['recovery_card'],'episode_id':episode['episode_id'],
                    'context_generation':lifecycle['context_generation'],'host_delivery_confirmed':False}
                conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?',(control.v.canonical(state),key))
    return lifecycle
