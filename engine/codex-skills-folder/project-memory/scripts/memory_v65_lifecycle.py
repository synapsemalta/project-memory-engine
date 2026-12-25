# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Exact-task lifecycle routing with durable reset reservations.

Each observation is serialized under the existing owner/worktree/task locks.
Independent context_reset children run only after those locks and connections
are released. No input capture, semantic promotion or recovery-completion claim
is made here.
"""
import contextlib
import copy
import json
import os
import uuid
from memory_v65_adapter_codex import read_meter
from memory_v65_adapter_base import AdapterUnavailable,capacity_baseline
from memory_v65_episodes import observe
from memory_v65_episode_store import persist,pending_resets,record_reset,recovery_episode
from memory_v65_schema import ensure

RECOVERY='PROJECT MEMORY RECOVERY REQUIRED. This lifecycle episode has one recorded reset. Resume this exact task and reconcile current input before dependent memory writes; bounded recovery must complete before automatic checkpoint scheduling resumes.'


@contextlib.contextmanager
def locked(control):
    with control.f._owner_guard():
        with control.c.connection(maintenance=True) as conn:task=control._task(conn)
        with control.c._coordinate(task_id=task['task_id'],worktree_id=task['worktree_id']):
            yield task


def snapshot(control,key,event_id,event_hash):
    c,v,r=control.c,control.v,control.r
    with c.connection(maintenance=True) as conn:
        task=control._task(conn)
        floor=0
        for reason in ('compaction','host_restart'):
            raw=v.metadata(conn).get('pm62_context_reset_host_'+v.digest({'task_run_id':task['task_run_id'],'reason':reason}))
            prior_reset=v.strict_loads(raw) if raw is not None else None
            control.need(prior_reset is None or (type(prior_reset) is dict and
                set(prior_reset)=={'observed_host_generation','effect_generation'} and
                all(type(prior_reset[k]) is int and 0<=prior_reset[k]<=2**53 for k in prior_reset)),
                'RECOVERY_REQUIRED','Invalid API2 lifecycle generation counter.')
            floor=max(floor,prior_reset['observed_host_generation'] if prior_reset else 0)
    with c.connection(plane='continuity',maintenance=True) as conn:
        c._assert_continuity(conn)
        row=conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone() if v.table_exists(conn,'pm65_watch') else None
        state=v.strict_loads(row[0]) if row else {}
        prior=conn.execute('SELECT event_sha256,observed_generation FROM pm65_episode_event_dedupe WHERE watch_key=? AND event_id=?',
            (key,event_id)).fetchone() if v.table_exists(conn,'pm65_episode_event_dedupe') else None
        pending=pending_resets(conn,key) if row and v.table_exists(conn,'pm65_compaction_episodes') else []
    if prior:
        control.need(prior[0]==event_hash,'INPUT_IDENTITY_CONFLICT','Lifecycle event identity changed on replay.')
        control.need(r['context_generation'] in (prior[1],task['context_generation']),
            'REBASE_REQUIRED','Lifecycle replay generation does not match the stored event.')
    else:
        with c.connection(maintenance=True) as conn:task=control._task(conn,mutable=True)
    return task,state,prior,pending,int(floor)


def drain(control,key,items):
    c,r=control.c,control.r
    results=[]
    for item in items:
        control.need(isinstance(item.get('request'),dict),'RECOVERY_REQUIRED','Confirmed episode has no exact reset reservation.')
        # _child retains the parent's deadline but executes outside its locks.
        result=control._child('context_reset',copy.deepcopy(item['request']))
        control.delegated=None
        control.need(result.get('ok') is True and result.get('commit_state')=='committed',
            'EPISODE_RESET_PENDING','The reserved reset is unresolved; keep its exact operation ID. Reset error: '+str((result.get('error') or {}).get('code','unknown')))
        c.fault('pm65_episode_reset_committed',episode_id=item['episode_id'],receipt_id=result.get('receipt_id'))
        with locked(control):
            with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                c._assert_continuity(conn);conn.pm_authorized=True
                record_reset(conn,key,item['episode_id'],result,now_ms=c.now())
        # This generation comes only from the actual committed reset of this
        # exact task. It is not a model-supplied replacement for stale input.
        r['context_generation']=result['data']['context_generation']
        results.append({'episode_id':item['episode_id'],'operation_id':item['operation_id'],
            'receipt_id':result['receipt_id'],'context_generation':r['context_generation'],
            'replayed':bool(result.get('replayed'))})
    return results


def _chat_log_flags(event):
    """6.6.1: booleans only (never the path) describing the chat log a prompt hook
    named, so a helper chat that never writes one can be told apart later
    (live test 9: three such chats were still bound to automatic tasks)."""
    path = event.get('transcript_path')
    given = isinstance(path, str) and bool(path)
    absolute = given and os.path.isabs(path)
    return {'path_given': given, 'absolute': absolute, 'exists': bool(absolute and os.path.exists(path))}


def _observation_metadata(control, event, current, cue_code=None):
    from memory_v65_capabilities import command_origin
    meta = {'origin': 'command_path_observation' if command_origin(control, event) else 'portable_explicit',
            'episode_pending': current.get('episode_pending', False), 'recovery_due': current.get('recovery_due', False)}
    if event.get('event') == 'UserPromptSubmit':
        meta['chat_log'] = _chat_log_flags(event)
        meta['priority_cue'] = cue_code   # 6.6.8 (F62): a closed code or None, never content
        if event.get('host_notice'):
            meta['host_notice'] = event['host_notice']   # 7.7.0: a closed kind, never content
    return meta


PRIORITY_PROMPT = ('Project Memory: this message was marked important ({cue}). Capture it with any other '
                   'waiting input and save a checkpoint that includes it before this turn ends.')


def _mark_priority(control, current, event, event_id, key, task):
    """6.6.8 (F62): mark a prompt that carries an importance cue, or that arrived while the
    chat's previous turn was still running (a steer), for its own checkpoint."""
    from memory_v65_config import parse
    from memory_v65_priority import mark, mid_turn
    c, r = control.c, control.r
    if event.get('event') != 'UserPromptSubmit' or r['agent_id'] != 'root':
        return None
    if event.get('host_notice'):
        # 7.7.0: Claude Code's own notice (a background task finished, a monitor event, another agent's message)
        # is recorded as a host notice that changes no request: counted here, never marked important and never
        # taken as the person's last prompt (it often arrives mid-turn, which marked it "mid turn" before).
        notices = current.get('host_notices') if isinstance(current.get('host_notices'), dict) else {}
        current['host_notices'] = {'count': int(notices.get('count') or 0) + 1, 'last_ms': c.now(),
                                   'kind': event['host_notice'], 'classified': 'no_request_change'}
        return None
    # 6.6.8 live test G1: prompts never reach the scheduler, so remember when the last one came.
    previous_prompt = current.get('last_prompt_ms')
    current['last_prompt_ms'] = c.now()
    switches, _ = parse(c.L.read_config_block(str(c.directory), 'continuity'),
                        keys=('priority_checkpoint_enabled', 'priority_checkpoint_max_per_hour'))
    if not switches['priority_checkpoint_enabled']:
        return None
    code = event.get('priority_cue') or ('mid_turn' if mid_turn(current, now_ms=c.now(),
                                                         previous_prompt_ms=previous_prompt) else None)
    if code:
        mark(current, watch_key=key, event_id=event_id, cue_code=code, turn_id=event.get('turn_id'),
             input_revision=task['input_revision'], context_generation=task['context_generation'],
             now_ms=c.now(), max_per_hour=switches['priority_checkpoint_max_per_hour'])
    return code


