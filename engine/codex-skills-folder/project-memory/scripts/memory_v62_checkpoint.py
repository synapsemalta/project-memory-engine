# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Request-aware provisional checkpoints. Current durable intent always wins.

All cross-plane reads/writes are sequential under owner/task coordination. An
accepted checkpoint is provisional and creates no request progress or effect.
"""
from __future__ import annotations

from memory_v65_features import feature_enabled
import copy
import json
import time
import uuid
from pathlib import Path

FIELDS={
 'checkpoint_task':{'task_run_id','context_generation','active_request_ref','payload','trigger','task_fence','budget','checkpoint_request_id','consolidates','anchor_content','waiting_input','remember'},
 'rebind_task_checkpoint':{'task_run_id','context_generation','active_request_ref','checkpoint_id','confirmed','trigger','task_fence','budget'},
}


def _ref(control,value,where='active_request_ref'):
    control.need(type(value) is dict and set(value)=={'id','intent_revision','record_version','binding_revision','input_revision'},
                 'REQUEST_BINDING_REQUIRED',where+' must be the complete current request reference: id, intent_revision, '
                 'record_version, binding_revision and input_revision, from the latest capture, prepare or plan result.')
    control._reqid(value['id'])
    for k in ('intent_revision','record_version','binding_revision','input_revision'):
        control._int(value[k],k,0 if k=='input_revision' else 1)
    return copy.deepcopy(value)


# 8.0.0: one call to save. A checkpoint may come in a short form: the note itself (objective, current_subtask,
# exact_next_action, last_completed and the lists it has something for), without the fields the engine already
# knows (project, task run, generation, request reference, scope) and without empty lists. The engine fills those in
# from this chat's bound task and its selected active request, so the stored checkpoint is the same as before. With
# waiting_input {"mode": "no_request_change", "reason": ...} it first files the messages that wait as changing
# nothing, through the same request_capture a chat would call. Every check of the long form still runs: the
# completed payload is validated as a whole, input that waits and is not filed still refuses the save, and the
# request reference is checked again under the task's lock.
SHORT_FORM_LISTS = ('user_constraints', 'working_files', 'evidence', 'provisional_hypotheses', 'open_questions',
                    'active_task_ids', 'relevant_decision_ids', 'source_refs')
INNER_CAPABILITIES = ('native_request_identity', 'current_request_observer', 'standing_grant', 'standing_grant_mode',
                      'request_acceptance_attestor')


def inner_call(control, operation, **fields):
    """One more call of this same chat, made by the engine on its behalf through the public route, so every check of
    that call runs as if the chat had made it. It shares what is left of this call's time."""
    c = control.c
    left = c.remaining()
    child = type(c)(c.L, c.db, c.explicit_direct, clock=c.clock, allowed_roots=c.allowed_roots,
                    approval_attestor=c.approval_attestor, fault_hook=c.fault_hook, provider=c.provider)
    child.pm65_recovery_internal = True
    for name in INNER_CAPABILITIES:
        if hasattr(c, name):
            setattr(child, name, getattr(c, name))
    if operation == 'request_plan_action' and hasattr(c, 'pm810_remember_operation'):
        child.pm810_remember_operation = c.pm810_remember_operation      # memory_v810_remember.reserved
    request = {k: control.r[k] for k in ('project_id', 'store_epoch', 'host_session_key', 'agent_id', 'task_run_id',
                                         'context_generation')}
    request.update(api_version=2, request_id=str(uuid.uuid4()), deadline_ms=max(500, int(left * 1000) - 250), **fields)
    return child.execute(operation, request)


REQUEST_STATES = frozenset({'active','paused','cancelled','superseded','completed','completion_pending','not selected'})

def normalize_payload(control,payload):
    control.need(type(payload) is dict and payload.get('payload_version')==3,'UNSUPPORTED_VERSION','New request-aware checkpoints require payload version 3.')
    ref=_ref(control,payload.get('active_request_ref'),'payload.active_request_ref')
    old=copy.deepcopy(payload);old.pop('active_request_ref');old['payload_version']=2
    result=control.c._checkpoint_payload(old)
    result.update(payload_version=3,active_request_ref=ref)
    control.need(len(control.v.canonical(result).encode())<=65536,'CONTEXT_INCOMPLETE','Complete request-aware checkpoint exceeds 64 KiB.')
    return result


