# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only health observations; never selects a task or changes either store."""
import json
from memory_v65_health_tiers import ALL_CAPABILITIES,capability_tier
from memory_v65_adapter_codex import ADAPTER_VERSION
from memory_v65_fingerprint import current
from memory_v65_capabilities import latest_rows
from memory_v65_runtime_pair import shared, align_health, sha as fingerprint_sha

# 7.6.0: the same plain sentences as memory_v65_mcp_health.CHECKPOINTING_NOTES, for health_status.
HEALTH_NOTES = {
    'verified_in_use': 'Automatic checkpoints were seen working end to end in this session.',
    'degraded': 'Automatic checkpoints work through a fallback path; recall and saving are unaffected.',
    'unavailable': 'Hooks were not seen working here; keep making AI-initiated checkpoints and check the hook setup.',
    'unverified': 'Not yet seen end to end; keep making AI-initiated checkpoints as usual. This is not a failure.',
}

FIELDS = {'task_run_id','context_generation','budget','observation_scope'}
# Fixed explanations for the global hook dispatcher's content-free notes. The note
# file only selects one of these; its own text is never shown to the model.
DISPATCH_REMEDIES = {
    'helpers_changed': 'Hooks are refused because this project\'s helpers changed since Setup verified them. '
                       'Open Project Memory Setup and choose Check setup for this project.',
    'legacy_plugin': 'Hooks stand down because a legacy Project Memory plugin is enabled for this project. '
                     'Review its activation plan in Project Memory Setup.',
    'local_hook': 'Project Memory hooks are not running in this project: it has older Project Memory hook '
                  'entries of its own, so the global hooks stand down. Run Project Memory Setup (Install / update; '
                  'for Codex then Allow Project Memory); it backs them up and replaces them. Do not edit hook files.',
    'global_hook': 'Hooks stand down because another Project Memory global hook is configured. '
                   'Review the host hook settings in Project Memory Setup.',
}


def dispatcher_note(directory, now_ms):
    """The global dispatcher's latest deferral or refusal for this project, if any."""
    path = directory/'runtime/hook-dispatcher.json'
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
            return None
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if type(raw) is not dict:
        return None
    reason, outcome, at = raw.get('reason'), raw.get('outcome'), raw.get('at')
    if outcome not in ('deferred', 'refused') or reason not in DISPATCH_REMEDIES or type(at) not in (int, float):
        return None
    observed = int(at*1000)
    event = raw.get('event')
    # 6.6.7 (F40): say plainly that hooks are not running; the remedy explains why.
    return {'outcome': outcome, 'reason': reason, 'hooks_running': False, 'remedy': DISPATCH_REMEDIES[reason],
            'host': raw.get('host') if raw.get('host') in ('codex', 'claude-code') else None,
            'event': event if type(event) is str and event.isalpha() and len(event) <= 64 else None,
            'observed_ms': observed, 'age_ms': max(0, now_ms-observed),
            'scope': 'Global hook dispatcher note for this project; not proof that any hook ran.'}


def recovery_control_state(key, state):
    """Expose bounded delivery controls, never checkpoint or request contents."""
    def selected(value, names):
        if type(value) is not dict:
            return {}
        result = {}
        for name in names:
            item = value.get(name)
            if name not in value:
                continue
            if (item is None or type(item) is bool
                    or (type(item) is int and 0 <= item <= 2**53)
                    or (type(item) is str and len(item.encode('utf-8')) <= 160)):
                result[name] = item
        return result
    cursor = state.get('episode_cursor')
    episode = cursor.get('latest_episode') if type(cursor) is dict else None
    return {'watch_key': key,
        'episode': selected(episode, ('episode_id', 'state', 'reset_receipt_id',
            'reset_operation_id', 'context_generation', 'started_ms', 'completed_ms')),
        'card': selected(state.get('recovery_card'), ('card_status', 'error',
            'episode_id', 'context_generation', 'card_delivery_id', 'notice_delivery_id',
            'card_payload_bytes', 'card_framing_bytes', 'card_complete',
            'card_contains_input_notice', 'host_delivery_confirmed', 'recovery_id')),
        'recovery_due': bool(state.get('recovery_due')),
        # 6.6.0: a recovery closed for stalling; bookmarks resumed, memory was not recovered.
        'stalled_recovery': selected(state.get('recovery_timed_out'), ('episode_id', 'recovery_id',
            'context_generation', 'timed_out_ms', 'idle_minutes')),
        'scope': 'Stored control metadata only; no host delivery or recovery success inferred.'}


