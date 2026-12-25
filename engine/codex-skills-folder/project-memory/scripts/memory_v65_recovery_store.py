# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Transaction-owned recovery accounting for guarded exact-task callers.

No database, authority context or host connection is opened here. Callers own
the existing task/owner locks and a continuity write transaction. An accounted
reply is conservatively charged before attempted delivery; it is not proof that
the host received it. This ledger never clears baseline_required/recovery_due.
"""
import dataclasses
import hashlib
import json
import re
import uuid
from memory_v65_recovery_budget import (
    Allowance, RecoveryBudgetExceeded, allowance, charge, no_meter_core_allowance,
    overhead, payload_limit, remaining, utf8_bytes, capped, card_limit, DIAGNOSTIC_MESSAGE,DIAGNOSTIC_RETRY,
    PENDING_CONTROL_MESSAGE, PENDING_CONTROL_RETRY, WAY_OUT_MESSAGE, WAY_OUT_RETRY, CAPTURE_PENDING_MESSAGE,
    CAPTURE_PENDING_RETRY, DELIVERY_REASONS, DELIVERY_RETRY)


def canonical(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':'))


def _uuid_text(value):
    """True for a canonical lowercase UUID string (a recovery episode ID)."""
    try:return type(value) is str and str(uuid.UUID(value))==value
    except (ValueError,TypeError,AttributeError):return False


def _hash(value):return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def _int(value,name):
    if type(value) is not int or value<0:raise ValueError(name+' must be a nonnegative integer.')


def _text(value,name,limit=256):
    if not isinstance(value,str) or not value or len(value.encode('utf-8'))>limit or any(ord(c)<32 for c in value):
        raise ValueError('Invalid '+name+'.')


def _tx(conn):
    if not conn.in_transaction:raise ValueError('Caller transaction required.')


def _one(conn,sql,args):
    cur=conn.execute(sql,args);row=cur.fetchone()
    return dict(zip((x[0] for x in cur.description),row)) if row is not None else None


def _framing_table(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pm65_recovery_framing'").fetchone() is not None


def _record_framing(conn,delivery_id,kind,framing):
    """Add custom framing without rewriting the legacy 200/600-byte column."""
    if framing==overhead(kind):return
    if kind!='tool' or type(framing) is not int or not 600 <= framing <= 65536:
        raise ValueError('Invalid configured delivery framing.')
    conn.execute('INSERT INTO pm65_recovery_framing(delivery_id,framing_bytes) VALUES(?,?)',
                 (delivery_id,framing))


def _checked_allowance(value):
    if not isinstance(value,Allowance):raise ValueError('Calculated allowance required.')
    if value.basis=='fresh_occupancy':
        expected=allowance(value.capacity_tokens,value.occupancy_tokens,
                           occupancy_fresh=True,meter_available=True,policy=value.policy)
    else:
        expected=allowance(value.capacity_tokens,meter_available=value.meter_available,policy=value.policy)
        if value.basis=='unverified_no_meter_core':expected=no_meter_core_allowance(expected)
    if dataclasses.asdict(value)!=dataclasses.asdict(expected):
        raise ValueError('Allowance does not match its capacity and observation policy.')
    return value


def _allow(row):
    try:return _checked_allowance(Allowance(**json.loads(row['allowance_json'])))
    except (TypeError,KeyError,json.JSONDecodeError) as error:
        raise ValueError('Invalid saved recovery allowance.') from error


def _load(conn,watch_key,recovery_id,generation,*,open_only=True,prepared_ref=None):
    _int(generation,'generation')
    row=_one(conn,'SELECT * FROM pm65_recovery_ledger WHERE recovery_id=?',(recovery_id,))
    if row is None or row['watch_key']!=watch_key or row['context_generation']!=generation:
        raise ValueError('Recovery belongs to a different watch or generation.')
    if prepared_ref is not None:
        from memory_v65_recovery_tag import prepared
        prepared(conn,row,prepared_ref)
    elif open_only and row['state']!='open':raise ValueError('Recovery is closed; old content references are invalid.')
    _allow(row)
    framed=_framing_table(conn)
    join=' LEFT JOIN pm65_recovery_framing f ON f.delivery_id=d.delivery_id' if framed else ''
    amount='COALESCE(f.framing_bytes,d.overhead_bytes)' if framed else 'd.overhead_bytes'
    if framed and conn.execute('''SELECT 1 FROM pm65_recovery_deliveries d
        JOIN pm65_recovery_framing f ON f.delivery_id=d.delivery_id
        WHERE d.recovery_id=? AND (d.kind!='tool' OR d.overhead_bytes!=600) LIMIT 1''',(recovery_id,)).fetchone():
        raise ValueError('Configured framing belongs to an incompatible delivery.')
    totals=conn.execute("SELECT COALESCE(SUM(CASE WHEN d.state='accounted' THEN d.payload_bytes+"+amount+
        " ELSE 0 END),0),COALESCE(SUM(CASE WHEN d.state='reserved' THEN d.payload_limit+"+amount+
        " ELSE 0 END),0) FROM pm65_recovery_deliveries d"+join+" WHERE d.recovery_id=?",(recovery_id,)).fetchone()
    if tuple(totals)!=(row['charged_bytes'],row['reserved_bytes']):
        raise ValueError('Recovery totals disagree with their delivery reservations.')
    return row


def _view(row):
    current=_allow(row)
    return {k:row[k] for k in ('recovery_id','watch_key','episode_id','context_generation','state',
        'allowance_revision','charged_bytes','reserved_bytes','core_fallback_used')} | {
        'allowance':dataclasses.asdict(current),
        'remaining_bytes':remaining(current,row['charged_bytes'],row['reserved_bytes']),
        'overdrawn_bytes':max(0,row['charged_bytes']+row['reserved_bytes']-current.max_bytes),
        'host_delivery_confirmed':False,'mutation_ready':False}


def inspect(conn,watch_key,recovery_id,generation):
    return _view(_load(conn,watch_key,recovery_id,generation,open_only=False))


def open_recovery(conn,watch_key,episode_id,generation,current,*,now_ms):
    _tx(conn);_int(now_ms,'now_ms');_int(generation,'generation');_checked_allowance(current)
    if current.basis=='unverified_no_meter_core':raise ValueError('Open with observed allowance; request fallback separately.')
    watch=_one(conn,'SELECT * FROM pm65_watch WHERE watch_key=?',(watch_key,))
    episode=_one(conn,'SELECT * FROM pm65_compaction_episodes WHERE episode_id=?',(episode_id,))
    if watch is None or episode is None or episode['watch_key']!=watch_key or not episode['reset_receipt_id']:
        raise ValueError('Exact episode with an acknowledged reset receipt required.')
    request=json.loads(episode['reset_request_json'] or '{}')
    if (any(request.get(k)!=watch[k] for k in ('project_id','store_epoch','host_session_key','agent_id','task_run_id'))
            or type(request.get('context_generation')) is not int or request['context_generation']+1!=generation
            or request.get('operation_id')!=episode['reset_operation_id']):
        raise ValueError('Recovery generation or owner differs from the recorded reset.')
    rid='REC-'+str(uuid.uuid5(uuid.NAMESPACE_URL,'pm650-recovery:'+canonical([
        watch['project_id'],watch['store_epoch'],watch_key,episode_id,generation])))
    previous=_one(conn,'SELECT * FROM pm65_recovery_ledger WHERE episode_id=?',(episode_id,))
    if previous is not None:
        if previous['recovery_id']!=rid:raise ValueError('Existing recovery identity differs.')
        return inspect(conn,watch_key,rid,generation)
    latest=conn.execute('SELECT MAX(seq) FROM pm65_compaction_episodes WHERE watch_key=? AND reset_receipt_id IS NOT NULL',(watch_key,)).fetchone()[0]
    if episode['state']!='recovering' or episode['seq']!=latest:
        raise ValueError('Only the latest recovering episode can open a recovery.')
    old=conn.execute("SELECT context_generation FROM pm65_recovery_ledger WHERE watch_key=? AND state='open'",(watch_key,)).fetchone()
    if old is not None and old[0]>=generation:raise ValueError('Recovery generation did not advance.')
    conn.execute("UPDATE pm65_recovery_ledger SET state='superseded',updated_ms=? WHERE watch_key=? AND state IN ('open','prepared')",(now_ms,watch_key))
    conn.execute("""INSERT INTO pm65_recovery_ledger
        (recovery_id,watch_key,episode_id,context_generation,state,allowance_json,allowance_revision,
         charged_bytes,reserved_bytes,core_fallback_used,created_ms,updated_ms)
        VALUES(?,?,?,?,'open',?,0,0,0,0,?,?)""",
        (rid,watch_key,episode_id,generation,canonical(dataclasses.asdict(current)),now_ms,now_ms))
    return inspect(conn,watch_key,rid,generation)


def update_allowance(conn,watch_key,recovery_id,generation,current,*,expected_revision,now_ms,prepared_ref=None):
    _tx(conn);_int(now_ms,'now_ms');_int(expected_revision,'expected_revision');_checked_allowance(current)
    row=_load(conn,watch_key,recovery_id,generation,prepared_ref=prepared_ref)
    if row['allowance_revision']!=expected_revision:raise ValueError('Allowance changed; inspect its current revision.')
    if current.basis=='unverified_no_meter_core':
        raise ValueError('Use the one-time fallback operation, not an observation update.')
    previous=_allow(row)
    if row['core_fallback_used'] and current.basis!='fresh_occupancy':
        # A parser becoming available is not fresh post-episode occupancy.
        # Keep this ceiling across repeated stale/unavailable transitions; the
        # basis may change, but that must never refill a one-time fallback.
        if not current.meter_available:current=no_meter_core_allowance(current)
        current=capped(current,previous.max_bytes)
    if prepared_ref is not None:
        current=capped(current,previous.max_bytes)
    encoded=canonical(dataclasses.asdict(current))
    if encoded==row['allowance_json']:return _view(row)
    conn.execute('UPDATE pm65_recovery_ledger SET allowance_json=?,allowance_revision=allowance_revision+1,updated_ms=? WHERE recovery_id=?',
                 (encoded,now_ms,recovery_id))
    return inspect(conn,watch_key,recovery_id,generation)


def request_core_fallback(conn,watch_key,recovery_id,generation,*,now_ms):
    _tx(conn);_int(now_ms,'now_ms');row=_load(conn,watch_key,recovery_id,generation)
    if row['core_fallback_used']:raise ValueError('The one-time no-meter core fallback was already requested.')
    current=no_meter_core_allowance(_allow(row))
    conn.execute('''UPDATE pm65_recovery_ledger SET allowance_json=?,allowance_revision=allowance_revision+1,
        core_fallback_used=1,updated_ms=? WHERE recovery_id=?''',
        (canonical(dataclasses.asdict(current)),now_ms,recovery_id))
    return inspect(conn,watch_key,recovery_id,generation)


def _delivery(conn,recovery_id,delivery_id):
    row=_one(conn,'SELECT * FROM pm65_recovery_deliveries WHERE delivery_id=?',(delivery_id,))
    if row is not None and row['recovery_id']!=recovery_id:raise ValueError('Delivery belongs to another recovery.')
    if row is not None and _framing_table(conn):
        recorded=conn.execute('SELECT framing_bytes FROM pm65_recovery_framing WHERE delivery_id=?',(delivery_id,)).fetchone()
        if recorded is not None:row['overhead_bytes']=recorded[0]
    return row


def _floor_room(row,floor):
    """7.5.0: what a complete baseline may still use under the must-have floor (bytes, framing included)."""
    _int(floor,'overdraw_ceiling')
    return max(0,floor-row['charged_bytes']-row['reserved_bytes'])


def reserve(conn,watch_key,recovery_id,generation,delivery_id,operation,*,kind,payload_bytes,now_ms,prepared_ref=None,
            overdraw_ceiling=None):
    """Reserve an exact upper limit before running the read or constructing a card.

    7.5.0: overdraw_ceiling (the must-have floor, given only for a complete baseline without a fresh reading of
    the chat's size) lets this one tool delivery use room past a smaller allowance, up to that total. Its bytes
    are charged like any other, so the overdraw stays visible (overdrawn_bytes) and leaves no further room; the
    saved allowance is unchanged, so an older engine reads the ledger as before."""
    _tx(conn);_int(now_ms,'now_ms');_int(payload_bytes,'payload_bytes')
    _text(delivery_id,'delivery_id');_text(operation,'operation',64)
    row=_load(conn,watch_key,recovery_id,generation,prepared_ref=prepared_ref);current=_allow(row)
    framing=overhead(kind,current)
    old=_delivery(conn,recovery_id,delivery_id)
    if old is not None:
        if (old['operation'],old['kind'],old['payload_limit'])!=(operation,kind,payload_bytes):
            raise ValueError('Delivery identity was reused for changed content limits.')
        if old['state']!='reserved':raise ValueError('Delivery is already settled; a new send needs a new reservation.')
        return {'delivery_id':delivery_id,'payload_limit':payload_bytes,'replayed_reservation':True}
    if overdraw_ceiling is not None:
        if kind!='tool' or prepared_ref is not None:raise ValueError('Only a complete baseline may use the must-have floor.')
        available=_floor_room(row,overdraw_ceiling)
        if payload_bytes+framing>available:
            raise RecoveryBudgetExceeded(minimum_required_bytes=payload_bytes+framing,remaining_bytes=available,
                                         reason='must_have_floor')
    else:
        available=remaining(current,row['charged_bytes'],row['reserved_bytes'])
    if overdraw_ceiling is None and (payload_bytes>payload_limit(current,row['charged_bytes'],row['reserved_bytes'],kind=kind)
                                     or payload_bytes+framing>available):
        raise RecoveryBudgetExceeded(minimum_required_bytes=payload_bytes+framing,remaining_bytes=available,
                                     reason='limited_space' if current.basis=='fresh_occupancy' else current.basis)
    conn.execute("""INSERT INTO pm65_recovery_deliveries
        (delivery_id,recovery_id,operation,kind,state,payload_limit,overhead_bytes,created_ms,updated_ms)
        VALUES(?,?,?,?,'reserved',?,?,?,?)""",
        (delivery_id,recovery_id,operation,kind,payload_bytes,overhead(kind),now_ms,now_ms))
    _record_framing(conn,delivery_id,kind,framing)
    conn.execute('UPDATE pm65_recovery_ledger SET reserved_bytes=reserved_bytes+?,updated_ms=? WHERE recovery_id=?',
                 (payload_bytes+framing,now_ms,recovery_id))
    return {'delivery_id':delivery_id,'payload_limit':payload_bytes,'replayed_reservation':False}


def _references(values):
    if type(values) is not list or len(values)>64:raise ValueError('At most 64 exact content references per delivery.')
    checked=[]
    for ref in values:
        if type(ref) is not dict:raise ValueError('Structured content reference required.')
        kind=ref.get('kind')
        required={'record':{'kind','record_kind','id','version','sha256'},
                  'record_content':{'kind','record_kind','id','version','sha256'},
                  'checkpoint_field':{'kind','checkpoint_id','field','sha256'},
                  'request':{'kind','id','record_version','manifest_sha256'}}.get(kind)
        if required is None or set(ref)!=required:raise ValueError('Unknown content reference fields.')
        for name,value in ref.items():
            if name in ('version','record_version'):
                _int(value,name)
                if value<1:raise ValueError('Content version must be positive.')
            else:_text(value,name)
        digest=ref.get('sha256',ref.get('manifest_sha256'))
        if not re.fullmatch('[0-9a-f]{64}',digest):raise ValueError('Exact SHA256 content reference required.')
        checked.append(json.loads(canonical(ref)))
    return sorted(checked,key=canonical)


def resize_reserved(conn,watch_key,recovery_id,generation,delivery_id,*,expected_limit,payload_bytes,now_ms,prepared_ref=None,
                    overdraw_ceiling=None):
    """Refine an unexposed preflight estimate; settled delivery identities stay immutable (7.5.0: within the
    must-have floor when the reservation was made under it)."""
    _tx(conn);_int(expected_limit,'expected_limit');_int(payload_bytes,'payload_bytes');_int(now_ms,'now_ms')
    row=_load(conn,watch_key,recovery_id,generation,prepared_ref=prepared_ref);delivery=_delivery(conn,recovery_id,delivery_id)
    if delivery is None or delivery['state']!='reserved' or delivery['payload_limit']!=expected_limit:
        raise ValueError('Exact unsettled reservation estimate required.')
    held=expected_limit+delivery['overhead_bytes']
    if overdraw_ceiling is not None:
        if delivery['kind']!='tool' or prepared_ref is not None:raise ValueError('Only a complete baseline may use the must-have floor.')
        available=max(0,overdraw_ceiling-row['charged_bytes']-(row['reserved_bytes']-held))
    else:
        available=remaining(_allow(row),row['charged_bytes'],row['reserved_bytes']-held)
    if payload_bytes+delivery['overhead_bytes']>available:
        raise RecoveryBudgetExceeded(minimum_required_bytes=payload_bytes+delivery['overhead_bytes'],
                                     remaining_bytes=available,reason='limited_space')
    if delivery['kind']=='card' and payload_bytes>card_limit(_allow(row)):raise ValueError('Card limit exceeded.')
    conn.execute('UPDATE pm65_recovery_deliveries SET payload_limit=?,updated_ms=? WHERE delivery_id=?',
                 (payload_bytes,now_ms,delivery_id))
    conn.execute('UPDATE pm65_recovery_ledger SET reserved_bytes=reserved_bytes+?,updated_ms=? WHERE recovery_id=?',
                 (payload_bytes-expected_limit,now_ms,recovery_id))


def account(conn,watch_key,recovery_id,generation,delivery_id,serialized,*,content_refs=None,now_ms,prepared_ref=None,
            overdraw_ceiling=None):
    """Charge the actual final bytes before attempted delivery, atomically with refs (7.5.0: within the
    must-have floor for the delivery reserved under it, see reserve)."""
    _tx(conn);_int(now_ms,'now_ms');raw=utf8_bytes(serialized)
    digest=hashlib.sha256(raw).hexdigest();refs=_references(content_refs if content_refs is not None else [])
    row=_load(conn,watch_key,recovery_id,generation,open_only=False,prepared_ref=prepared_ref)
    delivery=_delivery(conn,recovery_id,delivery_id)
    if delivery is None:raise ValueError('Delivery reservation required.')
    encoded=canonical(refs)
    if delivery['state']=='accounted':
        if (delivery['payload_bytes'],delivery['payload_sha256'],delivery['content_refs_json'])!=(len(raw),digest,encoded):
            raise ValueError('Accounted delivery cannot be changed or refunded.')
        return {'delivery_id':delivery_id,'charged_bytes':len(raw)+delivery['overhead_bytes'],
                'replayed_accounting':True,'host_delivery_confirmed':False}
    if delivery['state']!='reserved' or (row['state']!='open' and prepared_ref is None):raise ValueError('Delivery or recovery is closed.')
    if len(raw)>delivery['payload_limit']:raise ValueError('Response exceeded its reserved payload limit; do not deliver it.')
    held=delivery['payload_limit']+delivery['overhead_bytes']
    if overdraw_ceiling is not None:
        if delivery['kind']!='tool' or prepared_ref is not None:raise ValueError('Only a complete baseline may use the must-have floor.')
        cost=len(raw)+delivery['overhead_bytes']
        room=max(0,overdraw_ceiling-row['charged_bytes']-(row['reserved_bytes']-held))
        if cost>room:raise RecoveryBudgetExceeded(minimum_required_bytes=cost,remaining_bytes=room,reason='must_have_floor')
        total=row['charged_bytes']+cost
    else:
        total=charge(_allow(row),row['charged_bytes'],raw,kind=delivery['kind'],reserved_bytes=row['reserved_bytes']-held,
                     framing_bytes=delivery['overhead_bytes'])
    # Validate everything before the first mutation. The caller rolls back on any
    # later SQLite failure, preserving both totals and the original reservation.
    conn.execute("""UPDATE pm65_recovery_deliveries SET state='accounted',payload_bytes=?,
        payload_sha256=?,content_refs_json=?,updated_ms=? WHERE delivery_id=?""",
        (len(raw),digest,encoded,now_ms,delivery_id))
    conn.execute('UPDATE pm65_recovery_ledger SET charged_bytes=?,reserved_bytes=reserved_bytes-?,updated_ms=? WHERE recovery_id=?',
                 (total,held,now_ms,recovery_id))
    for ref in refs:
        conn.execute('''INSERT OR IGNORE INTO pm65_recovery_content
            (recovery_id,content_key,content_ref_json,delivery_id) VALUES(?,?,?,?)''',
            (recovery_id,_hash(ref),canonical(ref),delivery_id))
    return {'delivery_id':delivery_id,'charged_bytes':len(raw)+delivery['overhead_bytes'],
            'replayed_accounting':False,'host_delivery_confirmed':False}


def cancel_unsent(conn,watch_key,recovery_id,generation,delivery_id,*,reason,now_ms):
    """Caller must prove no response was sent; uncertain sends stay reserved."""
    _tx(conn);_int(now_ms,'now_ms');_text(reason,'cancellation reason')
    _load(conn,watch_key,recovery_id,generation)
    delivery=_delivery(conn,recovery_id,delivery_id)
    if delivery is None or delivery['state']!='reserved':raise ValueError('Only an unsent reservation can be cancelled.')
    conn.execute("UPDATE pm65_recovery_deliveries SET state='cancelled',cancellation_reason=?,updated_ms=? WHERE delivery_id=?",
                 (reason,now_ms,delivery_id))
    conn.execute('UPDATE pm65_recovery_ledger SET reserved_bytes=reserved_bytes-?,updated_ms=? WHERE recovery_id=?',
                 (delivery['payload_limit']+delivery['overhead_bytes'],now_ms,recovery_id))


def references(conn,watch_key,recovery_id,generation,content_refs,*,prepared_ref=None):
    _load(conn,watch_key,recovery_id,generation,prepared_ref=prepared_ref)
    result=[]
    for ref in _references(content_refs):
        row=conn.execute('SELECT c.content_ref_json,c.delivery_id,d.kind FROM pm65_recovery_content c JOIN pm65_recovery_deliveries d ON c.delivery_id=d.delivery_id WHERE c.recovery_id=? AND c.content_key=?',
                          (recovery_id,_hash(ref))).fetchone()
        if row is not None:
            if row[0]!=canonical(ref):raise ValueError('Content hash reference does not match its saved identity.')
            result.append({'reference':ref,'delivered_in':row[1],'delivery_kind':row[2],'host_delivery_confirmed':False})
    return result


def account_control_diagnostic(conn,watch_key,recovery_id,generation,delivery_id,operation,body,*,now_ms,prepared_ref=None):
    """Account a bounded non-content error even when the allowance is exhausted.

This private path cannot deliver memory or grant readiness. Its bytes remain in
the same charged total, so overdraw is visible and future memory-content space
stays zero. The normal reserve/account path never receives an overrun option.
"""
    _tx(conn);_int(now_ms,'now_ms');_text(delivery_id,'delivery_id');_text(operation,'operation')
    from memory_v65_pending_control import CONTROL_MAX_BYTES
    if type(body) is not str or len(body.encode('utf-8'))>CONTROL_MAX_BYTES:
        raise ValueError('A diagnostic must fit its UTF-8 byte ceiling.')
    value=json.loads(body);data=value.get('data',{});accounting=data.get('recovery_accounting',{})
    # Only typed pending-input control metadata (validated below) may use the
    # larger ceiling; every other overdraw diagnostic keeps 2,048 bytes.
    if len(body.encode('utf-8'))>2048 and not (isinstance(data,dict) and 'pending_input' in data):
        raise ValueError('A diagnostic must fit 2048 UTF-8 bytes.')
    top={'request_id','operation_id','project_id','store_epoch','api_version','ok','status','error','warnings',
         'commit_state','durable_committed','continuity_committed','retry_safe','same_request_retry_safe','data','receipt_id'}
    error=value.get('error') or {}
    details=error.get('details') if type(error) is dict else None
    details_valid=(details=={} or (type(details) is dict and set(details)=={'cause'} and
        type(details['cause']) is str and re.fullmatch('[A-Za-z_][A-Za-z0-9_]{0,95}',details['cause'])))
    # 7.5.0: an exhausted allowance's refusal keeps its fixed way out (recovery_end for this exact
    # episode). Before, this check refused it and the reply fell back to accounting_unavailable.
    way_out=(type(details) is dict and set(details)=={'next_operation','episode_id'} and
             details['next_operation']=='recovery_end' and _uuid_text(details['episode_id']))
    if way_out:details_valid=True
    # 7.7.0: a failed delivery may name its closed reason beside the error class (fixed text per reason).
    reason=(details.get('reason') if type(details) is dict and set(details)=={'cause','reason'} and
            type(details.get('cause')) is str and re.fullmatch('[A-Za-z_][A-Za-z0-9_]{0,95}',details['cause'])
            and details.get('reason') in DELIVERY_REASONS and error.get('code')=='RECOVERY_DELIVERY_INCOMPLETE' else None)
    if reason:details_valid=True
    expected_text=(PENDING_CONTROL_MESSAGE,PENDING_CONTROL_RETRY) if 'pending_input' in data else (
        (WAY_OUT_MESSAGE,WAY_OUT_RETRY) if way_out else (DELIVERY_REASONS[reason],DELIVERY_RETRY) if reason else
        # 7.7.0: a read refused while input waits for capture names that step (fixed text, no content).
        (CAPTURE_PENDING_MESSAGE,CAPTURE_PENDING_RETRY) if error.get('code')=='REQUEST_CAPTURE_PENDING' else
        (DIAGNOSTIC_MESSAGE,DIAGNOSTIC_RETRY))
    permitted={'mutation_ready','required_complete','recovery_complete','external_action_authorized',
        'memory_content_returned','error_details_omitted','recovery_accounting_incomplete',
        'recovery_accounting','historical_context_id','current_input_confirmed',
        'effect_executed','completion_state'}
    if 'pending_input' in data:
        from memory_v65_pending_control import valid
        if operation!='request_status' or error.get('code')!='REQUEST_CAPTURE_PENDING' or not valid(data['pending_input']):
            raise ValueError('Only exact typed pending-input control metadata may accompany this diagnostic.')
        permitted.add('pending_input')
    if (body!=canonical(value) or set(value)-top or value.get('api_version')!=2 or
            value.get('status')!='bounded_memory_read_diagnostic' or value.get('ok') is not False or
            value.get('warnings')!=[] or type(error) is not dict or
            set(error)!={'code','message','retry_action','details'} or not details_valid or
            (error.get('message'),error.get('retry_action'))!=expected_text or
            not re.fullmatch('[A-Z][A-Z0-9_]{0,95}',str(error.get('code',''))) or
            type(data) is not dict or set(data)-permitted or
            data.get('current_input_confirmed',False) is not False or
            data.get('effect_executed',False) is not False or
            data.get('completion_state','unverified')!='unverified' or
            any(data.get(k) is not False for k in ('mutation_ready','required_complete','recovery_complete',
                'external_action_authorized','memory_content_returned')) or
            accounting.get('state')!='outside_allowance_control_diagnostic' or
            accounting.get('combined_traffic_within_allowance') is not False or
            accounting.get('recovery_id')!=recovery_id or accounting.get('delivery_id')!=delivery_id):
        raise ValueError('Only an explicitly labelled non-authority control diagnostic may overdraw.')
    row=_load(conn,watch_key,recovery_id,generation,prepared_ref=prepared_ref)
    framing=overhead('tool',_allow(row))
    if accounting.get('framing_bytes')!=framing:raise ValueError('Diagnostic framing differs from the ledger policy.')
    if conn.execute('SELECT 1 FROM pm65_recovery_deliveries WHERE delivery_id=?',(delivery_id,)).fetchone():
        raise ValueError('A diagnostic delivery identity cannot be reused.')
    size=len(body.encode('utf-8'))
    conn.execute("""INSERT INTO pm65_recovery_deliveries
        (delivery_id,recovery_id,operation,kind,state,payload_limit,overhead_bytes,payload_bytes,
         payload_sha256,content_refs_json,created_ms,updated_ms)
        VALUES(?,?,?,'tool','accounted',?,?,?,?,'[]',?,?)""",
        (delivery_id,recovery_id,'diagnostic:'+operation,size,overhead('tool'),size,hashlib.sha256(body.encode()).hexdigest(),now_ms,now_ms))
    _record_framing(conn,delivery_id,'tool',framing)
    conn.execute('UPDATE pm65_recovery_ledger SET charged_bytes=charged_bytes+?,updated_ms=? WHERE recovery_id=?',
                 (size+framing,now_ms,recovery_id))
    return inspect(conn,watch_key,recovery_id,generation)


def close(conn,watch_key,recovery_id,generation,*,reason,evidence,now_ms,preserve_uncertain=False,prepared_ref=None):
    """Close accounting only. The guarded caller independently verifies recovery."""
    _tx(conn);_int(now_ms,'now_ms')
    if reason not in ('prepared','ended'):raise ValueError('Prepared context or explicit end required.')
    if type(preserve_uncertain) is not bool:
        raise ValueError('Uncertain-reservation preservation must be explicit.')
    if type(evidence) is not dict or len(canonical(evidence).encode('utf-8'))>2048:
        raise ValueError('Bounded closure evidence required.')
    row=_load(conn,watch_key,recovery_id,generation,prepared_ref=prepared_ref)
    if row['reserved_bytes'] and not preserve_uncertain:raise ValueError('Unresolved delivery reservations must stay accounted for.')
    evidence={**evidence,'uncertain_reserved_bytes_preserved':row['reserved_bytes']}
    if len(canonical(evidence).encode('utf-8'))>2048:raise ValueError('Bounded closure evidence required.')
    conn.execute('UPDATE pm65_recovery_ledger SET state=?,close_evidence_json=?,updated_ms=? WHERE recovery_id=?',
                 (reason,canonical(evidence),now_ms,recovery_id))
    return inspect(conn,watch_key,recovery_id,generation)