def read_exact(control,checkpoint_id):
    c,v=control.c,control.v
    with c.connection(plane='continuity',maintenance=True) as conn:
        c._assert_continuity(conn)
        store=v.metadata(conn,plane='continuity')
        control.need(store.get('pm_project_id')==control.r['project_id'] and
                     store.get('pm_store_epoch')==control.r['store_epoch'],
                     'EPOCH_MISMATCH','Checkpoint store belongs to another project or epoch.')
        row=conn.execute('SELECT * FROM checkpoints WHERE checkpoint_id=?',(checkpoint_id,)).fetchone()
        meta=conn.execute('SELECT * FROM pm_checkpoint_meta WHERE checkpoint_id=?',(checkpoint_id,)).fetchone()
        control.need(row is not None and meta is not None,'REQUEST_RECOVERY_INCOMPLETE','Checkpoint or exact metadata is missing.')
        row=dict(row);meta=dict(meta);payload=v.strict_loads(row['payload_json'])
        control.need(v.digest(payload)==row['payload_sha256'],'REQUEST_RECOVERY_INCOMPLETE','Checkpoint immutable payload hash differs.')
        control.need((row['host_session_key'],row['agent_id'],meta['task_run_id'])==
                     (control.r['host_session_key'],control.r['agent_id'],control.r['task_run_id']),
                     'OWNER_MISMATCH','Checkpoint belongs to another task or owner.')
        control.need(payload.get('payload_version') in (1,2,3) and meta['payload_version']==payload.get('payload_version'),
                     'REQUEST_RECOVERY_INCOMPLETE','Checkpoint payload version metadata differs.')
        if payload['payload_version']==3:
            ref=_ref(control,payload.get('active_request_ref'))
            control.need(type(payload.get('context_generation')) is int and
                         payload['context_generation']==meta['context_generation']==row['generation'] and
                         control._json_equal(payload.get('scope'),v.strict_loads(meta['scope_json'])),
                         'REQUEST_RECOVERY_INCOMPLETE','Checkpoint generation or scope metadata differs.')
            control.need(all(meta[column]==ref[key] for column,key in (
                ('active_request_id','id'),('intent_revision','intent_revision'),('request_record_version','record_version'),
                ('input_revision','input_revision'),('request_binding_revision','binding_revision'))),
                'REQUEST_RECOVERY_INCOMPLETE','Checkpoint request binding metadata differs.')
        return {'checkpoint':row,'metadata':meta,'payload':payload}


