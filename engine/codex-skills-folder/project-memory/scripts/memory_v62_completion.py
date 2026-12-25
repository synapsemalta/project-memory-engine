# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Request completion is a durable candidate followed by a fresh read proof.

Committing the candidate never claims that its own projection/continuity jobs
have finished. Only read-only inspection can report effective completion.
"""
from __future__ import annotations

from memory_v65_features import feature_enabled
import copy
import json

FIELDS={'request_complete':{'task_run_id','context_generation','task_fence','active_request_ref',
                           'context_id','source_receipt_ids','budget','consolidation'}}


def job_contract(control,conn,receipt):
    return [{k:row[k] for k in ('job_id','receipt_id','kind','store_epoch','target_json','payload_json','input_sha256')}
            for row in conn.execute('SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY job_id',(receipt,))]


def completion_ref_holds(stored,current):
    """6.6.7 (F16): a completion still describes this request after later no-change input.

    The same request (id), meaning (intent_revision) and saved revision (record_version)
    must match exactly. Input and binding revisions only grow with later messages that
    were classified as changing nothing; any change of meaning writes a new record
    version or intent revision and fails here, as before.
    """
    if type(stored) is not dict or type(current) is not dict:return False
    if any(stored.get(k)!=current.get(k) or type(stored.get(k)) is not (str if k=='id' else int)
           for k in ('id','intent_revision','record_version')):return False
    for key in ('binding_revision','input_revision'):
        old,new=stored.get(key),current.get(key)
        if type(old) is not int or type(new) is not int or old>new:return False
    return set(stored)==set(current)


def effective_completion(control,conn,task,binding,payload,fresh):
    """Read only. Missing, changed, pending or unobserved proof cannot complete."""
    body=payload['content']['request']
    result={'effective_state':body['lifecycle'],'completion_state':'unverified','completion_verified':False}
    if body['lifecycle']!='completion_pending':return result
    result.update(effective_state='completion_pending',completion_state='completion_pending')
    receipt=control._one(conn,'SELECT * FROM pm_commits WHERE receipt_id=?', (binding['completion_receipt_id'],))
    control.need(receipt is not None and receipt['operation_type']=='request_complete'
        and receipt['task_run_id']==task['task_run_id'] and receipt['owner_key']==control.f._owner()
        and receipt['store_epoch']==control.r['store_epoch'], 'REQUEST_RECOVERY_INCOMPLETE','Completion receipt is unavailable or belongs elsewhere.')
    vm=json.loads(receipt['validation_manifest_json']);stored=json.loads(receipt['result_json'])
    ref=control._ref(binding,payload,task['input_revision'])
    control.need(vm.get('project_id')==control.r['project_id'] and vm.get('owner')==control.f._owner()
        and completion_ref_holds(stored.get('active_request_ref'),ref)
        and binding['completion_record_version']==payload['version']
        and control._json_equal(payload['provenance'].get('completion_observation'),vm.get('completion_observation')),
        'REQUEST_RECOVERY_INCOMPLETE','Completion identity or immutable evidence changed.')
    expected=vm.get('expected_jobs')
    current_jobs=[dict(row) for row in conn.execute('SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY job_id',(receipt['receipt_id'],))]
    actual=[{k:row[k] for k in ('job_id','receipt_id','kind','store_epoch','target_json','payload_json','input_sha256')} for row in current_jobs]
    control.need(isinstance(expected,list) and len(expected)==2 and {j['kind'] for j in expected}=={'projection_refresh','continuity_delivery'}
        and control._json_equal(expected,actual), 'REQUEST_RECOVERY_INCOMPLETE','Complete finalization job inventory is missing or changed.')
    states=[{k:row[k] for k in ('job_id','kind','state','result_json')} for row in current_jobs]
    result.update(completion_receipt_id=receipt['receipt_id'],final_jobs=states,final_stored_check=True)
    decision=vm.get('completion_observation',{}).get('consolidation')
    if decision is not None or stored.get('consolidation') is not None:
        result['consolidation']=control.v.load_module('pm650_completion_consolidation','memory_v65_consolidation_completion.py').historical(control,decision,stored.get('consolidation'))
    complete=all(row['state']=='succeeded' for row in states)
    if fresh is None or not (fresh.get('current_input_confirmed') is True or
                            (fresh.get('current_request_bound') is True and fresh.get('capture_coverage') in {'mcp_current_request','cowork_standing_grant','claude_code_standing_grant','openclaw_standing_grant'})):
        result['reason']='fresh_current_input_confirmation_required';return result
    if not complete:
        result['reason']='final_follow_up_unfinished';return result
    if fresh.get('fresh_evidence_complete') is not True:
        result.update(effective_state='completion_revalidation_required',completion_state='completion_revalidation_required',reason='required_output_evidence_is_not_current');return result
    # Source jobs are rechecked by the reconciler. Final continuity is accepted
    # only for this exact request, and a real current projection is revalidated.
    source_module=control.v.load_module('pm62_completion_sources','memory_v62_sources.py')
    verifier=getattr(source_module,'verify_completion_effects',None)
    control.need(verifier is not None,'REQUEST_RECOVERY_INCOMPLETE','Fresh finalization effect verifier unavailable.')
    verifier(control,conn,task,binding,payload,receipt,actual,current_jobs=current_jobs)
    result.update(effective_state='completed',completion_state='completed',completion_verified=True,reason='fresh_outputs_and_complete_final_inventory')
    return result


def control_class(request_module,recovery_module):
    Recovery=recovery_module.control_class(request_module)
    class CompletionControl(Recovery):
        def __init__(self,foundation):
            super().__init__(foundation)
            self.completion_result=None
            self.completion_consolidation=None

        def validate(self):
            super().validate()
            self.v.uuid_field(self.r.get('operation_id'),'operation_id')
            self.v.identifier(self.r.get('context_id'),'context_id')
            ref=self.r.get('active_request_ref')
            self.need(isinstance(ref,dict) and set(ref)=={'id','intent_revision','record_version','binding_revision','input_revision'},
                      'REQUEST_BINDING_REQUIRED','Exact current request identity required.')
            self._reqid(ref['id'])
            for key in ('intent_revision','record_version','binding_revision'):self._int(ref[key],key,1)
            self._int(ref['input_revision'],'input_revision')
            if 'consolidation' in self.r:
                self.need(type(self.r['consolidation']) is str and self.r['consolidation'] in {'done','deferred'},
                    'VALIDATION_ERROR','consolidation must be done or deferred.')

        def _original_replay(self,conn):
            return request_module.RequestControl._replay(self,conn)

        def invoke(self,response):
            self.validate()
            with self.f._owner_guard():
                with self.c.connection(maintenance=True) as conn:
                    self._task(conn)
                    if self._original_replay(conn):return response
            Recovery.invoke(self,response)
            self.need(self.recovered is not None and self.reconciler is not None and self.fresh_result is not None,
                      'REQUEST_RECOVERY_INCOMPLETE','Fresh input and output reconciliation required.')
            self.need(self.fresh_result.get('fresh_evidence_complete') is True,
                      'COMPLETION_EVIDENCE_INCOMPLETE','Required outputs, conditions or source follow-up remain unverified.')
            selected=self.recovered.get('selected_request')
            self.need(selected is not None and self._json_equal(selected['ref'],self.r['active_request_ref'])
                      and selected['lifecycle']=='active','STALE_REQUEST','Completion must target the exact active request.')
            signature=self.v.digest(self.recovered)
            with self.f._owner_guard(planned=True) as targets:
                self._inspect_notices()
                route=targets['routing'] or {}
                with self.c._coordinate(task_id=route.get('task_id'),worktree_id=route.get('worktree_id')):
                    options=self.c.L.read_config_block(str(self.c.directory),'continuity')
                    consolidation=None;gate=None
                    if 'consolidation' in self.r or feature_enabled(self.c, 'v65_consolidation_enabled', options):
                        gate=self.v.load_module('pm650_completion_consolidation','memory_v65_consolidation_completion.py')
                        consolidation=gate.inspect(self);self.completion_consolidation=consolidation
                        self.c.fault('pm65_completion_consolidation_observed')
                    try:
                        with self.c.connection(write=True,semantic=True,maintenance=True,publish_unchanged=False) as conn:
                            with self.v.read_phase(self.c,conn) as view:
                                self.f._store_check(view)
                                if self._original_replay(view):return response
                                task=self._task(view,mutable=True)
                                self.v.load_module('pm62_phase_transfer','memory_v62_transfer.py').check_plan(self,view,targets)
                                binding,payload=self._target(view,self._bindings(view),task)
                                current,_=self._snapshot_locked(view)
                                self.need(self.v.digest(current)==signature and not current['pending_event_ids'],
                                          'STALE_REQUEST','Input, intent or evidence changed before completion acceptance.')
                                self.need(self.reconciler.result['fresh_evidence_complete'] is True,
                                          'COMPLETION_EVIDENCE_INCOMPLETE','Final stored output check failed.')
                                self.v.load_module('pm62_completion_context','memory_v62_context.py').validate_mutation_context(
                                    self,view,task,binding,payload,self.r['context_id'])
                                if gate is not None:gate.recheck(self,consolidation)
                                else:self.need(not feature_enabled(self.c, 'v65_consolidation_enabled', self.c.L.read_config_block(str(self.c.directory),'continuity')),
                                    'STALE_EVIDENCE','Consolidation was enabled during completion; retry with its current prerequisite.')
                            conn.pm_authorized=True
                            observed={'operation_id':self.r['operation_id'],'active_request_ref':copy.deepcopy(self.r['active_request_ref']),
                                      'context_generation':task['context_generation'],'evidence':copy.deepcopy(self.reconciler.result),
                                      'external_action_authorized':False}
                            if consolidation is not None:observed['consolidation']=copy.deepcopy(consolidation)
                            new=copy.deepcopy(payload);new['version']+=1;new['created_at']=self.c._timestamp()
                            new['status']='completion_pending';new['content']['request']['lifecycle']='completion_pending'
                            new['provenance']['completion_observation']=observed
                            self._write_payload(conn,new)
                            newref=self._ref(binding,new,task['input_revision'])
                            result={'active_request_ref':newref,'changed_requests':[newref],
                                    'completion_state':'completion_pending','completion_verified':False,'follow_up':{'job_ids':[],'state':'pending'}}
                            if consolidation is not None:result['consolidation']=copy.deepcopy(consolidation)
                            validation={'project_id':self.r['project_id'],'owner':self.f._owner(),
                                        'active_request_ref':copy.deepcopy(self.r['active_request_ref']),
                                        'context_generation':task['context_generation'],'completion_observation':observed}
                            receipt=self._store_receipt(conn,result,validation)
                            self.c._event(conn,receipt,0,'request_completion_pending','task',new['id'],new['version'],after=new['scope'])
                            self.c._enqueue(conn,receipt,'projection_refresh',{'target':'INDEX.md'},
                                {'revision':self.c.L._index_projection_state(conn)['source_revision']})
                            self.c._task_delivery(conn,receipt,task,'request_complete',{'durable_receipt_id':receipt,'active_request_ref':newref})
                            validation['expected_jobs']=job_contract(self,conn,receipt)
                            result['follow_up']['job_ids']=[j['job_id'] for j in validation['expected_jobs']]
                            conn.execute('UPDATE pm_commits SET validation_manifest_json=?,result_json=?,context_id=? WHERE receipt_id=?',
                                (self.v.canonical(validation),self.v.canonical(result),self.r['context_id'],receipt))
                            conn.execute('UPDATE pm_request_bindings SET completion_receipt_id=?,completion_record_version=? WHERE task_run_id=? AND active_request_id=?',
                                (receipt,new['version'],task['task_run_id'],new['id']))
                            self.result=result;self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt,)).fetchone())
                            self.c._lease_check(conn,task);self.c._clock_check(conn)
                            self.c.fault('m2_completion_before_commit')
                            if gate is not None:gate.recheck(self,consolidation)
                            else:self.need(not feature_enabled(self.c, 'v65_consolidation_enabled', self.c.L.read_config_block(str(self.c.directory),'continuity')),
                                'STALE_EVIDENCE','Consolidation was enabled before completion acceptance.')
                            self.c.remaining()
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed' and self.tentative_receipt:self.receipt=self.tentative_receipt
                        raise
                    else:self.receipt=self.tentative_receipt
            self.c.fault('m2_completion_after_commit')
            return response

        def decorate(self,response,error=None):
            response=request_module.RequestControl.decorate(self,response,error)
            response['data'].update(completion_state='completion_pending' if self.receipt is not None else 'unverified',
                completion_verified=False,mutation_ready=False,effect_executed=False,external_action_authorized=False,
                milestone_boundary='request_completion_candidate',final_stored_check=False)
            if self.receipt is None and self.completion_consolidation is not None:
                response['data']['consolidation_observation']=copy.deepcopy(self.completion_consolidation)
            return self._bound(response)
    return CompletionControl
