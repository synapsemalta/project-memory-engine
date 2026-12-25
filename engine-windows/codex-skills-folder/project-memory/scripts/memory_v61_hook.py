# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded event adapter for schema 7/8. Raw user content is never retained.

A delivered hook fixture proves adapter behavior, not native host qualification.
"""
from __future__ import annotations

from memory_v65_features import feature_enabled
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
import re
import uuid


def _delivery_id(event, name):
    """A turn groups events; it is never a per-delivery replay identity."""
    keys = ['compaction_id', 'event_id', 'record_id']
    if name in {'PostToolUse', 'PostToolBatch'}:
        keys += ['tool_use_id', 'tool_call_id']
    for key in keys:
        value = event.get(key)
        if isinstance(value, str) and value:
            return value
    if name=='PostToolBatch' and isinstance(event.get('tool_calls'),list):
        calls=event['tool_calls']
        ids=[item.get('tool_use_id') for item in calls if isinstance(item,dict)]
        if 1<=len(ids)<=128 and len(ids)==len(calls) and all(isinstance(x,str) and 0<len(x)<=256 for x in ids) and len(set(ids))==len(ids):
            return 'batch:'+str(uuid.uuid5(uuid.NAMESPACE_URL,'pm650-claude-batch:'+json.dumps(sorted(ids),separators=(',',':'))))
    # Hosts without an actual delivery ID cannot establish an exact retry.
    # Preserve every observation instead of silently collapsing the whole turn.
    return None


def _opaque_delivery_id(foundation,value):
    """Keep a host delivery ID stable for exact replay without failing its screen.

    Host tool-call IDs are random (Codex uses call_ plus 32 hex digits). About
    one in twenty contains 13+ consecutive decimal digits and so looks like a
    card number to the identity screen, which refused that whole hook. Such an
    ID is stored only as a stable UUID derived from it.
    """
    if value is None:return None
    try:
        if (isinstance(value,str) and 0<len(value)<=128 and
                re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:@/+-]*',value) and foundation._metadata_is_screened(value)):
            return value
    except Exception:pass
    return 'host-delivery:'+str(uuid.uuid5(uuid.NAMESPACE_URL,'pm-host-delivery:'+str(value)))


def _no_chat_log(event,wait_seconds=0.3):
    """6.6.7: true only when a Codex prompt names no chat log at all.

    The content-free chat-log flags recorded since 6.6.1 (pm65_host_observations,
    memory_v65_lifecycle._chat_log_flags) settled what 6.6.0 guessed: every Codex helper chat seen
    then (one prompt, then Stop, no tools; 36 of 36 in two real
    projects) arrived WITHOUT transcript_path, while every real chat (15 of 15) named
    an absolute one, sometimes before Codex had written the file. So a named path,
    absolute or relative, existing or not yet, is never a reason to skip, and no
    waiting is needed. `wait_seconds` is kept for callers of the 6.6.0 signature.
    """
    path=event.get('transcript_path')
    return not (isinstance(path,str) and bool(path))


def _earlier_waiting(core,module,owner,event_id):
    """6.6.8: how many other messages of this chat still wait for capture (a count only)."""
    try:
        with core.connection(maintenance=True) as conn:
            row=conn.execute("SELECT COUNT(*) FROM pm_input_events WHERE ingress_owner_key=? AND state='pending' AND event_id!=?",
                             (module.digest(owner),event_id)).fetchone()
            return int(row[0]) if row else 0
    except (module.PMError,OSError,ValueError,core.L.sqlite3.Error):
        return 0


def _new_request_hint(core,module,current):
    """7.7.0: the sentence that suggests a new request when this chat's selected request has grown long (revised many
    times or near its size limit: memory_v62_requests.new_request_hint), else ''. Numbers only; never raises."""
    try:
        requests=module.load_module('pm770_hook_request_hint','memory_v62_requests.py')
        with core.connection(maintenance=True) as conn:
            row=conn.execute('SELECT active_request_id FROM pm_request_bindings WHERE task_run_id=? AND selected=1 LIMIT 1',
                             (current['task_run_id'],)).fetchone()
            if row is None:return ''
            _,payload=core._head(conn,'task',row[0])
        hint=requests.new_request_hint(((payload or {}).get('content') or {}).get('request'))
    except Exception:  # noqa: BLE001 - a hint never changes what the hook records
        return ''
    if not hint:return ''
    why=('revised '+str(hint['revisions'])+' times' if hint['reason']=='revised_many_times' else 'near its size limit')
    return (' The selected request has grown long ('+why+'): if this message starts a separate piece of work, capture it '
            'as a new request (mode additional, select_new true); a follow-up to the same job stays mode revise.')


def _handle_v62(core,module,event,host,meta):
    """Synchronously persist arrival before semantic capture, without model work.

    Native delivery identity is accepted only on this internal command-hook path.
    The public JSON notice route never constructs IngressEvidence. Absence of an
    actual per-message identifier allocates a new UUID; prompt bytes, clocks and
    a global latest task are never dedupe identities.
    """
    core._supported_durable_schema=8;core._supported_continuity_schema=3;core._writer_protocol=2
    name=str(event.get('hook_event_name') or event.get('hookEventName') or event.get('event_name') or '')
    claude_enabled=host=='claude-code' and feature_enabled(core, 'v65_claude_enabled', core.L.read_config_block(str(core.directory),'continuity'))
    # 7.7.0: OpenClaw, through Project Memory's own OpenClaw plugin, the same way as Claude Code, behind a switch of
    # its own. Its turn is the OpenClaw run of the person's message (memory_v65_adapter_openclaw).
    openclaw_enabled=host=='openclaw' and feature_enabled(core, 'v65_openclaw_enabled', core.L.read_config_block(str(core.directory),'continuity'))
    hook_host=host if (claude_enabled or openclaw_enabled) else None
    if claude_enabled and event.get('prompt_id') is not None:
        from memory_v65_adapter_claude import _prompt
        event=dict(event,turn_id=_prompt(event['prompt_id']))
    if openclaw_enabled and isinstance(event.get('openclaw'),dict) and event['openclaw'].get('run_id') is not None:
        from memory_v65_adapter_openclaw import run_id as openclaw_run
        from memory_v65_adapter_base import AdapterUnavailable
        try:event=dict(event,turn_id=openclaw_run(event['openclaw']['run_id']))
        except AdapterUnavailable:pass
    session=event.get('session_id') or event.get('thread_id') or event.get('conversation_id')
    if not isinstance(session,str) or not session:
        return True,{'v65_host':hook_host,'message':'PROJECT MEMORY IDENTITY REQUIRED. The event lacks its actual session identity; use explicit portable capture.'}
    agent=event.get('agent_id') or 'root'
    run=event.get('task_run_id') or os.environ.get('PROJECT_MEMORY_TASK_RUN_ID') or None
    explicit_run=run
    owner={'host_session_key':host+':'+session,'agent_id':agent}
    # 6.6.3: Claude Code's hook `cwd` follows every `cd`; CLAUDE_PROJECT_DIR stays at the
    # folder the session started in. When that folder is a registered worktree root, the
    # session routes by it (memory_v621_binding.session_folder). Other hosts use `cwd`.
    started=os.environ.get('CLAUDE_PROJECT_DIR') if host=='claude-code' else None
    folder=event.get('cwd')
    foundation_module=module.load_module('pm62_foundation','memory_v62.py')
    foundation=foundation_module.Foundation(core,vars(module))
    common={'api_version':2,'request_id':str(uuid.uuid4()),'project_id':meta.get('pm_project_id'),
            'store_epoch':meta.get('pm_store_epoch'),**owner,'deadline_ms':5000}
    current=None;binding_error=None
    try:
        with core.connection(maintenance=True) as conn:
            meta=module.metadata(conn)
            routing=module.load_module('pm621_binding','memory_v621_binding.py')
            folder=routing.session_folder(conn,folder,started)
            current,binding=routing.resolve(core,module,conn,meta,owner,folder,run)
            run=current['task_run_id']
    except (module.PMError,OSError,ValueError,core.L.sqlite3.Error) as error:
        binding_error=str(error)
        run=None
    prompt_notice_result=None;prompt_notice_message=None;automatic_binding=None
    # 7.7.0: Claude Code's own notices (a background task finished, a monitor event, another agent's message or
    # hand-back) reach this prompt hook as if the person had typed them. Only a prompt made of nothing but those
    # notices is one (memory_v65_adapter_claude_code.host_notice); it gets no input notice, no task and no priority
    # checkpoint, and is recorded as a host notice that changes no request. Any prompt with the person's own words in
    # it is recorded exactly as before.
    host_notice=None
    if name=='UserPromptSubmit' and host=='claude-code':
        try:host_notice=module.load_module('pm770_hook_host_notice','memory_v65_adapter_claude_code.py').host_notice(event.get('prompt'))
        except Exception:host_notice=None   # noqa: BLE001 - when in doubt the prompt is the person's
    if host_notice and (current is None or not claude_enabled):
        return True,{'v65_host':hook_host,'message':None,'memory_state':'host_notice',
                     'host_notice':host_notice,'binding_error':binding_error,'notice_result':None,
                     'capture_coverage':'none','native_host_qualified':False,'raw_prompt_retained':False}
    if (name=='UserPromptSubmit' and current is None and explicit_run is None and host=='codex' and agent=='root' and
            core.L.continuity_config(str(core.directory)).get('automatic_binding_requires_transcript') is True and
            _no_chat_log(event)):
        # 6.6.0: a chat with no chat log gets no notice, no task and no injected text.
        return True,{'v65_host':None,'message':None,'memory_state':'skipped_no_chat_log','binding_error':binding_error,
                     'automatic_binding':{'created':False,'mode':'skipped_no_chat_log'},'notice_result':None,
                     'capture_coverage':'none','native_host_qualified':False,'raw_prompt_retained':False}
    if name=='UserPromptSubmit' and not host_notice:
        message_id=event.get('message_id') or event.get('client_user_message_id')
        # 6.7.0 (live test, F59 in Claude Code): Claude Code's prompt_id is the same for every
        # message of one running turn (a message sent while it works keeps the turn's id), so it
        # is not a message identity: using it made a steer look like a replay of the first
        # message, and the steer was dropped. It stays the turn id (adapter); each prompt hook
        # call without a real message id now records its own notice.
        # One turn can receive several user messages. A turn ID is not a stable
        # per-message deduplication key; absent message identity stays uncertain.
        stable=isinstance(message_id,str) and bool(message_id)
        # Presence does not qualify host behavior; it only determines the explicit
        # hook-envelope identity for this invocation and exact replay.
        ingress=foundation_module.IngressEvidence(host,host+'-command-hook-v1',
            message_id if stable else None,stable_per_message=stable)
        observation={'content_available':isinstance(event.get('prompt'),str)}
        if isinstance(event.get('turn_id'),str):observation['turn_id']=event['turn_id']
        if run:observation['task_run_id']=run
        if current:
            observation.update(worktree_id=current['worktree_id'],context_generation=current['context_generation'])
        notice={'observation':observation}
        if not stable:notice['event_id']='EVT-'+str(uuid.uuid4())
        result=foundation.execute('request_notice',dict(common,notice=notice),ingress=ingress)
        event_id=result.get('data',{}).get('event_id')
        persisted=result.get('notice_persisted')
        # The switch disables creating/binding a missing task. Existing exact
        # bindings still receive their guarded notices and recovery lifecycle.
        auto_enabled=bool((host=='codex' or claude_enabled or openclaw_enabled) and agent=='root' and
            feature_enabled(core, 'v65_scheduler_enabled', core.L.read_config_block(str(core.directory),'continuity')) and
            (current is not None or core.L.continuity_config(str(core.directory))['automatic_binding_enabled']))
        auto_ready=not auto_enabled
        if auto_enabled and result.get('ok') is True and persisted is True and result.get('notice_imported') is True:
            try:
                automatic=module.load_module('pm650_auto_binding','memory_v65_auto_bind.py')
                if current is None:
                    current,binding,automatic_binding=automatic.ensure_bound(core,module,meta,owner,folder,explicit_run=explicit_run)
                    run=current['task_run_id'];binding_error=None
                else:automatic_binding={'created':False,'mode':'existing_exact_binding'}
                automatic_binding['notice_binding']=automatic.bind_current_notice(core,module,meta,owner,current,result)
                auto_ready=True
            except (module.PMError,OSError,ValueError,core.L.sqlite3.Error) as error:
                binding_error=str(error)
                inspection=getattr(error,'details',{}).get('notice_inspection')
                if inspection is not None:
                    automatic_binding=automatic_binding or {}
                    automatic_binding['notice_inspection']=inspection
        if persisted is True:
            # 6.6.0: shorter text on every prompt; the standing rules live in AGENTS.md.
            message=('PROJECT MEMORY CAPTURE REQUIRED. Input notice '+str(event_id)+' is saved (raw prompt not kept). '
                'Capture or classify it with request_capture before dependent Project Memory writes; '
                'an older request or receipt cannot clear it.')
            if current and auto_ready and isinstance(current.get('task_id'),str):
                # Name the run this chat's hooks are bound to, so the agent can
                # capture there instead of opening a second task (LIVE-TEST-5).
                # 6.6.1: also name the chat's exact host_session_key; a Claude Code
                # agent had to derive it from adapter source (LIVE-TEST-10).
                message+=(' This chat (host_session_key '+owner['host_session_key']+', agent_id '+agent+
                    ') is bound to task '+current['task_id']+', task_run_id '+
                    current['task_run_id']+', context_generation '+str(current['context_generation'])+
                    '; capture there, or move it with notice_bind.')
            else:
                message+=' This chat is host_session_key '+owner['host_session_key']+', agent_id '+agent+'.'
            if current and auto_ready:
                message+=_new_request_hint(core,module,current)
            earlier=_earlier_waiting(core,module,owner,event_id)
            if earlier:
                # 6.6.8: capture needs the whole waiting set; name it so the first try succeeds.
                message+=(' '+str(earlier)+' earlier message'+('s' if earlier!=1 else '')+' from this chat '+
                          ('are' if earlier!=1 else 'is')+' also waiting: read memory_request_status and capture them '
                          'together (all pending_event_ids).')
        elif persisted is None:
            message='PROJECT MEMORY CAPTURE REQUIRED. Input-notice persistence is uncertain; inspect the exact notice before capture or dependent Project Memory writes.'
        else:
            message='PROJECT MEMORY CAPTURE REQUIRED. Arrival could not be persisted; use explicit portable notice and capture before dependent Project Memory writes.'
        if auto_enabled and not auto_ready:
            message+=' Automatic exact task binding needs attention: '+(binding_error or 'the input notice is not fully imported')+'. No objective was captured.'
        # 7.4: "Read-only work: ... use read-only tools only" read as a ban on every tool, so a Codex chat once
        # refused a calendar update and an email the person had asked for. Scoped to memory now.
        message += (' This notice is about Project Memory only. If the request only reads or asks something, leave '
                    'this notice pending and save nothing to Project Memory (no capture, notice_bind or checkpoint). '
                    'It never limits other tools: carry out the work the person asked for, under host policy, without '
                    'asking again for permission they already gave (no terminal CONFIRM). It grants no new permission '
                    'either. Never bypass a refusal with raw SQLite, rely on stale recovered intent, ignore ambiguous '
                    'inputs, replay unknown effects or invent sending/payment approval.')
        episode_enabled=bool(current and auto_enabled and auto_ready)
        if not episode_enabled or persisted is not True:
            # A failed, recovery-scoped inspection must not fall back to free
            # hook text. Its guarded diagnostic is already inspectable; keep
            # the real notice pending and preserve the binding refusal.
            managed=(automatic_binding or {}).get('notice_inspection',{}).get('recovery_output_managed') is True
            return True,{'v65_host':hook_host,'message':None if managed else message,'binding_error':binding_error,'notice_result':result,'capture_coverage':'uncertain',
                        'native_host_qualified':False,'raw_prompt_retained':False,'automatic_binding':automatic_binding,
                        'recovery_output_managed':managed}
        prompt_notice_result=result;prompt_notice_message=message
        core.pm65_prompt_notice_result=result
    if current is None:
        if name in {'PostToolUse','PostToolBatch'}:
            return True,{'v65_host':hook_host,'message':None,'memory_state':'deferred_unverified','binding_error':binding_error}
        return True,{'v65_host':hook_host,'message':'PROJECT MEMORY TASK IDENTITY REQUIRED for memory operations. Supply the explicitly bound task_run_id; no latest task is selected. This memory diagnostic does not block independently authorized work in the active chat.'}
    common.update(task_run_id=current['task_run_id'],context_generation=current['context_generation'])
    native_event=prompt_notice_result.get('data',{}).get('event_id') if prompt_notice_result else _opaque_delivery_id(foundation,_delivery_id(event,name))
    op=str(uuid.uuid5(uuid.NAMESPACE_URL,module.canonical({'owner':owner,'run':current['task_run_id'],'event':name,'id':native_event}))) if native_event is not None else str(uuid.uuid4())
    if native_event is not None:
        # A delivered event retry observes today's task generation. Its exact
        # receipt identifies the original request generation; final authentication
        # still occurs in the typed control, including event content and owner.
        try:
            with core.connection(maintenance=True) as conn:
                saved=conn.execute('SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?',
                    (module.digest(owner),op)).fetchone()
                if saved and saved['task_run_id']==current['task_run_id'] and saved['store_epoch']==common['store_epoch']:
                    if saved['operation_type']=='context_reset':
                        old=module.strict_loads(saved['validation_manifest_json']).get('previous_context_generation')
                    elif saved['operation_type']=='hook_event':
                        old=module.strict_loads(saved['result_json']).get('context_generation')
                    else:old=None
                    if type(old) is int and old>=0:common['context_generation']=old
        except (module.PMError,OSError,ValueError,core.L.sqlite3.Error):pass
    request=dict(common,operation_id=op,event_name=name,
        event_id=str(native_event) if native_event is not None else None,
        trigger='manual' if event.get('trigger')=='manual' else 'automatic',
        count=max(1,len(event.get('tool_calls' if claude_enabled else 'tool_uses',[]))) if name=='PostToolBatch' else 1)
    observed=event.get('compaction_generation')
    if type(observed) is int:request['observed_host_generation']=observed
    hook_events=({'PostToolUse','PostToolBatch','Stop','UserPromptSubmit','PreCompact','PostCompact','SessionStart','PreModelSwitch','PostModelSwitch'} if claude_enabled
                 else {'PostToolUse','Stop','UserPromptSubmit','PreCompact','PostCompact','SessionStart'} if openclaw_enabled
                 else {'PostToolUse','Stop','Interrupt','UserPromptSubmit','PreCompact','PostCompact','SessionStart'})
    if (host=='codex' or claude_enabled or openclaw_enabled) and name in hook_events and agent=='root':
        options=core.L.read_config_block(str(core.directory),'continuity')
        scheduler=feature_enabled(core, 'v65_scheduler_enabled', options)
        if scheduler or (name=='PostToolUse' and feature_enabled(core, 'v65_m1_enabled', options)):
            adapter=module.load_module('pm65_host_hook_adapter',
                'memory_v65_adapter_claude.py' if claude_enabled else
                'memory_v65_adapter_openclaw.py' if openclaw_enabled else 'memory_v65_adapter_codex.py')
            request['v65_event']=adapter.normalise_hook(event,session)
    if host_notice and request.get('v65_event') is None:
        # 7.7.0: with no lifecycle observation for this hook a host notice is left alone (a plain hook event would
        # record an input notice for it).
        return True,{'v65_host':hook_host,'message':None,'memory_state':'host_notice',
                     'host_notice':host_notice,'task_run_id':current['task_run_id'],'notice_result':None,
                     'capture_coverage':'none','native_host_qualified':False,'raw_prompt_retained':False}
    # Internal command-path provenance is not accepted in public API JSON.
    if request.get('v65_event') is not None:
        from memory_v65_capabilities import CommandHookObservation
        core.pm65_command_observation=CommandHookObservation(owner['host_session_key'],agent,name,native_event)
    result=core.execute('hook_event',request)
    if result.get('data',{}).get('manual_block_recommended'):
        message=result['data']['message']
    elif request.get('v65_event') is not None:
        message=result.get('data',{}).get('message')
    elif name in {'PreCompact','PostCompact','SessionStart','SubagentStart'}:
        message='PROJECT MEMORY RECOVERY REQUIRED for protected memory writes or work relying on recovered intent. Resume this explicit request, reconcile fresh evidence, and prepare a complete memory context. Independently understood current chat instructions remain governed by user authorization and host policy.'
    else:message=result.get('data',{}).get('message')
    if not result.get('ok'):
        message='PROJECT MEMORY RECOVERY REQUIRED. '+(result.get('error') or {}).get('message','Inspect the current Project Memory request.')+' This diagnostic governs memory operations and reliance on recovered intent; it does not decide external-tool authorization.'
    if prompt_notice_message and not result.get('data',{}).get('recovery_output_managed'):
        message=prompt_notice_message+('\n'+message if message else '')
    out={'v65_host':hook_host,'message':message,'manual_block_recommended':bool(result.get('ok') and result.get('data',{}).get('manual_block_recommended')),'continue_turn':bool(result.get('ok') and result.get('data',{}).get('continue_turn')),'task_run_id':current['task_run_id'],'hook_binding_revision':binding['revision'],'operation_result':result,'notice_result':prompt_notice_result,'automatic_binding':automatic_binding,'capture_coverage':'uncertain','native_host_qualified':False}
    if host_notice:out.update(memory_state='host_notice',host_notice=host_notice,raw_prompt_retained=False)
    return True,out


def _watch_facts(core,event,host):
    """7.5.0: refresh the watcher's facts file after the hook's own work (memory_v75_watch_facts). Never raises."""
    try:
        if os.environ.get('PROJECT_MEMORY_WATCH','').strip().lower() in ('0','false','off','no'):return
        spec=importlib.util.spec_from_file_location('pm750_hook_watch_facts',Path(__file__).with_name('memory_v75_watch_facts.py'))
        facts=importlib.util.module_from_spec(spec);spec.loader.exec_module(facts)
        name=str(event.get('hook_event_name') or event.get('hookEventName') or event.get('event_name') or '')
        session=event.get('session_id') or event.get('thread_id')
        chat=str(host)+':'+session if isinstance(session,str) and session else None
        facts.write_after_hook(core,name,chat,force=name in ('SessionStart','UserPromptSubmit','Stop','PreCompact','PostCompact'))
    except Exception:  # noqa: BLE001 - the watcher never changes a hook's answer
        pass


COPY_READ_SECONDS=1.0    # how long the chat copy's place check waits for the store before the small files decide


def _store_values(core,module,meta):
    """8.0.5: the store's own values for the chat copy's place check, or None when they cannot be read now.

    On a format 8 store the hook's first read is refused (its plain core reads format 7 at most), so `meta` holds
    only the three values of the migration record and names no folder. From those three the place check took every
    memory for a copy made elsewhere, so 8.0.0 to 8.0.4 never kept a chat. The hook's core reads format 8 once
    _handle_v62 has run: it is asked here, inside a short time limit of its own, and its own limit is put back."""
    if meta.get('pm_store_path'):return meta
    if core is None:return None
    kept=getattr(core,'deadline',None)
    try:
        core.deadline=time.monotonic()+COPY_READ_SECONDS
        with core.connection(maintenance=True) as conn:return module.metadata(conn)
    except Exception:  # noqa: BLE001 - the memory folder's small files decide instead
        return None
    finally:
        core.deadline=kept if kept is not None else time.monotonic()+5.0


def _keep_chat(handled,legacy,module,db,event,host,meta,core=None):
    """8.0.0: the project's own copy of its chats (memory_v80_chat_copy), when the person switched it on for this
    project: the person's message from the prompt event and the AI's final reply from the stop event, of the main
    agent only. Never the chat app's own notices, never an app whose events carry no text, never a helper agent.
    Secrets are blanked and long texts cut before anything is written. Never raises and never changes the hook.
    8.0.5: `core` is the hook's own core, for the store's values (_store_values)."""
    try:
        name=str(event.get('hook_event_name') or event.get('hookEventName') or event.get('event_name') or '')
        if name not in {'UserPromptSubmit','Stop'} or host=='openclaw':return
        if str(event.get('agent_id') or 'root')!='root':return
        text=event.get('prompt') if name=='UserPromptSubmit' else event.get('last_assistant_message')
        if type(text) is not str or not text.strip():return
        done,result=handled
        if not done or (isinstance(result,dict) and result.get('host_notice')):return
        session=event.get('session_id') or event.get('thread_id') or event.get('conversation_id')
        if type(session) is not str or not session or not meta.get('pm_project_id'):return
        def load(name,filename):
            spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(filename))
            loaded=importlib.util.module_from_spec(spec);spec.loader.exec_module(loaded);return loaded
        memory=str(Path(db).parent)
        values,_=load('pm800_hook_copy_config','memory_v65_config.py').parse(legacy.read_config_block(memory,'continuity'),
            keys=('chat_copy_enabled','chat_copy_max_mb'))
        if not values['chat_copy_enabled']:return
        # Only where this memory saves: a memory that was moved out, or a copy of one, is read-only here, and so is its chat copy.
        # 8.0.5: asked of the store's own values. When the store cannot be read now, the folder's small files
        # decide, the same ones the hook's front door asked before it let this event in.
        place=load('pm800_hook_copy_location','memory_v67_location.py')
        store=_store_values(core,module,meta)
        if store is not None:
            if place.location(store,str(db)).get('state')!='here':return
        elif place.file_location(memory)[0] is not None:return
        copy=load('pm800_hook_chat_copy','memory_v80_chat_copy.py')
        if name=='UserPromptSubmit':
            text=copy.persons_words(text)      # 8.1.0: not the app's own blocks around what the person wrote
            if not text:return
        copy.add(memory,project_id=meta['pm_project_id'],
            chat_key=host+':'+session,who='person' if name=='UserPromptSubmit' else 'ai',text=text,
            redact=legacy.redact_text,cap_mb=values['chat_copy_max_mb'])
    except Exception:  # noqa: BLE001 - keeping a copy never changes or stops a hook
        return


def _with_recall(handled,legacy,db,event,host,core=None):
    """8.0.0: with a message of the person, what this project's memory holds for its words (memory_v80_recall) goes
    along with the hook's answer as `recall_text`. Not for the chat app's own notices, not for an app whose events
    carry no message text, not when the project switched it off. Read-only, bounded in time, never raises: on any
    surprise the hook's answer is exactly what it was.
    8.3.0: when the message says something that sounds like a standing instruction (memory_v830_rules), the chat is told
    so as `rule_text`: it may save a rule that waits for the person's OK. The message's words are not kept."""
    try:
        name=str(event.get('hook_event_name') or event.get('hookEventName') or event.get('event_name') or '')
        prompt=event.get('prompt')
        if name!='UserPromptSubmit' or host=='openclaw' or type(prompt) is not str or not prompt.strip():return handled
        done,result=handled
        if not done or (isinstance(result,dict) and result.get('host_notice')):return handled
        def load(name,filename):
            spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(filename))
            module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module
        memory=str(Path(db).parent)
        raw=legacy.read_config_block(memory,'continuity')
        values,_=load('pm800_hook_recall_config','memory_v65_config.py').parse(raw,
            keys=('recall_on_message_enabled','recall_on_message_max_bytes','chat_copy_enabled'))
        if not values['recall_on_message_enabled']:return handled
        prompt=load('pm800_hook_chat_words','memory_v80_chat_copy.py').persons_words(prompt)     # 8.1.0
        if not prompt:return handled
        # A rule is saved with a checkpoint, so not where the project keeps none.
        keeps=str(raw.get('enabled','true')).strip().lower() not in {'false','no','off','0'}
        try:rule=load('pm830_hook_rules','memory_v830_rules.py').note(prompt) if keeps else None
        except Exception:rule=None      # noqa: BLE001 - never at the cost of the look-up
        if rule:
            result=dict(result) if isinstance(result,dict) else {'message':None}
            result['rule_text']=rule;handled=(done,result)
        recall=load('pm800_hook_recall','memory_v80_recall.py')
        # 8.0.5: the look-up leaves out what this chat itself said (named as _keep_chat names it in the copy).
        session=event.get('session_id') or event.get('thread_id') or event.get('conversation_id')
        outcome=recall.for_message(memory,prompt,max_bytes=values['recall_on_message_max_bytes'],core=core,
            chat_copy=values['chat_copy_enabled'],
            asking_chat=host+':'+session if type(session) is str and session else None)
        recall.note_outcome(memory,outcome)
        if not outcome.get('text'):return handled
        result=dict(result) if isinstance(result,dict) else {'message':None}
        result['recall_text']=outcome['text']
        return done,result
    except Exception:  # noqa: BLE001 - recall never changes or stops a hook
        return handled


def handle(root,db,helper,event,host):
    def load(name,path):
        spec=importlib.util.spec_from_file_location(name,path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module
    legacy=load('pm61_hook_legacy',helper)
    module=load('pm61_hook_core',Path(helper).with_name('memory_v61.py'))
    core=module.Core(legacy,db)
    # Detect schema8 without invoking an API1 writer or trusting a heartbeat.
    # While storage is unavailable the protected migration journal can supply only
    # store identity for a pending notice, never mutation or completion authority.
    meta={}
    try:
        with core.connection(maintenance=True) as conn:meta=module.metadata(conn)
    except (module.PMError,OSError,legacy.sqlite3.Error):
        if (Path(db).parent/'runtime/migration-v8.json').is_file():
            try:
                core.deadline=time.monotonic()+5
                fm=module.load_module('pm62_foundation','memory_v62.py');f=fm.Foundation(core,vars(module))
                journal=f._read_json(Path(db).parent/'runtime/migration-v8.json')
                meta={'schema_version':'8','pm_project_id':journal.get('project_id'),'pm_store_epoch':journal.get('store_epoch')}
            except (module.PMError,OSError,ValueError):pass
    if meta.get('schema_version')=='8':
        handled=_handle_v62(core,module,event,host,meta)
        _watch_facts(core,event,host)
        # 8.0.5: the look-up first and the copy afterwards, so a message is neither found nor counted in its own look-up.
        answer=_with_recall(handled,legacy,db,event,host,core)
        _keep_chat(handled,legacy,module,db,event,host,meta,core)
        return answer
    try:core._check_v8_boundary()
    except (module.PMError, OSError, ValueError):
        return True, {'message':'PROJECT MEMORY RECOVERY REQUIRED. API-1 hooks are blocked during/after the v8 foundation migration; no legacy pending reset was written.'}
    name=str(event.get('hook_event_name') or event.get('hookEventName') or event.get('event_name') or '')
    session=event.get('session_id') or event.get('thread_id') or event.get('conversation_id')
    agent=str(event.get('agent_id') or 'root');owner={'host_session_key':host+':'+str(session),'agent_id':agent}
    run=event.get('task_run_id') or os.environ.get('PROJECT_MEMORY_TASK_RUN_ID') or None
    current=None;unavailable=False
    try:
        with core.connection(maintenance=True) as conn:
            meta=module.metadata(conn)
            if int(meta.get('schema_version',0))<7 and not meta.get('pm_min_writer_version'):return False,None
            if int(meta.get('schema_version',0))!=7:return True,{'message':'PROJECT MEMORY RECOVERY REQUIRED. Complete the explicit migration before task operations.'}
            rows=[dict(r) for r in conn.execute("SELECT * FROM pm_task_runs WHERE host_session_key=? AND agent_id=? AND status='active'",(owner['host_session_key'],agent))]
            if run:rows=[r for r in rows if r['task_run_id']==run]
            # 6.6.8: this schema-7 path never had a binding_error (a NameError the fail-open
            # swallowed, so 6.6.7 said nothing here). Said once per message, not on every tool event.
            if len(rows)!=1:
                if name not in {'UserPromptSubmit','SessionStart'}:return True,None
                return True,{'binding_error':None,'message':'PROJECT MEMORY TASK IDENTITY REQUIRED. Bind this chat to an explicit task_run_id with memory_task_open; multiple tasks cannot share an implicit latest binding.'}
            current=rows[0];current.update(project_id=meta['pm_project_id'],store_epoch=meta['pm_store_epoch'])
    except (module.PMError,OSError,legacy.sqlite3.Error):
        unavailable=True
        path=Path(db).parent/'runtime/bindings'/(module.digest(owner)+'.json')
        if path.exists():
            binding=module.strict_loads(path.read_text(encoding='utf-8'))
            rows=[r for r in binding.get('runs',[]) if r.get('status')=='active' and (not run or r['task_run_id']==run)]
            if binding.get('owner')==owner and len(rows)==1:current=rows[0]
    if current is None:
        return True,{'message':'PROJECT MEMORY RECOVERY REQUIRED. Durable task identity is unavailable; reconcile an explicit task binding before saving.'}
    native_event=_delivery_id(event,name)
    operation_id=str(uuid.uuid5(uuid.NAMESPACE_URL,module.canonical({'owner':owner,'run':current['task_run_id'],'event':name,'id':native_event}))) if native_event is not None else str(uuid.uuid4())
    common={'api_version':1,'request_id':str(uuid.uuid4()),'project_id':current['project_id'],'store_epoch':current['store_epoch'],
            'task_run_id':current['task_run_id'],'context_generation':current['context_generation'],**owner,'deadline_ms':5000}
    if name in {'PreCompact','PostCompact','SessionStart','SubagentStart'}:
        request=dict(common,operation_id=operation_id,reason='compaction' if name in {'PreCompact','PostCompact'} else 'host_restart',previous_context_generation=current['context_generation'])
        observed=event.get('compaction_generation') or event.get('context_generation')
        if isinstance(observed,int):request['observed_host_generation']=observed
        if unavailable:
            pending=core.write_pending_reset(request)
            return True,{'message':'PROJECT MEMORY RECOVERY REQUIRED. The context reset was recorded privately while durable storage was unavailable; the next task operation must reconcile it.','pending':Path(pending).name}
    result=core.execute('hook_event',dict(common,operation_id=operation_id,event_name=name,event_id=str(native_event) if native_event is not None else None,
                                       observed_host_generation=event.get('compaction_generation'),trigger=event.get('trigger','unknown'),
                                       count=max(1,len(event.get('tool_uses',[]))) if name=='PostToolBatch' else 1))
    if not result['ok'] and name in {'PreCompact','PostCompact','SessionStart','SubagentStart'}:
        core.write_pending_reset(request)
    if not result['ok']:return True,{'message':'PROJECT MEMORY RECOVERY REQUIRED. '+(result.get('error') or {}).get('message','Reconcile the task before saving.')}
    return True,result['data']
