# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Leased consolidation passes and immutable batch planning/receipt repair."""
import copy
import uuid
from memory_v65_lifecycle import locked
from memory_v65_schema import ensure
from memory_v65_consolidation_store import enabled,OWNER_FIELDS,prepare,ingest
from memory_v65_consolidation_batches import references,freeze,read_pass,read_batch,source_contract,check_origins
from memory_v65_consolidation_config import settings,pin,admit
import memory_v801_tidy_up as tidy

BASE={'task_run_id','context_generation','active_request_ref','task_fence','budget'}
FIELDS={
    'consolidation_begin':BASE|{'origins'},
    'consolidation_plan':BASE|{'pass_id','anchor_id','payload_sha256','items','output_records','origin_records','dependencies'},
    'consolidation_repair':BASE|{'batch_id'},
    'consolidation_follow_up':{'task_run_id','context_generation','batch_id','max_jobs','budget'},
    'consolidation_end':BASE|{'pass_id','disposition','reason'},
}


def control_class(request_module,recovery_module):
    Base=recovery_module.control_class(request_module)
    class Control(Base):
        def __init__(self,foundation):
            super().__init__(foundation);self.output=None;self.committed=False;self.worker_outcome=None
            self.mode=foundation.operation

        def validate(self):
            super().validate();self.v.uuid_field(self.r.get('operation_id'),'operation_id')
            self.mode=self.f.operation
            if self.mode not in {'consolidation_repair','consolidation_follow_up'}:
                self.v.load_module('pm650_pass_checkpoint','memory_v62_checkpoint.py')._ref(self,self.r.get('active_request_ref'))
                self._int(self.r.get('task_fence'),'task_fence',1)
            for name in ('pass_id','anchor_id','batch_id'):
                if name in self.r:self.v.identifier(self.r[name],name)
            if self.mode=='consolidation_follow_up':self.v.integer(self.r.get('max_jobs',5),1,10,'max_jobs')
            if self.mode=='consolidation_end':
                self.need(self.r.get('disposition') in ('done','deferred'),'VALIDATION_ERROR','Choose done or deferred.')
                self._text(self.r.get('reason'),'reason',500)

        def _current(self,*,historical=False):
            with self.c.connection(maintenance=True) as conn:
                task=self._task(conn)
                self.need(task['context_generation']==self.r['context_generation'],'REBASE_REQUIRED','Task generation changed.')
                self.accepted_ms=self.c._clock_validate(conn)
                if self.mode=='consolidation_follow_up':
                    self.f._assert_operation_unreserved(conn)
                    self.need(conn.execute('SELECT 1 FROM pm_commits WHERE owner_key=? AND operation_id=?',
                        (self.f._owner(),self.r['operation_id'])).fetchone() is None,
                        'IDEMPOTENCY_KEY_REUSE','Follow-up control ID already belongs to a durable operation.')
                if historical:return task,None
                task,_,_=self._read_task(conn);pending,_=self._pending(conn,task)
                self.need(not pending,'REQUEST_CAPTURE_PENDING','Classify pending input before new consolidation work.')
                binding,payload=self._target(conn,self._bindings(conn),task)
                self.need(binding['selected']==1 and binding['binding_state']=='active' and
                    payload['content']['request']['lifecycle']=='active','STALE_REQUEST','Current active request required.')
                self.need(not task['baseline_required'],'CONTEXT_REQUIRED','Prepare a current baseline first.')
                lease=self.c._lease_check(conn,task)
                self.need(lease is not None and lease['fence']>0,'TASK_LEASE_REQUIRED','Claim this exact task before opening a consolidation pass.')
                self.c._clock_validate(conn);self.f._assert_operation_unreserved(conn)
                self.need(conn.execute('SELECT 1 FROM pm_commits WHERE owner_key=? AND operation_id=?',
                    (self.f._owner(),self.r['operation_id'])).fetchone() is None,
                    'IDEMPOTENCY_KEY_REUSE','Control operation ID already belongs to a durable effect.')
                return task,payload['content']['request']

        def _write_receipt(self,conn,response,data):
            out=self.f._outcomes(copy.deepcopy(response));out.update(status=self.mode+'_saved',same_request_retry_safe=True)
            out['data'].update(data,mutation_ready=False,external_action_authorized=False,durable_promotion=False)
            self.c._save_receipt(conn,self.mode,out,plane='continuity');self.c._finish_receipt(conn,out,plane='continuity')
            self.need(len(self.v.canonical(out).encode())<=self.limit,'CONTEXT_INCOMPLETE','Complete consolidation control receipt exceeds the budget.')
            self.output=out;self.c.fault('pm65_consolidation_control_written',mode=self.mode)

        def _begin(self,conn,task,prepared):
            c,v,r=self.c,self.v,self.r
            self.need(conn.execute("SELECT 1 FROM pm65_consolidation_passes WHERE project_id=? AND store_epoch=? AND task_id=? AND state='open'",
                (r['project_id'],r['store_epoch'],task['task_id'])).fetchone() is None,
                'CONSOLIDATION_PASS_OPEN','Inspect or finish the existing pass before opening another.')
            frozen=freeze(self,conn,prepared)
            pid='CPASS-'+str(uuid.uuid5(uuid.UUID(r['project_id']),v.canonical([r['task_run_id'],r['operation_id']])))
            c._insert(conn,'pm65_consolidation_passes',{'pass_id':pid,**{k:r[k] for k in OWNER_FIELDS},
                'task_id':task['task_id'],'context_generation':r['context_generation'],
                'initial_request_json':v.canonical(r['active_request_ref']),'task_fence':r['task_fence'],
                'state':'open','origins_json':v.canonical(frozen),'origins_sha256':v.digest(frozen),
                'begin_operation_id':r['operation_id'],'next_batch_no':1,'created_ms':c.now(),'updated_ms':c.now()})
            limits=pin(self.policy)
            return {'pass_id':pid,'origin_count':len(frozen),'origins_sha256':v.digest(frozen),
                    'task_fence':r['task_fence'],'max_batches':limits['max_batches_per_pass'],
                    'limits':limits,'limits_sha256':v.digest(limits)}

        def _pass_current(self,passed):
            r=self.r;original=self.v.strict_loads(passed['initial_request_json'])
            self.need(passed['state']=='open','CONSOLIDATION_PASS_CLOSED','The pass is no longer open.')
            self.need(passed['context_generation']==r['context_generation'] and passed['task_fence']==r['task_fence'] and
                all(original[k]==r['active_request_ref'][k] for k in ('id','intent_revision','binding_revision','input_revision')),
                'STALE_REQUEST','The pass belongs to an older instruction, generation or lease; repair its batches before deferring it.')

        def _plan(self,conn,task,body,anchor,contract):
            c,v,r=self.c,self.v,self.r;passed,frozen=read_pass(self,conn,r['pass_id']);self._pass_current(passed)
            limits=admit(self,conn,passed,batch_no=passed['next_batch_no'],policy=self.policy)
            self.need(conn.execute("SELECT 1 FROM pm65_consolidation_batches WHERE pass_id=? AND state IN ('planned','reserved')",
                (passed['pass_id'],)).fetchone() is None,'CONSOLIDATION_BATCH_OPEN','Repair the preceding batch before planning another.')
            self.need(conn.execute("SELECT 1 FROM pm65_consolidation_batches WHERE anchor_id=? AND state='stale'",
                (r['anchor_id'],)).fetchone() is None,'CONSOLIDATION_ANCHOR_REQUIRED','An uncommitted stale batch requires a fresh anchor before replanning.')
            # 8.0.1: what a pass saves goes under the pass's own output, which no request has to declare.
            self.need(not tidy.undeclared_outputs(contract['output_records'],body['required_outputs']),
                'COMPLETION_EVIDENCE_INCOMPLETE','Promotion outputs must already be declared in the captured request.')
            tidy.check_plan_items(self,r)
            selected=[x for x in frozen if x['origin_key'] in contract['origin_records']]
            self.need(len(selected)==len(contract['origin_records']),'OWNER_MISMATCH','Batch origins are outside the frozen pass.')
            check_origins(self,conn,selected)
            self.need(anchor['payload_sha256']==r['payload_sha256'] and
                anchor['origin']['context_generation']==r['context_generation'] and
                anchor['origin']['active_request_ref']==r['active_request_ref'],
                'STALE_REQUEST','Batch needs an anchor under the exact current reference and generation.')
            header=conn.execute('SELECT * FROM pm65_consolidation_anchors WHERE anchor_id=?',(r['anchor_id'],)).fetchone()
            if header is None:
                latest=conn.execute('SELECT last_checkpoint_id FROM pm_task_state WHERE task_run_id=?',(r['task_run_id'],)).fetchone()
                self.need(latest is not None and latest[0]==r['anchor_id'] and all(x['checkpoint_id']==r['anchor_id'] for x in selected),
                    'CONSOLIDATION_ANCHOR_REQUIRED','Write a current anchor citing all selected original checkpoints.')
                c._insert(conn,'pm65_consolidation_anchors',{'anchor_id':r['anchor_id'],**{k:r[k] for k in OWNER_FIELDS},
                    'payload_sha256':r['payload_sha256'],'context_generation':r['context_generation'],
                    'active_request_json':v.canonical(r['active_request_ref']),'operation_id':r['operation_id'],
                    'provenance_sha256':v.digest(sorted(x['origin_key'] for x in selected)),'created_ms':c.now()})
                for item in selected:c._insert(conn,'pm65_consolidation_anchor_items',{'anchor_id':r['anchor_id'],
                    'origin_key':item['origin_key'],'origin_decision_revision':item['decision_revision']})
            else:
                self.need(all(header[k]==r[k] for k in OWNER_FIELDS) and header['payload_sha256']==r['payload_sha256'] and
                    header['context_generation']==r['context_generation'] and header['active_request_json']==v.canonical(r['active_request_ref']),
                    'STALE_REQUEST','Anchor provenance differs from this current request.')
                linked={row['origin_key']:row['origin_decision_revision'] for row in conn.execute(
                    'SELECT * FROM pm65_consolidation_anchor_items WHERE anchor_id=?',(r['anchor_id'],))}
                self.need(all(linked.get(x['origin_key'])==x['decision_revision'] for x in selected),
                    'STALE_DISPOSITION','Anchor does not reflect every selected current origin decision.')
            number=passed['next_batch_no']
            operation=str(uuid.uuid5(uuid.UUID(r['project_id']),v.canonical([
                r['task_run_id'],r['anchor_id'],r['payload_sha256'],sorted(contract['origin_records']),number])))
            conditions=[x for x in body['completion_conditions'] if x.get('output_id') is None or x.get('output_id') in contract['output_records']]
            predicates={key:{} for key in contract['output_records']}
            for condition in conditions:
                if condition['validator']=='manifest_fields_equal' and condition.get('output_id') in predicates:
                    target=predicates[condition['output_id']]
                    for key,value in condition['expected'].items():
                        self.need(key not in target or target[key]==value,'COMPLETION_EVIDENCE_INCOMPLETE','Captured output predicates conflict.')
                        target[key]=copy.deepcopy(value)
            action={'action_id':'ACT-'+str(uuid.uuid5(uuid.UUID(operation),'source-action')),
                'action_type':'source_operation','output_refs':sorted(contract['output_records']),
                'condition_refs':[x['condition_id'] for x in conditions],
                'expected':{k:copy.deepcopy(body[k]) for k in ('workflow_id','date_scope','scope')},
                'external_key':None,'may_external_effect':False,'original_operation_id':operation}
            action['expected']['outputs']=predicates
            descriptor={**contract,'origins':selected,'pass_id':passed['pass_id'],'anchor_id':r['anchor_id'],
                'payload_sha256':r['payload_sha256'],'active_request_ref':copy.deepcopy(r['active_request_ref']),
                'context_generation':r['context_generation'],'task_fence':r['task_fence'],'batch_no':number,
                'action_template':action,'action_sha256':v.digest(action),'consolidation_limits':limits}
            bid='CB-'+operation;sha=v.digest(descriptor)
            c._insert(conn,'pm65_consolidation_batches',{'batch_id':bid,'pass_id':passed['pass_id'],
                'operation_id':operation,'batch_no':number,'anchor_id':r['anchor_id'],'payload_sha256':r['payload_sha256'],
                'context_generation':r['context_generation'],'active_request_json':v.canonical(r['active_request_ref']),
                'state':'planned','descriptor_json':v.canonical(descriptor),'descriptor_sha256':sha,
                'plan_operation_id':r['operation_id'],'created_ms':c.now(),'updated_ms':c.now()})
            for item in selected:
                conn.execute("UPDATE pm65_consolidation_items SET disposition=CASE WHEN disposition='superseded' THEN 'superseded' ELSE 'planned' END,batch_operation_id=?,updated_ms=? WHERE origin_key=?",
                    (operation,c.now(),item['origin_key']))
            conn.execute('UPDATE pm65_consolidation_passes SET next_batch_no=next_batch_no+1,updated_ms=? WHERE pass_id=?',(c.now(),passed['pass_id']))
            return {'batch':{'batch_id':bid,'operation_id':operation,'batch_no':number,'descriptor_sha256':sha,
                'origin_count':len(selected),'record_count':len(contract['targets']),'anchor_id':r['anchor_id'],
                'state':'planned','requires_action_reservation':True,'requires_fresh_context':True,
                'action_template':action,'action_sha256':v.digest(action),
                'reservation_operation_id':str(uuid.uuid5(uuid.UUID(operation),'reserve-action'))}}

        def _end(self,conn):
            passed,frozen=read_pass(self,conn,self.r['pass_id'])
            self.need(passed['state']=='open','CONSOLIDATION_PASS_CLOSED','Pass is already closed.')
            self.need(conn.execute("SELECT 1 FROM pm65_consolidation_batches WHERE pass_id=? AND state IN ('planned','reserved')",
                (passed['pass_id'],)).fetchone() is None,'CONSOLIDATION_BATCH_OPEN','Inspect/repair every unconfirmed batch before closing.')
            if self.r['disposition']=='done':
                from memory_v65_consolidation_follow_up import certificate
                for row in conn.execute("SELECT batch_id FROM pm65_consolidation_batches WHERE pass_id=? AND state='committed'",(passed['pass_id'],)):
                    batch,_,_,_=read_batch(self,conn,row[0])
                    self.need(certificate(self,conn,batch) is not None,'CONSOLIDATION_FOLLOW_UP_PENDING','Every committed batch needs receipt-backed readback.')
                from memory_v65_consolidation_lineage import settled
                states={row['origin_key']:settled(self,conn,row) for row in conn.execute(
                    'SELECT * FROM pm65_consolidation_items WHERE origin_key IN ('+','.join('?' for _ in frozen)+')',
                    [x['origin_key'] for x in frozen])}
                self.need(all(states.get(x['origin_key']) for x in frozen),
                    'CONSOLIDATION_FOLLOW_UP_PENDING','Every origin needs a disposition and promoted records need verified readback.')
            conn.execute('UPDATE pm65_consolidation_passes SET state=?,updated_ms=? WHERE pass_id=?',
                (self.r['disposition'],self.c.now(),passed['pass_id']))
            # 8.0.1: say what the pass did with its notes, in numbers and in words.
            counts=tidy.pass_counts(conn,[x['origin_key'] for x in frozen])
            # 6.6.3: the lease outlives the pass; say so, so later saves carry the fence.
            return {'pass_id':passed['pass_id'],'state':self.r['disposition'],'task_lease_released':False,
                    'task_fence':passed['task_fence'],'counts':counts,'summary':tidy.in_words(counts),
                    'task_lease_note':'The task lease outlives this pass: later saves in this task carry this task_fence '
                        'while the lease is live; after it expires, claim it again and prepare again.'}

        def _follow_up(self,response):
            from memory_v65_consolidation_promotion import inspect_operation
            from memory_v65_consolidation_follow_up import service,inspect,write_result
            c,r=self.c,self.r
            with locked(self):
                self._current(historical=True);observation=inspect_operation(self,r['batch_id'])
                self.need(observation['state']=='committed' and observation['batch']['state']=='committed',
                    'CONSOLIDATION_REPAIR_REQUIRED','Repair the source receipt into the ledger before follow-up.')
                # Readback and job-inventory integrity precede any worker call.
                checked=inspect(self,observation)
            if not checked['follow_up_complete']:
                self.worker_outcome=service(self,'jobs_run',receipt_id=observation['proof']['receipt_id'],
                    max_jobs=r.get('max_jobs',5),once=True)
                c.fault('pm65_follow_up_worker_returned',batch_id=r['batch_id'])
            with locked(self):
                self._current(historical=True);observation=inspect_operation(self,r['batch_id'])
                checked=inspect(self,observation)
                c.fault('pm65_follow_up_readback_observed',batch_id=r['batch_id'])
                try:
                    with c.connection(write=True,semantic=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                        c._assert_continuity(conn);replay=c._receipt(conn,self.mode,plane='continuity')
                        if replay:self.output=replay;self.committed=True;return response
                        conn.pm_authorized=True;c._clock_validate(conn,'continuity',self.accepted_ms)
                        data=write_result(self,conn,observation,checked)
                        self._write_receipt(conn,response,data)
                except Exception as error:
                    if getattr(error,'commit_state',None)=='committed':self.committed=True
                    else:self.output=None
                    raise
                else:self.committed=True
            c.fault('pm65_consolidation_control_committed',mode=self.mode)
            return response

        def invoke(self,response):
            self.validate();c,v,r=self.c,self.v,self.r
            with c.connection(plane='continuity',maintenance=True) as conn:
                c._assert_continuity(conn);replay=c._receipt(conn,self.mode,plane='continuity')
                if not replay:
                    from memory_v65_consolidation_batches import reject_source_uuid
                    reject_source_uuid(self,conn)
            if replay:self.output=replay;self.committed=True;return response
            self.need(enabled(self),'CONSOLIDATION_DISABLED','Consolidation is not enabled.')
            if self.mode=='consolidation_follow_up':return self._follow_up(response)
            self.policy=settings(self) if self.mode in {'consolidation_begin','consolidation_plan'} else None
            if self.mode=='consolidation_end' and r['disposition']=='done':
                # 8.0.1: records this pass saved whose read-back was still waiting for follow-up work get one more
                # try before the pass is judged (outside every lock, like the follow-up call itself).
                with c.connection(plane='continuity',maintenance=True) as conn:
                    c._assert_continuity(conn)
                    waiting=tidy.read_back_pending(self,conn,r['pass_id']) if v.table_exists(conn,'pm65_consolidation_batches') else []
                if waiting:tidy.read_back_now(self,waiting)
            with locked(self):
                task,body=self._current(historical=self.mode=='consolidation_repair')
                prepared=references(self,r.get('origins'),max_items=self.policy['consolidation_max_items_per_pass']) if self.mode=='consolidation_begin' else None
                anchor=prepare(self,r.get('anchor_id'),r.get('payload_sha256')) if self.mode=='consolidation_plan' else None
                contract=source_contract(self,r) if self.mode=='consolidation_plan' else None
                if contract is not None:
                    from memory_v65_consolidation_prior import reject_prior_origins
                    reject_prior_origins(self,contract)
                repair=None
                if self.mode=='consolidation_repair':
                    from memory_v65_consolidation_promotion import inspect_operation
                    repair=inspect_operation(self,r.get('batch_id'))
                else:task,body=self._current()
                try:
                    with c.connection(write=True,semantic=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                        c._assert_continuity(conn);replay=c._receipt(conn,self.mode,plane='continuity')
                        if replay:self.output=replay;self.committed=True;return response
                        conn.pm_authorized=True;c._clock_validate(conn,'continuity',self.accepted_ms);ensure(conn)
                        if self.mode=='consolidation_begin':data=self._begin(conn,task,prepared)
                        elif self.mode=='consolidation_plan':data=self._plan(conn,task,body,anchor,contract)
                        elif self.mode=='consolidation_end':data=self._end(conn)
                        else:
                            from memory_v65_consolidation_promotion import apply_repair
                            data=apply_repair(self,conn,repair)
                        self._write_receipt(conn,response,data)
                        if self.policy is not None:
                            self.need(settings(self)==self.policy,'CONSOLIDATION_POLICY_CHANGED',
                                'Consolidation settings changed before acceptance; no new pass or plan was committed.')
                except Exception as error:
                    if getattr(error,'commit_state',None)=='committed':self.committed=True
                    else:self.output=None
                    raise
                else:self.committed=True
            c.fault('pm65_consolidation_control_committed',mode=self.mode)
            return response

        def decorate(self,response,error=None):
            if self.committed and self.output:
                result=copy.deepcopy(self.output)
                if error is not None:result.update(ok=False,status='consolidation_control_observation_failed',error=response.get('error'))
                response.update(result)
            response['data'].update(mutation_ready=False,external_action_authorized=False)
            if self.mode=='consolidation_follow_up' and response.get('replayed'):
                response['data'].update(fresh_observation=False,historical_receipt_replay=True,
                    read_back_is_historical=bool(response['data'].get('read_back_verified')))
            if self.worker_outcome is not None:
                worker=self.worker_outcome
                response['data']['receipt_worker']={k:copy.deepcopy(worker.get(k)) for k in
                    ('ok','commit_state','durable_committed','continuity_committed','data','error')}
                for plane in ('durable','continuity'):
                    name=plane+'_committed'
                    if worker.get(name) is None:response[name]=None
                    elif worker.get(name) is True:response[name]=True
                if worker.get('commit_state')=='unknown':response['commit_state']='unknown'
                elif any(response.get(p+'_committed') for p in ('durable','continuity')):response['commit_state']='committed'
            return response
    return Control
