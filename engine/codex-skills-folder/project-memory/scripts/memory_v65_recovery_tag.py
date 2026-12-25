# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Exact, opt-in continuation of one recovery's accounting after preparation.

Preparation still closes automatic recovery. This private admission only spends
the old remainder for explicitly tagged reads; it never reopens or refunds it.
"""

from memory_v65_features import feature_enabled
import copy
import json


def validate_request(foundation,reads):
    r,c=foundation.request,foundation.c
    foundation._need(foundation.operation in reads,'VALIDATION_ERROR','This operation cannot carry a recovery read tag.')
    raw=c.L.read_config_block(str(c.directory),'continuity')
    foundation._need(feature_enabled(c, 'v65_recovery_enabled', raw),'RECOVERY_DISABLED','Recovery accounting is disabled.')
    for field in ('recovery_episode_id','task_run_id'):
        foundation._privacy_identifier(r.get(field),field)
    foundation.v.integer(r.get('context_generation'),0,2**53,'context_generation')
    ref=r.get('active_request_ref')
    foundation._need(type(ref) is dict and set(ref)=={'id','intent_revision','record_version','binding_revision','input_revision'},
                     'REQUEST_BINDING_REQUIRED','Tagged recovery reads require the exact current request reference.')


def current(control):
    """Recheck the ordinary exact task/request and pending-input predicates."""
    with control.c.connection(maintenance=True) as conn:
        task,_,_=control._read_task(conn)
        control.need(not control._pending_rows(conn) and not control.f._pending_for_owner(),
                     'REQUEST_CAPTURE_PENDING','Capture newer input before a tagged recovery read.')
        binding,payload=control._target(conn,control._bindings(conn),task)
        ref=control._ref(binding,payload,task['input_revision'])
        control.need(binding['selected']==1 and binding['binding_state']=='active' and
            payload['content']['request']['lifecycle']=='active' and control._json_equal(ref,control.r.get('active_request_ref')),
            'STALE_REQUEST','Tagged recovery reads require the exact active request.')
        return copy.deepcopy(ref)


def prepared(conn,row,ref):
    """Validate persisted closure evidence on every private prepared-ledger use."""
    if row['state']!='prepared' or type(ref) is not dict:
        raise ValueError('Exact prepared recovery accounting is required.')
    proof=json.loads(row['close_evidence_json'] or '{}')
    if (proof.get('active_request_ref')!=ref or proof.get('context_generation')!=row['context_generation'] or
            proof.get('validation')!='current_context_ticket_and_input_revalidated' or not proof.get('context_id')):
        raise ValueError('The prepared recovery belongs to another request or generation.')
    watch=conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(row['watch_key'],)).fetchone()
    episode=conn.execute('SELECT state,reset_receipt_id FROM pm65_compaction_episodes WHERE watch_key=? AND episode_id=?',
                         (row['watch_key'],row['episode_id'])).fetchone()
    state=json.loads(watch[0]) if watch else {};latest=(state.get('episode_cursor') or {}).get('latest_episode') or {}
    if (state.get('recovery_due') or state.get('episode_pending') or state.get('reset_pending') or
            latest.get('episode_id')!=row['episode_id'] or episode is None or episode[0]!='recovered' or not episode[1]):
        raise ValueError('A newer or unfinished recovery invalidates this accounting tag.')
    return proof


def admission(conn,control,key,eid,generation):
    row=conn.execute('SELECT * FROM pm65_recovery_ledger WHERE watch_key=? AND episode_id=? AND context_generation=?',
                     (key,eid,generation)).fetchone()
    control.need(row is not None,'RECOVERY_CLOSED','This exact recovery ledger is unavailable.')
    row=dict(row)
    control.need(row['state'] in {'open','prepared'},'RECOVERY_CLOSED','This recovery no longer accepts tagged reads.')
    if row['state']=='prepared':
        try:prepared(conn,row,control.r['active_request_ref'])
        except ValueError as error:control.need(False,'RECOVERY_CLOSED',str(error))
        return copy.deepcopy(control.r['active_request_ref'])
    return None


def require_delivered(control,observation):
    """A registered but unaccounted context is evidence, not usable authority."""
    marker=observation['recovery_delivery'];c=control.c;r=control.r
    if type(marker) is dict and marker.get('accounting_ended') is True:
        return _require_ended_delivery(control,marker)
    control.need(type(marker) is dict and set(marker)=={'recovery_id','delivery_id','watch_key','context_generation'},
                 'RECOVERY_DELIVERY_INCOMPLETE','The context delivery evidence is incomplete.')
    with c.connection(plane='continuity',maintenance=True) as conn:
        c._assert_continuity(conn)
        row=conn.execute('''SELECT d.state,d.operation,l.context_generation,w.project_id,w.store_epoch,
            w.host_session_key,w.agent_id,w.task_run_id FROM pm65_recovery_deliveries d
            JOIN pm65_recovery_ledger l ON d.recovery_id=l.recovery_id
            JOIN pm65_watch w ON w.watch_key=l.watch_key
            WHERE d.delivery_id=? AND l.recovery_id=? AND l.watch_key=?''',
            (marker.get('delivery_id'),marker.get('recovery_id'),marker.get('watch_key'))).fetchone()
    control.need(row is not None and row[0]=='accounted' and row[1] in {'prepare_context','memory_changes','expand_records'}
        and row[2]==marker['context_generation']==r['context_generation']
        and tuple(row[3:])==tuple(r[k] for k in ('project_id','store_epoch','host_session_key','agent_id','task_run_id')),
        'RECOVERY_DELIVERY_INCOMPLETE','This context was not completely accounted; prepare or expand again from a valid baseline.')


def _require_ended_delivery(control,marker):
    """Post-end contexts need their exact committed completion, not byte charges.

    Legitimate expansions inherit this private marker only from a validated
    baseline. A later successful preparation has a different delivery ID and
    cannot make a context from an earlier failed preparation usable.
    """
    c,r=control.c,control.r
    control.need(set(marker)=={'recovery_id','delivery_id','watch_key','context_generation','accounting_ended'},
                 'RECOVERY_DELIVERY_INCOMPLETE','Post-end context delivery evidence is incomplete.')
    with c.connection(plane='continuity',maintenance=True) as conn:
        c._assert_continuity(conn)
        row=conn.execute('''SELECT l.state,l.context_generation,l.close_evidence_json,
            w.project_id,w.store_epoch,w.host_session_key,w.agent_id,w.task_run_id
            FROM pm65_recovery_ledger l JOIN pm65_watch w ON w.watch_key=l.watch_key
            WHERE l.recovery_id=? AND l.watch_key=?''',
            (marker['recovery_id'],marker['watch_key'])).fetchone()
    proof=json.loads(row[2]).get('prepared_after_end',{}) if row is not None else {}
    control.need(row is not None and row[0]=='ended'
        and row[1]==marker['context_generation']==r['context_generation']
        and tuple(row[3:])==tuple(r[k] for k in ('project_id','store_epoch','host_session_key','agent_id','task_run_id'))
        and proof.get('delivery_id')==marker['delivery_id'] and bool(proof.get('context_id'))
        and proof.get('context_generation')==r['context_generation']
        and proof.get('validation')=='current_context_ticket_and_input_revalidated',
        'RECOVERY_DELIVERY_INCOMPLETE','This post-end context did not finish recovery; prepare again from current input.')
