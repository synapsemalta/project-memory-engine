# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Request-aware service routes over the inherited fenced storage engine.

Workers finish existing receipts; they never infer a new request or source save.
Other writes recheck the active request and mutation context at acceptance.
"""
from __future__ import annotations
import copy
import json
import contextlib

BASE={'task_run_id','context_generation','task_fence','active_request_ref','context_id','budget'}
FIELDS={
 'operation_status':BASE|{'owner_identity'},
 'jobs_run':BASE|{'max_jobs','once','worker_id','receipt_id','job_ids'},
 'jobs_status':BASE|{'limit','receipt_id','job_ids','include_completed'},
 'jobs_retry':BASE|{'job_ids','confirmed'},
 'task_close':BASE|{'expected_status','summary'},
 'task_claim':BASE|{'task_id','expected_fence','lease_seconds'},
 'task_renew':BASE|{'task_id','fence','lease_seconds'},
 'task_release':BASE|{'task_id','fence'},
 'register_worktree':BASE|{'worktree_id','canonical_root','branch_ref','observed_commit','repository_identity','confirmed'},
 'request_backfill':BASE|{'confirmed','refs','provider_permission'},
 'maintenance':BASE|{'action','confirmed','expected_revision','value','ids','limit'},
 'import_ferry':BASE|{'path','confirmed','legacy_policy'},
 'restore_project':BASE|{'confirmed','accept_data_loss','durable_backup','continuity_backup','reason'},
 'hook_event':BASE|{'event_name','event_id','count','trigger','observed_host_generation'},
}
WORKERS={'jobs_run','jobs_status','jobs_retry'}


def control_class(request_module):
    class Routes(request_module.RequestControl):
        _accepts_store_inputs=True
        def __init__(self,foundation):
            super().__init__(foundation)
            self.service_result=None
            # Read current helper code once for this call before acquiring a
            # database guard. Every receipt/transfer decision remains fresh SQL
            # on the connection doing the inventory or worker transition.
            self.worker_transfer=(self.v.load_module('pm62_worker_selection_transfer','memory_v62_transfer.py')
                                  if foundation.operation in WORKERS else None)

        def validate(self):
            for key in ('project_id','store_epoch','host_session_key','agent_id','task_run_id'):
                self.f._privacy_identifier(self.r.get(key),key)
            self._int(self.r.get('context_generation'),'context_generation')
            self.limit=self.r.get('budget',{}).get('max_bytes',16000 if self.f.operation in {'operation_status','jobs_status'} else 65536)
            self.v.integer(self.limit,2048,65536,'budget.max_bytes')
            self.need(len(self.v.canonical(self.r).encode())<=65536,'VALIDATION_ERROR','Bounded service request exceeded.')
            if self.f.operation not in {'jobs_status','jobs_run'}:self.v.uuid_field(self.r.get('operation_id'),'operation_id')

        def _check_jobs(self,conn):
            receipt,ids=self.c._job_selection()
            self.need(receipt is not None or ids is not None,'REQUEST_BINDING_REQUIRED','API-2 workers require explicit receipt or job identities.')
            transfer=self.worker_transfer
            checked={}
            def owned(identifier):
                if identifier not in checked:
                    row=conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(identifier,)).fetchone()
                    checked[identifier]=transfer.worker_receipt_authorized(self,conn,row)
                return checked[identifier]
            if receipt is not None:
                self.need(owned(receipt),'OWNER_MISMATCH','Worker receipt requires the exact task or an authenticated source handoff.')
            if ids:
                rows=conn.execute('SELECT * FROM pm_jobs WHERE job_id IN ('+','.join('?' for _ in ids)+')',ids).fetchall()
                self.need(len(rows)==len(ids) and all(j['store_epoch']==self.r['store_epoch']
                          and (receipt is None or j['receipt_id']==receipt) and owned(j['receipt_id']) for j in rows),
                          'OWNER_MISMATCH','Explicit jobs differ from the authorized receipt inventory.')

        def acceptance_guard(self,conn,meta=None):
            task=self._task(conn,meta=meta)
            self.need(task['context_generation']==self.r['context_generation'],'REBASE_REQUIRED','Service task generation changed.')
            if self.f.operation in WORKERS:
                self._check_jobs(conn);return
            if self.f.operation=='operation_status':return
            task=self._task(conn,mutable=True,meta=meta,task_row=task)
            binding,payload=self._target(conn,self._bindings(conn),task)
            if self.f.operation=='task_close':
                self.need(getattr(self,'closing_recovery',None) is not None,'COMPLETION_EVIDENCE_INCOMPLETE','Fresh completion inspection required before closing.')
                snapshot,_=self.closing_recovery._snapshot_locked(conn)
                selected=snapshot['selected_request']
                self.need(not snapshot['pending_event_ids'] and selected is not None
                    and self._json_equal(selected['ref'],self.r['active_request_ref'])
                    and snapshot.get('completion_verified') is True,'COMPLETION_EVIDENCE_INCOMPLETE','Current request is not freshly complete. '
                    'A chat never needs task_close: request_complete ends a request, and tasks stay open between requests.')
                self.need(all(b['active_request_id']==binding['active_request_id'] or b['binding_state'] in {'history','terminal'} for b in self._bindings(conn)),
                          'COMPLETION_EVIDENCE_INCOMPLETE','Other unfinished requests remain on this task.')
                self.c._lease_check(conn,task)
                return
            self.need(binding['selected']==1 and binding['binding_state']=='active' and payload['content']['request']['lifecycle']=='active',
                      'STALE_REQUEST','Service write requires its exact active request.')
            self.need(not self._pending_rows(conn) and not self.f._pending_for_owner(),
                      'REQUEST_CAPTURE_PENDING','Resolve newly observed input before service writes.')
            self._dependency(conn,'pm62_service_context','memory_v62_context.py').validate_mutation_context(
                self,conn,task,binding,payload,self.r.get('context_id'))
            self.c._lease_check(conn,task)

        def _operation_status(self,response):
            with self.c.connection(maintenance=True) as conn:
                task=self._task(conn)
                row=conn.execute('SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?',(self.f._owner(),self.r['operation_id'])).fetchone()
                if row is not None:
                    self.need(row['store_epoch']==self.r['store_epoch'] and row['task_run_id']==task['task_run_id'],
                              'OWNER_MISMATCH','Receipt is not owned by this task in this epoch.')
                    vm=json.loads(row['validation_manifest_json'])
                    self.need(vm.get('project_id')==self.r['project_id'] and vm.get('owner')==self.f._owner(),
                              'RECOVERY_REQUIRED','Receipt provenance is not authenticated.')
                    result=json.loads(row['result_json'])
                    for ref in result.get('changed_requests',[]):
                        _,p=self.c._head(conn,'task',ref['id'],ref['record_version'])
                        self.need(p is not None,'RECOVERY_REQUIRED','Original receipt revision is unavailable.')
                    self.receipt=dict(row);self.result=result;self.replayed=True;self.lookup_complete=True
                    response['data']['follow_up_jobs']=[dict(j) for j in conn.execute('SELECT job_id,kind,state FROM pm_jobs WHERE receipt_id=? ORDER BY job_id',(row['receipt_id'],))]
                    return response
                self.lookup_complete=True
            # Checkpoints use the continuity plane and the inherited actor key.
            with self.c.connection(plane='continuity',maintenance=True) as conn:
                self.c._assert_continuity(conn)
                row=conn.execute('SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=?',(self.c._owner_key(),self.r['operation_id'])).fetchone()
                if row is not None:
                    self.need(row['task_run_id']==self.r['task_run_id'],'OWNER_MISMATCH','Checkpoint receipt belongs to another task.')
                    result=json.loads(row['result_json']);self.service_result=copy.deepcopy(result)
                    result['request_id']=self.r['request_id'];result['replayed']=True;return result
            self.f.fail('NOT_FOUND','No authenticated receipt in this epoch. Absence is not proof that an earlier epoch had no effect.')

        def invoke(self,response):
            self.validate()
            if self.f.operation=='operation_status':return self._operation_status(response)
            # Restore and ferry need the pair/import-specific guards completed
            # before enabling them; this is explicit, not an API-1 fallback.
            if self.f.operation in {'restore_project','import_ferry','hook_event'}:
                self.f.fail('MILESTONE_UNAVAILABLE','This service requires its remaining request-aware integration.')
            if self.f.operation not in {'jobs_run','jobs_status'}:
                # Exact authenticated replay precedes mutable-state checks. A
                # closed task or newly arrived message cannot erase commitment.
                with self.f._owner_guard():
                    with self.c.connection(maintenance=True) as conn:
                        self.f._store_check(conn);self._task(conn)
                        replay=self.c._receipt(conn,self.f.operation)
                        if replay is not None:
                            self.service_result=copy.deepcopy(replay);return replay
            if self.f.operation=='task_close':
                module=self.v.load_module('pm62_close_recovery','memory_v62_recovery.py')
                self.closing_recovery=module.control_class(request_module)(self.f)
                self.closing_recovery.invoke(copy.deepcopy(response))
            old=getattr(self.c,'_m2_route_guard',None)
            self.c._m2_route_guard=self.acceptance_guard
            try:
                guard=contextlib.nullcontext() if self.f.operation in WORKERS else self.f._owner_guard()
                with guard:
                    # Status authorizes its exact inventory on the fresh read
                    # connection through _assert_store. Workers and writes keep
                    # their preflight for admission and early-return paths.
                    if self.f.operation!='jobs_status':
                        with self.c.connection(maintenance=True) as conn:self.acceptance_guard(conn)
                    result=getattr(self.c,'op_'+self.f.operation)(response)
                    self.service_result=copy.deepcopy(result)
                    return result
            finally:
                if old is None:self.c.__dict__.pop('_m2_route_guard',None)
                else:self.c._m2_route_guard=old

        def decorate(self,response,error=None):
            if self.receipt is not None:
                response=request_module.RequestControl.decorate(self,response,error)
            elif self.c.known_result is not None and self.c.known_result.get('receipt_id'):
                # Authenticated historical success remains known despite a later
                # observer or empty transaction failure.
                known=copy.deepcopy(self.c.known_result)
                response.update(receipt_id=known['receipt_id'],durable_committed=known.get('durable_committed',False),
                                continuity_committed=known.get('continuity_committed',False),commit_state='committed')
                response['data']['persisted_operation_result']=known
                response['replayed']=known.get('replayed',False)
            response['api_version']=2
            response['data'].update(mutation_ready=False,completion_state='unverified',external_action_authorized=False,speed_enabled=bool(response['data'].get('completion_claim_handoff',{}).get('effective')))
            response['same_request_retry_safe']=self.f.operation!='jobs_run'
            response['retry_safe']=False
            return self._bound(response)
    return Routes
