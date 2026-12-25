# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded API-2 task bootstrap; no captured intent or business-write authority.

Only caller-explicit identities are supported here. A host name is not native
attestation. No input meaning is read and no pending notice is auto-bound.
"""
from __future__ import annotations

from memory_v65_features import feature_enabled
import copy
import json
from pathlib import Path
import re
import uuid

# Named shape, so a refused task_open says exactly what to send (6.5.7).
TASK_SCOPE_SHAPE = ('task_open needs scope {"project_id", "level": "task", "task_id", "worktree_id", '
    '"branch_ref", "observed_commit", "path_prefixes": [], "topic_keys": []} for this project, task and '
    'worktree; branch_ref and observed_commit exactly as discover lists this worktree. Nothing was saved.')

FIELDS = {'task_id','worktree_id','scope','context_generation',
          'expected_worktree_sha256','identity_binding','budget','capture_state','lease_registration_only'}


def control_class(capture_module):
    # Share the existing receipt-outcome/budget machinery without importing a
    # second copy of the package or creating import-time database side effects.
    class BootstrapControl(capture_module.RequestControl):
        def validate(self):
            self.need(type(self.r.get('lease_registration_only',False)) is bool,
                'VALIDATION_ERROR','lease_registration_only must be an explicit boolean.')
            self.need('capture_state' not in self.r or self.r['capture_state']=='awaiting_capture',
                      'VALIDATION_ERROR','Only an empty awaiting_capture bootstrap is supported.')
            for key in ('project_id','store_epoch','host_session_key','agent_id','task_id','worktree_id'):
                self.f._privacy_identifier(self.r.get(key),key)
            self.f._privacy_path(self.c.db)
            self.v.uuid_field(self.r.get('operation_id'),'operation_id')
            self.need(type(self.r.get('context_generation')) is int and self.r['context_generation']==0,
                      'REBASE_REQUIRED','Fresh task bootstrap requires context_generation 0; it does not resume a run.')
            b=self.r.get('identity_binding')
            self.need(isinstance(b,dict) and set(b)=={'mode','host','source_ref'},
                      'IDENTITY_REQUIRED','Provide identity_binding as an object {mode, host, source_ref}: in a native chat '
                      'mode host_explicit with the host_session_key prefix as host (for example codex); otherwise '
                      'mode portable_explicit with host portable.')
            self.need(b['mode'] in {'portable_explicit','host_explicit'},'IDENTITY_REQUIRED',
                      'This checkpoint has no native identity attestor; use honest explicit caller identity.')
            for key in ('host','source_ref'):self.f._privacy_identifier(b[key],'identity_binding.'+key)
            self.need(self.r['host_session_key'].startswith(b['host']+':') and
                      len(self.r['host_session_key'])>len(b['host'])+1,
                      'IDENTITY_REQUIRED','Host and exact session key must agree; no environment/latest-session fallback.')
            self.need(b['mode']!='portable_explicit' or b['host']=='portable','IDENTITY_REQUIRED',
                      'Portable identity uses an explicitly allocated portable session.')
            self.need(isinstance(self.r.get('expected_worktree_sha256'),str) and
                      re.fullmatch(r'[0-9a-f]{64}',self.r['expected_worktree_sha256']),
                      'SCOPE_MISMATCH','An exact registered worktree fingerprint is required.')
            scope=self.r.get('scope')
            self.need(isinstance(scope,dict),'SCOPE_MISMATCH',TASK_SCOPE_SHAPE)
            self._safe_json(scope)
            self.need(scope.get('level')=='task' and scope.get('task_id')==self.r['task_id'] and
                      scope.get('worktree_id')==self.r['worktree_id'] and
                      scope.get('project_id')==self.r['project_id'] and
                      'branch_ref' in scope and 'observed_commit' in scope,
                      'SCOPE_MISMATCH',TASK_SCOPE_SHAPE)
            for key in ('task_id','worktree_id','branch_ref','observed_commit'):
                if scope.get(key) is not None:self.f._privacy_identifier(scope[key],'scope.'+key)
            # Do not resolve relative scope paths against a previous operation's
            # workspace. Validate them after the exact registered root is known.
            self.scope=copy.deepcopy(scope)
            budget=self.r.get('budget',{})
            self.need(isinstance(budget,dict) and not(set(budget)-{'max_bytes'}),'VALIDATION_ERROR','Unsupported budget fields.')
            self.limit=budget.get('max_bytes',65536);self.v.integer(self.limit,2048,65536,'budget.max_bytes')
            self.need(len(self.v.canonical(self.r).encode())<=65536,'VALIDATION_ERROR','Task-open request too large.')

        def _paired(self):
            with self.c.connection(maintenance=True) as conn:
                meta=self.f._store_check(conn)
            with self.c.connection(plane='continuity',maintenance=True) as conn:
                cm=self.v.metadata(conn,'continuity')
                self.need(cm.get('schema_version')=='3' and cm.get('pm_migration_state')=='foundation_only' and
                          cm.get('pm_project_id')==meta['pm_project_id'] and cm.get('pm_store_epoch')==meta['pm_store_epoch'] and
                          cm.get('pm_migration_v8_id')==meta['pm_migration_v8_id'],
                          'RECOVERY_REQUIRED','Both stores must have the same completed foundation identity.')
            # No simultaneous database connections, no claim of cross-store atomicity.

        def _replay(self,conn):
            self.f._store_check(conn)
            row=conn.execute('SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?',
                             (self.f._owner(),self.r['operation_id'])).fetchone()
            if row is not None:
                self.need(row['operation_type']=='task_open' and row['request_sha256']==self._receipt_hash(),
                          'IDEMPOTENCY_KEY_REUSE','Operation ID belongs to different content or another operation.')
                self.need(row['store_epoch']==self.r['store_epoch'],'EPOCH_CHANGED','Historical receipt epoch differs.')
                val=json.loads(row['validation_manifest_json']);res=json.loads(row['result_json'])
                self.need(val.get('project_id')==self.r['project_id'] and val.get('owner')==self.f._owner() and
                          val.get('identity_binding')==self.r['identity_binding'] and
                          val.get('worktree_sha256')==self.r['expected_worktree_sha256'],
                          'RECOVERY_REQUIRED','Historical bootstrap validation is inconsistent.')
                task=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(row['task_run_id'],)).fetchone()
                keys=('task_run_id','task_id','host_session_key','agent_id','worktree_id','durable_session_id','scope_sha256')
                self.need(task is not None and all(task[k]==res.get(k) for k in keys) and
                          task['host_session_key']==self.r['host_session_key'] and task['agent_id']==self.r['agent_id'] and
                          task['task_id']==self.r['task_id'] and task['worktree_id']==self.r['worktree_id'],
                          'RECOVERY_REQUIRED','Saved receipt does not match the original task identity.')
                self.need(conn.execute('SELECT 1 FROM sessions WHERE session_id=?',(task['durable_session_id'],)).fetchone() is not None,
                          'RECOVERY_REQUIRED','Historical durable session is missing.')
                self.receipt=dict(row);self.result=res;self.replayed=True
            if row is None:self.f._assert_operation_unreserved(conn)
            self.lookup_complete=True
            return self.receipt

        def _worktree(self,conn):
            row=conn.execute('SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1',(self.r['worktree_id'],)).fetchone()
            self.need(row is not None and row['project_id']==self.r['project_id'],'SCOPE_MISMATCH','No matching registered worktree.')
            root=Path(row['canonical_root']);self.f._privacy_path(str(root))
            self.need(root.is_dir() and root.resolve()==root and any(root==p or p in root.parents for p in self.c.allowed_roots),
                      'SCOPE_MISMATCH','Registered worktree moved, escaped its allowlist or is unavailable.')
            self.need(self.c._worktree_fingerprint(row)==self.r['expected_worktree_sha256'],
                      'REBASE_REQUIRED','Registered worktree observation changed; obtain the exact current fingerprint.')
            self.need(self.scope.get('branch_ref')==row['branch_ref'] and self.scope.get('observed_commit')==row['observed_commit'],
                      'SCOPE_MISMATCH','Explicit branch/commit does not match the registered observation.')
            self.c.workspace_root=root
            self.scope=self.c._scope(self.r['scope'],self.r['project_id'])
            return row

        def _create(self,conn):
            meta=self.f._store_check(conn);worktree=self._worktree(conn);now=self.c._clock_validate(conn)
            existing=conn.execute("SELECT task_run_id FROM pm_task_runs WHERE host_session_key=? AND agent_id=? AND task_id=? AND status IN ('active','paused') LIMIT 1",
                (self.r['host_session_key'],self.r['agent_id'],self.r['task_id'])).fetchone()
            self.need(existing is None,'TASK_ALREADY_OPEN','This owner already has an active run for this task; inspect its exact receipt, do not guess or create another.')
            lease=conn.execute('SELECT * FROM pm_leases WHERE task_id=?',(self.r['task_id'],)).fetchone()
            registration_only=self.r.get('lease_registration_only',False)
            if registration_only:
                options=self.c.L.read_config_block(str(self.c.directory),'continuity')
                self.need(feature_enabled(self.c, 'v65_consolidation_enabled', options),
                    'CONSOLIDATION_DISABLED','Registration beside a fenced lease requires the6.5 control feature.')
            self.need(registration_only or lease is None or (lease['fence']==0 and lease['owner_task_run_id'] is None),
                      'FENCE_EXPIRED' if lease is not None and (lease['expires_at_ms'] or 0)<=now else 'TASK_OWNED',
                      'Bootstrap does not replace, renew, release or bypass existing fenced task ownership.')
            run=str(uuid.uuid4());session='SES-'+str(uuid.uuid4())
            task={'task_run_id':run,'task_id':self.r['task_id'],'host_session_key':self.r['host_session_key'],'agent_id':self.r['agent_id'],
                  'worktree_id':self.r['worktree_id'],'durable_session_id':session,
                  'objective':'' if self.r.get('capture_state')=='awaiting_capture' else 'Await explicit current-request capture.',
                  'scope_json':self.v.canonical(self.scope),'scope_sha256':self.v.digest(self.scope),
                  'context_generation':0,'baseline_required':1,'status':'active','created_at_ms':now,'updated_at_ms':now,
                  'input_revision':0,'request_recovered_generation':None,'request_recovery_hash':None,'request_mode':'enforced'}
            self.c._insert(conn,'sessions',{'session_id':session,'start_ts':self.c._timestamp(now)})
            self.c._insert(conn,'pm_task_runs',task);self.c._bind_worktree(conn,task,worktree)
            result={k:task[k] for k in ('task_run_id','task_id','host_session_key','agent_id','worktree_id','durable_session_id','scope_sha256','context_generation','input_revision','request_mode')}
            capture_state=self.r.get('capture_state','uncaptured')
            result.update(binding_revision=0,baseline_required=True,capture_state=capture_state,mutation_ready=False,
                request_recovery_available=False,external_action_authorized=False,speed_enabled=False,
                identity_provenance={**copy.deepcopy(self.r['identity_binding']),'attested':False,'stable_per_message_verified':False},
                worktree_observation={k:worktree[k] for k in ('canonical_root','branch_ref','observed_commit','repository_identity')},
                worktree_sha256=self.r['expected_worktree_sha256'],input_binding='explicit_notice_controls_required',ownership=None)
            if registration_only:
                result.update(lease_registration_only=True,lease_acquired=False,
                    ownership=dict(lease) if lease is not None else None,source_write_authorized=False)
            receipt_id='RCPT-'+str(uuid.uuid4())
            self.c._insert(conn,'pm_commits',{'receipt_id':receipt_id,'owner_key':self.f._owner(),'operation_id':self.r['operation_id'],
                'operation_type':'task_open','task_run_id':run,'store_epoch':self.r['store_epoch'],
                'request_sha256':self._receipt_hash(),'context_id':None,
                'validation_manifest_json':self.v.canonical({'project_id':meta['pm_project_id'],'owner':self.f._owner(),
                    'identity_binding':self.r['identity_binding'],'worktree_sha256':self.r['expected_worktree_sha256']}),
                'result_json':self.v.canonical(result),'committed_at_ms':now})
            self.c._event(conn,receipt_id,0,'task_opened',after=self.scope,extra={'task_run_id':run,'request_mode':'enforced','capture_state':capture_state})
            job=self.c._task_delivery(conn,receipt_id,task,'task_open',{'request_mode':'enforced','active_request_id':None,'mutation_ready':False})
            result['follow_up']={'job_ids':[job],'continuity':'pending','worker_state':'not_started'}
            conn.execute('UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(self.v.canonical(result),receipt_id))
            self.result=result;self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt_id,)).fetchone())
            self._check_response_budget(self.tentative_receipt,None)
            self.c._clock_check(conn);self.c.remaining()
            self.c.fault('m2_bootstrap_before_commit',receipt_id=receipt_id,task_run_id=run)

        def invoke(self,response):
            self.validate()
            with self.f._owner_guard():
                self._paired()
                with self.c.connection(maintenance=True) as conn:
                    if self._replay(conn):
                        self.c.fault('m2_bootstrap_receipt_authenticated',receipt_id=self.receipt['receipt_id'])
                        return response
                # Inspect only own bounded pending metadata. No import, ordering,
                # identity guessing or attachment to the newly opening task.
                self.f._check_pending_count()
                with self.c._coordinate(worktree_id=self.r['worktree_id'],task_id=self.r['task_id']):
                    if self.r.get('lease_registration_only'):
                        with self.c.connection(plane='continuity',maintenance=True) as conn:
                            self.c._assert_continuity(conn)
                            if self.v.table_exists(conn,'pm65_consolidation_batches'):
                                self.need(conn.execute('SELECT 1 FROM pm65_consolidation_batches WHERE operation_id=?',
                                    (self.r['operation_id'],)).fetchone() is None,
                                    'IDEMPOTENCY_KEY_REUSE','Operation ID belongs to a planned source batch.')
                    try:
                        with self.c.connection(write=True,semantic=True,maintenance=True,publish_unchanged=False) as conn:
                            if self._replay(conn):return response
                            conn.pm_authorized=True;self._create(conn)
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed' and self.tentative_receipt:
                            self.receipt=self.tentative_receipt
                        raise
                    else:self.receipt=self.tentative_receipt
                self.c.fault('m2_bootstrap_after_commit',receipt_id=self.receipt['receipt_id'])
            return response

        def decorate(self,response,error=None):
            response=super().decorate(response,error)
            if self.receipt is not None and not response['data'].get('persisted_operation_result_omitted'):
                response['data'].update(copy.deepcopy(json.loads(self.receipt['result_json'])))
                response['status']='task_identity_committed' if error is None else 'task_identity_committed_observation_failed'
            elif error is not None:response['status']='task_bootstrap_incomplete'
            response['data'].update(mutation_ready=False,speed_enabled=False,request_recovery_available=False,
                                   milestone_boundary='task_bootstrap_and_capture_steering_only')
            return self._bound(response)
    return BootstrapControl