def inspect_checkpoint(control,task,selected,*,allow_details=True):
    c,v=control.c,control.v
    result={'available':False,'inspected':True,'used_as_current_intent':False,'provisional':True,'compatible':False,
            'reason':'no_checkpoint','checkpoint_id':None,'support_eligible':False,
            'details_complete':False,'details_returned':False,'approval_reused':False,
            'effects_authorized':False,'promotion_requires_rebind':True}
    if not Path(c.cdb).exists():return result
    with c.connection(plane='continuity',maintenance=True) as conn:
        c._assert_continuity(conn)
        state=conn.execute('SELECT * FROM pm_task_state WHERE task_run_id=?',(task['task_run_id'],)).fetchone()
        if state is None or not state['last_checkpoint_id']:return result
        control.need((state['host_session_key'],state['agent_id'])==(task['host_session_key'],task['agent_id']),
                     'REQUEST_RECOVERY_INCOMPLETE','Continuity task owner differs.')
        checkpoint_id=state['last_checkpoint_id']
    item=read_exact(control,checkpoint_id);p=item['payload'];result.update(available=True,checkpoint_id=checkpoint_id,
        payload_version=p['payload_version'],payload_sha256=item['checkpoint']['payload_sha256'],source_refs=copy.deepcopy(p.get('source_refs',[])))
    if p['payload_version']!=3:result['reason']='legacy_checkpoint_is_unbound_history'
    elif selected is None:result['reason']='no_selected_authoritative_request'
    elif p.get('project_id')!=control.r['project_id'] or p.get('task_run_id')!=task['task_run_id']:result['reason']='foreign_request_owner'
    elif not control._json_equal(p.get('scope'),v.strict_loads(task['scope_json'])):result['reason']='incompatible_scope'
    elif not control._json_equal(p['active_request_ref']['id'],selected['ref']['id']):
        # A different request never inherits another request's working notes.
        result['reason']='stale_request_binding'
    elif (p['active_request_ref']['record_version']>selected['ref']['record_version'] or
          p['active_request_ref']['intent_revision']>selected['ref']['intent_revision']):result['reason']='future_request_progress'
    elif p['context_generation']>task['context_generation']:result['reason']='future_context_generation'
    elif not allow_details:result['reason']='pending_input_capture_required'
    elif selected['lifecycle'] not in {'active','completion_pending'}:result['reason']='request_not_active'
    else:
        older=p['context_generation']<task['context_generation']
        older_progress=p['active_request_ref']['record_version']<selected['ref']['record_version']
        # Newer messages classified as not changing the request (or binding
        # bookkeeping) keep the same intent: its working notes still apply, as
        # provisional support only. Previously any later message withheld them.
        newer_input=any(p['active_request_ref'][k]!=selected['ref'][k] for k in ('input_revision','binding_revision'))
        # The same request, revised since the save: its notes are history for the
        # earlier wording. They are returned (losing all progress after a compaction
        # is worse) but labelled, and the current request alone governs.
        revised=p['active_request_ref']['intent_revision']<selected['ref']['intent_revision']
        fields=set(c.L.CHECKPOINT_REQUIRED_FIELDS)|set(c.L.CHECKPOINT_OPTIONAL_LIST_FIELDS)|{
            'provisional_drafts','last_durable_step_id','worktree_observation','_workspace'}
        details={k:copy.deepcopy(p[k]) for k in sorted(fields) if k in p}
        result.update(compatible=not older and not revised,
            reason='prior_intent_provisional_support' if revised else 'old_context_generation' if older else 'same_intent_provisional_support',
            older_progress=older_progress,
            support_eligible=True,details_complete=True,details_returned=True,
            working_details=details,details_bytes=len(v.canonical(details).encode()),
            promotion_requires_rebind=older or older_progress or newer_input or revised,
            authority='provisional_working_memory_not_current_intent',
            provenance={'project_id':control.r['project_id'],'store_epoch':control.r['store_epoch'],
                'host_session_key':task['host_session_key'],'agent_id':task['agent_id'],'task_run_id':task['task_run_id'],
                'active_request_ref':copy.deepcopy(p['active_request_ref']),
                'saved_context_generation':p['context_generation'],'recovered_context_generation':task['context_generation'],
                'created_at':item['checkpoint']['created_ts']})
        # Present only when true: recovery responses share a tight byte allowance.
        if newer_input:result['newer_input_since_checkpoint']=True
        if revised:
            result.update(intent_revised_since_checkpoint=True,
                guidance='Saved for an earlier revision; the current request governs. Progress and evidence only.')
    # Older generations can supply historical working detail for the same request.
    # They never restore approvals, replace current instructions, authorize
    # effects or satisfy promotion's separate exact-generation/reference checks.
    return result


def prepare_source_continuity_update(control,update):
    control.need(type(update) is dict and (not update or set(update) in ({'checkpoint'},{'checkpoint_id'})),
                 'VALIDATION_ERROR','Continuity update requires one checkpoint payload or exact ID.')
    if not update:return {}
    if 'checkpoint' in update:return {'checkpoint':normalize_payload(control,update['checkpoint'])}
    item=read_exact(control,update['checkpoint_id'])
    return {'checkpoint_id':update['checkpoint_id'],'_prepared_checkpoint':item}


