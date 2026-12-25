# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Validate recovery completion and atomically retain its one anchor marker."""
import copy
import json
from memory_v65_recovery_store import close,inspect


def candidate(operation,result):
    data=result.get('data') or {}
    return bool(operation in {'prepare_context','memory_changes'} and result.get('ok') is True and
        'request_manifest' in data and 'required' in data and
        data.get('context_prepared') is True and data.get('required_complete') is True and
        data.get('mutation_ready') is True and isinstance(data.get('context_id'),str))


def validate(control,result):
    """Caller owns the ordinary owner/task guards; repeat current predicates."""
    c,v,r=control.c,control.v,control.r;data=result['data'];cid=data['context_id']
    with c.connection(maintenance=True) as conn:
        task,_,_=control._read_task(conn)
        binding,payload=control._target(conn,control._bindings(conn),task)
        context=v.load_module('pm650_finish_context','memory_v62_context.py')
        ticket=context.validate_mutation_context(control,conn,task,binding,payload,cid,allow_pending_recovery_delivery=True)
        ref=control._ref(binding,payload,task['input_revision'])
        control.need(data.get('context_generation')==task['context_generation'] and
            control._json_equal(data.get('active_request_ref'),ref),
            'STALE_REQUEST','Recovery result no longer matches the current request.')
        proof={'context_id':cid,'context_generation':task['context_generation'],
            'active_request_ref':copy.deepcopy(ref),'required_set_hash':ticket['required_set_hash'],
            'validation':'current_context_ticket_and_input_revalidated'}
        delivery=v.strict_loads(ticket['continuity_observation_json']).get('recovery_delivery') or {}
        if delivery.get('accounting_ended') is True:
            proof['delivery_id']=delivery['delivery_id']
        return proof