def process(control):
    from memory_v65_watch import watch_key
    from memory_v65_capabilities import command_origin
    c,v,r=control.c,control.v,control.r
    key=watch_key(control);event=r['v65_event']
    event_id=r.get('event_id') or r['operation_id'];event_hash=v.digest(event)
    resets=[];duplicate=False
    # Bounded retry handles another process installing a reservation between
    # the initial inspection and our observation transaction.
    for _ in range(3):
        with locked(control):task,state,prior,pending,floor=snapshot(control,key,event_id,event_hash)
        if pending:
            resets.extend(drain(control,key,pending))
            continue
        with locked(control):
            task,state,prior,pending,floor=snapshot(control,key,event_id,event_hash)
            if pending:continue
            if prior:
                duplicate=True
                break
            if event.get('host')=='claude-code':
                from memory_v65_host import read_claude
                meter=read_claude(control,event,state.get('episode_meter_cursor'),now_ms=c.now(),state=state)
            elif event.get('host')=='openclaw':
                # 7.7.0: the token counts OpenClaw reported, sent by Project Memory's own OpenClaw plugin with Stop
                from memory_v65_host import read_openclaw
                meter=read_openclaw(control,event,state.get('episode_meter_cursor'),now_ms=c.now())
            else:
                meter=read_meter(event.get('transcript_path',''),event['session_id'],
                    state.get('episode_meter_cursor'),now_ms=c.now())
            # Recovery observes the meter even while the scheduler is paused.
            # Keep the task's baseline when a file error discarded its cursor;
            # otherwise a new tail read could inflate recovery's allowance.
            baseline=state.get('capacity_baseline')
            try:baseline=capacity_baseline(meter.get('sample') if meter.get('available') else None,baseline)
            except AdapterUnavailable as error:
                meter={**meter,'available':False,'fresh':False,'sample':None,'reason':error.reason}
            previous=state.get('episode_cursor',{})
            seeded=copy.deepcopy(previous) if previous else {'format':1,'watch_key':key,'sequence':floor}
            seeded['sequence']=max(seeded['sequence'],floor)
            if event['event']=='SessionStart' and event.get('source') in {'startup','resume','clear','fork'}:
                # A separately recorded context reset is fresh evidence too.
                # Do not reuse a restart episode belonging to an older actual
                # task generation merely because no numeric sample changed.
                with c.connection(plane='continuity',maintenance=True) as conn:
                    c._assert_continuity(conn)
                    known=conn.execute('SELECT reset_request_json FROM pm65_compaction_episodes WHERE watch_key=? AND reset_receipt_id IS NOT NULL ORDER BY seq DESC LIMIT 1',
                        (key,)).fetchone() if v.table_exists(conn,'pm65_compaction_episodes') else None
                if known is not None:
                    generation=v.strict_loads(known[0]).get('context_generation')
                    control.need(type(generation) is int and generation>=0,'RECOVERY_REQUIRED','Invalid prior episode generation.')
                    if generation+1!=task['context_generation']:
                        seeded['activity']=seeded.get('activity',0)+1
            decision=observe(seeded,event,meter,watch_key=key,now_ms=c.now())
            reservations={}
            for ep in decision['episodes']:
                if ep['episode_id'] in decision['reset_episode_ids']:
                    reservations[ep['episode_id']]={k:r[k] for k in
                        ('api_version','project_id','store_epoch','host_session_key','agent_id','task_run_id')}
                    reservations[ep['episode_id']].update(request_id=str(uuid.uuid4()),
                        operation_id=ep['reset_operation_id'],context_generation=task['context_generation'],
                        previous_context_generation=task['context_generation'],
                        reason='host_restart' if ep['opened_by']=='SessionStartRestart' else 'compaction',
                        observed_host_generation=ep['seq'],deadline_ms=r.get('deadline_ms',10000))
            with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                c._assert_continuity(conn);conn.pm_authorized=True;ensure(conn)
                conn.execute("""INSERT OR IGNORE INTO pm65_watch
                    (watch_key,project_id,store_epoch,host_session_key,agent_id,task_run_id,state_json,updated_ms)
                    VALUES(?,?,?,?,?,?,?,?)""",(key,r['project_id'],r['store_epoch'],r['host_session_key'],
                    r['agent_id'],r['task_run_id'],v.canonical(state),c.now()))
                persist(conn,key,previous,decision,reservations,now_ms=c.now())
                current=v.strict_loads(conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()[0])
                current['capacity_baseline']=baseline
                current['episode_meter_cursor']=meter.get('cursor')
                if event.get('host')=='claude-code':
                    if 'claude_pending_model' in state:current['claude_pending_model']=state['claude_pending_model']
                    else:current.pop('claude_pending_model',None)
                sample=meter.get('sample') or {}
                latest=decision['state'].get('latest_episode') or {}
                if latest.get('state') in {'pending','not_completed','blocked'}:
                    # An attempt that has not reset this context cannot replace
                    # the completed episode to which fresh occupancy belongs.
                    acknowledged=recovery_episode(conn,key,task['context_generation'])
                    if acknowledged is not None:latest=acknowledged
                from memory_v65_recovery_meter import remember_source
                remember_source(control,current,event,meter,latest.get('episode_id'))
                current['recovery_meter']={
                    'episode_id':latest.get('episode_id'),
                    'available':meter.get('available') is True,'fresh':meter.get('fresh') is True,
                    'after_episode':latest.get('post_sample_seq') is not None and
                        sample.get('sequence')!=latest.get('pre_sample_seq'),
                    'sample':{k:sample[k] for k in ('sequence','used_tokens','window_tokens','timestamp_ms') if k in sample}}
                # 6.6.0: a recovery stalled past its window stops pausing this chat's bookmarks.
                from memory_v65_config import parse
                from memory_v65_recovery_finish import time_out_stalled
                window,_=parse(c.L.read_config_block(str(c.directory),'continuity'),keys=('stalled_recovery_timeout_minutes',))
                time_out_stalled(conn,key,current,task['context_generation'],now_ms=c.now(),
                                 limit_ms=window['stalled_recovery_timeout_minutes']*60000)
                cue_code=_mark_priority(control,current,event,event_id,key,task)
                conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?',(v.canonical(current),key))
                conn.execute("""INSERT INTO pm65_episode_event_dedupe
                    (watch_key,event_id,event_sha256,observed_generation,observed_ms) VALUES(?,?,?,?,?)""",
                    (key,event_id,event_hash,task['context_generation'],c.now()))
                conn.execute("""DELETE FROM pm65_episode_event_dedupe WHERE watch_key=? AND event_id NOT IN
                    (SELECT event_id FROM pm65_episode_event_dedupe WHERE watch_key=? ORDER BY rowid DESC LIMIT 256)""",(key,key))
                blocked=bool(current.get('episode_pending') or current.get('reset_pending') or current.get('recovery_due'))
                if blocked or event['event'] not in {'PostToolUse','PostToolBatch','Stop','Interrupt','PreModelSwitch','PostModelSwitch'}:
                    conn.execute("""INSERT OR IGNORE INTO pm65_host_observations
                        (watch_key,event_id,event_name,observed_ms,metadata_json) VALUES(?,?,?,?,?)""",
                        (key,event_id,event['event'],c.now(),v.canonical(_observation_metadata(control,event,current,cue_code))))
                    conn.execute("""DELETE FROM pm65_host_observations WHERE watch_key=? AND event_name=? AND event_id NOT IN
                        (SELECT event_id FROM pm65_host_observations WHERE watch_key=? AND event_name=? ORDER BY rowid DESC LIMIT 64)""",
                        (key,event['event'],key,event['event']))
                state=current
            c.fault('pm65_episode_observed',event_id=event_id,reset_episode_ids=decision['reset_episode_ids'])
        # Newly confirmed reservations are settled outside the observation locks.
        with locked(control):
            with c.connection(plane='continuity',maintenance=True) as conn:pending=pending_resets(conn,key)
        resets.extend(drain(control,key,pending))
        break
    else:control.need(False,'STORAGE_BUSY','Compaction observation is busy; retain the event identity.')
    with locked(control):
        task,state,_,pending,_=snapshot(control,key,event_id,event_hash)
    blocked=bool(pending or state.get('episode_pending') or state.get('recovery_due'))
    acknowledged=None
    if state.get('recovery_due'):
        with c.connection(plane='continuity',maintenance=True) as conn:
            c._assert_continuity(conn);acknowledged=recovery_episode(conn,key,task['context_generation'])
    control.lookup_complete=True
    message=RECOVERY if state.get('recovery_due') or pending else None
    if message is None and event['event']=='UserPromptSubmit' and not duplicate:
        # 6.6.8 live test G2: say at once that this message is marked; a model may otherwise
        # leave it uncaptured, and nothing can be asked for before something is captured.
        from memory_v65_priority import marker_id
        held=state.get('priority_checkpoint') or {}
        if held.get('state')=='pending' and held.get('marker_id')==marker_id(key,event_id):
            message=PRIORITY_PROMPT.format(cue=str(held.get('cue')).replace('_',' '))
    return {'prototype':'episode-routing','context_generation':task['context_generation'],
        'episode_pending':bool(state.get('episode_pending')),'recovery_due':bool(state.get('recovery_due')),
        'reset_pending':bool(pending),'episode':state.get('episode_cursor',{}).get('latest_episode'),
        'recovery_episode':acknowledged,
        'restart_receipt_id':acknowledged.get('reset_receipt_id') if acknowledged and 'SessionStartRestart' in acknowledged.get('signals',{}) else None,
        'recovery_accounting_end':copy.deepcopy(state.get('recovery_accounting_end')),
        'resets':resets,'deduplicated_episode_event':duplicate,
        'allow_scheduler':not blocked and event['event'] in {'PostToolUse','PostToolBatch','Stop','Interrupt','PreModelSwitch','PostModelSwitch'},
        'message':message,
        'continue_turn':False,'checkpoint_due':False,'native_host_qualified':False,
        'mutation_ready':False,'external_action_authorized':False}
