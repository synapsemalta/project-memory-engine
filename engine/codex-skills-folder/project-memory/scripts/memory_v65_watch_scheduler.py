# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Transactional S3 watch implementation, entered under exact owner/task locks.

It uses the existing checkpoint front door and continuity store. Missing
fingerprint capability evidence never becomes a native qualification claim.
"""

from memory_v65_features import feature_enabled
from pathlib import Path
import json
import uuid
from memory_v65_scheduler import advance
from memory_v65_capacity import read_codex_config, resolve_codex_capacity
from memory_v65_adapter_codex import ADAPTER_VERSION, read_meter
from memory_v65_schema import ensure
from memory_v65_fingerprint import current as current_fingerprint
from memory_v65_capabilities import (command_origin, latest_rows, observe as observe_capabilities,
                                    evidence_for_readback, receipt_transport, persist as persist_capabilities)


# 8.0.1: importance cues after which a message may be a decision or a standing instruction (memory_v65_priority.CUES).
PROPOSE_CUES = ('explicit', 'decision', 'steer')


def _number(raw, key, default, low, high):
    value = raw.get(key, default)
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    if type(value) is not int or not low <= value <= high:
        raise ValueError('Invalid continuity.' + key)
    return value


def configuration(control):
    from memory_v65_config import parse
    raw = control.c.L.read_config_block(str(control.c.directory), 'continuity')
    names = ('checkpoint_interval_divisor','checkpoint_interval_min_tokens','checkpoint_capacity_tokens',
        'checkpoint_target_bytes','checkpoint_request_max_attempts','checkpoint_request_retry_events',
        'checkpoint_request_retry_seconds','checkpoint_request_cooldown_seconds','meter_stale_events',
        'meter_stale_seconds','stop_continuation_enabled','meter_allow_provisional','large_output_fraction')
    values, _ = parse(raw, keys=names, strict=True)
    return {'divisor': values['checkpoint_interval_divisor'],
            'minimum': values['checkpoint_interval_min_tokens'],
            'user_cap': values['checkpoint_capacity_tokens'] or None,
            'target_bytes': values['checkpoint_target_bytes'],
            'policy': {
                'max_deliveries': values['checkpoint_request_max_attempts'],
                'retry_events': values['checkpoint_request_retry_events'],
                'retry_ms': values['checkpoint_request_retry_seconds'] * 1000,
                'cooldown_ms': values['checkpoint_request_cooldown_seconds'] * 1000,
                'toolgap_limit': _number(raw, 'max_tool_calls_without_checkpoint', 5, 1, 1000),
                'stale_events': values['meter_stale_events'],
                'stale_ms': values['meter_stale_seconds'] * 1000,
                'large_output_fraction': values['large_output_fraction'],
                'stop_enabled': values['stop_continuation_enabled'],
                'meter_allow_provisional': values['meter_allow_provisional']}}


# 6.7.1 (B, Claude Code model tests): requested saves were declined with "you only asked for
# the files", "the memory tools are not loaded" or "it needs the setting and several calls". Claude
# Code requests now say plainly that the save is part of the work and how to reach the tools.
CLAUDE_CODE_LINE = (' This project asks for these saves in its own rules: they are part of the work, not an '
                    'extra, and need no confirmation from the person. If the project-memory tools are not '
                    'loaded yet, load them first (search your tools for project-memory).')


# 7.7.0: OpenClaw names a connector's tools <server>__<tool>; the request names them that way.
OPENCLAW_LINE = (' This project asks for these saves in its own rules: they are part of the work, not an extra, and '
                 'need no confirmation from the person. The memory tools are the project-memory ones (for example '
                 'project-memory__memory_checkpoint_task), with this project\'s folder as project_root.')


def host_line(event):
    if not isinstance(event, dict):
        return ''
    return CLAUDE_CODE_LINE if event.get('host') == 'claude-code' else OPENCLAW_LINE if event.get('host') == 'openclaw' else ''


def capabilities(control, fingerprint_hash):
    result = {'meter': 'unverified', 'toolgap_verified': False,
              'interruption_verified':False}
    # Claude Stop stays off until its host qualification path can supply a
    # receipt-backed interruption proof. Meter/tool-gap evidence is insufficient.
    with control.c.connection(plane='continuity', maintenance=True) as conn:
        if control.v.table_exists(conn, 'pm65_compat_evidence'):
            rows=latest_rows(conn,fingerprint_hash,('meter','toolgap'))
            for row in rows:
                if row['capability']=='meter':result['meter']=row['state']
                elif row['capability']=='toolgap':result['toolgap_verified']=row['state'] in ('qualified','verified_in_use')
    return result


def observe_locked(control, task, ref, state, request, event, event_id, event_hash, *, request_ref=None, pending_input=False):
    # The wrapper has already taken _owner_guard and _coordinate before reading
    # state. Keep reading, deciding and persisting inside that same lock scope.
    from memory_v65_watch import watch_key, _readback
    c, v, r = control.c, control.v, control.r
    config = configuration(control)
    if event.get('host')=='claude-code':
        from memory_v65_host import read_claude,read_claude_transcript,claude_fingerprint
        from memory_v65_capacity import resolve_capacity,resolve_claude_capacity
        meter=read_claude(control,event,state.get('cursor'),now_ms=c.now(),stale_after_ms=config['policy']['stale_ms'],state=state)
        if not meter.get('available') and meter.get('reason')!='model_change_not_observed':
            # 7.3.0: no status-line reading (the desktop app runs none): the chat's own transcript
            transcript=read_claude_transcript(event.get('transcript_path'),event['session_id'],now_ms=c.now())
            meter=transcript if transcript.get('available') else dict(meter,transcript_reason=transcript.get('reason'))
        sample=meter.get('sample') or {}
        if type(meter.get('auto_compaction_pre_tokens')) is int:
            # 7.3.0: with no window reported, the most the chat held before Claude Code compacted it
            # automatically (its own marker in the transcript; the newest one wins, a model change can change it) is its room
            state['claude_compaction_floor']=meter['auto_compaction_pre_tokens']
        window=sample.get('window_tokens') or (state.get('capacity_baseline') or {}).get('window_tokens')
        capacity=(resolve_claude_capacity(window,compaction_floor=None if window else state.get('claude_compaction_floor'),
                      divisor=config['divisor'],minimum_interval=config['minimum'],user_cap=config['user_cap'])
                  if sample else resolve_capacity(None,divisor=config['divisor'],minimum_interval=config['minimum'],
                      user_cap=config['user_cap']))
        observation=claude_fingerprint(control,meter)
    elif event.get('host')=='openclaw':
        # 7.7.0: the counts OpenClaw reported (with Stop); the window only when OpenClaw resolved one, else checkpoints
        # are asked for every fifth of a 200,000-token window, as for a Claude Code chat with no reported window.
        from memory_v65_host import read_openclaw,openclaw_fingerprint
        from memory_v65_capacity import resolve_claude_capacity
        meter=read_openclaw(control,event,state.get('cursor'),now_ms=c.now())
        sample=meter.get('sample') or {}
        window=sample.get('window_tokens') or (state.get('capacity_baseline') or {}).get('window_tokens')
        capacity=resolve_claude_capacity(window,divisor=config['divisor'],minimum_interval=config['minimum'],
                                         user_cap=config['user_cap'])
        observation=openclaw_fingerprint(control)
    else:
        meter = read_meter(event.get('transcript_path', ''), event['session_id'],
                           state.get('cursor'), now_ms=c.now(),
                           stale_after_ms=config['policy']['stale_ms'])
        sample = meter.get('sample') or {}
        observations = [read_codex_config(Path.home()/'.codex/config.toml'),
                        read_codex_config(c.directory.parent/'.codex/config.toml')]
        capacity = resolve_codex_capacity(sample.get('window_tokens'), observations,
                        divisor=config['divisor'], minimum_interval=config['minimum'], user_cap=config['user_cap'])
        observation = current_fingerprint(c.directory.parent, ADAPTER_VERSION,
                                           recorded_cli_version=meter.get('recorded_cli_version'))
    current_fp = observation['fingerprint']
    fingerprint_hash = current_fp['sha256']
    command_verified=command_origin(control,event)
    effective_event=event
    if event.get('host')=='claude-code':
        from memory_v65_claude_tools import account
        effective_event=account(state,event)
    observe_capabilities(state,fingerprint=current_fp,event=effective_event,command_verified=command_verified)
    capability = capabilities(control, fingerprint_hash)
    config['policy']['fallback_verified'] = capability['toolgap_verified']
    if event.get('host')=='claude-code':
        config['policy']['stop_enabled']=bool(config['policy']['stop_enabled'] and
            capability.get('interruption_verified') is True)
        # 7.3.0: once Claude Code's own in-use check passed, its reading (status line or transcript) asks
        # by growth, and the 5-tool-call fallback covers only the times it has none
        config['policy']['provisional_meter_trusted']=capability['toolgap_verified']
    elif event.get('host')=='openclaw':
        # 7.7.0: the same in-use rule for OpenClaw (memory_v65_capabilities.openclaw_evidence). Its Stop continuation
        # stays as configured: the end of a turn (one revise pass) is the only place OpenClaw lets a plugin answer
        # after the message, so that is where a checkpoint request is delivered.
        config['policy']['provisional_meter_trusted']=capability['toolgap_verified']
    # 6.6.0: an open request stays current while the same request is captured
    # further (newer revisions); a different selected request or generation
    # still overtakes it. The save's own guards check the exact reference.
    asking = ref or request_ref
    def _request_id(raw):
        try:return (v.strict_loads(raw) or {}).get('id')
        except (TypeError, ValueError):return None
    obsolete = bool(request and (request['context_generation'] != task['context_generation'] or
                        (asking and _request_id(request['active_request_json']) != asking.get('id'))))
    verified = None
    try:
        verified = _readback(control, request) if not obsolete else None
        if verified:
            # 6.6.8 (F62): the input revision the saved checkpoint reflects (an integer only).
            saved_ref = v.strict_loads(request['active_request_json']) if request.get('active_request_json') else {}
            verified['input_revision'] = (saved_ref or {}).get('input_revision')
        state.pop('last_readback_error',None)
    except Exception as error:
        state['last_readback_error']={'code':getattr(error,'code','CHECKPOINT_READBACK_FAILED'),
            'checkpoint_request_id':request['request_id'],'observed_ms':c.now()}
    # Ordinary verified saves also move the baseline. Without the exact request
    # ID they cannot satisfy an outstanding automatic request or hide bad readback.
    capability_readback = None
    if verified is None and not state.get('last_readback_error'):
        with c.connection(plane='continuity', maintenance=True) as conn:
            row = conn.execute('SELECT last_checkpoint_id FROM pm_task_state WHERE task_run_id=?',
                               (task['task_run_id'],)).fetchone()
        cp = row[0] if row else None
        new_checkpoint = bool(cp and cp != state.get('last_verified', {}).get('checkpoint_id'))
        calibration_key = [cp, fingerprint_hash, task['context_generation'], ref]
        # An ordinary native save can precede the five command observations
        # needed to establish the fallback. Re-read it once when those arrive,
        # without representing old saved progress as a new checkpoint.
        calibrate = bool(cp and not new_checkpoint and command_verified and
            not capability['toolgap_verified'] and
            state.get('capability_observation', {}).get('command_tool_events', 0) >= 5 and
            state.get('capability_readback_attempt') != calibration_key)
        if new_checkpoint or calibrate:
            try:
                item = v.load_module('pm65_manual_readback', 'memory_v62_checkpoint.py').read_exact(control, cp)
                payload = item['payload']
                if payload['context_generation'] == task['context_generation'] and payload['active_request_ref'] == ref:
                    with c.connection(plane='continuity',maintenance=True) as conn:
                        transport=receipt_transport(control,conn,checkpoint_id=cp,
                            payload_sha256=item['checkpoint']['payload_sha256'])
                    readback = {'checkpoint_id': cp, 'payload_sha256': item['checkpoint']['payload_sha256'],
                                'checkpoint_request_id': None, 'verified_ms': c.now(),
                                'transport_observation':transport,
                                'input_revision': (payload.get('active_request_ref') or {}).get('input_revision')}
                    if new_checkpoint:
                        verified = readback
                    else:
                        capability_readback = readback
                if calibrate:
                    state['capability_readback_attempt'] = calibration_key
            except Exception as error:
                state['last_readback_error']={'code':getattr(error,'code','CHECKPOINT_READBACK_FAILED'),
                    'checkpoint_id':cp,'observed_ms':c.now()}
    anchor=state.get('post_recovery_anchor')
    anchor_due=bool(anchor and anchor.get('state')=='pending' and
        anchor.get('context_generation')==task['context_generation'] and ref and
        anchor.get('active_request_ref')==ref)
    if anchor and anchor.get('state')=='pending' and ref and not anchor_due:
        anchor.update(state='overtaken',reason='request_or_generation_changed')
    if anchor and anchor.get('state')=='requested' and verified and verified.get('checkpoint_request_id')==anchor.get('request_id'):
        anchor.update(state='verified',checkpoint_id=verified['checkpoint_id'])
    # 6.6.8 (F62): a marked message (an importance cue or a steer) gets its own checkpoint.
    from memory_v65_priority import due as priority_due, settle as priority_settle
    held = state.get('priority_checkpoint')
    if (held and held.get('state') == 'requested' and obsolete and request and
            request['request_id'] == held.get('request_id')):
        # Its request was overtaken (new request or generation): ask again now, as a new
        # request (the attempt is part of its identity, so it can never reuse the old one's).
        held.update(state='pending', attempt=int(held.get('attempt') or 0) + 1)
    priority_settle(state, verified, now_ms=c.now())
    # 6.6.8 live test G2: with nothing captured yet (no active request) a marked message is
    # still asked for: capture first; the checkpoint request follows once capture names one.
    capture_first = bool(pending_input and not asking)
    marker = None if anchor_due else priority_due(state, context_generation=task['context_generation'],
                                                  asking=asking or capture_first)
    decision = advance(state, request, effective_event, meter, capacity, now_ms=c.now(),
                generation=task['context_generation'],
                can_checkpoint=bool(asking and not task['baseline_required'] and task['status'] == 'active'),
                input_revision=task['input_revision'], meter_quality=capability['meter'],
                verified=verified, request_obsolete=obsolete,
                episode_pending=bool(state.get('episode_pending')), recovery_anchor=anchor_due,
                priority=marker, settings=config['policy'], capture_first=capture_first)
    state = decision['state']
    held = state.get('priority_checkpoint')
    if decision['action'] == 'capture_first' and marker and held and held.get('marker_id') == marker['marker_id']:
        held['nudges'] = int(held.get('nudges') or 0) + 1
    if (held and held.get('state') == 'requested' and request and request['request_id'] == held.get('request_id')
            and decision['transition'] in ('verified', 'overtaken')):
        # Its request ended without a save that includes the marked message: ask again (a new attempt).
        held.update(state='pending', attempt=int(held.get('attempt') or 0) + 1)
    if pending_input:
        # Still reported: a save waits for capture even though a request may be asked for.
        state['waiting_for_capture'] = True
    capability_rows=evidence_for_readback(control,state,verified or capability_readback,request,observation,
                                          command_verified=command_verified)
    state['cursor'] = meter.get('cursor')
    state['scheduler_fingerprint'] = fingerprint_hash
    state['fingerprint_scope'] = 'host_adapter_platform_interpreter_and_selected_integration_fields'
    state['fingerprint_changed'] = bool(state.get('previous_fingerprint') and state['previous_fingerprint'] != fingerprint_hash)
    state['previous_fingerprint'] = fingerprint_hash
    state['integration'] = observation['integration']
    created, message, rid, operation = None, None, None, None
    if decision['action'] == 'request':
        identity=(['post_recovery_anchor',anchor['episode_id']] if anchor_due else
                  ['priority_checkpoint',marker['marker_id']]+([marker['attempt']] if marker.get('attempt') else [])
                  if marker else event_id)
        seed = v.canonical([watch_key(control), identity, asking, task['context_generation']])
        rid = 'CPREQ-' + str(uuid.uuid5(uuid.NAMESPACE_URL, 'pm650-request:' + seed))
        operation = str(uuid.uuid5(uuid.NAMESPACE_URL, 'pm650-checkpoint:' + seed))
        created = {'request_id': rid, 'operation_id': operation}
        state['delivery']['request_id'] = rid
        state['request_command_origin']=command_verified
        state['request_fingerprint']=fingerprint_hash
        state['request_meter'] = {k: state.get(k) for k in
            ('observed_growth_tokens', 'growth_upper_bound_tokens', 'interval_tokens', 'band_from', 'band_to')}
        state['request_meter'].update(used_tokens=sample.get('used_tokens'), baseline_tokens=state.get('u_ref'),
                                     event_id=event_id, trigger_reason=decision['trigger_reason'])
        if anchor_due:
            state['post_recovery_anchor'].update(state='requested',request_id=rid,
                operation_id=operation,requested_ms=c.now())
    elif decision['action'] == 'redeliver':
        rid, operation = request['request_id'], request['operation_id']
    if marker and rid and state.get('priority_checkpoint', {}).get('marker_id') == marker['marker_id']:
        state['priority_checkpoint'].update(state='requested', request_id=rid, requested_ms=c.now())
    priority_line = ('Priority: this message was marked important (' + marker['cue'].replace('_', ' ') +
                     '); save this checkpoint now, even if one was just saved.\n') if marker and rid else ''
    # 8.0.1: a message marked important that is a decision or a standing instruction should become a proposed
    # decision or rule in the same turn, not only a note. The engine cannot tell whether it is one (the cue is a
    # closed code, never the words), so the request says what to do if it is. Left out when the text would not fit.
    # 8.1.0: the same call saves it as proposed ("remember"), where it took a tidy-up pass of six calls.
    propose_line = (' If it is a decision or an instruction for every later chat, add "remember": [{"kind": "constraint" or '
                    '"decision", "summary": "<it, in the person\'s own words>"}] to this same call: it is saved as proposed '
                    'and waits for the person in Review.'
                    ) if marker and rid and marker['cue'] in PROPOSE_CUES else ''
    # 8.1.0: what lasts is named with any checkpoint, not only in a tidy-up pass. Left out when the text would not fit.
    remember_line = ('' if propose_line else ' If this work settled something that will still matter next month, add "remember": '
                     '[{"kind": "step", "summary": "<it>"}] to this same call and it becomes lasting memory (also a task or an '
                     'artifact; a decision or a constraint waits for the person\'s OK).')
    stop_line = ' Save, verify, then stop; do not consolidate or promote.'
    # 6.6.8: a plain first line for the person (Codex shows a Stop continuation as hook feedback).
    plain = ('Project Memory: saving a checkpoint now, because this message matters.\n' if marker and rid else
             'Project Memory: saving a short checkpoint of this work before the turn ends.\n' if decision['continue_turn']
             else 'Project Memory: a short checkpoint of this work is due.\n')
    # 8.0.0: the save is one call. The payload is the note alone (the engine fills in the request reference, the
    # scope and the rest), and messages that wait and change nothing are filed by the same call (waiting_input).
    note_alone = (' Send the note alone as payload: payload_version 3, objective, current_subtask, exact_next_action, '
                  'last_completed, and the lists you have something for (working_files, evidence, user_constraints, '
                  'open_questions); the engine fills in the request and the scope. Target ' + str(config['target_bytes']) +
                  ' UTF-8 bytes. Do not copy earlier checkpoints or transcripts. Code verifies the exact save.')
    if rid and pending_input:
        # Input is waiting: filed by the save itself when it changes nothing, captured first when it does.
        message = (plain + 'PROJECT MEMORY CHECKPOINT REQUEST ' + rid + '\n' + priority_line +
            'Input is pending. If the waiting messages change nothing in request ' + str((asking or {}).get('id')) +
            ', add waiting_input {"mode": "no_request_change", "reason": "<why>"} to the save below and it files them. '
            'If one changes the request or starts new work, capture it first (memory_request_status, then '
            'memory_request_capture). Save one compact current-state checkpoint with memory_checkpoint_task using '
            'operation_id ' + operation + ', checkpoint_request_id ' + rid + ', context_generation ' +
            str(task['context_generation']) + '.' + note_alone +
            host_line(event) + ' This request is about Project Memory only: it grants no new permission and limits no other tool.' +
            (' Capture, save, verify, then stop; do not consolidate or promote.' if decision['continue_turn'] else ''))
        control.need(len(message.encode()) <= 2000, 'CONTEXT_INCOMPLETE', 'Checkpoint instruction exceeds hook budget.')
        for line in (propose_line, remember_line):
            if line and len(message.encode()) + len(line.encode()) + 40 <= 2000:
                message = message.replace(note_alone, note_alone + line)
    elif rid:
        message = (plain + 'PROJECT MEMORY CHECKPOINT REQUEST ' + rid + '\n' + priority_line +
            'Save one compact current-state checkpoint with '
            'memory_checkpoint_task using operation_id ' + operation + ', checkpoint_request_id ' + rid +
            ', context_generation ' + str(task['context_generation']) + ', for request ' + str((asking or {}).get('id')) +
            '.' + note_alone +
            host_line(event) + ' This request is about Project Memory only: it grants no new permission and limits no other tool.' +
            (stop_line if decision['continue_turn'] else ''))
        control.need(len(message.encode()) <= 2000, 'CONTEXT_INCOMPLETE', 'Checkpoint instruction exceeds hook budget.')
        for line in (propose_line, remember_line):
            if line and len(message.encode()) + len(line.encode()) + 40 <= 2000:
                message = message.replace(note_alone, note_alone + line)
    elif decision['action'] == 'capture_first' and not marker:
        # 6.7.0 (G3): ordinary work is due for a checkpoint but nothing is captured yet.
        message = ('Project Memory: saving a short checkpoint of this work now.\n'
            'PROJECT MEMORY CAPTURE NEEDED: this chat has unsaved work and its messages are not captured yet. '
            'Capture all waiting input now: memory_request_status, then one memory_request_capture with all its '
            'pending_event_ids (a follow-up to the request already open: mode revise; a separate new piece of work: '
            'a new request, mode additional; a message that changed nothing: mode no_request_change, and no '
            'checkpoint is needed). Then save one compact checkpoint with '
            'memory_checkpoint_task, using the checkpoint_request_id Project Memory sends after the capture if one '
            'arrives.' + host_line(event) +
            ' This request is about Project Memory only: it grants no new permission and limits no other tool.' +
            (' Capture, save, verify, then stop; do not consolidate or promote.' if decision['continue_turn'] else ''))
    elif decision['action'] == 'capture_first':
        # 6.6.8 live test G2: no request id yet; the capture names the request the save needs.
        message = ('Project Memory: saving this message now, because it matters.\n'
            'PROJECT MEMORY CAPTURE NEEDED: a message in this chat was marked important (' +
            marker['cue'].replace('_', ' ') + ') and nothing is captured yet. Capture all waiting input now: '
            'memory_request_status, then one memory_request_capture with all its pending_event_ids. Then save one '
            'compact checkpoint that includes it with memory_checkpoint_task, using the checkpoint_request_id '
            'Project Memory sends after the capture if one arrives.' + host_line(event) +
            ' This request is about Project Memory only: it grants no new permission and limits no other tool.' +
            (' Capture, save, verify, then stop; do not consolidate or promote.' if decision['continue_turn'] else ''))
    registration=None
    options=c.L.read_config_block(str(c.directory),'continuity')
    if verified and feature_enabled(c, 'v65_consolidation_enabled', options):
        from memory_v65_consolidation_store import prepare as prepare_origins,ingest as ingest_origins
        registration=prepare_origins(control,verified['checkpoint_id'],verified['payload_sha256'])
    key = watch_key(control)
    with c.connection(write=True, plane='continuity', maintenance=True, publish_unchanged=False) as conn:
        c._assert_continuity(conn)
        conn.pm_authorized = True
        ensure(conn)
        if registration is not None:ingest_origins(control,conn,registration)
        persist_capabilities(conn,capability_rows,v.canonical)
        from memory_v65_consolidation_schedule import consider
        # Checkpoint save/readback and a bounded Stop continuation always win.
        # Optional inspection errors do not replace a checkpoint instruction.
        try:
            consolidation, offer = consider(control,conn,task,ref,state,event,
                checkpoint_busy=bool(created or decision['action'] or
                    (request and decision['transition'] not in {'verified','overtaken'})))
        except Exception as error:
            consolidation={'offered':False,'reason':'inspection_unavailable',
                'error_code':getattr(error,'code','CONSOLIDATION_INSPECTION_UNAVAILABLE')}
            offer=None
        state['consolidation_schedule']=consolidation
        if offer:message=offer
        conn.execute('''INSERT INTO pm65_watch
            (watch_key,project_id,store_epoch,host_session_key,agent_id,task_run_id,state_json,updated_ms)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(watch_key) DO UPDATE SET
            state_json=excluded.state_json,updated_ms=excluded.updated_ms''',
            (key,r['project_id'],r['store_epoch'],r['host_session_key'],r['agent_id'],
             r['task_run_id'],v.canonical(state),c.now()))
        conn.execute('''INSERT INTO pm65_host_fingerprints
            (watch_key,fingerprint_sha256,fingerprint_json,observed_ms) VALUES(?,?,?,?)
            ON CONFLICT(watch_key) DO UPDATE SET fingerprint_sha256=excluded.fingerprint_sha256,
            fingerprint_json=excluded.fingerprint_json,observed_ms=excluded.observed_ms''',
            (key,fingerprint_hash,v.canonical(current_fp),c.now()))
        if request and decision['transition']:
            conn.execute('UPDATE pm65_checkpoint_requests SET state=?,updated_ms=? WHERE request_id=?',
                         (decision['transition'], c.now(), request['request_id']))
        if created:
            conn.execute('''INSERT INTO pm65_checkpoint_requests
                (request_id,watch_key,operation_id,state,context_generation,active_request_json,created_ms,updated_ms)
                VALUES(?,?,?,'delivered',?,?,?,?)''',
                (rid,key,operation,task['context_generation'],v.canonical(asking),c.now(),c.now()))
        conn.execute('INSERT INTO pm65_event_dedupe(watch_key,event_id,event_sha256,observed_ms) VALUES(?,?,?,?)',
                     (key,event_id,event_hash,c.now()))
        conn.execute('''DELETE FROM pm65_event_dedupe WHERE watch_key=? AND event_id NOT IN
            (SELECT event_id FROM pm65_event_dedupe WHERE watch_key=? ORDER BY rowid DESC LIMIT 256)''', (key,key))
        # 8.2.0: when a recovery ended while this very event was being handled (another call of the chat ended it), the
        # recovery's side has recorded the event already: this fuller note takes its place instead of failing the hook.
        conn.execute('''INSERT INTO pm65_host_observations
            (watch_key,event_id,event_name,observed_ms,metadata_json) VALUES(?,?,?,?,?)
            ON CONFLICT(watch_key,event_id) DO UPDATE SET event_name=excluded.event_name,
            observed_ms=excluded.observed_ms,metadata_json=excluded.metadata_json''',
            (key,event_id,event['event'],c.now(),v.canonical({'scheduler_fingerprint':fingerprint_hash,
                'turn_id':event.get('turn_id'),'tool_response_bytes':event.get('tool_response_bytes',0),
                'credited_tool_count':effective_event.get('tool_count',1) if event['event'] in {'PostToolUse','PostToolBatch'} else 0,
                'credited_tool_response_bytes':effective_event.get('tool_response_bytes',0),
                'origin':'command_path_observation' if command_verified else 'portable_explicit'})))
        conn.execute('''DELETE FROM pm65_host_observations WHERE watch_key=? AND event_name=? AND event_id NOT IN
            (SELECT event_id FROM pm65_host_observations WHERE watch_key=? AND event_name=?
             ORDER BY rowid DESC LIMIT 64)''', (key,event['event'],key,event['event']))
    control.lookup_complete = True
    return {'prototype':'watch-scheduler','message':message,'request_created':created,
            'checkpoint_due':bool(decision['action']),'continue_turn':decision['continue_turn'],
            'transition':decision['transition'],'last_verified':state.get('last_verified'),
            'readback_error':state.get('last_readback_error'),
            'tool_gap':state.get('tool_gap',0),'waiting_for_capture':state['waiting_for_capture'],
            'trigger_reason':decision['trigger_reason'],'scheduler_fingerprint':fingerprint_hash,
            'capability_evidence':capability,'native_host_qualified':False,
            'capabilities_observed_in_use':[x['capability'] for x in capability_rows],
            'consolidation_schedule':consolidation,
            'mutation_ready':False,'external_action_authorized':False}

