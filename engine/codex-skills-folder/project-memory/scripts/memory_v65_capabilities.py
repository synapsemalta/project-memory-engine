# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""In-use capability evidence, recorded only on existing checkpoint/hook writes.

These observations never confer input/source authority or full native suite
qualification. Portable API JSON cannot supply either of the internal origins.
"""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class CommandHookObservation:
    host_session_key: str
    agent_id: str
    event_name: str
    delivery_id: Optional[str]


def command_path_origin(control,event):
    """Internal command provenance, independent of optional host delivery IDs.

    SessionStart may have no delivery ID. Its private capability still identifies
    the command path; episode/card ledgers provide their own deduplication.
    This does not attest host delivery or let portable JSON create the capability.
    """
    origin=getattr(control.c,'pm65_command_observation',None)
    return bool(isinstance(origin,CommandHookObservation) and
        (origin.host_session_key,origin.agent_id,origin.event_name,origin.delivery_id)==
        (control.r['host_session_key'],control.r['agent_id'],event['event'],control.r.get('event_id')))


def command_origin(control,event):
    # Capability calibration still requires a distinct host delivery identity.
    origin=getattr(control.c,'pm65_command_observation',None)
    return bool(command_path_origin(control,event) and origin.delivery_id)


def checkpoint_transport(control):
    """Capture SDK identity at the actual write, never from model-supplied JSON."""
    identity=getattr(control.c,'native_request_identity',None)
    if (not isinstance(identity,dict) or not all(isinstance(identity.get(k),str) and
            0<len(identity[k])<=256 for k in ('thread_id','turn_id')) or
            control.r['host_session_key']!='codex:'+identity['thread_id']):
        return None
    from memory_v65_adapter_codex import ADAPTER_VERSION
    from memory_v65_fingerprint import current
    observation=current(control.c.directory.parent,ADAPTER_VERSION)
    # Bind to the last actual command-path observation of this exact task at
    # save time. A subsequent interpreter change cannot reuse this pairing.
    from memory_v65_watch import watch_key
    from memory_v65_runtime_pair import create
    command=None
    with control.c.connection(plane='continuity',maintenance=True) as conn:
        control.c._assert_continuity(conn)
        if control.v.table_exists(conn,'pm65_watch'):
            row=conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(watch_key(control),)).fetchone()
            if row:
                command=control.v.strict_loads(row['state_json']).get('command_fingerprint')
    return {'format':2,'source':'sdk_request_context','native_identity':{k:identity[k] for k in ('thread_id','turn_id')},
            'fingerprint_sha256':observation['fingerprint']['sha256'],
            'runtime_pair':create(command,observation['fingerprint']),
            'version_observed':observation['active_versions'].get('available') is True,
            'integration_observed':observation['integration']['integration_observation_complete'] is True and
                                   observation['integration']['hook_entries_present'] is True,
            'input_authority':False,'native_host_qualified':False}


def receipt_transport(control,conn,*,checkpoint_id,payload_sha256,operation_id=None):
    """Return only transport metadata tied to this exact committed checkpoint."""
    if operation_id:
        row=conn.execute('''SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=?
            AND task_run_id=? AND store_epoch=? AND operation_type='checkpoint_task' ''',
            (control.c._owner_key(),operation_id,control.r['task_run_id'],control.r['store_epoch'])).fetchone()
        rows=[row] if row else []
    else:
        # The checkpoint ID is an engine UUID, not a caller-controlled LIKE
        # expression. A bounded receipt suffix avoids unbounded historical scans.
        rows=conn.execute('''SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND task_run_id=?
            AND store_epoch=? AND operation_type='checkpoint_task' ORDER BY committed_at_ms DESC,rowid DESC LIMIT 64''',
            (control.c._owner_key(),control.r['task_run_id'],control.r['store_epoch'])).fetchall()
    for row in rows:
        result=control.v.strict_loads(row['result_json']);data=result.get('data',{})
        if data.get('checkpoint_id')==checkpoint_id and data.get('payload_sha256')==payload_sha256:
            observed=data.get('checkpoint_transport_observation')
            if observed:
                return {'receipt_id':row['receipt_id'],'operation_id':row['operation_id'],**observed}
    return None


def observe(state,*,fingerprint,event,command_verified):
    """Count actual command-path deliveries separately from portable fixtures."""
    from memory_v65_scheduler import memory_tool
    key=fingerprint['sha256']
    if command_verified:
        # Portable hook API calls may not replace the command-runtime evidence.
        import copy
        state['command_fingerprint']=copy.deepcopy(fingerprint)
    previous=state.get('capability_observation',{})
    if previous.get('fingerprint_sha256')!=key:
        previous={'fingerprint_sha256':key,'command_tool_events':0,'portable_tool_events':0}
    if event['event'] in {'PostToolUse','PostToolBatch'} and not memory_tool(event.get('tool_name')):
        name='command_tool_events' if command_verified else 'portable_tool_events'
        previous[name]=min(1000000,previous.get(name,0)+event.get('tool_count',1))
    state['capability_observation']=previous


def evidence_for_readback(control,state,verified,request,observation,*,command_verified):
    """Passive evidence from ordinary use; never force a test save in a live store.

    Five distinct command-path tool observations plus a native checkpoint/readback
    establish the counter fallback in use. A request-ID echo additionally observes
    model-visible delivery. Meter parsing alone never verifies its semantics.
    """
    if not verified or not command_verified:return []
    if (observation['fingerprint'].get('components') or {}).get('host')=='claude-code':
        return claude_code_evidence(control,state,verified,observation)
    if (observation['fingerprint'].get('components') or {}).get('host')=='openclaw':
        return openclaw_evidence(control,state,verified,observation)
    transport=verified.get('transport_observation') or {}
    fingerprint=observation['fingerprint']['sha256']
    native=transport.get('native_identity') or {}
    from memory_v65_runtime_pair import matches
    pair=transport.get('runtime_pair')
    paired=(transport.get('format')==2 and type(transport.get('format')) is int
        and matches(pair,observation['fingerprint'],'hook')
        and pair['mcp_fingerprint_sha256']==transport.get('fingerprint_sha256'))
    # Historical receipts from the earlier exact-interpreter contract are only
    # eligible for that exact fingerprint; they cannot establish a mixed pair.
    legacy=('format' not in transport and transport.get('fingerprint_sha256')==fingerprint)
    if not (transport.get('source')=='sdk_request_context' and
            (paired or legacy) and transport.get('version_observed') is True and
            transport.get('integration_observed') is True and observation['active_versions'].get('available') is True and
            observation['integration']['integration_observation_complete'] is True and
            observation['integration']['hook_entries_present'] is True and
            control.r['host_session_key']=='codex:'+str(native.get('thread_id')) and
            transport.get('receipt_id')):
        return []
    if paired:
        import copy
        state['last_runtime_pair']=copy.deepcopy(pair)
    capabilities=['checkpoint_readback','mcp_connection','native_identity','hook_execution']
    counter=state.get('capability_observation',{})
    if counter.get('fingerprint_sha256')==fingerprint and counter.get('command_tool_events',0)>=5:
        capabilities.append('toolgap')
    echoed=bool(request and verified.get('checkpoint_request_id')==request['request_id'] and
                state.get('request_command_origin') and state.get('request_fingerprint')==fingerprint)
    if echoed:capabilities.append('model_visible_delivery')
    from memory_v65_qualification import reference_for_meter
    reference,_=reference_for_meter(observation['fingerprint'],
        control.c.directory/'references/COMPATIBILITY-EVIDENCE.json')
    if reference and state.get('meter_available') is True and state.get('meter_fresh') is True:
        capabilities.append('meter')
    # A matching numeric-interface reference plus this exact local native save
    # can verify use here. Parsing or a reference alone never upgrades the meter.
    return [{'fingerprint_sha256':fingerprint,'capability':name,
        'evidence_key':'use:'+transport['receipt_id'],'state':'verified_in_use','observed_ms':control.c.now(),
        'evidence':{'checkpoint_id':verified['checkpoint_id'],'payload_sha256':verified['payload_sha256'],
            'receipt_id':transport['receipt_id'],'operation_id':transport['operation_id'],
            'runtime_pair':pair if paired else None,
            'native_identity':native,'command_tool_events':counter.get('command_tool_events',0),
            'checkpoint_request_id':verified.get('checkpoint_request_id') if echoed else None,
            'meter_reference':reference if name=='meter' else None,
            'scope':'In-use command-path/SDK/checkpoint correlation; not a full native suite pass.',
            'native_host_qualified':False,'source_authority':False}} for name in capabilities]


CLAUDE_CODE_SCOPE=('Claude Code in use: tool events through the installed hook command plus a checkpoint from this '
    'same chat, saved while the project\'s Claude Code switch is on, read back. Switches on automatic checkpoint '
    'requests only; not native identity, a meter qualification, source authority or a host qualification.')


def claude_code_evidence(control,state,verified,observation):
    """7.3.0: Claude Code's own in-use evidence.

    Claude Code sends no SDK chat identity, so the Codex check above can never pass
    for it and its automatic checkpoint requests stayed off (7.2.1: none in the
    terminal or the desktop app). Five or more tool events through the installed hook
    command for this fingerprint, plus a checkpoint receipt from this exact chat
    (its owner key) read back while Setup's "Claude Code may save without asking"
    switch is on for the project, verify the tool-gap fallback in use. Nothing else.
    """
    from memory_v651_standing_grant import claude_code_switch
    return _hook_host_evidence(control,state,verified,observation,'claude-code:',claude_code_switch,
                               'claude-code-use:',CLAUDE_CODE_SCOPE)


OPENCLAW_SCOPE=('OpenClaw in use: tool events through Project Memory\'s OpenClaw plugin plus a checkpoint from this '
    'same chat, saved while the project\'s OpenClaw switch is on, read back. Switches on automatic checkpoint '
    'requests only; not native identity, a meter qualification, source authority or a host qualification.')


def openclaw_evidence(control,state,verified,observation):
    """7.7.0: OpenClaw's in-use evidence, by Claude Code's rule: five or more tool events through the plugin's hook
    call for this fingerprint, plus a checkpoint receipt from this exact chat read back while Setup's "OpenClaw may
    save without asking" switch is on for the project, verify the tool-gap fallback in use. Nothing else."""
    from memory_v651_standing_grant import openclaw_switch
    return _hook_host_evidence(control,state,verified,observation,'openclaw:',openclaw_switch,
                               'openclaw-use:',OPENCLAW_SCOPE)


