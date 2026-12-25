# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""05D: saved intent, trusted input/evidence and historical source inspection.

Without a trusted input capability, saved intent and explicitly requested
historical receipts remain inspection only. Historical R7 sources/jobs have no
current-request binding. Full recovery, mutation and effect authority stay blocked.
"""
from __future__ import annotations
import copy
import json
from pathlib import Path

FIELDS = {'task_run_id', 'context_generation', 'budget', 'source_receipt_ids'}
MAX_BINDINGS = 64
# Operations sharing this validation that only read: they keep the lean 16 KB
# default. Every other operation defaults to the full 64 KB bound, including
# resume_task: its result is complete-or-refused (never paged), and even a small
# task with one saved output exceeded 16 KB in LIVE-TEST-4.
READ_DEFAULT_OPERATIONS = frozenset({'expand_records', 'memory_changes', 'consolidation_queue',
    'consolidation_status', 'consolidation_prior', 'task_lease_status', 'watch_status', 'health_status'})


# 7.7.0: the operations whose own validation is this module's (budget.max_bytes up to 1,048,576). Every other
# operation that inspects a request inventory here (a status's completion check, closing a task) accepts 65,536.
FULL_BUDGET_OPERATIONS = frozenset({'prepare_context', 'resume_task', 'context_reset', 'checkpoint_task',
    'rebind_task_checkpoint', 'request_complete', 'expand_records', 'memory_changes', 'request_transfer', 'task_lease',
    'task_lease_status', 'consolidation_retire', 'consolidation_begin', 'consolidation_plan', 'consolidation_repair',
    'consolidation_follow_up', 'consolidation_end', 'consolidation_queue', 'consolidation_disposition',
    'consolidation_status', 'consolidation_prior', 'consolidation_review_prior', 'recovery_package', 'recovery_end'})


def budget_maximum(operation, request_module=None):
    """7.7.0: the largest budget.max_bytes this operation accepts, so a suggested retry is always one it takes."""
    return 1048576 if operation in FULL_BUDGET_OPERATIONS else 65536


def control_class(request_module):
    class RecoveryControl(request_module.RequestControl):
        def __init__(self,foundation):
            super().__init__(foundation)
            self.recovered=None
            self.limit=16000
            self.reconciler=None
            self.fresh_result=None
            self.recovery_scope={}
            self.checkpoint_observation=None
            self.source_effect_snapshot=None

        def validate(self):
            for key in ('project_id','store_epoch','host_session_key','agent_id','task_run_id'):
                self.f._privacy_identifier(self.r.get(key),key)
            self.f._privacy_path(self.c.db)
            self._int(self.r.get('context_generation'),'context_generation')
            budget=self.r.get('budget',{})
            self.need(isinstance(budget,dict) and not(set(budget)-{'max_bytes','max_tokens'}),
                      'VALIDATION_ERROR','Unsupported recovery budget.')
            # Reads stay lean by default (they can be paged); saves default to the
            # full bound so a complete receipt is never refused for size alone.
            limit=budget.get('max_bytes',1048576 if self.f.operation=='prepare_context' else
                             16000 if self.f.operation in READ_DEFAULT_OPERATIONS else 65536)
            self.v.integer(limit,2048,1048576,'budget.max_bytes')
            self.token_limit=budget.get('max_tokens')
            if self.token_limit is not None:
                self.v.integer(self.token_limit,2048,1048576,'budget.max_tokens')
            self.limit=min(limit,self.token_limit) if self.token_limit is not None else limit
            self.byte_ceiling=limit
            # 6.7.4: the budget sent; self.limit may grow past it for must-haves only.
            self.asked_limit=self.limit
            self.need(len(self.v.canonical(self.r).encode())<=65536,'VALIDATION_ERROR','Bounded recovery request exceeded.')
            self.v.load_module('pm62_sources','memory_v62_sources.py').validate(self)

        def _stored_int(self,value,minimum=0):
            self.need(type(value) is int and minimum<=value<=2**53,'REQUEST_RECOVERY_INCOMPLETE',
                      'Stored request identity/revision has an invalid type or range.')

        def _read_task(self,conn):
            task=self._task(conn)
            for key in ('context_generation','input_revision'):self._stored_int(task[key])
            self.need(task['context_generation']==self.r['context_generation'],'REBASE_REQUIRED','Task context generation changed.')
            self.need(task['request_mode']=='enforced','LEGACY_INTENT_UNBOUND','Capture an explicit current request before recovery.')
            self.need(task['status'] in {'active','paused'},'REQUEST_RECOVERY_INCOMPLETE','Task run is not open for current intent inspection.')
            inputs=getattr(conn,'read_inputs',None)
            row=inputs._worktree(task['worktree_id']) if inputs is not None else self._one(conn,'SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1', (task['worktree_id'],))
            self.need(row is not None and row['project_id']==self.r['project_id'],'SCOPE_MISMATCH','Registered task worktree is unavailable.')
            worktree=dict(row);root=Path(worktree['canonical_root']);self.f._privacy_path(str(root))
            self.need(root.is_dir() and root.resolve()==root and any(root==p or p in root.parents for p in self.c.allowed_roots),
                      'SCOPE_MISMATCH','Registered worktree moved, escaped its allowlist or is unavailable.')
            scope=self.v.strict_loads(task['scope_json'])
            self.need(self.v.digest(scope)==task['scope_sha256'],'REQUEST_RECOVERY_INCOMPLETE','Task scope hash changed.')
            self.need(scope.get('project_id')==self.r['project_id'] and scope.get('task_id')==task['task_id']
                      and scope.get('worktree_id')==task['worktree_id'] and scope.get('branch_ref')==worktree['branch_ref']
                      and scope.get('observed_commit')==worktree['observed_commit'],
                      'SCOPE_MISMATCH','Task scope differs from its exact worktree observation.')
            meta=self.v.metadata(conn)
            self.need(meta.get('pm_run_worktree_'+self.v.digest(task['task_run_id']))==self.c._worktree_fingerprint(worktree),
                      'REBASE_REQUIRED','Registered worktree observation changed.')
            self.c.workspace_root=root
            self.need(self._json_equal(self.c._scope(scope,self.r['project_id']),scope),'SCOPE_MISMATCH','Task scope is no longer canonical.')
            return task,worktree,scope

        def _origin_allowed(self,conn,owner,run):
            if owner==self.f._owner() and run in (None,self.r['task_run_id']):return True
            return self._dependency(conn,'pm62_recovery_transfer','memory_v62_transfer.py').is_authorized_origin(
                self,conn,self.authenticating_request_id,owner,run)

        def _receipt(self,conn,receipt_id,task,operation_type=None):
            row=self._one(conn,'SELECT * FROM pm_commits WHERE receipt_id=?',(receipt_id,))
            self.need(row is not None,'REQUEST_RECOVERY_INCOMPLETE','Required request receipt is missing.')
            row=dict(row)
            self.need(self._origin_allowed(conn,row['owner_key'],row['task_run_id'])
                      and row['store_epoch']==self.r['store_epoch'] and (operation_type is None or row['operation_type']==operation_type),
                      'REQUEST_RECOVERY_INCOMPLETE','Request receipt has a foreign operation/owner binding.')
            validation=self._json_owned(conn,row['validation_manifest_json']);result=self._json_owned(conn,row['result_json'])
            self.need(validation.get('owner')==row['owner_key'] and validation.get('project_id')==self.r['project_id'],
                      'REQUEST_RECOVERY_INCOMPLETE','Request receipt validation differs.')
            return row,result,validation

        def _notice_control_receipt(self,conn,event,operation_id,operation_type,task_run_id):
            self.v.uuid_field(operation_id,'notice control operation_id')
            row=self._one(conn,'SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?', (event['ingress_owner_key'],operation_id))
            self.need(row is not None and row['operation_type']==operation_type
                      and row['task_run_id']==task_run_id and row['store_epoch']==self.r['store_epoch'],
                      'REQUEST_RECOVERY_INCOMPLETE','Notice control has no matching owner/epoch receipt.')
            validation=self.v.strict_loads(row['validation_manifest_json'])
            result=self.v.strict_loads(row['result_json'])
            self.need(self._json_equal(validation,{'event_id':event['event_id'],'envelope_sha256':event['envelope_sha256']})
                      and result.get('event_id')==event['event_id'],
                      'REQUEST_RECOVERY_INCOMPLETE','Notice control receipt differs from the original envelope.')
            return dict(row)

        def _event_envelope(self,conn,event):
            # Captured events need not retain their processed sidecar: the
            # immutable envelope and explicit later bindings survive in SQL.
            self.need(self._origin_allowed(conn,event['ingress_owner_key'],event['task_run_id']),'REQUEST_RECOVERY_INCOMPLETE','Captured notice has no authorized original ownership.')
            body=self.f._validate_notice_body(self.v.strict_loads(event['metadata_json']),event['event_id'],require_owner=False)
            original=body['first_observation'];immutable=body['immutable'];proof=[]
            self.need(event['event_sha256']==body['immutable_sha256'] and event['envelope_sha256']==self.v.digest(body)
                      and all(event[k]==immutable[k] for k in ('event_id','project_id','host','host_session_key','agent_id',
                          'ingress_owner_key','native_event_id','identity_namespace','host_order_token','predecessor_event_id'))
                      and event['content_available']==int(original['content_available']) and event['redacted']==1
                      and event['observed_at_ms']==original['observed_at_ms'],
                      'REQUEST_RECOVERY_INCOMPLETE','Stored input metadata, identity mirrors or envelope digest differ.')
            self.need(event['store_epoch']==self.r['store_epoch'],'REQUEST_RECOVERY_INCOMPLETE','Stored event epoch differs.')
            if original['store_epoch'] is None:
                resolution=self.v.strict_loads(event['epoch_resolution_json'])
                self.need(set(resolution)=={'operation_id','project_id','store_epoch','reason','actor','confirmed'}
                          and resolution['project_id']==self.r['project_id'] and resolution['store_epoch']==self.r['store_epoch']
                          and resolution['actor']==event['ingress_owner_key'] and resolution['confirmed'] is True
                          and resolution['reason'] in {'same_store_after_outage','operator_reconciled_unknown_epoch'},
                          'REQUEST_RECOVERY_INCOMPLETE','Unknown first epoch lacks exact explicit reconciliation.')
                proof.append(self._notice_control_receipt(conn,event,resolution['operation_id'],'notice_resolve_epoch',None))
            elif immutable['identity_namespace']=='restore-recapture-v1':
                module=self.v.load_module('pm62_restore_barrier_proof','memory_v62_restore_notice.py')
                proof.append(module.validate_barrier(self,conn,event,body))
            else:
                self.need(original['store_epoch']==event['store_epoch'] and event['epoch_resolution_json'] is None,
                          'REQUEST_RECOVERY_INCOMPLETE','Known original event epoch changed.')
            if event['binding_observation_json'] is not None:
                binding=self.v.strict_loads(event['binding_observation_json'])
                self.need(set(binding)=={'operation_id','run','envelope_sha256'} and binding['run']==event['task_run_id']
                          and binding['envelope_sha256']==event['envelope_sha256'],
                          'REQUEST_RECOVERY_INCOMPLETE','Explicit notice binding differs from its stored event.')
                proof.append(self._notice_control_receipt(conn,event,binding['operation_id'],'notice_bind',event['task_run_id']))
                bound=self._one(conn,'SELECT worktree_id FROM pm_task_runs WHERE task_run_id=?', (event['task_run_id'],))
                self.need(bound is not None and bound['worktree_id']==event['worktree_id'],
                          'REQUEST_RECOVERY_INCOMPLETE','Later notice binding worktree differs.')
            elif event['task_run_id'] is not None:
                self.need(original['task_run_id']==event['task_run_id'] and original['worktree_id']==event['worktree_id'],
                          'REQUEST_RECOVERY_INCOMPLETE','Notice task binding has no matching original or explicit observation.')
            return body,proof

        def _request(self,conn,binding,task,worktree,scope):
            rid=binding['active_request_id'];self._reqid(rid);self.authenticating_request_id=rid
            for key in ('binding_revision','capture_input_revision'):self._stored_int(binding[key],1 if key=='binding_revision' else 0)
            self.need(type(binding['selected']) is int and binding['selected'] in (0,1),'REQUEST_RECOVERY_INCOMPLETE','Selection flag is invalid.')
            self.need(binding['request_record_id']==rid and binding['task_id']==task['task_id'] and binding['worktree_id']==task['worktree_id']
                      and self._origin_allowed(conn,binding['ingress_owner_key'],binding['originating_run']) and binding['capture_input_revision']<=task['input_revision'],
                      'REQUEST_RECOVERY_INCOMPLETE','Request binding differs from its owner/task/worktree.')
            head,payload=self.c._head_readonly(conn,'task',rid)
            self.need(head is not None and payload is not None,'REQUEST_RECOVERY_INCOMPLETE','Current request head or immutable revision is missing.')
            historical=self._dependency(conn,'pm62_recovery_transfer','memory_v62_transfer.py').historical_binding(self,conn,binding,payload)
            if historical is not None:return historical,{'transfer_history':historical}
            body=payload['content']['request'];provenance=payload['provenance']
            self._stored_int(head['current_version'],1);self._stored_int(payload['version'],1);self._stored_int(body['intent_revision'],1)
            self.need(payload['id']==rid==body['active_request_id'] and payload['version']==head['current_version']
                      and payload['kind']=='task' and payload['authority']=='user_intent' and payload['status']==body['lifecycle'],
                      'REQUEST_RECOVERY_INCOMPLETE','Request head has inconsistent intent identity.')
            self.need(provenance.get('origin')=='captured_user_intent' and provenance.get('project_id')==self.r['project_id']
                      and provenance.get('store_epoch')==self.r['store_epoch'] and self._origin_allowed(conn,binding['ingress_owner_key'],provenance.get('creating_run'))
                      and provenance.get('current_run')==task['task_run_id'] and provenance.get('external_action_authorized') is False,
                      'REQUEST_RECOVERY_INCOMPLETE','Current request provenance is not bound to this task.')
            self.need(self._json_equal(payload['scope'],scope) and self._json_equal(body['scope'],
                      {'task_id':task['task_id'],'worktree_id':task['worktree_id'],'branch_ref':worktree['branch_ref']}),
                      'REQUEST_RECOVERY_INCOMPLETE','Current request scope differs from this task.')
            states={'active':'active','paused':'paused','cancelled':'terminal','superseded':'history','completion_pending':'active','completed':'terminal'}
            self.need(body['lifecycle'] in states and states[body['lifecycle']]==binding['binding_state']
                      and (not binding['selected'] or body['lifecycle'] in {'active','paused','completion_pending'}),
                      'REQUEST_RECOVERY_INCOMPLETE','Request lifecycle/selection differs from its binding.')
            # Revalidate the supported captured shape without accepting a saved
            # progress statement as fresh evidence, or changing original bytes.
            fields=('request_format','active_request_id','workflow_id','objective','date_scope','scope','required_outputs','completion_conditions')
            self._structured({k:copy.deepcopy(body[k]) for k in fields})
            self.need(len(self.v.canonical(body).encode())<=request_module.MAX_REQUEST_BYTES,
                      'CONTEXT_INCOMPLETE','Stored intent exceeds its bounded complete representation.')
            origin=body.get('origin');events=origin.get('capture_event_ids') if isinstance(origin,dict) else None
            self.need(isinstance(events,list) and 1<=len(events)<=64 and len(set(events))==len(events)
                      and self._json_equal(provenance.get('capture'),origin),
                      'REQUEST_RECOVERY_INCOMPLETE','Captured event provenance is incomplete.')
            proof=[]
            for event_id in events:
                self.c.remaining();self.f._event_id(event_id)
                event=self._one(conn,'SELECT * FROM pm_input_events WHERE event_id=?', (event_id,))
                self.need(event is not None,'REQUEST_RECOVERY_INCOMPLETE','Captured input event is missing.')
                event=dict(event)
                self.need(event['state']=='captured' and event['project_id']==self.r['project_id'] and event['store_epoch']==self.r['store_epoch']
                          and self._origin_allowed(conn,event['ingress_owner_key'],event['task_run_id']),
                          'REQUEST_RECOVERY_INCOMPLETE','Captured input event is not resolved for this request owner.')
                envelope,control_proof=self._event_envelope(conn,event)
                receipt,result,validation=self._receipt(conn,event['resolution_receipt'],task,'request_capture')
                capture=validation.get('capture_provenance',{})
                expected_origin={'capture_event_ids':result.get('event_ids'),'mode':capture.get('mode'),
                    'capture_actor':{'host_session_key':event['host_session_key'],'agent_id':event['agent_id']},
                    'source_ref':capture.get('source_ref'),'trust':'caller_recorded_not_host_attested',
                    'confirmed_order':capture.get('ordered_event_ids') if capture.get('mode')=='portable_user_confirmation' else None}
                # 6.6.8 (F55/F60): a capture of several messages also records how their order
                # was known; rebuild it from the receipt exactly as the capture wrote it.
                order_basis=validation.get('order_basis')
                if order_basis not in (None,'single','classified_subset'):
                    expected_origin.update(order_basis=order_basis,message_order=validation.get('message_order'),
                                           order_flagged=bool(result.get('order_flagged')))
                self.need(receipt['operation_id']==event['resolution_operation'] and event_id in result.get('event_ids',[])
                          and self._json_equal(expected_origin,origin),
                          'REQUEST_RECOVERY_INCOMPLETE','Input resolution does not match its capture receipt.')
                refs=json.loads(event['resolved_request_refs_json'])
                self.need(isinstance(refs,list) and len(refs)<=64 and all(isinstance(r,dict) for r in refs),
                          'REQUEST_RECOVERY_INCOMPLETE','Input resolution reference list is malformed.')
                self.need(self._json_equal(refs,result.get('changed_requests')),'REQUEST_RECOVERY_INCOMPLETE','Input resolution refs differ from its receipt.')
                matches=[r for r in refs if r.get('id')==rid and r.get('intent_revision')==body['intent_revision']]
                self.need(len(matches)==1,'REQUEST_RECOVERY_INCOMPLETE','Capture receipt does not identify this intent revision.')
                ref=matches[0]
                for key in ('intent_revision','record_version','binding_revision','input_revision'):self._stored_int(ref[key],0 if key=='input_revision' else 1)
                _,captured=self.c._head_readonly(conn,'task',rid,ref['record_version'])
                self.need(captured is not None and ref['record_version']<=payload['version']
                          and self._json_equal({k:v for k,v in captured['content']['request'].items() if k!='progress' and not (k=='lifecycle' and body['lifecycle']=='completion_pending')},
                                              {k:v for k,v in body.items() if k!='progress' and not (k=='lifecycle' and body['lifecycle']=='completion_pending')}),
                          'REQUEST_RECOVERY_INCOMPLETE','Current intent differs from its captured immutable revision.')
                proof.append({'event':event,'receipt':receipt,'notice_control_receipts':control_proof})
            version=self._one(conn,"SELECT operation_id FROM pm_versions WHERE kind='task' AND record_id=? AND version=?", (rid,payload['version']))
            row=self._one(conn,'SELECT receipt_id FROM pm_commits WHERE owner_key=? AND operation_id=?', (self.f._owner(),version['operation_id']))
            self.need(row is not None,'REQUEST_RECOVERY_INCOMPLETE','Current request revision receipt is missing.')
            receipt,result,_=self._receipt(conn,row['receipt_id'],task)
            self.need(receipt['operation_type'] in {'request_capture','request_progress','commit_memory','promote_task_checkpoint','request_complete','request_transfer','request_select'} and any(
                r.get('id')==rid and type(r.get('record_version')) is int and r['record_version']==payload['version']
                and type(r.get('intent_revision')) is int and r['intent_revision']==body['intent_revision']
                for r in result.get('changed_requests',[])),'REQUEST_RECOVERY_INCOMPLETE','Current source revision is not anchored to its receipt.')
            if body['lifecycle']=='completion_pending':
                self.need(receipt['operation_type']=='request_complete' and binding['completion_receipt_id']==receipt['receipt_id']
                          and binding['completion_record_version']==payload['version'],'REQUEST_RECOVERY_INCOMPLETE','Completion lifecycle lacks its exact current completion receipt.')
            actions=self._dependency(conn,'pm62_recovery_actions','memory_v62_actions.py').status_actions(self,conn,rid,body['intent_revision'])
            return {'ref':self._ref(binding,payload,task['input_revision']),'selected':bool(binding['selected']),
                    'lifecycle':body['lifecycle'],'request':copy.deepcopy(body),'actions':actions,
                    'payload_sha256':head['payload_sha256']}, {'capture':proof,'current_receipt':receipt}

        def _pending(self,conn,task):
            pending=self._pending_rows(conn);ids={x['event_id'] for x in pending};proof=[]
            for row in pending:
                stored,control_proof=self._event_envelope(conn,row)
                _,envelope=self.f._lookup_notice(row['event_id'])
                self.need(self._json_equal(stored,envelope),'REQUEST_RECOVERY_INCOMPLETE','Pending sidecar and stored envelope differ.')
                self.need(self.v.digest(envelope)==row['envelope_sha256'] and envelope['immutable_sha256']==row['event_sha256']
                          and row['store_epoch']==self.r['store_epoch'],'REQUEST_RECOVERY_INCOMPLETE','Pending input envelope does not match its stored identity.')
                proof.append({'event':row,'envelope_sha256':self.v.digest(envelope),'notice_control_receipts':control_proof})
            for path in self.f._pending_for_owner():
                _,envelope=self.f._lookup_notice(path.stem)
                hint=envelope['first_observation']['task_run_id']
                if hint not in (None,task['task_run_id']):continue
                row=self._one(conn,'SELECT * FROM pm_input_events WHERE event_id=?', (path.stem,))
                if row is None:ids.add(path.stem)
                else:
                    self.need(row['ingress_owner_key']==self.f._owner() and row['envelope_sha256']==self.v.digest(envelope),
                              'REQUEST_RECOVERY_INCOMPLETE','Pending sidecar and imported event disagree.')
                    if row['task_run_id'] in (None,task['task_run_id']) and row['state'] in {'pending','ambiguous'}:ids.add(path.stem)
                proof.append({'disk_event_id':path.stem,'envelope_sha256':self.v.digest(envelope)})
            self.need(len(ids)<=64,'REQUEST_RECOVERY_INCOMPLETE','Pending input exceeds complete bounded inspection.')
            return sorted(ids),proof

        def _snapshot(self):
            self.source_effect_snapshot=self.v.load_module('pm62_sources','memory_v62_sources.py').prepare_effects(self)
            with self.f._owner_guard(planned=True) as targets:
                route=targets['routing'] or {}
                with self.c._coordinate(task_id=route.get('task_id'),worktree_id=route.get('worktree_id')):
                    with self.c.connection(maintenance=True) as conn:
                        data,signature=self._snapshot_locked(conn,targets=targets)
                        task=copy.deepcopy(self.snapshot_task)
                    self.checkpoint_observation=self.v.load_module('pm62_checkpoint','memory_v62_checkpoint.py').inspect_checkpoint(
                        self,task,data.get('selected_request'),allow_details=not data['pending_event_ids'])
                    data['checkpoint']=copy.deepcopy(self.checkpoint_observation)
                    return data,signature

        def _snapshot_locked(self,conn,*,targets=None):
            inputs=self.v.phase_inputs(conn)
            if inputs is not None:
                return self._snapshot_inputs(inputs.view,targets=targets)
            with self.v.read_phase(self.c,conn) as view:
                return self._snapshot_inputs(view,targets=targets)

        def _snapshot_inputs(self,conn,*,targets=None):
            task,worktree,scope=self._read_task(conn)
            if targets is not None:
                self._dependency(conn,'pm62_phase_transfer','memory_v62_transfer.py').check_plan(self,conn,targets)
            self.snapshot_task=copy.deepcopy(task)
            bindings=self._bindings(conn)
            inputs=getattr(conn,'read_inputs',None)
            if inputs is not None: inputs.prefetch_heads([('task',b['active_request_id']) for b in bindings])
            self.recovery_scope=copy.deepcopy(scope)
            pending,pending_proof=self._pending(conn,task)
            requests=[];proof=[]
            for binding in bindings:
                self.c.remaining()
                item,evidence=self._request(conn,binding,task,worktree,scope)
                requests.append(item);proof.append(evidence)
            selected=[r for r in requests if r['selected']]
            self.need(len(selected)<=1,'REQUEST_RECOVERY_INCOMPLETE','More than one request is selected.')
            data={'task_run_id':task['task_run_id'],'context_generation':task['context_generation'],
                  'input_revision':task['input_revision'],'binding_revision':self._binding_revision(bindings),
                  'requests':requests,'unfinished_request_ids':[r['ref']['id'] for r in requests if r['lifecycle'] in {'active','paused'}],
                  'selected_request_id':selected[0]['ref']['id'] if selected else None,
                  'selected_request':selected[0] if selected else None,'pending_event_ids':pending,'has_more':False}
            native = getattr(self.c, 'native_request_identity', None)
            if native is not None:
                matches=[]
                rows=conn.execute("SELECT receipt_id,result_json,validation_manifest_json FROM pm_commits WHERE owner_key=? AND task_run_id=? AND operation_type='request_capture' ORDER BY committed_at_ms DESC LIMIT 65", (self.f._owner(),task['task_run_id']))
                for row in rows:
                    result=self.v.strict_loads(row['result_json']);validation=self.v.strict_loads(row['validation_manifest_json'])
                    if result.get('binding_revision') != data['binding_revision'] or result.get('input_revision') != data['input_revision']:
                        continue
                    if result.get('selected_request_id') != data['selected_request_id'] or not result.get('event_ids'):
                        continue
                    if validation.get('owner') == self.f._owner() and validation.get('project_id') == self.r['project_id'] and validation.get('native_capture_identity') == native:
                        matches.append({'receipt_id':row['receipt_id'],'native_identity':copy.deepcopy(native),
                            'input_revision':data['input_revision'],'binding_revision':data['binding_revision'],
                            'selected_request_id':data['selected_request_id']})
                data['native_capture'] = matches[0] if len(matches)==1 else None
            sources,source_signature=({'source_observations':[],'source_reservation_observations':[],
                'source_diagnostics_complete':False,'source_diagnostics_scope':'blocked_by_pending_input','required_jobs_observed':False},None) if pending else self._dependency(conn,'pm62_sources','memory_v62_sources.py').inspect(self,conn,task,data['selected_request'])
            data.update(sources)
            signature=self.v.digest({'source_observation':source_signature,'task':task,'worktree':worktree,'bindings':bindings,'data':data,
                                     'request_proof':proof,'pending':pending_proof})
            inspection_limit=getattr(self.c,'pm65_recovery_inspection_limit',self.limit)
            if (self.f.operation in {'prepare_context','resume_task'} and request_module.smart_budget_allowed(self)):
                # 6.7.4: the current request is a must-have; its reply sizes it past the budget
                # (7.0: up to the person's catch-up size).
                inspection_limit=max(inspection_limit,request_module.smart_budget_ceiling(self,self.f.operation))
            needed=len(self.v.canonical(data).encode())+3000
            if needed>inspection_limit:
                # 6.7.2 (F67): a long request outgrows a small budget (7 actions, 12 outputs did not
                # fit 65,536). Say what fits; past the largest budget, there is none.
                # 7.7.0: never more than this operation itself accepts (a status's completion check once
                # suggested 81,920 bytes, which status refuses): a status allows 65,536.
                maximum=budget_maximum(self.f.operation,request_module)
                fits=min(maximum,-(-needed//16384)*16384)
                details={'needed_bytes':needed,'max_budget_bytes':maximum}
                if needed<=maximum:
                    details['retry_with']={'budget':{key:min(maximum,max(fits,self.r.get('budget',{}).get(key,0))) for key in
                                                     ('max_bytes',*(['max_tokens'] if self.token_limit is not None else []))}}
                self.f.fail('CONTEXT_INCOMPLETE','Complete request inventory exceeds the inspection budget.'+
                            (' Retry with the budget in retry_with.' if 'retry_with' in details else
                             ' It is larger than this operation can return: start a new request (mode additional) for '
                             'the next piece of work; this one stays saved.'),**details)
            if self.reconciler is not None and not pending:
                self.reconciler.accept(conn)
            if self.checkpoint_observation is not None:data['checkpoint']=copy.deepcopy(self.checkpoint_observation)
            if selected and selected[0]['lifecycle']=='completion_pending' and pending:
                data.update(effective_state='completion_pending',completion_state='blocked_by_pending_input',completion_verified=False)
            if selected and selected[0]['lifecycle']=='completion_pending' and not pending:
                binding=next(b for b in bindings if b['active_request_id']==selected[0]['ref']['id'])
                _,payload=self.c._head_readonly(conn,'task',selected[0]['ref']['id'])
                complete=self._dependency(conn,'pm62_recovery_completion','memory_v62_completion.py').effective_completion(
                    self,conn,task,binding,payload,self.reconciler.result if self.reconciler else None)
                data.update(complete)
            return data,signature

        def invoke(self,response):
            self.validate()
            try:
                first,signature=self._snapshot()
                self.c.fault('m2_recovery_snapshot_prepared',task_run_id=self.r['task_run_id'])
                second,current=self._snapshot()
                # No partial first snapshot escapes if anything changed. Pending
                # input takes precedence, but only the second complete read is used.
                if (signature!=current or first.get('checkpoint')!=second.get('checkpoint')) and not second['pending_event_ids']:
                    self.f.fail('REQUEST_RECOVERY_INCOMPLETE','Task, intent, action or input state changed during recovery; inspect again.')
                selected=second.get('selected_request')
                observer=getattr(self.c,'current_request_observer',None)
                # The trusted Cowork connector (and from 6.6.2 the project's Claude Code
                # server) registers the person's standing-grant observer on every call
                # while Setup's switch is on (no verified per-turn identity reaches it);
                # it may verify the completion it already allowed.
                standing=type(observer) is dict and observer.get('coverage') in {'cowork_standing_grant','claude_code_standing_grant','openclaw_standing_grant'}
                if (observer is not None and getattr(self.c,'recovery_input_attestor',None) is None and selected
                        and not second['pending_event_ids'] and (self.f.operation=='request_complete' or
                        (self.f.operation=='resume_task' and selected['lifecycle']=='completion_pending'
                         and (second.get('native_capture') is not None or standing)))):
                    # A native host registers its current-turn observer per call (as
                    # for prepare_context). It confirms only that this turn's input is
                    # the captured request; it grants no human confirmation. A plain
                    # read never starts depending on it.
                    self.c.recovery_input_attestor=observer
                if getattr(self.c,'recovery_input_attestor',None) is not None and selected and selected['lifecycle'] in {'active','completion_pending'} and not second['pending_event_ids']:
                    module=self.v.load_module('pm62_reconcile','memory_v62_reconcile.py')
                    rec=module.Reconciliation(self,second,current,request_module)
                    rec.confirm('initial')
                    rec.prepare('initial')
                    self.c.fault('m2_recovery_evidence_prepared',task_run_id=self.r['task_run_id'])
                    rec.prepare('final')
                    rec.confirm('final')
                    self.c.fault('m2_recovery_confirmation_prepared',task_run_id=self.r['task_run_id'])
                    self.reconciler=rec
                    final,latest=self._snapshot()
                    if final['pending_event_ids']:
                        self.reconciler=None
                        second=final
                    else:
                        self.need(current==latest,'REQUEST_RECOVERY_INCOMPLETE','Task, intent, action or input changed during fresh confirmation; repeat the read.')
                        self.need(second.get('checkpoint')==final.get('checkpoint'),'REQUEST_RECOVERY_INCOMPLETE',
                                  'Working checkpoint changed during confirmation; repeat the read.')
                        rec.remaining()
                        self.fresh_result=rec.result
                        second=final
                self.recovered=second
            except Exception as error:
                self.recovered=None
                self.fresh_result=None
                self.reconciler=None
                if getattr(error,'code',None) in {'RECOVERY_REQUIRED','INPUT_IDENTITY_CONFLICT'} or isinstance(error,(KeyError,TypeError,ValueError)):
                    self.f.fail('REQUEST_RECOVERY_INCOMPLETE','Stored request/input/action authentication is incomplete; no repair or authority granted.')
                raise
            return response

        def decorate(self,response,error=None):
            data=self.recovered if error is None and self.recovered is not None else {}
            response['data'].update(copy.deepcopy(data))
            selected=data.get('selected_request');pending=data.get('pending_event_ids',[])
            intent=bool(selected and selected['lifecycle']=='active' and not pending)
            response['data'].update(intent_recovered=intent,recovery_complete=False,current_input_confirmed=False,
                mutation_ready=False,completion_state='unverified',effect_executed=False,external_action_authorized=False,
                request_recovery_available=False,durable_intent_inspection_available=True,speed_enabled=False,
                selected_request_is_current=False,milestone_boundary='read_only_intent_and_historical_source_inspection',
                capture_coverage='unverified_latest_input',required_jobs_observed=False,
                checkpoint=copy.deepcopy(data.get('checkpoint') or {'available':False,'inspected':False,
                    'reason':'checkpoint_inspection_unavailable','used_as_current_intent':False,
                    'support_eligible':False,'details_complete':False,'details_returned':False}),
                evidence_freshness='stored_historical_observation_not_revalidated',
                incomplete_reasons=(['pending_input_capture_required'] if pending else
                    ['active_request_selection_required'] if selected is None else
                    ['latest_input_confirmation_required'] +
                    (['saved_evidence_not_revalidated'] if selected['actions'] else [])),
                authorization_scope='project_memory_records_and_recovered_intent',
                external_authorization_source='current_user_instruction_and_host_policy',
                input_confirmation_adapter_registered=getattr(self.c,'recovery_input_attestor',None) is not None,
                unresolved_actions=[{'active_request_id':r['ref']['id'],'action_id':a['action_id'],'state':a['state'],
                    'creating_intent_revision':a['creating_intent_revision'],'observation_revision':a['observation_revision'],
                    'requires_reconciliation':True,'may_resend':False} for r in data.get('requests',[]) for a in r['actions']])
            if error is None and self.fresh_result is not None:
                fresh=copy.deepcopy(self.fresh_result)
                response['data'].update(fresh)
                response['data']['milestone_boundary']='current_request_recovery'
                response['data']['checkpoint']=copy.deepcopy(self.checkpoint_observation)
                response['data']['request_recovery_available']=True
                response['data']['selected_request_is_current']=True
                response['data']['required_jobs_observed']=data.get('required_jobs_observed',False)
                response['data']['incomplete_reasons']=['mutation_context_must_be_prepared']
                if not fresh['fresh_evidence_complete']:
                    response['data']['incomplete_reasons'].append('selected_request_evidence_unresolved')
                by_id={x['action_id']:x for x in fresh['evidence_reconciliation']}
                for unresolved in response['data']['unresolved_actions']:
                    item=by_id.get(unresolved['action_id'])
                    if item is not None:
                        unresolved['requires_reconciliation']=item['status']!='verified'
            if error is None and data.get('effective_state'):
                response['data'].update({k:copy.deepcopy(data[k]) for k in ('effective_state','completion_state','completion_verified','completion_receipt_id','final_jobs','final_stored_check','reason','consolidation') if k in data})
            if error is None:
                code='REQUEST_RECOVERY_INCOMPLETE';message=(
                    'Saved Project Memory intent was inspected. Current-input confirmation is required for '
                    'protected memory writes or relying on recovered intent. This result does not decide '
                    'authorization for independently understood work assigned in the active chat.')
                if self.fresh_result is not None:
                    message='Current request and saved evidence were reconciled. Prepare a complete current context before protected Project Memory writes.'
                if pending:
                    code='REQUEST_CAPTURE_PENDING';message='Capture or clarify the newer observed input; do not resume the old request as current.'
                elif not data.get('requests'):
                    code='REQUEST_BINDING_REQUIRED';message='No captured request is bound to this task; obtain and capture the current instruction.'
                elif selected and selected['lifecycle']=='paused':
                    code='REQUEST_PAUSED';message='The selected request is paused; preserve its saved intent without resuming work.'
                elif selected is None:
                    code='REQUEST_CANCELLED' if all(r['lifecycle']=='cancelled' for r in data['requests']) else 'REQUEST_CLARIFICATION_REQUIRED'
                    message='No active request is explicitly selected; do not choose from history or receipts.'
                response.update(ok=False,error={'code':code,'message':message,'retry_action':'confirm_capture_select_or_reconcile_explicitly','details':{}})
            response['status']='request_recovery_incomplete'
            if error is None and self.fresh_result is not None and not pending and selected and selected['lifecycle'] in {'active','completion_pending'}:
                response.update(ok=True,error=None,status='request_reconciled')
                response['data']['next_action']='Prepare a complete current-request context before protected Project Memory writes; retain unresolved actions and their original effect keys.'
                if data.get('completion_verified') is True:response['data']['next_action']='This exact request has fresh completion evidence; preserve it as historical if newer input arrives.'
            else:
                response['data']['next_action']=(response.get('error') or {}).get('message','Inspect the current durable request explicitly.')
            response.update(durable_committed=False,continuity_committed=False,commit_state='not_committed',
                            retry_safe=True,same_request_retry_safe=True)
            size=len(self.v.canonical(response).encode())
            if size>self.limit and request_module.smart_budget_allowed(self):
                # 6.7.4: the saved requests come in full past the budget, up to the ceiling,
                # and say so; measured with the longest note, then the real one (never longer).
                operation=self.f.operation;ceiling=request_module.smart_budget_ceiling(self,operation)
                asked=getattr(self,'asked_limit',self.limit);tokens=getattr(self,'token_limit',None)
                response['data']['budget_note']=request_module.smart_budget_note(operation,asked,ceiling,tokens,ceiling)
                # 1,024 bytes of room for a native connector's own short notes on this reply (an MCP server
                # marks a read-only inspection deferred_unverified), like prepare's 2,400 and status's 900.
                bound=len(self.v.canonical(response).encode())+1024
                if bound<=ceiling:
                    response['data']['budget_note']=request_module.smart_budget_note(operation,asked,bound,tokens,ceiling)
                    self.smart_budget=copy.deepcopy(response['data']['budget_note'])
                    self.limit=bound
                else:
                    del response['data']['budget_note']
                size=len(self.v.canonical(response).encode())
            if size>self.limit:
                response.update(ok=False,error={'code':'CONTEXT_INCOMPLETE','message':'Complete recovery result exceeds response budget.',
                    'retry_action':'repeat_read_with_larger_budget','details':{}})
                response['data']={'intent_recovered':False,'recovery_complete':False,'current_input_confirmed':False,
                    'mutation_ready':False,'completion_state':'unverified','request_recovery_available':False,
                    'effect_executed':False,'external_action_authorized':False,'speed_enabled':False,
                    'fresh_evidence_checked':False,'fresh_evidence_complete':False,
                    'minimum_required_bytes':size,'required_complete':False,'snapshot_omitted':True}
            return response
    return RecoveryControl