def validate_source_continuity_update(control,conn,task,binding,payload,prepared):
    if not prepared:return {}
    checkpoint=prepared.get('checkpoint') or prepared['_prepared_checkpoint']['payload']
    control.need(checkpoint.get('payload_version')==3,'LEGACY_INTENT_UNBOUND','Historical checkpoint cannot bind new request work.')
    current=control._ref(binding,payload,task['input_revision'])
    # Each mismatch is named on its own (6.5.7); one combined refusal sent
    # agents searching receipts for what was wrong.
    control.need(control._json_equal(checkpoint.get('active_request_ref'),current),'STALE_REQUEST',
                 'Checkpoint active_request_ref is not the current request reference. Use the one from the latest capture, '
                 'prepare or plan result; nothing was saved.')
    control.need(checkpoint.get('task_run_id')==task['task_run_id'] and checkpoint.get('context_generation')==task['context_generation'],
                 'STALE_REQUEST','Checkpoint task_run_id or context_generation is not the current one for this task; nothing was saved.')
    task_scope=control.v.strict_loads(task['scope_json'])
    if not control._json_equal(checkpoint.get('scope'),task_scope):
        raise control.v.PMError('SCOPE_MISMATCH',"Checkpoint scope must be its task's exact scope; details.expected_scope "
                                'has it. Nothing was saved.',{'expected_scope':task_scope})
    control.c._validate_dependencies(conn,checkpoint.get('source_refs',[]))
    return {k:copy.deepcopy(v) for k,v in prepared.items() if not k.startswith('_')}


def promotion_checkpoint(control,checkpoint_id):
    """Prepare exact provisional source support outside durable ownership."""
    return prepare_source_continuity_update(control,{'checkpoint_id':checkpoint_id})