def check_episode(conn,key,recovery_id,generation,*,allow_ended=False):
    budget=inspect(conn,key,recovery_id,generation)
    if budget['state']!='open' and not (allow_ended and budget['state']=='ended'):
        raise ValueError('An open recovery or explicitly ended accounting phase is required.')
    row=conn.execute('SELECT state_json,task_run_id,store_epoch FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()
    state=json.loads(row[0]);cursor=state.get('episode_cursor') or {};latest=cursor.get('latest_episode') or {}
    if budget['state']=='ended':
        marker=state.get('recovery_accounting_end') or {}
        if (marker.get('state')!='ended' or marker.get('recovery_id')!=recovery_id or
                marker.get('episode_id')!=budget['episode_id'] or marker.get('context_generation')!=generation):
            raise ValueError('Exact explicit-end marker required before post-end preparation.')
        receipt=conn.execute("SELECT result_json FROM pm_continuity_receipts WHERE receipt_id=? AND operation_id=? AND operation_type='recovery_end' AND task_run_id=? AND store_epoch=?",
                             (marker.get('receipt_id'),marker.get('operation_id'),row[1],row[2])).fetchone()
        result=json.loads(receipt[0]).get('data',{}) if receipt is not None else {}
        if (result.get('recovery_id')!=recovery_id or result.get('context_generation')!=generation
                or result.get('accounting_ended') is not True):
            raise ValueError('The explicit-end receipt must match this recovery.')
    if state.get('episode_pending') or state.get('reset_pending'):
        raise ValueError('A pending compaction/reset must resolve before recovery closes.')
    episode=conn.execute('SELECT episode_json,state,reset_receipt_id FROM pm65_compaction_episodes WHERE watch_key=? AND episode_id=?',
                         (key,budget['episode_id'])).fetchone()
    if episode is None or episode[1]!='recovering' or not episode[2]:
        raise ValueError('The acknowledged recovering episode is required.')
    if latest.get('episode_id')!=budget['episode_id'] and latest.get('state') not in {'not_completed','blocked'}:
        raise ValueError('A newer compaction episode must recover first.')
    return state,json.loads(episode[0]),budget


def time_out_stalled(conn,key,state,generation,*,now_ms,limit_ms):
    """6.6.0: a recovery with no AI recovery read for `limit_ms` is closed.

    While recovery is due the chat's bookmarks stay paused and every hook repeats
    the recovery notice. A stalled one would do that forever. Closing it resumes
    scheduling only: the task still needs a fresh prepared context before any
    memory write (baseline_required is untouched), and nothing is marked recovered.
    Updates `state` in place; the caller persists it in this transaction.
    """
    if not state.get('recovery_due') or limit_ms<=0:return None
    from memory_v65_episode_store import recovery_episode
    episode=recovery_episode(conn,key,generation)
    if episode is None or episode.get('state')!='recovering':return None
    ledger=conn.execute("SELECT recovery_id,created_ms FROM pm65_recovery_ledger WHERE watch_key=? AND episode_id=? AND state='open'",
                        (key,episode['episode_id'])).fetchone()
    last=episode.get('confirmed_ms') or episode.get('updated_ms') or 0
    if ledger is not None:
        # Hook cards repeat on their own; only the AI's own recovery reads count as progress.
        read=conn.execute("SELECT MAX(updated_ms) FROM pm65_recovery_deliveries WHERE recovery_id=? AND kind='tool'",
                          (ledger[0],)).fetchone()[0]
        last=max(last,ledger[1],read or 0)
    if now_ms-last<limit_ms:return None
    if ledger is not None:
        close(conn,key,ledger[0],generation,reason='ended',now_ms=now_ms,preserve_uncertain=True,
              evidence={'reason':'stalled_recovery_timed_out','explicit_accounting_end':False,'idle_ms':now_ms-last})
    episode.update(state='not_completed',closed_ms=now_ms,updated_ms=now_ms,timed_out_ms=now_ms)
    encoded=json.dumps(episode,sort_keys=True,separators=(',',':'),ensure_ascii=False)
    conn.execute("UPDATE pm65_compaction_episodes SET state='not_completed',episode_json=?,updated_ms=? WHERE episode_id=?",
                 (encoded,now_ms,episode['episode_id']))
    cursor=state.get('episode_cursor') or {}
    cursor['recovery_due']=False
    if (cursor.get('latest_episode') or {}).get('episode_id')==episode['episode_id']:
        cursor['latest_episode']=copy.deepcopy(episode)
    state['recovery_due']=False
    state['recovery_timed_out']={'episode_id':episode['episode_id'],'recovery_id':ledger[0] if ledger else None,
        'context_generation':generation,'timed_out_ms':now_ms,'idle_minutes':(now_ms-last)//60000}
    return state['recovery_timed_out']


def finish(conn,key,recovery_id,generation,evidence,*,now_ms,allow_ended=False):
    if not conn.in_transaction:raise ValueError('Caller transaction required.')
    state,episode,budget=check_episode(conn,key,recovery_id,generation,allow_ended=allow_ended)
    if evidence.get('context_generation')!=generation or evidence.get('validation')!='current_context_ticket_and_input_revalidated':
        raise ValueError('Exact validated context evidence required.')
    if budget['state']=='ended':
        row=conn.execute('SELECT close_evidence_json FROM pm65_recovery_ledger WHERE recovery_id=?',(recovery_id,)).fetchone()
        historical=json.loads(row[0]);historical['prepared_after_end']=evidence
        encoded=json.dumps(historical,sort_keys=True,separators=(',',':'),ensure_ascii=False)
        if len(encoded.encode())>2048:raise ValueError('Post-end closure evidence exceeds its bound.')
        conn.execute('UPDATE pm65_recovery_ledger SET close_evidence_json=?,updated_ms=? WHERE recovery_id=?',
                     (encoded,now_ms,recovery_id))
    else:
        close(conn,key,recovery_id,generation,reason='prepared',evidence=evidence,
              preserve_uncertain=True,now_ms=now_ms)
    episode.update(state='recovered',closed_ms=now_ms,updated_ms=now_ms)
    encoded=json.dumps(episode,sort_keys=True,separators=(',',':'),ensure_ascii=False)
    conn.execute("UPDATE pm65_compaction_episodes SET state='recovered',episode_json=?,updated_ms=? WHERE episode_id=?",
                 (encoded,now_ms,episode['episode_id']))
    cursor=state['episode_cursor'];cursor['recovery_due']=False
    if cursor.get('latest_episode',{}).get('episode_id')==episode['episode_id']:
        cursor['latest_episode']=copy.deepcopy(episode)
    state['recovery_due']=False
    if budget['state']=='ended':
        state['recovery_accounting_end'].update(state='prepared_after_end',context_id=evidence['context_id'])
    state['post_recovery_anchor']={'episode_id':episode['episode_id'],'recovery_id':recovery_id,
        'context_generation':generation,'context_id':evidence['context_id'],
        'active_request_ref':copy.deepcopy(evidence['active_request_ref']),
        'state':'pending','queued_ms':now_ms}
    conn.execute('UPDATE pm65_watch SET state_json=?,updated_ms=? WHERE watch_key=?',
        (json.dumps(state,sort_keys=True,separators=(',',':'),ensure_ascii=False),now_ms,key))
