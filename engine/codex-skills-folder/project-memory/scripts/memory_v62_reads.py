# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded request-aware expansion and incremental source reads.

Request intent is obtained only through its authenticated request routes. It is
never leaked through general source expansion or the incremental source stream.
"""
from __future__ import annotations
import copy
import json
import uuid

BASE={'task_run_id','context_generation','task_fence','active_request_ref','budget'}
FIELDS={
 'expand_records':BASE|{'context_id','refs','max_records'},
 'memory_changes':BASE|{'context_id','cursor','max_events','baseline_if_needed','query'},
}


def control_class(request_module,recovery_module):
    # The inherited registration/outcome contract is also used by prepare_context.
    def factory(foundation):
        module=foundation.v.load_module('pm62_reads_context','memory_v62_context.py')
        Context=module.control_class(request_module,recovery_module)
        class ReadControl(Context):
            def __init__(self,f):
                super().__init__(f);self.read_result=None;self.used_baseline=False

            def validate(self):
                recovery_module.control_class(request_module).validate(self)
                ref=self.r.get('active_request_ref')
                self.need(type(ref) is dict and set(ref)=={'id','intent_revision','record_version','binding_revision','input_revision'},
                          'REQUEST_BINDING_REQUIRED','Exact current request reference required for request-aware reads.')
                self._reqid(ref['id'])
                for key in ('intent_revision','record_version','binding_revision'):self._int(ref[key],key,1)
                self._int(ref['input_revision'],'input_revision')
                if 'task_fence' in self.r:self._int(self.r['task_fence'],'task_fence',1)
                if self.f.operation=='expand_records':
                    self.v.identifier(self.r.get('context_id'),'context_id')
                    self.refs=self.c._refs(self.r.get('refs'),50,sections=True)
                    maximum=self.r.get('max_records',50);self.v.integer(maximum,0,50,'max_records')
                    self.need(len(self.refs)<=maximum,'CONTEXT_INCOMPLETE','Explicit expansions exceed the record budget.')
                else:
                    self.v.integer(self.r.get('max_events',100),1,1000,'max_events')
                    self.need(type(self.r.get('baseline_if_needed',False)) is bool,'VALIDATION_ERROR','baseline_if_needed must be boolean.')
                    if 'query' in self.r:self._text(self.r['query'],'query',8000)
                    if self.r.get('context_id') is not None:self.v.identifier(self.r['context_id'],'context_id')

            def guard(self,conn,*,ticket=True):
                self.f._store_check(conn);task,_,scope=self._read_task(conn)
                binding,payload=self._target(conn,self._bindings(conn),task)
                self.need(binding['selected']==1 and binding['binding_state']=='active' and payload['content']['request']['lifecycle']=='active',
                          'STALE_REQUEST','Source reads require the active selected request.')
                self.need(not self._pending_rows(conn) and not self.f._pending_for_owner(),'REQUEST_CAPTURE_PENDING','Capture new input before request-aware source reads.')
                current=module.validate_mutation_context(self,conn,task,binding,payload,self.r['context_id']) if ticket else None
                return task,scope,current

            def bounded(self,response,data):
                trial=copy.deepcopy(response);trial['data'].update(data)
                self.need(len(self.v.canonical(trial).encode())+1800<=self.limit,'CONTEXT_INCOMPLETE',
                          'Complete requested source data exceeds the response budget; nothing was silently clipped.')
                preview=getattr(self.c,'pm65_recovery_preview',None)
                if preview is not None:preview(self,len(self.v.canonical(trial).encode())+1800)

            def expand(self,response):
                self._configuration(initial=True)
                with self.f._owner_guard():
                    with self.c.connection(maintenance=True) as conn:
                        task,scope,ticket=self.guard(conn);meta=self.v.metadata(conn)
                        required=json.loads(ticket['required_manifest_json']);dependencies=json.loads(ticket['dependency_manifest_json']);records=[];proof=[]
                        for ref in self.refs:
                            self.c.remaining();head,payload=self.c._head(conn,ref['kind'],ref['id'],ref['version'])
                            item={'ref':copy.deepcopy(ref),'status':'missing'}
                            if payload is not None:
                                if payload.get('authority')=='user_intent' or not self.c._scope_matches(payload['scope'],scope):item['status']='denied'
                                else:
                                    if 'payload_sha256' in ref:self.need(self.v.digest(payload)==ref['payload_sha256'],'STALE_DEPENDENCY','Expansion payload hash differs.')
                                    item.update(status='tombstoned' if payload['status']=='deleted' else 'historical' if head['current_version']!=ref['version'] else 'current',record=self.c._item(payload,complete=True,head=head))
                                    if 'history' in ref.get('sections',[]):
                                        item['history']=[{'version':x['version'],'payload_sha256':x['payload_sha256'],'created_at':self.c._timestamp(x['created_at_ms'])} for x in conn.execute('SELECT version,payload_sha256,created_at_ms FROM pm_versions WHERE kind=? AND record_id=? ORDER BY version',(ref['kind'],ref['id']))]
                                    proof.append((copy.deepcopy(ref),self.v.digest(payload)))
                                    if item['status']=='current':
                                        entry=self.c._manifest_ref(head)
                                        if entry not in dependencies:dependencies.append(entry)
                            records.append(item)
                        high=conn.execute('SELECT COALESCE(MAX(change_id),0) FROM pm_changes').fetchone()[0]
                        cursor=self.c._cursor(meta,task,high)
                    candidate='CTX-'+str(uuid.uuid4())
                    data={'records':records,'context_id':candidate,'mutation_context_id':candidate,'required_complete':True,
                          'context_prepared':True,'mutation_ready':True,'recovery_complete':True,'baseline_required':False,
                          'context_kind':'request_mutation_m2','active_request_ref':copy.deepcopy(self.r['active_request_ref']),
                          'context_generation':task['context_generation'],'cursor':cursor,'superset_of':self.r['context_id'],
                          'completion_state':'unverified','external_action_authorized':False,'effect_executed':False}
                    projection=getattr(self.c,'pm65_recovery_project',None)
                    if projection is not None:projection.expansion(self,data,proof)
                    self.bounded(response,data);self.c.fault('m2_expand_snapshot_released')
                    with self.c._coordinate(task_id=task['task_id'],worktree_id=task['worktree_id']):
                        try:
                            with self.c.connection(write=True,maintenance=True,publish_unchanged=False) as conn:
                                self._configuration();fresh,_,current=self.guard(conn)
                                self.need(current==ticket,'STALE_DURING_PREPARE','Expansion baseline changed before registration.')
                                self.c._validate_dependencies(conn,dependencies)
                                for ref,sha in proof:
                                    _,payload=self.c._head(conn,ref['kind'],ref['id'],ref['version'])
                                    self.need(payload is not None and self.v.digest(payload)==sha,'STALE_DEPENDENCY','Expanded immutable source changed.')
                                conn.pm_authorized=True;self.c._clock_check(conn)
                                observation=json.loads(ticket['continuity_observation_json'])
                                if observation.get('required_summary_refs'):
                                    from memory_v65_details_rule import with_expanded
                                    observation['expanded_refs']=with_expanded(observation,
                                        [x['ref'] for x in records if x.get('status')=='current'])
                                delivery=getattr(self.c,'pm65_recovery_delivery',None)
                                if delivery is not None:observation['recovery_delivery']=copy.deepcopy(delivery)
                                self.c._register_context(conn,fresh,required,ticket['required_set_hash'],dependencies,high,observation,candidate)
                                fields=('active_request_id','intent_revision','request_record_version_at_prepare','input_revision','input_set_hash','request_binding_revision')
                                conn.execute('UPDATE pm_contexts SET '+','.join(k+'=?' for k in fields)+' WHERE context_id=?',tuple(ticket[k] for k in fields)+(candidate,))
                                self.tentative_context=data;self.c.fault('m2_expand_context_registered',context_id=candidate);self.c.remaining()
                        except Exception as error:
                            if getattr(error,'commit_state',None)=='committed':self.prepared_context=data;self.prepared_committed=True
                            raise
                        else:self.prepared_context=data;self.prepared_committed=True
                self.c.fault('m2_expand_context_committed',context_id=candidate);self.c.remaining();return response

            def changes(self,response):
                self._configuration(initial=True)
                with self.f._owner_guard():
                    with self.c.connection(maintenance=True) as conn:
                        task,scope,_=self.guard(conn,ticket=False);meta=self.v.metadata(conn)
                        cursor=self.c._parse_cursor(self.r.get('cursor'),meta,task)
                        self.need(not task['baseline_required'],'REBASE_REQUIRED','Task baseline was reset.')
                        high=conn.execute('SELECT COALESCE(MAX(change_id),0) FROM pm_changes').fetchone()[0]
                        self.need(cursor['last_scanned_change_id']<=high,'REBASE_REQUIRED','Cursor is ahead of retained history.')
                        rebaseline=not self.r.get('context_id')
                        if not rebaseline:
                            try:self.guard(conn)
                            except self.v.PMError as error:
                                if error.code not in {'REBASE_REQUIRED','REQUIRED_SET_CHANGED','STALE_DEPENDENCY'}:raise
                                rebaseline=True
                        # This stream will be discarded for a complete baseline.
                        # Route before composing/reserving unused change text.
                        self.need(not (rebaseline and self.r.get('baseline_if_needed')),
                            'REBASE_REQUIRED','A complete baseline is needed.')
                        last=cursor['last_scanned_change_id'];changes=[]
                        groups=conn.execute('SELECT receipt_id,MAX(change_id) AS tail FROM pm_changes WHERE change_id>? AND change_id<=? GROUP BY receipt_id ORDER BY MIN(change_id) LIMIT ?',
                                            (last,high,self.r.get('max_events',100))).fetchall()
                        for group in groups:
                            matching=[]
                            events=conn.execute('SELECT e.*,c.operation_id FROM pm_changes e JOIN pm_commits c ON c.receipt_id=e.receipt_id WHERE e.receipt_id=? AND e.change_id>? AND e.change_id<=? ORDER BY e.change_id',(group['receipt_id'],last,high)).fetchall()
                            for event in events:
                                self.c.remaining()
                                # Request revisions, controls and owner metadata use
                                # authenticated request/status routes, not this stream.
                                if event['kind'] is None or event['record_id'] is None:continue
                                _,payload=self.c._head(conn,event['kind'],event['record_id'],event['record_version'])
                                self.need(payload is not None,'RECOVERY_REQUIRED','Change revision is unavailable.')
                                if payload.get('authority')=='user_intent':continue
                                before=json.loads(event['before_scope_json']) if event['before_scope_json'] else None
                                after=json.loads(event['after_scope_json']) if event['after_scope_json'] else None
                                if any(x is not None and self.c._scope_matches(x,scope) for x in (before,after)):
                                    matching.append({'sequence':event['change_id'],'receipt_id':event['receipt_id'],'operation_id':event['operation_id'],'action':event['action'],
                                        'kind':event['kind'],'id':event['record_id'],'version':event['record_version'],'before_scope':before,'after_scope':after,
                                        'required_context_impact':bool(event['required_impact']),'details':json.loads(event['event_json'])})
                            if changes and len(changes)+len(matching)>self.r.get('max_events',100):break
                            changes.extend(matching);last=group['tail']
                        data={'changes':changes,'next_cursor':self.c._cursor(meta,task,last),'has_more':last<high,'snapshot_change_id':high,'last_scanned_change_id':last,
                              'rebaseline_required':rebaseline,'context_id':None if rebaseline else self.r['context_id'],'mutation_context_id':None if rebaseline else self.r['context_id'],
                              'mutation_ready':not rebaseline,'completion_state':'unverified','external_action_authorized':False,'effect_executed':False}
                        self._configuration();self.c.remaining();self.bounded(response,data)
                if rebaseline and self.r.get('baseline_if_needed'):return self.baseline(response)
                self.read_result=data;return response

            def baseline(self,response):
                self.used_baseline=True;old=(self.r,self.c.request,self.f.request)
                allowed={'api_version','request_id','project_id','store_epoch','host_session_key','agent_id','deadline_ms',
                         'task_run_id','context_generation','task_fence','active_request_ref','budget'}
                request={k:copy.deepcopy(v) for k,v in self.r.items() if k in allowed}
                request.update(query=self.r.get('query','Resume this task safely'),intent='auto',max_records=24)
                self.r=self.c.request=self.f.request=request
                try:Context.validate(self);return self._prepare(response)
                finally:self.r,self.c.request,self.f.request=old

            def invoke(self,response):
                self.validate()
                if self.f.operation=='expand_records':return self.expand(response)
                try:return self.changes(response)
                except self.v.PMError as error:
                    if self.r.get('baseline_if_needed') and error.code in {'REBASE_REQUIRED','REQUIRED_SET_CHANGED','STALE_DEPENDENCY'}:return self.baseline(response)
                    raise

            def decorate(self,response,error=None):
                if self.f.operation=='expand_records' or self.used_baseline:return Context.decorate(self,response,error)
                response['data'].update(mutation_ready=False,mutation_context_id=None,completion_state='unverified',external_action_authorized=False,effect_executed=False)
                if self.read_result is not None:response['data'].update(copy.deepcopy(self.read_result))
                if error is not None or not response.get('ok'):response['data'].update(mutation_ready=False,mutation_context_id=None)
                response['same_request_retry_safe']=True;response['retry_safe']=False;return response
        return ReadControl(foundation)
    return factory
