# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Opt-in M1 spike: one numeric growth request and exact checkpoint readback.

This is deliberately not the S3 scheduler: no Stop continuation, consolidation,
automatic binding or retry policy is enabled here. Only existing, exact task
bindings and request captures can produce a checkpoint. State uses continuity.
"""
from __future__ import annotations

from memory_v65_features import feature_enabled
import copy
import json
import uuid
from memory_v65_adapter_codex import read_meter
from memory_v65_capacity import resolve_capacity
from memory_v65_schema import ensure

M1_ENABLED_KEY = 'v65_m1_enabled'


def settings(control):
    raw = control.c.L.read_config_block(str(control.c.directory), 'continuity')
    enabled = feature_enabled(control.c, M1_ENABLED_KEY, raw)
    override = None
    if raw.get('v65_m1_test_interval_tokens') is not None:
        try:
            override = int(raw['v65_m1_test_interval_tokens'])
        except (ValueError, TypeError):
            raise ValueError('Invalid M1 test interval.')
        if not 512 <= override <= 1000000:
            raise ValueError('M1 test interval must be 512 through 1000000 tokens.')
    scheduler_enabled = feature_enabled(control.c, 'v65_scheduler_enabled', raw)
    return {'enabled': enabled or scheduler_enabled, 'test_interval_tokens': override,
            'scheduler_enabled': scheduler_enabled}


def watch_key(control):
    r = control.r
    return control.v.digest([r[k] for k in ('project_id','store_epoch','host_session_key',
                                            'agent_id','task_run_id')])


def _status_rows(control, conn):
    if not control.v.table_exists(conn, 'pm65_watch'):
        return {}, None
    key = watch_key(control)
    row = conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?', (key,)).fetchone()
    state = json.loads(row[0]) if row else {}
    request = conn.execute("""SELECT * FROM pm65_checkpoint_requests WHERE watch_key=?
        AND state IN ('requested','delivered','saved','overdue') ORDER BY created_ms LIMIT 1""", (key,)).fetchone()
    return state, dict(request) if request else None


def status(control):
    with control.c.connection(maintenance=True) as conn:
        control._task(conn)
    with control.c.connection(plane='continuity', maintenance=True) as conn:
        control.c._assert_continuity(conn)
        state, request = _status_rows(control, conn)
    return {'prototype': 'watch-scheduler' if settings(control)['scheduler_enabled'] else 'watch',
            'bookkeeping_only': True, 'watch_key': watch_key(control),
            'state': {k:v for k,v in state.items() if k not in {'cursor','claude_tool_credits','recovery_input_notices','recovery_meter_source'}},
            'open_request': request, 'native_host_qualified': False, 'mutation_ready': False,
            'external_action_authorized': False}


def _readback(control, request):
    if not request or request['state'] != 'saved':
        return None
    module = control.v.load_module('pm65_readback', 'memory_v62_checkpoint.py')
    item = module.read_exact(control, request['checkpoint_id'])
    payload = item['payload']
    valid = (item['checkpoint']['payload_sha256'] == request['payload_sha256']
             and payload['context_generation'] == request['context_generation']
             and control.v.canonical(payload['active_request_ref']) == request['active_request_json'])
    control.need(valid, 'CHECKPOINT_READBACK_FAILED', 'The exact requested checkpoint failed readback.')
    from memory_v65_capabilities import receipt_transport
    with control.c.connection(plane='continuity',maintenance=True) as conn:
        transport=receipt_transport(control,conn,checkpoint_id=request['checkpoint_id'],
            payload_sha256=request['payload_sha256'],operation_id=request['operation_id'])
    return {'checkpoint_id': request['checkpoint_id'], 'payload_sha256': request['payload_sha256'],
            'checkpoint_request_id': request['request_id'], 'verified_ms': control.c.now(),
            'transport_observation':transport}


def observe(control):
    c, v, r = control.c, control.v, control.r
    config = settings(control)
    from memory_v65_host import enabled as host_enabled
    host=r.get('v65_event',{}).get('host')
    control.need(config['enabled'] and host_enabled(c,host) and
                 (host=='codex' or config['scheduler_enabled']) and r['host_session_key'].startswith(host+':')
                 and r['agent_id']=='root','M1_DISABLED','This path requires an enabled exact root host adapter.')
    event = r['v65_event']
    control.need(event.get('host_session_key') == r['host_session_key']
                 and event.get('agent_id') == r['agent_id']
                 and event.get('event') in ({'PostToolUse','PostToolBatch','Stop','Interrupt','UserPromptSubmit','PreCompact','PostCompact','SessionStart','PreModelSwitch','PostModelSwitch'}
                     if config['scheduler_enabled'] else {'PostToolUse'}),
                 'OWNER_MISMATCH', 'The observed hook belongs to a different owner or event.')
    if config['scheduler_enabled']:
        from memory_v65_watch_scheduler import configuration
        configuration(control)  # Refuse invalid policy before any lifecycle write.
        from memory_v65_lifecycle import process
        lifecycle=process(control)
        if not lifecycle['allow_scheduler']:
            from memory_v65_recovery_card import for_hook
            return for_hook(control,lifecycle)
    key = watch_key(control)
    event_id = r.get('event_id') or r['operation_id']
    event_hash = v.digest(event)
    with control.f._owner_guard():
        with c.connection(maintenance=True) as conn:
            task = control._task(conn, mutable=True)
        with c._coordinate(task_id=task['task_id'], worktree_id=task['worktree_id']):
            with c.connection(maintenance=True) as conn:
                task = control._task(conn, mutable=True)
                pending = control._pending_rows(conn)
                bindings = control._bindings(conn)
                binding = next((item for item in bindings if item['selected'] == 1
                                and item['binding_state'] == 'active'), None)
                ref = None
                # 6.6.0: the selected request's reference also while input is
                # pending, so a bookmark can be asked for (capture comes first).
                # `ref` itself keeps its meaning: present only with no pending input.
                request_ref = None
                if binding is not None:
                    _, payload = c._head(conn, 'task', binding['active_request_id'])
                    if payload['content']['request']['lifecycle'] == 'active':
                        request_ref = control._ref(binding, payload, task['input_revision'])
                        if not pending:
                            ref = request_ref
            with c.connection(plane='continuity', maintenance=True) as conn:
                c._assert_continuity(conn)
                state, request = _status_rows(control, conn)
                previous = None
                if v.table_exists(conn, 'pm65_event_dedupe'):
                    previous = conn.execute('SELECT event_sha256 FROM pm65_event_dedupe WHERE watch_key=? AND event_id=?',
                                            (key,event_id)).fetchone()
                if previous:
                    control.need(previous[0] == event_hash, 'INPUT_IDENTITY_CONFLICT',
                                 'A hook delivery id was reused with different numeric metadata.')
                    return {'prototype':'watch','deduplicated_event':True,'message':None,
                            'checkpoint_due':False,'last_verified':state.get('last_verified')}
            if config['scheduler_enabled']:
                from memory_v65_watch_scheduler import observe_locked
                return observe_locked(control,task,ref,state,request,event,event_id,event_hash,
                                      request_ref=request_ref,pending_input=bool(pending))
            verified = _readback(control, request)
            state['observed_tool_events'] = state.get('observed_tool_events',0)+1
            if verified:
                verified['observed_tool_events_since_request'] = (
                    state['observed_tool_events']-state.get('request_observed_at',state['observed_tool_events']))
            meter = read_meter(event.get('transcript_path',''), event['session_id'],
                               state.get('cursor'), now_ms=c.now())
            sample = meter.get('sample')
            if 'cursor' in meter:
                state['cursor'] = meter['cursor']
            state['meter_available'] = bool(meter.get('available'))
            state['meter_fresh'] = bool(meter.get('fresh'))
            state['meter_reason'] = meter.get('reason')
            state['last_hook_event_id'] = event_id
            state['last_hook_ms'] = c.now()
            state['context_generation'] = task['context_generation']
            message = None
            obsolete = bool(request and request['state'] != 'saved'
                            and (request['context_generation'] != task['context_generation']
                                 or (ref and request['active_request_json'] != v.canonical(ref))))
            if verified:
                state['last_verified'] = verified
                state['awaiting_baseline_after_sequence'] = sample['sequence'] if sample else -1
                state['unmetered_bytes'] = 0
            if sample and meter.get('fresh'):
                sequence = sample['sequence']
                if state.get('sample_sequence') != sequence:
                    state['unmetered_bytes'] = 0
                state['sample_sequence'] = sequence
                waiting = state.get('awaiting_baseline_after_sequence')
                if waiting is not None and sequence > waiting:
                    state['u_ref'] = sample['used_tokens']
                    state.pop('awaiting_baseline_after_sequence', None)
                if 'u_ref' not in state:
                    state['u_ref'] = sample['used_tokens']
                capacity = resolve_capacity(sample['window_tokens'])
                interval = config['test_interval_tokens'] or capacity['interval_tokens']
                state['interval_tokens'] = interval
                state['test_interval_override'] = config['test_interval_tokens'] is not None
            tool = event.get('tool_name','').lower()
            memory_tool = 'project_memory' in tool or 'project-memory' in tool or 'memory_' in tool
            if not memory_tool:
                state['unmetered_bytes'] = min(10000000, state.get('unmetered_bytes',0)
                                              + event.get('tool_response_bytes',0))
            growth = max(0, (sample['used_tokens'] if sample else state.get('u_ref',0))
                         + state.get('unmetered_bytes',0) - state.get('u_ref',0))
            state['growth_upper_bound_tokens'] = growth
            observed_growth = max(0, (sample['used_tokens'] if sample else state.get('u_ref',0))
                                  - state.get('u_ref',0))
            state['observed_growth_tokens'] = observed_growth
            state['waiting_for_capture'] = ref is None
            # S2 proves the numeric meter boundary. Byte/tool-gap fallback and
            # deadline escalation belong to the later S3 scheduler.
            due = bool(ref and not task['baseline_required'] and meter.get('fresh')
                       and 'awaiting_baseline_after_sequence' not in state
                       and observed_growth >= state.get('interval_tokens',2**53)
                       and (request is None or obsolete) and not memory_tool)
            created = None
            if due:
                identity = v.canonical([key,event_id,ref,task['context_generation']])
                rid = 'CPREQ-'+str(uuid.uuid5(uuid.NAMESPACE_URL,'pm650-request:'+identity))
                operation = str(uuid.uuid5(uuid.NAMESPACE_URL,'pm650-checkpoint:'+identity))
                created = {'request_id':rid,'operation_id':operation}
                state['request_observed_at'] = state['observed_tool_events']
                state['request_meter'] = {'used_tokens':sample['used_tokens'],
                    'baseline_tokens':state['u_ref'],'interval_tokens':state['interval_tokens'],
                    'observed_growth_tokens':observed_growth,'event_id':event_id}
                message = ('PROJECT MEMORY M1 CHECKPOINT REQUEST '+rid+'\n'
                    'Save one compact current-state checkpoint with memory_checkpoint_task. '
                    'Use operation_id '+operation+', checkpoint_request_id '+rid+
                    ', context_generation '+str(task['context_generation'])+
                    ', active_request_ref '+v.canonical(ref)+'. '
                    'Use this task and project, payload version 3; aim for 6 KiB. '
                    'Do not paste earlier checkpoints or transcripts. Code will verify this exact save. '
                    'This request grants no permission for external actions.')
                control.need(len(message.encode()) <= 1200, 'CONTEXT_INCOMPLETE', 'M1 prompt exceeds its byte budget.')
            with c.connection(write=True, plane='continuity', maintenance=True, publish_unchanged=False) as conn:
                c._assert_continuity(conn)
                conn.pm_authorized = True
                ensure(conn)
                conn.execute("""INSERT INTO pm65_watch
                    (watch_key,project_id,store_epoch,host_session_key,agent_id,task_run_id,state_json,updated_ms)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(watch_key) DO UPDATE SET
                    state_json=excluded.state_json,updated_ms=excluded.updated_ms""",
                    (key,r['project_id'],r['store_epoch'],r['host_session_key'],r['agent_id'],
                     r['task_run_id'],v.canonical(state),c.now()))
                if verified:
                    conn.execute("UPDATE pm65_checkpoint_requests SET state='verified',updated_ms=? WHERE request_id=?",
                                 (c.now(),request['request_id']))
                elif obsolete:
                    conn.execute("UPDATE pm65_checkpoint_requests SET state='overtaken',updated_ms=? WHERE request_id=?",
                                 (c.now(),request['request_id']))
                if created:
                    conn.execute("""INSERT INTO pm65_checkpoint_requests
                        (request_id,watch_key,operation_id,state,context_generation,active_request_json,created_ms,updated_ms)
                        VALUES(?,?,?,'delivered',?,?,?,?)""",
                        (created['request_id'],key,created['operation_id'],task['context_generation'],
                         v.canonical(ref),c.now(),c.now()))
                conn.execute('INSERT INTO pm65_event_dedupe(watch_key,event_id,event_sha256,observed_ms) VALUES(?,?,?,?)',
                             (key,event_id,event_hash,c.now()))
                conn.execute("""DELETE FROM pm65_event_dedupe WHERE watch_key=? AND event_id NOT IN
                    (SELECT event_id FROM pm65_event_dedupe WHERE watch_key=?
                     ORDER BY observed_ms DESC,event_id DESC LIMIT 256)""", (key,key))
            control.lookup_complete = True
            return {'prototype':'watch','bookkeeping_only':True,'message':message,
                    'checkpoint_due':due,'request_created':created,'last_verified':state.get('last_verified'),
                    'meter_available':state['meter_available'],'meter_reason':state['meter_reason'],
                    'growth_upper_bound_tokens':growth,'interval_tokens':state.get('interval_tokens'),
                    'observed_growth_tokens':observed_growth,
                    'test_interval_override':state.get('test_interval_override',False),
                    'waiting_for_capture':ref is None,'native_host_qualified':False,
                    'mutation_ready':False,'external_action_authorized':False}


def _saved_reference(control):
    """8.0.1: the request reference this save uses. A checkpoint sent in the short form leaves it out of the
    call and the engine fills it in; a checkpoint request is then linked to that filled-in reference."""
    # 8.1.0: after "remember" saved its facts the request record has moved on, and that is what the checkpoint names.
    return getattr(control, 'advanced_ref', None) or control.r.get('active_request_ref') or getattr(control, 'filled_ref', None)


def validate_link(control, conn):
    rid = control.r.get('checkpoint_request_id')
    if rid is None:
        return None
    control.v.identifier(rid,'checkpoint_request_id')
    control.need(control.v.table_exists(conn,'pm65_checkpoint_requests'),
                 'CHECKPOINT_REQUEST_NOT_FOUND','No M1 checkpoint request exists.')
    row = conn.execute("""SELECT q.*, w.project_id,w.store_epoch,w.host_session_key,w.agent_id,w.task_run_id
        FROM pm65_checkpoint_requests q JOIN pm65_watch w ON w.watch_key=q.watch_key
        WHERE q.request_id=?""", (rid,)).fetchone()
    control.need(row is not None,'CHECKPOINT_REQUEST_NOT_FOUND','Unknown checkpoint request id.')
    row = dict(row)
    control.need(all(row[k] == control.r[k] for k in
                 ('project_id','store_epoch','host_session_key','agent_id','task_run_id')),
                 'OWNER_MISMATCH','Checkpoint request belongs to another owner.')
    if row['state'] not in ('requested','delivered','overdue'):
        original=conn.execute('''SELECT result_json FROM pm_continuity_receipts
            WHERE owner_key=? AND operation_id=? AND task_run_id=? AND store_epoch=?''',
            (control.c._owner_key(),row['operation_id'],row['task_run_id'],row['store_epoch'])).fetchone()
        control.f.fail('REQUEST_ALREADY_SATISFIED','This checkpoint request is already saved or no longer current.',
            checkpoint_request_id=rid,state=row['state'],original_operation_id=row['operation_id'],
            original_receipt=control.v.strict_loads(original[0]) if original else None)
    control.need(row['operation_id'] == control.r['operation_id'],
                 'OPERATION_MISMATCH','Use the checkpoint request stable operation id.')
    # 6.6.0: a request asked for while input was pending is satisfied by a save
    # for the same request after capture (newer revisions). The save itself is
    # still checked against the exact current reference by its own guards.
    stored = control.v.strict_loads(row['active_request_json']) if row['active_request_json'] else None
    saved = _saved_reference(control)
    control.need(row['context_generation'] == control.r['context_generation']
                 and isinstance(stored, dict) and isinstance(saved, dict) and stored.get('id') == saved.get('id'),
                 'STALE_REQUEST','Checkpoint request no longer binds the current request.')
    return row


def link_saved(control, conn, linked, checkpoint_id, payload_sha256):
    if linked is None:
        return
    # Record the exact reference actually saved, so readback compares like with like.
    changed = conn.execute("""UPDATE pm65_checkpoint_requests SET state='saved',checkpoint_id=?,
        payload_sha256=?,active_request_json=?,updated_ms=? WHERE request_id=? AND state IN ('requested','delivered','overdue')""",
        (checkpoint_id,payload_sha256,control.v.canonical(_saved_reference(control)),control.c.now(),
         linked['request_id'])).rowcount
    control.need(changed == 1,'STALE_REQUEST','Checkpoint request changed before save.')