def evidence_states(rows, fingerprint):
    states = {name:{'state':'unknown'} for name in ALL_CAPABILITIES}
    # Rows arrive newest first. A later failure wins over an earlier pass.
    for name in states:
        same = next((r for r in rows if r['capability']==name and r['fingerprint_sha256']==fingerprint),None)
        historical = next((r for r in rows if r['capability']==name and r['state'] in ('qualified','verified_in_use')),None)
        if same:
            states[name] = {key:same[key] for key in ('state','evidence_key','observed_ms','fingerprint_sha256')}
            states[name].update({key:same[key] for key in ('reason','source_fingerprint_sha256','runtime_pair_sha256') if key in same})
        elif historical:
            states[name] = {'state':'reverify_required','previous_fingerprint':historical['fingerprint_sha256'],
                            'previous_state':historical['state'],'observed_ms':historical['observed_ms']}
    return states


JOB_BACKLOG_RUNS = ("Jobs run after their own chat's next save. INDEX jobs the published INDEX already "
                    "includes are marked done after 10 minutes. Waiting jobs never block saving or completion.")


def job_backlog(conn, now_ms, task_run_id=None):
    """6.6.0: housekeeping jobs still waiting (they keep INDEX.md and deliveries current).

    6.6.4: with a task, `this_chat_waiting` counts that chat's own waiting jobs (the
    only ones its saves run); the rest belong to other chats.
    """
    try:
        rows = conn.execute("SELECT kind,state,COUNT(*) AS n,MIN(created_at_ms) AS oldest FROM pm_jobs "
                            "WHERE state IN ('queued','retry_wait','running','blocked','failed') GROUP BY kind,state").fetchall()
        own = None
        if isinstance(task_run_id, str):
            own = conn.execute("SELECT COUNT(*) FROM pm_jobs j JOIN pm_commits c ON c.receipt_id=j.receipt_id "
                               "WHERE j.state IN ('queued','retry_wait') AND c.task_run_id=?", (task_run_id,)).fetchone()[0]
    except Exception:
        return None
    waiting = [row for row in rows if row['state'] in ('queued', 'retry_wait')]
    oldest = min((row['oldest'] for row in waiting if row['oldest'] is not None), default=None)
    out = {'waiting': sum(row['n'] for row in waiting),
           'by_kind_and_state': {row['kind'] + ':' + row['state']: row['n'] for row in rows},
           'oldest_waiting_minutes': None if oldest is None else max(0, (now_ms - oldest) // 60000),
           'runs': JOB_BACKLOG_RUNS}
    if own is not None:
        out.update(this_chat_waiting=own, other_chats_waiting=max(0, out['waiting'] - own))
    return out


def control_class(request_module):
    class HealthControl(request_module.RequestControl):
        def validate(self):
            for key in ('project_id','store_epoch','host_session_key','agent_id'):
                self.f._privacy_identifier(self.r.get(key),key)
            if self.r.get('task_run_id') is not None:
                self.f._privacy_identifier(self.r['task_run_id'],'task_run_id')
            if 'context_generation' in self.r:self._int(self.r['context_generation'],'context_generation')
            self.need(self.r.get('observation_scope','session') in ('session','project'),'VALIDATION_ERROR','Unknown health observation scope.')
            self.need(not(self.r.get('task_run_id') and self.r.get('observation_scope')=='project'),
                      'VALIDATION_ERROR','Exact task health cannot use aggregate project scope.')
            budget = self.r.get('budget',{})
            self.need(type(budget) is dict and not(set(budget)-{'max_bytes'}),'VALIDATION_ERROR','Unknown health budget.')
            self.limit = budget.get('max_bytes',16000)
            self.v.integer(self.limit,2048,65536,'budget.max_bytes')

        def invoke(self,response):
            self.validate()
            c,v,r=self.c,self.v,self.r
            from memory_v65_config import parse
            health_policy, invalid_policy = parse(c.L.read_config_block(str(c.directory),'continuity'),
                keys=('health_hook_silence_calls','health_delivery_failures'))
            # 6.6.7 (F21): the plain report reads its job counts in this same connection.
            report_module=v.load_module('pm667_health_report','memory_v65_health_report.py')
            try:
                # The project's settings as they are now (a long-running connector may predate a
                # search model switch made in Setup), as every search and save reads them.
                c.interface=v.read_interface(c.directory/'config.yaml');c.embedding_config=c.L.embed_config(str(c.directory))
            except Exception:
                pass
            with c.connection(maintenance=True) as conn:
                self.f._store_check(conn)
                if r.get('task_run_id'):self._task(conn)
                backlog=job_backlog(conn,c.now(),r.get('task_run_id'))
                # 6.6.8 (F61): the jobs line also says what the background chores last did.
                try:report_jobs=report_module.jobs_part(conn,r.get('task_run_id'),directory=c.directory,now_ms=c.now())
                except Exception:report_jobs=None
                try:report_vectors=report_module.vector_counts(conn,c,v.digest)
                except Exception:report_vectors=None
            declared=r['host_session_key'].partition(':')[0]
            host=declared if declared in ('codex','claude-code','cowork') else 'unknown'
            if host=='claude-code':
                from memory_v65_claude_fingerprint import current as claude_current
                session=r['host_session_key'].partition(':')[2] if r.get('observation_scope','session')=='session' else None
                observation=claude_current(c.directory.parent,session_id=session,now_ms=c.now())
            elif host=='codex':observation=current(c.directory.parent,ADAPTER_VERSION)
            elif host=='cowork':
                from memory_v65_adapter_cowork import current as cowork_current
                observation=cowork_current(c.directory.parent)
            else:
                components={'host':host,'adapter_version':None,'observation':'host_unidentified_or_unsupported'}
                observation={'fingerprint':{'sha256':v.digest(components),'components':components},
                    'active_versions':{'available':False},'integration':{'hook_entries_present':None,
                    'integration_observation_complete':False,'observation_scope':'No host configuration inferred.'}}
            fingerprint=observation['fingerprint']['sha256']
            watches, hooks, checkpoints, previous, rows, failures, meters = [], [], [], [], [], [], []
            recovery_controls = []
            more=False; command_fingerprints={}; pairing_history=set(); linked_hooks=[]
            with c.connection(plane='continuity',maintenance=True) as conn:
                c._assert_continuity(conn)
                meta=v.metadata(conn,plane='continuity')
                self.need(meta.get('pm_project_id')==r['project_id'] and meta.get('pm_store_epoch')==r['store_epoch'],
                          'EPOCH_MISMATCH','Health stores belong to different identities.')
                if v.table_exists(conn,'pm65_watch'):
                    where,args='project_id=? AND store_epoch=?',[r['project_id'],r['store_epoch']]
                    if r.get('observation_scope','session')=='session':
                        where+=' AND host_session_key=?';args.append(r['host_session_key'])
                    else:
                        where+=' AND host_session_key LIKE ?';args.append(host+':%')
                    if r.get('task_run_id'):
                        where+=' AND agent_id=? AND task_run_id=?';args.extend((r['agent_id'],r['task_run_id']))
                    watches=conn.execute('SELECT * FROM pm65_watch WHERE '+where+' ORDER BY watch_key LIMIT 65',args).fetchall()
                    more=len(watches)>64
                    for watch in watches[:64]:
                        key=watch['watch_key']
                        state=json.loads(watch['state_json'])
                        recovery_controls.append(recovery_control_state(key, state))
                        command=state.get('command_fingerprint')
                        if shared(command) is not None:
                            command_fingerprints[command['sha256']]=command
                        prior_pair=state.get('last_runtime_pair') or {}
                        old_hook=prior_pair.get('hook_fingerprint_sha256') if type(prior_pair) is dict else None
                        if fingerprint_sha(old_hook):pairing_history.add(old_hook)
                        meters.append({'watch_key':key,'fingerprint_sha256':state.get('scheduler_fingerprint'),
                            'available':state.get('meter_available'),'fresh':state.get('meter_fresh'),
                            'reason':state.get('meter_reason')})
                        if state.get('last_readback_error'):
                            failures.append({'watch_key':key,'capability':'checkpoint_readback',
                                'state':'unavailable','reason':'checkpoint_readback_failed'})
                        if state.get('delivery',{}).get('attempts',0)>=health_policy['health_delivery_failures']:
                            pending=conn.execute("SELECT 1 FROM pm65_checkpoint_requests WHERE watch_key=? AND state IN ('delivered','overdue')",(key,)).fetchone()
                            if pending:failures.append({'watch_key':key,'capability':'model_visible_delivery',
                                'state':'unavailable','reason':'delivery_or_compliance_failure'})
                        if state.get('last_verified'):
                            checkpoints.append({'watch_key':key,**state['last_verified']})
                        old=conn.execute('SELECT fingerprint_sha256,observed_ms FROM pm65_host_fingerprints WHERE watch_key=?',(key,)).fetchone()
                        if old:previous.append(dict(old))
                        seen=set()
                        for row in conn.execute('SELECT event_name,event_id,observed_ms,metadata_json,rowid FROM pm65_host_observations WHERE watch_key=? ORDER BY rowid DESC LIMIT 512',(key,)):
                            details=json.loads(row['metadata_json'])
                            marker=(row['event_name'],details.get('origin','portable_explicit'))
                            if marker in seen:continue
                            seen.add(marker)
                            hooks.append({'watch_key':key,'event_name':row['event_name'],'event_id':row['event_id'],
                                'observed_ms':row['observed_ms'],'fingerprint_sha256':details.get('scheduler_fingerprint'),
                                'origin':details.get('origin','portable_explicit')})
                    rows=latest_rows(conn,fingerprint,ALL_CAPABILITIES,include_history=True,include_proof=True,
                        history_fingerprints={fingerprint,*[p['fingerprint_sha256'] for p in previous]})
                    # Distinct interpreter roles have distinct full fingerprints.
                    # Read their latest evidence, including failures, and only
                    # align a pass through its exact receipt-bound runtime pair.
                    for key in sorted(set(command_fingerprints)|pairing_history):
                        if key!=fingerprint:
                            rows.extend(latest_rows(conn,key,ALL_CAPABILITIES,include_proof=True))
                    rows,linked_hooks=align_health(rows,observation['fingerprint'],command_fingerprints)
            # A server interpreter change invalidates a prior positive pair,
            # but it does not repair the current hook's observed meter failure.
            # Carry only negative observations across compatible runtime roles;
            # changed host/configuration dependencies cannot reuse that failure.
            dependencies=shared(observation['fingerprint'])
            compatible_commands={key for key,value in command_fingerprints.items()
                if dependencies is not None and shared(value)==dependencies}
            meters=[{k:v for k,v in item.items() if k!='fingerprint_sha256'} for item in meters
                    if item['fingerprint_sha256'] in {fingerprint,*linked_hooks}
                    or (item['available'] is False and item['fingerprint_sha256'] in compatible_commands)]
            post=[h for h in hooks if h['event_name'] in {'PostToolUse','PostToolBatch'} and
                  h['origin']=='command_path_observation']
            states=evidence_states(rows,fingerprint)
            for failure in failures:
                states[failure['capability']]={k:failure[k] for k in ('state','reason')}
            unavailable=next((m for m in meters if m['available'] is False),None)
            if unavailable:states['meter']={'state':'unavailable','reason':unavailable['reason'] or 'meter_unavailable'}
            elif meters and states['meter']['state']=='unknown':states['meter']={'state':'unverified','reason':'numeric_observation_only'}
            self.output={'prototype':'health-status','read_only':True,'bookkeeping_only':True,
                'health_thresholds':health_policy,'configuration_warnings':invalid_policy,
                'observed_host':host,'version_observation':observation.get('version_observation'),
                'observation_scope':r.get('observation_scope','session'),'has_more':more,
                'fingerprint':observation['fingerprint'],'integration':observation['integration'],
                'previous_fingerprints':previous,'capabilities':states,
                'linked_hook_fingerprints':linked_hooks,
                'observed_failures':failures,
                'meter_observations':meters,
                'last_hooks':hooks,'last_verified_checkpoints':checkpoints,
                'recovery_controls':recovery_controls,
                'housekeeping':backlog,
                'hook_marker':v.digest(sorted((h['watch_key'],h['event_id']) for h in post)) if post else None,
                'last_hook_ms':max((h['observed_ms'] for h in post),default=None),
                'hook_dispatcher':dispatcher_note(c.directory,c.now()),
                'automatic_checkpointing':'unverified','native_host_qualified':False,
                'mutation_ready':False,'external_action_authorized':False,
                'scope':'Stored observations and current files only. No hook trust or model delivery is inferred.',
                'monitoring':'No resident monitor. Missing channels are checked at the next reachable entry point.'}
            if observation['integration']['hook_entries_present'] is False:
                self.output['automatic_checkpointing']='unavailable'
                states['hook_execution']={'state':'unavailable','reason':'required_hook_entries_missing'}
            if failures:self.output['automatic_checkpointing']='unavailable'
            # 7.6.0: what the state means, in one plain sentence (as the MCP server's report says it),
            # so "unverified" or "degraded" is not read as broken.
            self.output['automatic_checkpointing_note']=HEALTH_NOTES.get(self.output['automatic_checkpointing'],
                                                                         HEALTH_NOTES['unverified'])
            self.output['capability_tier']=capability_tier(states)
            try:
                # 7.7.0: the budget this chat's searches use when they send none, and why (memory_v62_search).
                search=v.load_module('pm770_health_search_budget','memory_v62_search.py')
                choice=search.budget_choice(c,v,{'host_session_key':r['host_session_key'],'agent_id':r['agent_id']})
                self.output['search_budget']=dict(choice,note=search.budget_choice_text(choice))
            except Exception:
                self.output['search_budget']=None
            try:self.output['report']=report_module.build(c,c.L,self.output,r,jobs=report_jobs,vectors=report_vectors)
            except Exception:self.output['report']=None
            self.lookup_complete=True
            return response

        def decorate(self,response,error=None):
            if error is None and hasattr(self,'output'):
                response['data'].update(self.output);response['status']='health_status'
            return self._bound(response)
    return HealthControl