def control_class(request_module,recovery_module):
    Base=recovery_module.control_class(request_module)
    class CheckpointControl(Base):
        def __init__(self,foundation):
            super().__init__(foundation);self.output=None;self.checkpoint_committed=False;self.advanced_ref=None
        def validate(self):
            super().validate();self.v.uuid_field(self.r.get('operation_id'),'operation_id')
            # 8.0.0: checkpoint_task may leave the request reference to the engine (the short form).
            if self.f.operation!='checkpoint_task' or 'active_request_ref' in self.r:_ref(self,self.r.get('active_request_ref'))
            if 'task_fence' in self.r:self._int(self.r['task_fence'],'task_fence',1)
            if self.f.operation=='rebind_task_checkpoint':self.need(self.r.get('confirmed') is True,'VALIDATION_ERROR','Explicit checkpoint clone confirmation required.')
            if 'waiting_input' in self.r:
                waiting=self.r['waiting_input']
                if not (type(waiting) is dict and set(waiting)=={'mode','reason'} and waiting['mode']=='no_request_change'):
                    self.f.fail('VALIDATION_ERROR','waiting_input is {"mode": "no_request_change", "reason": "<why the waiting '
                                'messages change nothing>"}. A message that changes the request is captured with request_capture '
                                '(revise, or a new request) before the checkpoint. Nothing was saved.',field='waiting_input')
                self._text(waiting['reason'],'waiting_input.reason',500)
            if 'remember' in self.r:
                # 8.1.0: what lasts, saved in this same call (memory_v810_remember).
                self.need('consolidates' not in self.r,'VALIDATION_ERROR','A tidy-up\'s anchor checkpoint takes no "remember": '
                          'promote or propose its notes in the pass. Nothing was saved.')
                self.v.load_module('pm810_remember','memory_v810_remember.py').check(self,self.r['remember'])
        def _target(self,conn,bindings,task):
            # The short form's request reference, read by the engine, stands in for the one a long form sends; the
            # request itself is left as it was sent (its hash is what makes a retry safe).
            # 8.1.0: after "remember" saved its facts the request record has moved on; the checkpoint is checked against that.
            filled=self.advanced_ref or getattr(self,'filled_ref',None)
            sent=self.r.get('active_request_ref')
            if filled is None or (sent is not None and self.advanced_ref is None):return super()._target(conn,bindings,task)
            self.r['active_request_ref']=copy.deepcopy(filled)
            try:return super()._target(conn,bindings,task)
            finally:
                if sent is None:self.r.pop('active_request_ref',None)
                else:self.r['active_request_ref']=sent
        def _file_waiting(self):
            """8.0.0: file the messages that wait as changing nothing, when the call says so. Returns how many."""
            status=inner_call(self,'request_status')
            data=status.get('data') or {}
            waiting=data if data.get('pending_event_ids') else (data.get('pending_input') or {})
            ids=waiting.get('pending_event_ids') or []
            if not ids:return 0
            fields=dict(operation_id=str(uuid.uuid5(uuid.UUID(self.r['operation_id']),'waiting_input')),
                mode='no_request_change',classify_subset=True,reason=self.r['waiting_input']['reason'],
                expected_input_revision=waiting.get('input_revision'),expected_binding_revision=waiting.get('binding_revision'),
                pending_event_ids=list(ids),pending_set_sha256=waiting.get('pending_set_sha256'),
                capture_provenance={'mode':'agent_interpretation',
                                    'source_ref':str(self.r['host_session_key']).split(':',1)[0]+':current-turn'})
            if 'task_fence' in self.r:fields['task_fence']=self.r['task_fence']
            filed=inner_call(self,'request_capture',**fields)
            if not filed.get('ok'):
                error=filed.get('error') or {}
                self.f.fail(error.get('code') or 'REQUEST_CAPTURE_PENDING','The waiting messages could not be filed as changing '
                            'nothing ('+str(error.get('message') or 'no reason given')[:300]+'). Nothing was saved: capture them '
                            'with request_capture, then save the checkpoint.',waiting_input_refusal=error.get('code'))
            return len(ids)
        def _short_form(self,raw):
            """8.0.0: the payload with the fields the engine knows filled in (a long form comes back unchanged)."""
            self.need(type(raw) is dict,'VALIDATION_ERROR','Checkpoint payload must be an object.')
            known=('project_id','task_run_id','context_generation','active_request_ref','scope')
            if 'active_request_ref' in self.r and all(k in raw for k in known+SHORT_FORM_LISTS):
                return raw if self.advanced_ref is None else {**copy.deepcopy(raw),'active_request_ref':copy.deepcopy(self.advanced_ref)}
            with self.c.connection(maintenance=True) as conn:
                task,_,_=self._read_task(conn);bindings=self._bindings(conn)
                chosen=[b for b in bindings if b['selected']==1 and b['binding_state']=='active']
                self.need(len(chosen)==1,'REQUEST_BINDING_REQUIRED','This chat has no selected active request to save a '
                          'checkpoint for: capture the request first (request_capture). Nothing was saved.')
                _,head=self.c._head(conn,'task',chosen[0]['active_request_id'])
                self.need(head is not None and isinstance(head.get('content',{}).get('request'),dict),'RECOVERY_REQUIRED','Request head missing.')
                current=self._ref(chosen[0],head,task['input_revision']);scope=self.v.strict_loads(task['scope_json'])
            if 'active_request_ref' not in self.r:self.filled_ref=current
            reference=self.advanced_ref or self.r.get('active_request_ref') or current
            full=copy.deepcopy(raw)
            if self.advanced_ref is not None:full.pop('active_request_ref',None)
            for key,value in (('project_id',self.r['project_id']),('task_run_id',self.r['task_run_id']),
                              ('context_generation',self.r['context_generation']),('active_request_ref',reference),('scope',scope)):
                full.setdefault(key,copy.deepcopy(value))
            for key in SHORT_FORM_LISTS:full.setdefault(key,[])
            return full
        def invoke(self,response):
            self.validate()
            watcher=self.v.load_module('pm65_checkpoint_link','memory_v65_watch.py') if self.r.get('checkpoint_request_id') is not None else None
            # Historical identical replay is checked before current request gates.
            with self.c.connection(plane='continuity',maintenance=True) as conn:
                self.c._assert_continuity(conn);replay=self.c._receipt(conn,self.f.operation,plane='continuity')
            if replay:self.output=replay;self.checkpoint_committed=True;return response
            clone=None;remembered=None
            if self.f.operation=='rebind_task_checkpoint':
                original=read_exact(self,self.r['checkpoint_id']);raw=copy.deepcopy(original['payload'])
                self.need(raw['payload_version']==3,'LEGACY_INTENT_UNBOUND','Explicit recapture is required for an unbound historical checkpoint.')
                self.need(self._json_equal(raw['active_request_ref'],self.r['active_request_ref']),'STALE_REQUEST','Clone cannot silently rebase request intent or progress.')
                raw.pop('_workspace',None);raw['context_generation']=self.r['context_generation']
                clone={'checkpoint_id':self.r['checkpoint_id'],'payload_sha256':original['checkpoint']['payload_sha256']}
            else:
                filed=0
                if 'waiting_input' in self.r:
                    # 8.3.0: filing them moves the request's reference on. A call that named the one before meant this request.
                    now=self.v.load_module('pm810_remember','memory_v810_remember.py').request_now
                    named='active_request_ref' in self.r and self._json_equal(self.r['active_request_ref'],now(self)[0])
                    filed=self._file_waiting()
                    if filed and named:self.advanced_ref=now(self)[0]
                if 'remember' in self.r:
                    keeper=self.v.load_module('pm810_remember','memory_v810_remember.py')
                    normalize_payload(self,self._short_form(self.r.get('payload')))      # a payload that is refused is refused first
                    remembered=keeper.run(self);self.advanced_ref=remembered['reference']
                raw=self._short_form(self.r.get('payload'))
                if remembered is not None:raw=keeper.into_payload(raw,remembered)
            prepared=prepare_source_continuity_update(self,{'checkpoint':raw})
            # Diagnostic provenance only; source/current-input guards below are
            # unchanged. Public JSON has no transport-observation field.
            transport,transport_failure=None,None
            options=self.c.L.read_config_block(str(self.c.directory),'continuity')
            if feature_enabled(self.c, 'v65_scheduler_enabled', options) and getattr(self.c,'native_request_identity',None) is not None:
                try:
                    observer=self.v.load_module('pm65_checkpoint_transport','memory_v65_capabilities.py')
                    transport=observer.checkpoint_transport(self)
                except (ImportError,OSError,ValueError,TypeError,AttributeError) as error:
                    # Metadata is optional. Keep every existing checkpoint guard
                    # and report unavailable evidence instead of failing a save.
                    transport_failure=type(error).__name__
            with self.f._owner_guard():
                with self.c.connection(maintenance=True) as conn:task,_,_=self._read_task(conn)
                with self.c._coordinate(task_id=task['task_id'],worktree_id=task['worktree_id']):
                    with self.c.connection(maintenance=True) as conn:
                        task,_,_=self._read_task(conn);pending,_=self._pending(conn,task)
                        self.need(not pending,'REQUEST_CAPTURE_PENDING','Checkpoint cannot replace unresolved input.')
                        bindings=self._bindings(conn);binding,payload=self._target(conn,bindings,task)
                        state=(payload['content']['request']['lifecycle'] if binding['selected']==1 and binding['binding_state']=='active'
                               else 'not selected')
                        self.need(state=='active','STALE_REQUEST','Checkpoints are for the selected active request; this request is '+
                                  (state.replace('_',' ') if state in REQUEST_STATES else 'not active')+'. Nothing was saved.')
                        normalized=validate_source_continuity_update(self,conn,task,binding,payload,prepared)['checkpoint']
                        self.c._lease_check(conn,task,owner_optional=self.f.operation=='checkpoint_task')
                        accepted_at=self.c._clock_validate(conn)
                        high=conn.execute('SELECT COALESCE(MAX(change_id),0) FROM pm_changes').fetchone()[0]
                    consolidation=None;origins=None
                    self.need('anchor_content' not in self.r or 'consolidates' in self.r,
                        'VALIDATION_ERROR','Anchor content policy requires explicit origin provenance.')
                    if 'consolidates' in self.r:
                        self.need(not task['baseline_required'],'CONTEXT_REQUIRED','Prepare the current baseline before a consolidation anchor.')
                        consolidation=self.v.load_module('pm650_anchor_provenance','memory_v65_consolidation_store.py')
                        origins=consolidation.prepare_anchor(self)
                    self.c.fault('m2_checkpoint_authority_validated',task_run_id=task['task_run_id'])
                    try:
                        with self.c.connection(write=True,semantic=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                            self.c._assert_continuity(conn);replay=self.c._receipt(conn,self.f.operation,plane='continuity')
                            if replay:self.output=replay;self.checkpoint_committed=True;return response
                            conn.pm_authorized=True;self.c._clock_validate(conn,'continuity',accepted_at)
                            linked=watcher.validate_link(self,conn) if watcher is not None else None
                            checkpoint=self.c._insert_task_checkpoint(conn,task,normalized,self.f.operation,clone_from=clone)
                            ref=normalized['active_request_ref']
                            conn.execute('UPDATE pm_checkpoint_meta SET payload_version=3,active_request_id=?,intent_revision=?,request_record_version=?,input_revision=?,request_binding_revision=? WHERE checkpoint_id=?',
                                (ref['id'],ref['intent_revision'],ref['record_version'],ref['input_revision'],ref['binding_revision'],checkpoint))
                            self.c._advance_causal_order(conn,task,high,direct=True)
                            if watcher is not None:watcher.link_saved(self,conn,linked,checkpoint,self.v.digest(normalized))
                            out=copy.deepcopy(response);out['data'].update(checkpoint_id=checkpoint,payload_version=3,payload_sha256=self.v.digest(normalized),
                                context_generation=task['context_generation'],active_request_ref=ref,provisional=True,mutation_ready=False,effect_executed=False,external_action_authorized=False)
                            if linked is not None:out['data']['checkpoint_request_id']=linked['request_id']
                            if self.f.operation=='checkpoint_task' and filed:out['data']['waiting_input_filed']=filed
                            if remembered is not None:out['data']['remembered']=keeper.told(remembered)
                            if origins is not None:
                                out['data']['consolidation']=consolidation.record_anchor(self,conn,checkpoint,normalized,origins)
                                self.c.fault('pm65_anchor_written',checkpoint_id=checkpoint)
                            if transport is not None:out['data']['checkpoint_transport_observation']=transport
                            if transport_failure is not None:out['warnings'].append({'code':'CAPABILITY_OBSERVATION_UNAVAILABLE',
                                'message':'Checkpoint transport evidence unavailable; no capability pass is recorded.',
                                'reason':transport_failure})
                            self.c._save_receipt(conn,self.f.operation,out,plane='continuity');self.c._finish_receipt(conn,out,plane='continuity')
                            self.output=out;self.c.fault('m2_checkpoint_written',checkpoint_id=checkpoint)
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed':self.checkpoint_committed=True
                        else:self.output=None
                        raise
                    else:self.checkpoint_committed=True
            self.c.fault('m2_checkpoint_committed',checkpoint_id=checkpoint)
            try:self.c._publish_task_projection(task)
            except Exception:self.output['warnings'].append({'code':'FOLLOW_UP_FAILED','message':'Checkpoint committed; provisional projection unavailable.'})
            return response
        def decorate(self,response,error=None):
            if self.checkpoint_committed and self.output:
                stored=copy.deepcopy(self.output)
                if error is not None:
                    stored.update(ok=False,status='checkpoint_observation_failed',error=response.get('error'))
                response.update(stored)
            else:
                response['data'].update(mutation_ready=False,effect_executed=False,external_action_authorized=False)
                if self.advanced_ref is not None:
                    # The facts were saved and the checkpoint was not: say so, and how to finish.
                    response['data'].update(active_request_ref=copy.deepcopy(self.advanced_ref),remembered_note='The facts of '
                        '"remember" are saved as records and the checkpoint is not. Send the identical call again, with the same '
                        'operation_id: it saves the checkpoint and makes no record twice.')
            return response
    return CheckpointControl
