# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""API-2 delivered hook controls, with no implicit request or effect authority.

Public JSON is portable event input, never proof of native delivery. Lifecycle
resets use the exact API-2 reset contract; prompt arrival persists only metadata.
"""
from __future__ import annotations
import copy
import json
import uuid

FIELDS={'hook_event':{'task_run_id','context_generation','task_fence','event_name','event_id',
                      'count','trigger','observed_host_generation','budget','v65_event'},
        'watch_status':{'task_run_id','context_generation','budget'}}
NAMES={'SessionStart','SubagentStart','UserPromptSubmit','PostToolUse','PostToolBatch','PreCompact','PostCompact','Stop','Interrupt','PreModelSwitch','PostModelSwitch'}
LIFECYCLE={'SessionStart','SubagentStart','PreCompact','PostCompact'}


def control_class(request_module):
    class HookControl(request_module.RequestControl):
        def __init__(self,foundation):
            super().__init__(foundation);self.delegated=None;self.m1_result=None;self.prompt_notice=None

        def validate(self):
            for key in ('project_id','store_epoch','host_session_key','agent_id','task_run_id'):
                self.f._privacy_identifier(self.r.get(key),key)
            self.f._privacy_path(self.c.db)
            if self.f.operation=='watch_status':
                self._int(self.r.get('context_generation'),'context_generation')
                budget=self.r.get('budget',{})
                self.need(type(budget) is dict and not(set(budget)-{'max_bytes'}),'VALIDATION_ERROR','Unknown watch status budget.')
                self.limit=budget.get('max_bytes',16000);self.v.integer(self.limit,2048,65536,'budget.max_bytes')
                return
            self.v.uuid_field(self.r.get('operation_id'),'operation_id')
            self._int(self.r.get('context_generation'),'context_generation')
            if 'task_fence' in self.r:self._int(self.r['task_fence'],'task_fence',1)
            self.need(self.r.get('event_name') in NAMES,'VALIDATION_ERROR','Unsupported hook event.')
            if self.r.get('event_id') is not None:self.f._privacy_identifier(self.r['event_id'],'event_id')
            self.v.integer(self.r.get('count',1),0,1000,'count')
            self.need(self.r.get('trigger') in {None,'automatic','manual'},'VALIDATION_ERROR','Unknown hook trigger.')
            if 'observed_host_generation' in self.r:self._int(self.r['observed_host_generation'],'observed_host_generation')
            budget=self.r.get('budget',{})
            self.need(type(budget) is dict and not(set(budget)-{'max_bytes'}),'VALIDATION_ERROR','Unknown hook budget.')
            self.limit=budget.get('max_bytes',16000);self.v.integer(self.limit,2048,65536,'budget.max_bytes')

        def _child(self,operation,request,*,recovery_card=None):
            # Never execute recursively on our Core: Foundation resets outcome
            # state. An independent child is constrained by the original deadline.
            self.c.remaining();deadline=self.c.deadline
            child=type(self.c)(self.c.L,self.c.db,self.c.explicit_direct,clock=self.c.clock,
                fault_hook=self.c.fault_hook,allowed_roots=self.c.allowed_roots)
            if recovery_card is not None:child.pm65_hook_card=recovery_card
            # In-process provenance only (never a request field): a reset this hook
            # reserved is host lifecycle bookkeeping, not an agent mutation.
            if operation=='context_reset':child.pm_hook_lifecycle_reset=True
            remaining=child.remaining
            def bounded_remaining():
                child.deadline=min(child.deadline,deadline)
                return remaining()
            child.remaining=bounded_remaining
            self.delegated=child.execute(operation,request)
            return self.delegated

        def _notice(self,response):
            common={k:copy.deepcopy(v) for k,v in self.r.items() if k in {'api_version','request_id','project_id','store_epoch','host_session_key','agent_id','deadline_ms'}}
            # Event identity is explicit caller identity, not inferred message
            # order, prompt text, timestamps or native transport attestation.
            identity=self.r.get('event_id') or self.r['operation_id']
            event='EVT-'+str(uuid.uuid5(uuid.NAMESPACE_URL,self.v.canonical([
                self.r['project_id'],self.f._owner(),'portable_hook',self.r['task_run_id'],identity])))
            common['notice']={'event_id':event,'event_kind':'user_message','observation':{
                'task_run_id':self.r['task_run_id'],'context_generation':self.r['context_generation'],'content_available':False}}
            self._child('request_notice',common)
            return response

        def _lifecycle(self,response):
            r=self.r
            existing=False
            if r['event_name']=='PreCompact' and r.get('trigger')=='manual':
                with self.c.connection(maintenance=True) as conn:
                    self._task(conn)
                    existing=conn.execute('SELECT 1 FROM pm_commits WHERE owner_key=? AND operation_id=?',(self.f._owner(),r['operation_id'])).fetchone() is not None
            if r['event_name']=='PreCompact' and r.get('trigger')=='manual' and not existing:
                settings=self.c.L.continuity_config(str(self.c.directory))
                if settings['enabled'] and settings['block_manual_compact_without_checkpoint']:
                    with self.f._owner_guard():
                        with self.c.connection(maintenance=True) as conn:
                            task=self._task(conn,mutable=True)
                            raw=self.v.metadata(conn).get('pm62_hook_'+task['task_run_id'])
                            gap=self.v.strict_loads(raw)['gap'] if raw else 0
                        with self.c.connection(plane='continuity',maintenance=True) as conn:
                            self.c._assert_continuity(conn)
                            row=conn.execute('SELECT last_checkpoint_id FROM pm_task_state WHERE task_run_id=?',(task['task_run_id'],)).fetchone()
                    if not row or not row[0] or gap>0:
                        self.lookup_complete=True
                        response['status']='manual_checkpoint_required'
                        response['data'].update(manual_block_recommended=True,context_generation=task['context_generation'],
                            message='Manual compaction requires a current semantic checkpoint.')
                        return response
            request={k:copy.deepcopy(v) for k,v in r.items() if k in {
                'api_version','request_id','operation_id','project_id','store_epoch','host_session_key','agent_id','deadline_ms',
                'task_run_id','context_generation','task_fence','observed_host_generation','budget'}}
            request.update(previous_context_generation=r['context_generation'],
                reason='compaction' if r['event_name'] in {'PreCompact','PostCompact'} else 'host_restart',
                hook_event_identity={'event_name':r['event_name'],'event_id':r.get('event_id') or r['operation_id'],
                                     'trigger':r.get('trigger') or 'automatic','count':r.get('count',1)})
            self._child('context_reset',request)
            return response

        def _counters(self,response):
            with self.f._owner_guard():
                with self.c.connection(maintenance=True) as conn:
                    task=self._task(conn)
                    if self._replay(conn):return response
                with self.c._coordinate(task_id=task['task_id'],worktree_id=task['worktree_id']):
                    # Checkpoints are provisional; this marker only resets the
                    # diagnostic tool gap. It grants no current-request authority.
                    with self.c.connection(plane='continuity',maintenance=True) as conn:
                        self.c._assert_continuity(conn)
                        row=conn.execute('SELECT last_checkpoint_id FROM pm_task_state WHERE task_run_id=?',(task['task_run_id'],)).fetchone()
                        checkpoint=row[0] if row else None
                    try:
                        with self.c.connection(write=True,maintenance=True,publish_unchanged=False) as conn:
                            task=self._task(conn,mutable=True)
                            if self._replay(conn):return response
                            latest=conn.execute("SELECT receipt_id FROM pm_commits WHERE task_run_id=? AND operation_type IN ('commit_memory','promote_task_checkpoint') ORDER BY committed_at_ms DESC,receipt_id DESC LIMIT 1",(task['task_run_id'],)).fetchone()
                            marker=latest[0] if latest else None
                            key='pm62_hook_'+task['task_run_id'];meta=self.v.metadata(conn)
                            counters=self.v.strict_loads(meta[key]) if key in meta else {'gap':0,'checkpoint':None,'durable_receipt':None}
                            self.need(type(counters) is dict and set(counters)=={'gap','checkpoint','durable_receipt'} and type(counters['gap']) is int and counters['gap']>=0,
                                      'RECOVERY_REQUIRED','Stored hook counter is malformed.')
                            event_id=self.r.get('event_id') or self.r['operation_id']
                            event_key='pm62_hook_event_'+self.v.digest({'owner':self.f._owner(),'run':task['task_run_id'],
                                'event_name':self.r['event_name'],'event_id':event_id})
                            event_body={'count':self.r.get('count',1),'context_generation':self.r['context_generation']}
                            duplicate=event_key in meta
                            if duplicate:self.need(self.v.strict_loads(meta[event_key])==event_body,'INPUT_IDENTITY_CONFLICT','Hook event identity changed under delivery retry.')
                            if counters['checkpoint']!=checkpoint or counters['durable_receipt']!=marker:
                                counters.update(gap=0,checkpoint=checkpoint,durable_receipt=marker)
                            elif not duplicate:counters['gap']+=self.r.get('count',1)
                            settings=self.c.L.continuity_config(str(self.c.directory))
                            result={'event_name':self.r['event_name'],'event_id':event_id,'context_generation':task['context_generation'],
                                'deduplicated_event':duplicate,'tool_gap':counters['gap'],
                                'checkpoint_due':bool(settings['enabled'] and counters['gap']>=settings['max_tool_calls_without_checkpoint']),
                                'resume_required':bool(task['baseline_required']),'native_host_qualified':False,
                                'message':'PROJECT MEMORY RECOVERY REQUIRED. Resume this exact task and prepare a complete context.' if task['baseline_required'] else 'PROJECT MEMORY CHECKPOINT DUE. Save an exact-request checkpoint before broad work.' if settings['enabled'] and counters['gap']>=settings['max_tool_calls_without_checkpoint'] else None,
                                'capture_coverage':'portable_explicit','mutation_ready':False,'effect_executed':False,
                                'external_action_authorized':False,'changed_requests':[]}
                            conn.pm_authorized=True;self.c._clock_check(conn)
                            self.v.set_meta(conn,key,self.v.canonical(counters));self.v.set_meta(conn,event_key,self.v.canonical(event_body))
                            validation={'project_id':self.r['project_id'],'owner':self.f._owner(),'task_run_id':task['task_run_id']}
                            rid=self._store_receipt(conn,result,validation);self.result=result
                            self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(rid,)).fetchone())
                            self.c.fault('m2_hook_counters_written',receipt_id=rid);self.c.remaining()
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed':self.receipt=self.tentative_receipt
                        raise
                    else:self.receipt=self.tentative_receipt
            self.c.fault('m2_hook_counters_committed',receipt_id=self.receipt['receipt_id'])
            return response

        def invoke(self,response):
            self.validate()
            if self.f.operation=='watch_status':
                watcher=self.v.load_module('pm65_watch_status','memory_v65_watch.py')
                self.m1_result=watcher.status(self);return response
            if self.r.get('v65_event') is not None:
                event=self.r['v65_event']
                allowed={'contract_version','host','event','session_id','host_session_key','agent_id',
                         'authority','model','source','turn_id','tool_use_id','trigger','stop_hook_active',
                         'transcript_path','tool_name','tool_response_bytes','tools','from_model','to_model','priority_cue',
                         'host_notice','context_tokens','context_window'}
                self.need(type(event) is dict and not(set(event)-allowed),'VALIDATION_ERROR','Unknown M1 event metadata.')
                self.need(type(event.get('contract_version')) is int and event['contract_version']==1
                          and self.r['event_name'] in ({'PostToolUse','PostToolBatch','Stop','UserPromptSubmit','PreCompact','PostCompact','SessionStart','PreModelSwitch','PostModelSwitch'}
                              if event.get('host')=='claude-code' else
                              # 7.7.0: the events Project Memory's own OpenClaw plugin sends
                              {'PostToolUse','Stop','UserPromptSubmit','PreCompact','PostCompact','SessionStart'}
                              if event.get('host')=='openclaw' else
                              {'PostToolUse','Stop','Interrupt','UserPromptSubmit','PreCompact','PostCompact','SessionStart'})
                          and event.get('event')==self.r['event_name']
                          and event.get('host') in {'codex','claude-code','openclaw'} and event.get('authority')=='observation_only',
                          'VALIDATION_ERROR','Unsupported host scheduler observation.')
                if 'context_tokens' in event or 'context_window' in event:
                    # 7.7.0: the token counts OpenClaw reported for its newest reply, sent with Stop only.
                    self.need(event.get('host')=='openclaw' and self.r['event_name']=='Stop'
                              and type(event.get('context_tokens')) is int and 0<=event['context_tokens']<=10000000
                              and (event.get('context_window') is None or
                                   (type(event['context_window']) is int and
                                    max(8000,event['context_tokens'])<=event['context_window']<=10000000)),
                              'VALIDATION_ERROR','Invalid reported token counts.')
                for key in ('session_id','host_session_key','agent_id') + (('tool_name',) if self.r['event_name']=='PostToolUse' else ()):
                    self.need(isinstance(event.get(key),str) and 0<len(event[key])<=256,
                              'VALIDATION_ERROR','M1 metadata needs a bounded '+key+'.')
                self.need(event.get('host_session_key')==event['host']+':'+event['session_id'],
                          'OWNER_MISMATCH','M1 session and owner disagree.')
                self.need(event.get('transcript_path') is None or
                          (isinstance(event['transcript_path'],str) and 0<len(event['transcript_path'])<=4096),
                          'VALIDATION_ERROR','Invalid M1 transcript path.')
                self.v.integer(event.get('tool_response_bytes',0),0,2**53,'tool_response_bytes')
                if 'stop_hook_active' in event:
                    self.need(type(event['stop_hook_active']) is bool,'VALIDATION_ERROR','Invalid Stop recursion flag.')
                if 'turn_id' in event:
                    self.need(isinstance(event['turn_id'],str) and 0<len(event['turn_id'])<=256,
                              'VALIDATION_ERROR','Invalid turn identity.')
                if 'priority_cue' in event:
                    from memory_v65_priority import CUES
                    self.need(self.r['event_name']=='UserPromptSubmit' and event['priority_cue'] in CUES,
                              'VALIDATION_ERROR','Unknown priority cue.')
                if 'host_notice' in event:
                    # 7.7.0: the host's own notice (a closed kind), never with an importance cue.
                    self.need(self.r['event_name']=='UserPromptSubmit' and event.get('host')=='claude-code'
                              and event['host_notice'] in ('task_notification','agent_message') and 'priority_cue' not in event,
                              'VALIDATION_ERROR','Unknown host notice.')
                if self.r['event_name']=='PostToolBatch':
                    from memory_v65_claude_tools import validate
                    try:validate(event.get('tools'))
                    except ValueError:self.f.fail('VALIDATION_ERROR','Invalid bounded tool batch.')
                elif 'tools' in event:self.f.fail('VALIDATION_ERROR','Tool arrays require a batch event.')
                if self.r['event_name'] in {'PreModelSwitch','PostModelSwitch'}:
                    for key in ('from_model','to_model'):
                        self.need(type(event.get(key)) is str and 0<len(event[key])<=256,'VALIDATION_ERROR','Invalid model identifier.')
                    sources={'command','picker','sdk'}|({'auto','resume'} if self.r['event_name']=='PostModelSwitch' else set())
                    self.need(event.get('source') in sources,'VALIDATION_ERROR','Unsupported model switch source.')
                if self.r['event_name']=='SessionStart':
                    # 6.6.8: Codex documents clear and fork too (the lifecycle already treats them
                    # as a restart, as for Claude Code); refusing them injected a false recovery alarm.
                    self.need(event.get('source') in {'startup','resume','compact','clear','fork'},
                              'CAPABILITY_UNAVAILABLE','SessionStart source is missing or unsupported; no restart or compaction is guessed.')
                watcher=self.v.load_module('pm65_watch','memory_v65_watch.py')
                if self.r['event_name']=='UserPromptSubmit' and event.get('host_notice'):
                    # 7.7.0: Claude Code's own notice (a background task finished, a monitor event, another agent's
                    # message or hand-back) is not a message from the person: no input notice waits for capture and
                    # no priority checkpoint is asked for. The lifecycle records it as a host notice that changes no
                    # request.
                    self.prompt_notice=None
                elif self.r['event_name']=='UserPromptSubmit':
                    # Persist arrival even if later lifecycle processing fails.
                    # This is metadata only; no capture or classification occurs.
                    observed=getattr(self.c,'pm65_prompt_notice_result',None)
                    if observed is not None:
                        self.need(observed.get('project_id')==self.r['project_id'] and
                            observed.get('store_epoch')==self.r['store_epoch'] and
                            observed.get('notice_persisted') is True,
                            'OWNER_MISMATCH','Command input notice does not match this store.')
                        self.prompt_notice=observed
                    else:
                        self._notice(response)
                        if not self.delegated.get('ok'):return response
                        self.prompt_notice=self.delegated;self.delegated=None
                    self.f.notice_persisted=self.prompt_notice.get('notice_persisted')
                self.m1_result=watcher.observe(self)
                # The episode coordinator owns both restart and compaction
                # reset reservations, including missing-ID duplicate delivery.
                return response
            if self.r['event_name']=='UserPromptSubmit':return self._notice(response)
            if self.r['event_name'] in LIFECYCLE:return self._lifecycle(response)
            if self.r['event_name'] in {'Stop','Interrupt','PreModelSwitch','PostModelSwitch'}:
                self.m1_result={'message':None,'continue_turn':False,'scheduler_disabled':True}
                return response
            return self._counters(response)

        def decorate(self,response,error=None):
            if self.prompt_notice is not None:
                response['data']['input_notice_result']={k:self.prompt_notice.get(k) for k in
                    ('ok','status','receipt_id','notice_persisted','operation_id')}
            if self.m1_result is not None:
                response['data'].update(self.m1_result)
                response['status']='m1_watch_status' if self.f.operation=='watch_status' else 'm1_watch_observed'
                response['data'].update(mutation_ready=False,native_host_qualified=False,external_action_authorized=False)
                return self._bound(response)
            if self.delegated is not None:
                response.update(copy.deepcopy(self.delegated))
                response['data'].update(delegated_operation='request_notice' if self.r['event_name']=='UserPromptSubmit' else 'context_reset',
                    hook_event_name=self.r['event_name'],native_host_qualified=False,capture_coverage='portable_explicit',
                    mutation_ready=False,effect_executed=False,external_action_authorized=False)
                return response
            response=request_module.RequestControl.decorate(self,response,error)
            if self.receipt is not None:response['data'].update(copy.deepcopy(self.result))
            response['data'].update(mutation_ready=False,effect_executed=False,external_action_authorized=False,
                                   native_host_qualified=False,capture_coverage='portable_explicit')
            return self._bound(response)
    return HookControl
