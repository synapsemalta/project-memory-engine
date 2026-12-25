# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Transactional episode ledger primitives for exact-watch callers.

No database is opened here. The guarded hook/recovery caller owns the transaction
and owner/task locks. Persist reset reservations before invoking context_reset;
resume those same requests after a crash, then attach the matching receipt.
"""
import copy
import json


def canonical(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':'))


def _watch(conn,watch_key):
    row=conn.execute('SELECT * FROM pm65_watch WHERE watch_key=?',(watch_key,)).fetchone()
    if row is None:raise ValueError('Exact existing watch required.')
    columns=[d[0] for d in conn.execute('SELECT * FROM pm65_watch LIMIT 0').description]
    return dict(zip(columns,row))


def _transaction(conn):
    if not conn.in_transaction:raise ValueError('Caller transaction required.')


def read_cursor(conn,watch_key):
    watch=_watch(conn,watch_key)
    return json.loads(watch['state_json']).get('episode_cursor',{})


def recovery_episode(conn,watch_key,generation):
    """A later uncompleted attempt must not hide the last acknowledged reset."""
    _watch(conn,watch_key)
    row=conn.execute('SELECT episode_json,reset_request_json,reset_receipt_id,state FROM pm65_compaction_episodes WHERE watch_key=? AND reset_receipt_id IS NOT NULL ORDER BY seq DESC LIMIT 1',
                     (watch_key,)).fetchone()
    if row is None:return None
    request=json.loads(row[1]);episode=json.loads(row[0])
    previous=request.get('context_generation')
    if type(previous) is not int or previous<0:raise ValueError('Invalid acknowledged reset generation.')
    if previous+1!=generation:return None
    if episode.get('reset_receipt_id')!=row[2] or episode.get('state')!=row[3]:
        raise ValueError('Acknowledged episode metadata differs.')
    return episode


def pending_resets(conn,watch_key):
    _watch(conn,watch_key)
    rows=conn.execute("""SELECT episode_id,reset_operation_id,reset_request_json
        FROM pm65_compaction_episodes WHERE watch_key=? AND reset_receipt_id IS NULL
        AND state IN ('confirmed','recovering') ORDER BY seq LIMIT 2""",(watch_key,)).fetchall()
    # Normal callers settle one reservation before observing another event.
    # Two rows remain bounded and diagnose an interrupted older caller.
    return [{'episode_id':r[0],'operation_id':r[1],'request':json.loads(r[2]) if r[2] else None} for r in rows]


def persist(conn,watch_key,expected_cursor,decision,reset_requests,*,now_ms):
    _transaction(conn)
    watch=_watch(conn,watch_key);state=json.loads(watch['state_json'])
    if state.get('episode_cursor',{})!=expected_cursor:raise ValueError('Episode cursor changed; re-read under the owner lock.')
    cursor=decision['state']
    if cursor.get('watch_key')!=watch_key or cursor.get('format')!=1:raise ValueError('Foreign episode decision.')
    if set(reset_requests)!=set(decision['reset_episode_ids']):raise ValueError('Exact reset reservations required.')
    encoded=[]
    for episode in decision['episodes']:
        eid=episode['episode_id'];request=reset_requests.get(eid)
        if request is not None:
            for name in ('project_id','store_epoch','host_session_key','agent_id','task_run_id'):
                if request.get(name)!=watch[name]:raise ValueError('Reset owner differs: '+name)
            reason='host_restart' if episode['opened_by']=='SessionStartRestart' else 'compaction'
            if (request.get('operation_id')!=episode['reset_operation_id'] or
                request.get('reason')!=reason or type(request.get('observed_host_generation')) is not int or
                request['observed_host_generation']!=episode['seq'] or
                type(request.get('context_generation')) is not int or request['context_generation']<0 or
                type(request.get('previous_context_generation')) is not int or
                request.get('previous_context_generation')!=request['context_generation']):
                raise ValueError('Reset reservation does not match the episode.')
        row=conn.execute('SELECT watch_key,seq,reset_operation_id,reset_request_json,reset_receipt_id FROM pm65_compaction_episodes WHERE episode_id=?',(eid,)).fetchone()
        if row:
            if (row[0],row[1],row[2])!=(watch_key,episode['seq'],episode['reset_operation_id']):
                raise ValueError('Stored episode identity changed.')
            if request is not None and row[3] is not None and row[3]!=canonical(request):
                raise ValueError('A reset reservation is immutable.')
            episode=copy.deepcopy(episode);episode['reset_receipt_id']=row[4]
            request_json=row[3] if request is None else canonical(request)
        else:request_json=canonical(request) if request is not None else None
        encoded.append((episode,request_json))
    # Validate all rows before the first mutation; the caller can roll back all
    # writes on any subsequent SQLite failure or injected crash.
    for episode,request_json in encoded:
        conn.execute("""INSERT INTO pm65_compaction_episodes
            (episode_id,watch_key,seq,state,episode_json,reset_operation_id,
             reset_request_json,reset_receipt_id,created_ms,updated_ms) VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(episode_id) DO UPDATE SET state=excluded.state,
            episode_json=excluded.episode_json,reset_request_json=excluded.reset_request_json,
            updated_ms=excluded.updated_ms""",
            (episode['episode_id'],watch_key,episode['seq'],episode['state'],canonical(episode),
             episode['reset_operation_id'],request_json,episode.get('reset_receipt_id'),episode['first_signal_ms'],now_ms))
    state.update(episode_cursor=cursor,episode_pending=decision['episode_pending'],
                 recovery_due=decision['recovery_due'],reset_pending=bool(pending_resets(conn,watch_key)))
    transition=decision.get('request_transition')
    if transition=='overtaken':
        rows=conn.execute("""SELECT request_id FROM pm65_checkpoint_requests WHERE watch_key=?
            AND state IN ('requested','delivered','saved','overdue')""",(watch_key,)).fetchall()
        if rows:
            state['compaction_checkpoint_marker']={'request_id':rows[0][0],
                'last_verified_checkpoint':(state.get('last_verified') or {}).get('checkpoint_id'),
                'pre_occupancy':cursor['latest_episode'].get('pre_occupancy')}
        conn.execute("""UPDATE pm65_checkpoint_requests SET state='overtaken',updated_ms=?
            WHERE watch_key=? AND state IN ('requested','delivered','saved','overdue')""",(now_ms,watch_key))
    elif transition=='delivered':
        # A pending episode pauses delivery; it never discards a committed save.
        conn.execute("""UPDATE pm65_checkpoint_requests SET state='delivered',updated_ms=?
            WHERE watch_key=? AND state IN ('requested','delivered','overdue')""",(now_ms,watch_key))
    conn.execute('UPDATE pm65_watch SET state_json=?,updated_ms=? WHERE watch_key=?',(canonical(state),now_ms,watch_key))


def record_reset(conn,watch_key,episode_id,result,*,now_ms):
    _transaction(conn);watch=_watch(conn,watch_key)
    row=conn.execute("""SELECT reset_operation_id,reset_request_json,reset_receipt_id,episode_json
        FROM pm65_compaction_episodes WHERE watch_key=? AND episode_id=?""",(watch_key,episode_id)).fetchone()
    if row is None or row[1] is None:raise ValueError('No reserved reset for this watch.')
    request=json.loads(row[1])
    if (result.get('ok') is not True or result.get('commit_state')!='committed' or
        result.get('operation_id')!=row[0] or not isinstance(result.get('receipt_id'),str) or
        not result['receipt_id'] or result.get('project_id')!=watch['project_id'] or
        result.get('store_epoch')!=watch['store_epoch']):
        raise ValueError('No matching committed reset receipt.')
    data=result.get('data') or {}
    if (data.get('baseline_required') is not True or type(data.get('context_generation')) is not int or
        data['context_generation']!=request['context_generation']+1):
        raise ValueError('Reset generation differs from its reservation.')
    if row[2] is not None and row[2]!=result['receipt_id']:raise ValueError('Reset receipt changed.')
    if row[2] is not None:return  # An identical replay cannot regress later recovery.
    episode=json.loads(row[3]);episode.update(reset_receipt_id=result['receipt_id'],state='recovering')
    conn.execute("""UPDATE pm65_compaction_episodes SET state='recovering',
        reset_receipt_id=?,episode_json=?,updated_ms=? WHERE episode_id=?""",
        (result['receipt_id'],canonical(episode),now_ms,episode_id))
    state=json.loads(watch['state_json'])
    if state.get('episode_cursor',{}).get('latest_episode',{}).get('episode_id')==episode_id:
        state['episode_cursor']['latest_episode']=episode
    state['reset_pending']=bool(pending_resets(conn,watch_key))
    conn.execute('UPDATE pm65_watch SET state_json=?,updated_ms=? WHERE watch_key=?',(canonical(state),now_ms,watch_key))