def _hook_host_evidence(control,state,verified,observation,prefix,switch_of,key_prefix,scope):
    fingerprint=observation['fingerprint']['sha256']
    integration=observation.get('integration') or {}
    counter=state.get('capability_observation',{})
    if not (str(control.r.get('host_session_key','')).startswith(prefix) and
            integration.get('integration_observation_complete') is True and
            integration.get('hook_entries_present') is True and
            counter.get('fingerprint_sha256')==fingerprint and counter.get('command_tool_events',0)>=5):
        return []
    switch=switch_of(control.c.directory.parent)
    if switch.get('active') is not True:return []
    with control.c.connection(plane='continuity',maintenance=True) as conn:
        rows=conn.execute('''SELECT receipt_id,operation_id,result_json FROM pm_continuity_receipts WHERE owner_key=?
            AND task_run_id=? AND store_epoch=? AND operation_type='checkpoint_task'
            ORDER BY committed_at_ms DESC,rowid DESC LIMIT 64''',
            (control.c._owner_key(),control.r['task_run_id'],control.r['store_epoch'])).fetchall()
    receipt=None
    for row in rows:
        data=(control.v.strict_loads(row['result_json']) or {}).get('data',{})
        if data.get('checkpoint_id')==verified['checkpoint_id'] and data.get('payload_sha256')==verified['payload_sha256']:
            receipt=row;break
    if receipt is None:return []
    return [{'fingerprint_sha256':fingerprint,'capability':'toolgap','evidence_key':key_prefix+receipt['receipt_id'],
        'state':'verified_in_use','observed_ms':control.c.now(),
        'evidence':{'checkpoint_id':verified['checkpoint_id'],'payload_sha256':verified['payload_sha256'],
            'receipt_id':receipt['receipt_id'],'operation_id':receipt['operation_id'],
            'grant_id':switch['grant']['grant_id'],'command_tool_events':counter.get('command_tool_events',0),
            'scope':scope,'native_host_qualified':False,'source_authority':False}}]


