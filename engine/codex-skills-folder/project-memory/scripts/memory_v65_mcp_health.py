# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only server-side health entry point, independent of hook execution.

The injected caller is the same guarded API used for tools. This module never
opens SQLite, writes a file, creates a task, or supplies source-write authority.
"""
import copy
import json
import threading
import uuid

DAY_MS=86400000
# Lean defaults for reads; saves default to the full bound (as the core does).
READ_OPERATIONS={'search_memory','expand_records','memory_changes','request_status','notice_status',
    'task_binding_status','operation_status','jobs_status','watch_status','health_status','discover','status',
    'resume_task','consolidation_queue','consolidation_status','consolidation_prior','task_lease_status'}
from memory_v65_health import HookActivityMonitor
from memory_v65_health_tiers import capability_tier


# 6.6.6 (F20): what each automatic_checkpointing state means, in one plain sentence, so a
# working setup is not described to the user as broken. Wording only; states are unchanged.
CHECKPOINTING_NOTES={
    'verified_in_use':'Automatic checkpoints were seen working end to end in this session.',
    'degraded':'Automatic checkpoints work through a fallback path; recall and saving are unaffected.',
    'unavailable':'Hooks were not seen in this session; keep making AI-initiated checkpoints and check the hook setup.',
    'unknown':'Nothing has been checked yet in this session (no calls), which is normal at the start.',
}


def automatic_checkpointing_note(report):
    state=(report or {}).get('automatic_checkpointing')
    if state=='unverified':
        if (report or {}).get('reason')=='observed_activity_not_full_delivery_qualification':
            return ('Hooks were seen working in this session. "Unverified" only means this host has not been '
                    'formally qualified end to end; it is not a failure.')
        return 'Not yet seen end to end in this session; keep making AI-initiated checkpoints as usual.'
    return CHECKPOINTING_NOTES.get(state,'Not yet checked in this session.')


class ServerHealth:
    def __init__(self,settle_seconds=None):
        self.monitor=HookActivityMonitor() if settle_seconds is None else HookActivityMonitor(settle_seconds=settle_seconds)
        self._lock=threading.RLock()
        self._roots={}
        self.instance_id=str(uuid.uuid4())

    def snapshot(self,invoke,root,request,native_identity):
        # Missing native identity gives project-level observations only. A
        # model-supplied session name can never make that an exact host signal.
        identity_exact=bool(native_identity)
        hint=request.get('host_session_key')
        declared=hint.partition(':')[0] if isinstance(hint,str) else ''
        host=declared if declared in ('codex','claude-code','cowork') else 'health'
        session='codex:'+native_identity['thread_id'] if identity_exact else host+':unconfirmed'
        key=(str(root),session)
        try:
            project,epoch=request.get('project_id'),request.get('store_epoch')
            if not project or not epoch:
                discovered=invoke(root,'discover',{'api_version':2,'request_id':str(uuid.uuid4())})
                meta=(discovered.get('data',{}).get('stores',{}).get('durable') or {})
                project,epoch=meta.get('pm_project_id'),meta.get('pm_store_epoch')
            if not project or not epoch:
                return key,{'available':False,'reason':'store_identity_unavailable'},identity_exact
            req={'api_version':2,'request_id':str(uuid.uuid4()),'project_id':project,'store_epoch':epoch,
                 'host_session_key':session,'agent_id':'root','budget':{'max_bytes':65536},
                 'observation_scope':'session' if identity_exact else 'project'}
            out=invoke(root,'health_status',req)
            if not out.get('ok'):
                return key,{'available':False,'reason':(out.get('error') or {}).get('code','health_read_failed')},identity_exact
            return key,{'available':True,**out['data']},identity_exact
        except Exception as error:
            # Diagnostics cannot turn a failed save into success or break a
            # successful recall. Do not leak exception text or config contents.
            return key,{'available':False,'reason':'health_observer_'+type(error).__name__},identity_exact

    def begin(self,invoke,root,request,native_identity):
        key,snapshot,exact=self.snapshot(invoke,root,request,native_identity)
        tracked=self.monitor.begin(key,snapshot.get('hook_marker')) if snapshot['available'] else False
        return {'key':key,'snapshot':snapshot,'identity_exact':exact,'tracked':tracked}

    def finish(self,invoke,root,request,native_identity,ticket):
        self.complete(ticket)
        key,snapshot,exact=self.snapshot(invoke,root,request,native_identity)
        return self.report(key,snapshot,exact)

    def complete(self,ticket):
        # Native invocation calls this synchronously in finally, including
        # cancellation/disconnection. Never leave a phantom in-flight call.
        with self._lock:
            if ticket.get('tracked') and not ticket.get('completed'):
                self.monitor.complete(ticket['key']);ticket['completed']=True

    def report(self,key,snapshot,exact):
        if not snapshot['available']:
            return {'available':False,'state':'unknown','reason':snapshot['reason'],
                    'server_instance_id':self.instance_id,'native_host_qualified':False}
        current=snapshot['fingerprint']['sha256']
        linked=set(snapshot.get('linked_hook_fingerprints',[]))
        previous=next((p['fingerprint_sha256'] for p in snapshot['previous_fingerprints']
                       if p['fingerprint_sha256']!=current and p['fingerprint_sha256'] not in linked),None)
        report=self.monitor.inspect(key,snapshot.get('hook_marker'),identity_exact=exact,
            hooks_present=snapshot['integration']['hook_entries_present'],last_hook_ms=snapshot['last_hook_ms'],
            previous_fingerprint=previous,current_fingerprint=current,
            threshold=snapshot.get('health_thresholds',{}).get('health_hook_silence_calls',self.monitor.threshold))
        report.update(available=True,identity_exact=exact,server_instance_id=self.instance_id,
                      capabilities=copy.deepcopy(snapshot['capabilities']))
        note=snapshot.get('hook_dispatcher')
        if type(note) is dict:
            report['hook_dispatcher']=copy.deepcopy(note)
            # A recent dispatcher refusal explains silent hooks better than a generic hint.
            if report['state'] in ('unavailable','unknown') and note.get('age_ms',DAY_MS)<DAY_MS and note.get('remedy'):
                report['trust_action']=note['remedy']
        connected=exact or report.get('server_completed_calls',0)>0
        report['capabilities']['mcp_connection']={'state':'verified_in_use' if connected else 'unknown',
            'scope':'Observed SDK call only; server startup by itself is not a client connection.'}
        report['capabilities']['native_identity']={'state':'verified_in_use' if exact else 'unavailable',
                                                 'scope':'SDK identity observation only; no source authority'}
        if report['state'] in ('unavailable','reverify_required'):
            report['capabilities']['hook_execution']={'state':report['state'],'reason':report['reason']}
        pipeline=all(report['capabilities'][name]['state'] in ('qualified','verified_in_use')
                  for name in ('native_identity','mcp_connection','hook_execution','model_visible_delivery','checkpoint_readback'))
        ready=pipeline and report['capabilities']['meter']['state'] in ('qualified','verified_in_use')
        fallback=pipeline and report['capabilities']['toolgap']['state'] in ('qualified','verified_in_use')
        report['automatic_checkpointing']=('unavailable' if report['state']=='unavailable' or snapshot.get('observed_failures')
                                            else 'verified_in_use' if ready else 'degraded' if fallback else 'unverified')
        report['automatic_checkpointing_note']=automatic_checkpointing_note(report)
        report['fallback_mode']='verified_toolgap_with_provisional_or_missing_meter' if fallback and not ready else None
        if not ready and not fallback:
            report['next_action']='Continue ordinary AI-initiated checkpoints. Verify full host behaviour in a disposable project; a parser pass alone is insufficient.'
        report['continuous_monitoring']=False
        report['capability_tier']=capability_tier(report['capabilities'],identity_exact=exact)
        return report

    def startup(self,invoke,roots):
        # Reconnection/new server process starts a fresh RAM counter. History
        # comes from the same read-only API, never a replay of pending writes.
        for root in list(roots)[:64]:
            key,snapshot,exact=self.snapshot(invoke,root,{},None)
            with self._lock:
                self._roots[str(root)]=self.report(key,snapshot,exact)


LIVE_STATES=('verified_in_use','qualified')


def harmonize(data,report):
    """6.6.7 (F21): one answer per capability. What this server saw live (for example the
    connection this very answer came through) replaces an older stored "unknown" or
    "unverified"; a stored failure is never overwritten. The plain report says the same."""
    caps=data.get('capabilities')
    live=report.get('capabilities') if isinstance(report.get('capabilities'),dict) else {}
    if isinstance(caps,dict):
        for name,value in live.items():
            if (isinstance(value,dict) and value.get('state') in LIVE_STATES and
                    (caps.get(name) or {}).get('state') in (None,'unknown','unverified')):
                caps[name]={**value,'source':'observed_live_by_this_server'}
        if report.get('capability_tier'):data['capability_tier']=report['capability_tier']
    plain=data.get('report')
    if isinstance(plain,dict) and isinstance(plain.get('lines'),list):
        working=(live.get('mcp_connection') or {}).get('state') in LIVE_STATES
        plain['connection']={'state':'working' if working else 'not_confirmed'}
        line=('Memory connection: working (this answer came through it).' if working else
              'Memory connection: answering, not yet confirmed for this chat.')
        plain['lines']=[line]+[x for x in plain['lines'] if not str(x).startswith('Memory connection:')]


def attach_report(result,report,operation,request):
    """Respect the response budget even when the health check finds a failure."""
    if not isinstance(result,dict):return result
    # The core has already accounted the complete context (including optional
    # token bounds). Diagnostic discovery must not enlarge that disclosure.
    if operation=='prepare_context':return result
    changed=copy.deepcopy(result)
    if operation=='health_status' and result.get('ok'):
        changed.setdefault('data',{})['server_health']=report
        changed['data']['automatic_checkpointing']=report.get('automatic_checkpointing','unknown')
        changed['data']['automatic_checkpointing_note']=report.get('automatic_checkpointing_note') or automatic_checkpointing_note(report)
        harmonize(changed['data'],report)
    elif operation=='discover':
        changed.setdefault('data',{})['memory_health']={k:report.get(k) for k in
            ('state','reason','automatic_checkpointing','identity_exact','continuous_monitoring')}
        changed['data']['memory_health']['automatic_checkpointing_note']=(report.get('automatic_checkpointing_note')
                                                                          or automatic_checkpointing_note(report))
        if report.get('hook_dispatcher'):
            changed['data']['memory_health']['hook_dispatcher']={k:report['hook_dispatcher'].get(k) for k in ('outcome','reason','remedy','age_ms')}
    elif report.get('state')=='unavailable' and report.get('warning_already_shown') is not True:
        # The Cowork connector has no hooks: say so once (its dispatcher marks
        # repeats), instead of a generic reason on every call (6.5.8).
        if (report.get('reason')=='hooks_not_observed_unconfirmed' and
                str(report.get('observation_scope','')).startswith('Cowork activity')):
            warning=('Project Memory automatic checkpointing unavailable: the Cowork connector has no hooks, so save '
                     'checkpoints yourself at milestones. Call memory_health_status for details; recall remains available.')
        elif report.get('reason')=='hooks_not_observed_unconfirmed':
            # 6.6.1: the hooks may well be running (LIVE-TEST-10: Claude Code hooks
            # fired); this server just cannot tie the chat's calls to them.
            warning=('Project Memory automatic checkpointing is unconfirmed for this chat: its memory calls carry no '
                     'chat identity, so this server cannot see the hooks that may be running '
                     '(hooks_not_observed_unconfirmed). Save checkpoints yourself at milestones; recall remains '
                     'available. Call memory_health_status for details.')
        else:
            warning='Project Memory automatic checkpointing unavailable: '+report['reason']+'. Call memory_health_status; recall remains available.'
        if warning not in changed.setdefault('warnings',[]):changed['warnings'].append(warning)
    default=1048576 if operation=='prepare_context' else 16000 if operation in READ_OPERATIONS else 65536
    limit=(request.get('budget') or {}).get('max_bytes',default)
    if type(limit) is not int:return result
    token_limit=(request.get('budget') or {}).get('max_tokens')
    if type(token_limit) is int:limit=min(limit,token_limit)
    size=len(json.dumps(changed,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode())
    if size<=limit:return changed
    if operation=='health_status' and result.get('ok'):
        changed=copy.deepcopy(result)
        changed.update(ok=False,status='context_incomplete',error={'code':'CONTEXT_INCOMPLETE',
            'message':'Health report exceeds the requested budget. Request a larger bounded health response.',
            'details':{'minimum_required_bytes':size}})
        changed['data']={'mutation_ready':False,'read_only':True,'required_complete':False}
        return changed
    return result
