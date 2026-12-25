# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Fenced lease bookkeeping without granting or renewing source authority.

An expired lease cannot supply a mutation context to reclaim itself. This control
route authenticates the existing task/worktree and exact observed lease instead.
It neither captures pending input nor supplies a source-write context. Every new
claim/release revokes that task's old contexts; source routes retain their guards.
"""
import copy
from pathlib import Path
from memory_v65_lifecycle import locked
from memory_v65_consolidation_store import enabled

# 8.0.0: a claim or a renewal lasts 30 minutes unless the call names another time (it was 5 minutes: a tidy-up pass
# and the saves after it rarely fitted, so each save began with a new claim and a new prepare).
LEASE_SECONDS=1800

FIELDS={
    'task_lease':{'task_run_id','context_generation','task_id','action','expected_fence',
        'expected_owner_task_run_id','lease_seconds','budget'},
    'task_lease_status':{'task_run_id','context_generation','task_id','budget'},
}


def control_class(request_module,recovery_module):
    Base=recovery_module.control_class(request_module)
    class LeaseControl(Base):
        def __init__(self,foundation):
            super().__init__(foundation);self.output=None;self.committed=False

        def validate(self):
            super().validate();v,r=self.v,self.r
            v.identifier(r.get('task_id'),'task_id')
            if self.f.operation=='task_lease_status':return
            v.uuid_field(r.get('operation_id'),'operation_id')
            self.need(type(r.get('action')) is str and r['action'] in {'claim','renew','release'},
                'VALIDATION_ERROR','Choose claim, renew or release for this existing task lease.')
            self._int(r.get('expected_fence'),'expected_fence')
            self.need('expected_owner_task_run_id' in r,'VALIDATION_ERROR','Supply the exact observed owner, or null for an unowned lease.')
            if r['expected_owner_task_run_id'] is not None:v.uuid_field(r['expected_owner_task_run_id'],'expected_owner_task_run_id')
            v.integer(r.get('lease_seconds',LEASE_SECONDS),30,3600,'lease_seconds')

        def _task_scope(self,conn):
            c,v,r=self.c,self.v,self.r;task=self._task(conn)
            self.need(task['context_generation']==r['context_generation'],'REBASE_REQUIRED','Lease control generation changed.')
            self.need(task['status']=='active','OWNER_MISMATCH','Lease control requires an existing active task run.')
            if task['task_id']!=r['task_id']:
                # 7.8.0: name the task this run belongs to (an automatic chat's is TASK-AUTO-...), not only the mismatch.
                self.f.fail('SCOPE_MISMATCH','Lease task differs from the exact task run: this run\'s task_id is '+
                            task['task_id']+' (error.details.expected_task_id). Send it as task_id; nothing was changed.',
                            field='task_id',expected_task_id=task['task_id'])
            worktree=conn.execute('SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1',(task['worktree_id'],)).fetchone()
            self.need(worktree is not None and worktree['project_id']==r['project_id'],'SCOPE_MISMATCH','Registered worktree is unavailable.')
            root=Path(worktree['canonical_root']);self.f._privacy_path(str(root))
            self.need(root.is_dir() and root.resolve()==root and any(root==p or p in root.parents for p in c.allowed_roots),
                'SCOPE_MISMATCH','Registered worktree moved or escaped its allowed roots.')
            scope=v.strict_loads(task['scope_json'])
            self.need(v.digest(scope)==task['scope_sha256'] and
                scope.get('project_id')==r['project_id'] and scope.get('task_id')==task['task_id'] and
                scope.get('worktree_id')==task['worktree_id'] and scope.get('branch_ref')==worktree['branch_ref'] and
                scope.get('observed_commit')==worktree['observed_commit'],
                'SCOPE_MISMATCH','Task scope differs from its registered worktree.')
            self.need(v.metadata(conn).get('pm_run_worktree_'+v.digest(task['task_run_id']))==c._worktree_fingerprint(worktree),
                'REBASE_REQUIRED','Worktree observation changed.')
            c.workspace_root=root
            self.need(self._json_equal(c._scope(scope,r['project_id']),scope),'SCOPE_MISMATCH','Task scope is not canonical.')
            return task,scope

        def _transition(self,conn,task,now):
            c,r=self.c,self.r;row=conn.execute('SELECT * FROM pm_leases WHERE task_id=?',(r['task_id'],)).fetchone()
            old=dict(row) if row else None;fence=old['fence'] if old else 0;owner=old['owner_task_run_id'] if old else None
            self.need(type(fence) is int and 0<=fence<=2**53,'RECOVERY_REQUIRED','Stored lease fence is invalid.')
            self.need(r['expected_fence']==fence and r['expected_owner_task_run_id']==owner,
                'FENCE_EXPIRED','Observed lease fence or owner changed; inspect it again.')
            expires=old['expires_at_ms'] if old else None
            self.need((owner is None and expires is None) or
                (owner is not None and type(expires) is int and 0<=expires<=2**53),
                'RECOVERY_REQUIRED','Stored ownership and expiry are inconsistent.')
            live=owner is not None and expires>now
            if r['action']=='claim':
                self.need(not live,'TASK_OWNED','An unexpired lease cannot be claimed; its owner may renew it.')
                self.need(fence<2**53,'RECOVERY_REQUIRED','The lease fence is exhausted; preserve it for explicit recovery.')
                fence+=1;owner=task['task_run_id'];expires=now+r.get('lease_seconds',LEASE_SECONDS)*1000
            else:
                self.need(owner==task['task_run_id'],'OWNER_MISMATCH','Only the exact lease owner may renew or release it.')
                if r['action']=='renew':
                    # 8.3.0: also one that ran out: nobody claimed it since (the fence above is still the current one).
                    expires=now+r.get('lease_seconds',LEASE_SECONDS)*1000
                else:owner=None;expires=None
            return old,fence,owner,expires

        def invoke(self,response):
            self.validate();c,v,r=self.c,self.v,self.r
            if self.f.operation=='task_lease_status':
                with locked(self):
                    with c.connection(maintenance=True) as conn:
                        task,_=self._task_scope(conn);now=c._clock_validate(conn)
                        row=conn.execute('SELECT * FROM pm_leases WHERE task_id=?',(r['task_id'],)).fetchone()
                        row=dict(row) if row else {'fence':0,'owner_task_run_id':None,'expires_at_ms':None}
                        self.need(type(row['fence']) is int and 0<=row['fence']<=2**53,
                            'RECOVERY_REQUIRED','Stored fence is invalid.')
                        owner=row['owner_task_run_id'];expires=row['expires_at_ms']
                        self.need((owner is None and expires is None) or (owner is not None and type(expires) is int and 0<=expires<=2**53),
                            'RECOVERY_REQUIRED','Stored lease owner and expiry disagree.')
                        live=owner is not None and expires>now
                        data={'task_id':task['task_id'],'task_run_id':task['task_run_id'],
                            'context_generation':task['context_generation'],'read_only':True,'lease_only':True,
                            'owner_task_run_id':owner,'fence':row['fence'],'expires_at_ms':expires,
                            'observed_at_ms':now,'owned_by_this_run':owner==task['task_run_id'],
                            'unexpired':live,'claim_available':not live and row['fence']<2**53,'baseline_required':bool(task['baseline_required']),
                            'control_feature_enabled':enabled(self),'source_write_authorized':False}
                candidate=copy.deepcopy(response);candidate['data'].update(data);candidate['status']='task_lease_status'
                self.need(len(v.canonical(candidate).encode())+512<=self.limit,'CONTEXT_INCOMPLETE','Complete lease status exceeds its budget.')
                self.output=candidate;return response
            with c.connection(maintenance=True) as conn:
                self._task(conn);replay=c._receipt(conn,'task_lease')
            if replay:self.output=replay;self.committed=True;return response
            self.need(enabled(self),'CONSOLIDATION_DISABLED','The6.5 consolidation/lease feature is disabled.')
            with locked(self):
                # A source reservation or continuity receipt cannot be spent as
                # a new lease command. Checks and the durable write share locks.
                with c.connection(plane='continuity',maintenance=True) as conn:
                    c._assert_continuity(conn)
                    from memory_v65_consolidation_batches import reject_source_uuid
                    reject_source_uuid(self,conn)
                    self.need(conn.execute('SELECT 1 FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=?',
                        (self.f._owner(),r['operation_id'])).fetchone() is None,
                        'IDEMPOTENCY_KEY_REUSE','Operation ID already belongs to continuity work.')
                try:
                    with c.connection(write=True,maintenance=True,publish_unchanged=False) as conn:
                        self._task(conn);replay=c._receipt(conn,'task_lease')
                        if replay:self.output=replay;self.committed=True;return response
                        self.need(enabled(self),'CONSOLIDATION_DISABLED','The6.5 lease control feature was disabled.')
                        task,scope=self._task_scope(conn);self.f._assert_operation_unreserved(conn)
                        now=c._clock_validate(conn);old,fence,owner,expires=self._transition(conn,task,now)
                        c.fault('pm65_lease_before_write',action=r['action'])
                        # Recheck on the accepting connection after any callback.
                        self.need(enabled(self),'CONSOLIDATION_DISABLED','The6.5 lease control feature was disabled.')
                        task,scope=self._task_scope(conn);self.f._assert_operation_unreserved(conn)
                        now=c._clock_validate(conn);old,fence,owner,expires=self._transition(conn,task,now)
                        conn.pm_authorized=True;c._clock_check(conn)
                        conn.execute('''INSERT INTO pm_leases(task_id,owner_task_run_id,fence,expires_at_ms,updated_at_ms)
                            VALUES(?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET
                            owner_task_run_id=excluded.owner_task_run_id,fence=excluded.fence,
                            expires_at_ms=excluded.expires_at_ms,updated_at_ms=excluded.updated_at_ms''',
                            (r['task_id'],owner,fence,expires,now))
                        invalidated=r['action'] in {'claim','release'}
                        if invalidated:
                            conn.execute('UPDATE pm_task_runs SET baseline_required=1,updated_at_ms=? WHERE task_run_id=?',(now,r['task_run_id']))
                            conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE task_run_id=? AND revoked_at_ms IS NULL',(now,r['task_run_id']))
                        data={'task_id':task['task_id'],'task_run_id':task['task_run_id'],'action':r['action'],
                            'fence':fence,'owner_task_run_id':owner,'expires_at_ms':expires,'observed_at_ms':now,
                            'previous_fence':old['fence'] if old else 0,'baseline_required':invalidated or bool(task['baseline_required']),
                            'old_contexts_invalidated':invalidated,'lease_only':True,'current_ownership_verified':True,
                            'mutation_ready':False,'source_write_authorized':False,'current_input_confirmed':False,
                            'input_capture_performed':False,'pending_input_untouched':True,
                            'fresh_context_required_before_source_write':invalidated or bool(task['baseline_required']),
                            'lease_grants_source_context':False,'external_action_authorized':False}
                        out=copy.deepcopy(response);out['data'].update(data);out['status']='task_lease_saved'
                        c._save_receipt(conn,'task_lease',out)
                        c._event(conn,out['receipt_id'],0,'ownership_changed',after=scope,extra=data)
                        c._finish_receipt(conn,out)
                        self.need(len(v.canonical(out).encode())<=self.limit,'CONTEXT_INCOMPLETE','Complete lease receipt exceeds its budget.')
                        self.output=out;c.fault('pm65_lease_written',action=r['action']);c.remaining()
                except Exception as error:
                    if getattr(error,'commit_state',None)=='committed':self.committed=True
                    else:self.output=None
                    raise
                else:self.committed=True
            c.fault('pm65_lease_committed',action=r['action']);return response

        def decorate(self,response,error=None):
            if self.f.operation=='task_lease_status' and error is None and self.output is not None:
                response['data'].update(copy.deepcopy(self.output['data']));response['status']='task_lease_status'
            if self.committed and self.output:
                result=copy.deepcopy(self.output)
                if error is not None:result.update(ok=False,error=response.get('error'),status='task_lease_observation_failed')
                response.update(result)
            elif error is not None and isinstance(response.get('error'),dict) and \
                    'expected_task_id' in (response['error'].get('details') or {}):
                response['error']['retry_action']='correct_field_before_retrying'    # 7.8.0: the right task_id is named
            response['data'].update(mutation_ready=False,source_write_authorized=False,current_input_confirmed=False,
                external_action_authorized=False)
            if response.get('replayed'):
                response['data'].update(current_ownership_verified=False,historical_receipt_replay=True)
            return response
    return LeaseControl