def persist(conn,rows,canonical):
    for row in rows:
        conn.execute('''INSERT INTO pm65_compat_evidence
            (fingerprint_sha256,capability,evidence_key,state,evidence_json,observed_ms) VALUES(?,?,?,?,?,?)
            ON CONFLICT(fingerprint_sha256,capability,evidence_key) DO UPDATE SET
            state=excluded.state,evidence_json=excluded.evidence_json,observed_ms=excluded.observed_ms''',
            (row['fingerprint_sha256'],row['capability'],row['evidence_key'],row['state'],
             canonical(row['evidence']),row['observed_ms']))


def latest_rows(conn,fingerprint,names,*,include_history=False,history_fingerprints=None,include_proof=False):
    """A fixed number of small indexed reads, independent of history length."""
    rows=[]
    fields='rowid,fingerprint_sha256,capability,evidence_key,state,observed_ms'
    if include_proof:fields+=',substr(evidence_json,1,16385) AS proof_json'
    for name in names:
        row=conn.execute('SELECT '+fields+''' FROM pm65_compat_evidence
            WHERE fingerprint_sha256=? AND capability=? ORDER BY observed_ms DESC,rowid DESC LIMIT 1''',
            (fingerprint,name)).fetchone()
        if row:rows.append(dict(row))
        if include_history and (history_fingerprints is None or history_fingerprints):
            history=sorted(set(history_fingerprints or []))
            if len(history)>65:raise ValueError('Historical fingerprint selection exceeds its bound.')
            clause=' AND fingerprint_sha256 IN ('+','.join('?' for _ in history)+')' if history else ''
            old=conn.execute('SELECT '+fields+''' FROM pm65_compat_evidence
                WHERE capability=? AND state IN ('qualified','verified_in_use')
                '''+clause+' ORDER BY observed_ms DESC,rowid DESC LIMIT 1',(name,*history)).fetchone()
            if old and (not row or old['rowid']!=row['rowid']):rows.append(dict(old))
    return sorted(rows,key=lambda x:(x['observed_ms'],x['rowid']),reverse=True)
