# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Explicit, receipt-backed native hook routing. Routing is never input authority."""
from pathlib import Path
import json

FIELDS = {'task_run_id', 'context_generation', 'worktree_id',
          'expected_worktree_sha256', 'expected_binding_revision', 'budget'}
PREFIX = 'pm_native_binding_v1:'


def domain(meta, owner, worktree):
    return {'project_id': meta['pm_project_id'], 'store_epoch': meta['pm_store_epoch'],
            'host_session_key': owner['host_session_key'], 'agent_id': owner['agent_id'],
            'worktree_id': worktree['worktree_id'], 'canonical_root': worktree['canonical_root']}


def session_folder(conn, cwd, started=None):
    """6.6.3: the folder a hook routes by (still an exact registered worktree root).

    Claude Code's hook `cwd` follows every `cd` its shell makes, into a subfolder or
    even into another project, while CLAUDE_PROJECT_DIR (`started`, passed only for
    Claude Code) stays at the folder the session started in. When that folder is an
    active registered worktree root of this store, every hook of the session routes
    by it, so one chat never splits across folders or projects. Otherwise, and for
    every other host, the hook's own `cwd` is used exactly as before.
    """
    if isinstance(started, str) and started and Path(started).is_absolute():
        root = str(Path(started).resolve())
        if conn.execute('SELECT 1 FROM pm_worktrees WHERE canonical_root=? AND active=1', (root,)).fetchone():
            return root
    return cwd


def resolve(core, module, conn, meta, owner, cwd, explicit_run=None, *, inspection=False):
    """No task enumeration or most-recent fallback. Validate the single saved route."""
    module.expect(isinstance(cwd, str) and bool(cwd), 'IDENTITY_REQUIRED', 'Hook worktree observation is missing.')
    owner = {k:owner[k] for k in ('host_session_key','agent_id')}
    root = str(Path(cwd).resolve())
    trees = conn.execute('SELECT * FROM pm_worktrees WHERE canonical_root=? AND active=1', (root,)).fetchall()
    module.expect(len(trees) == 1, 'SCOPE_MISMATCH', 'Hook cwd must identify exactly one registered worktree root.')
    tree = dict(trees[0]); scope = domain(meta, owner, tree)
    key = PREFIX + module.digest(scope)
    raw = meta.get(key)
    module.expect(raw is not None, 'IDENTITY_REQUIRED', 'No explicit hook binding; call task_bind for this chat/agent/worktree.')
    binding = module.strict_loads(raw)
    module.expect(type(binding) is dict and set(binding)=={'format','scope','task_run_id','worktree_sha256','revision','receipt_id'} and
                  type(binding['revision']) is int and binding['revision']>0 and type(binding['format']) is int and binding['format']==1,
                  'RECOVERY_REQUIRED','Malformed hook binding; explicit recovery is required.')
    module.expect(binding.get('scope') == scope and (inspection or binding.get('worktree_sha256') == core._worktree_fingerprint(tree)),
                  'REBASE_REQUIRED', 'Hook binding worktree or epoch changed; explicitly bind again.')
    module.expect(explicit_run is None or explicit_run == binding['task_run_id'], 'OWNER_MISMATCH',
                  'Explicit task hint conflicts with the persisted hook binding.')
    row = conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?', (binding['task_run_id'],)).fetchone()
    module.expect(row is not None and row['host_session_key'] == owner['host_session_key'] and
                  row['agent_id'] == owner['agent_id'] and row['worktree_id'] == tree['worktree_id'] and
                  (inspection or row['status'] in ('active', 'paused')), 'OWNER_MISMATCH', 'Bound hook task is closed, absent or foreign.')
    receipt = conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?', (binding['receipt_id'],)).fetchone()
    module.expect(receipt is not None and receipt['operation_type'] == 'task_bind' and
                  receipt['store_epoch'] == scope['store_epoch'] and receipt['task_run_id'] == row['task_run_id'] and
                  receipt['owner_key'] == module.digest(owner), 'RECOVERY_REQUIRED', 'Hook binding receipt is unavailable.')
    saved = module.strict_loads(receipt['result_json'])
    module.expect(saved.get('hook_binding') == binding, 'RECOVERY_REQUIRED', 'Hook binding does not match its committed receipt.')
    return dict(row), binding


def control_class(request_module):
    class BindingControl(request_module.RequestControl):
        def validate(self):
            for key in ('project_id','store_epoch','host_session_key','agent_id','task_run_id','worktree_id'):
                self.f._privacy_identifier(self.r.get(key),key)
            if self.f.operation!='task_binding_status':self.v.uuid_field(self.r.get('operation_id'),'operation_id')
            self._int(self.r.get('context_generation'),'context_generation')
            if self.f.operation!='task_binding_status':self._int(self.r.get('expected_binding_revision'),'expected_binding_revision')
            self.need(isinstance(self.r.get('expected_worktree_sha256'),str) and len(self.r['expected_worktree_sha256'])==64,
                      'SCOPE_MISMATCH','Exact observed worktree fingerprint required.')
            self.limit=self.r.get('budget',{}).get('max_bytes',16000 if self.f.operation=='task_binding_status' else 65536)
            self.v.integer(self.limit,2048,65536,'budget.max_bytes')

        def invoke(self,response):
            self.validate()
            if self.f.operation=='task_binding_status':
                with self.c.connection(maintenance=True) as conn:
                    meta=self.f._store_check(conn);task=self._task(conn)
                    self.need(task['worktree_id']==self.r['worktree_id'],'SCOPE_MISMATCH','Status worktree differs from this task.')
                    tree=conn.execute('SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1',(self.r['worktree_id'],)).fetchone()
                    self.need(tree is not None,'SCOPE_MISMATCH','Worktree is not registered.')
                    self.need(self.c._worktree_fingerprint(tree)==self.r['expected_worktree_sha256'],'REBASE_REQUIRED','Worktree observation changed.')
                    key=PREFIX+self.v.digest(domain(meta,self.r,dict(tree)));raw=meta.get(key)
                    binding=self.v.strict_loads(raw) if raw else None
                    usable=False
                    if binding:
                        prior,_=resolve(self.c,self.v,conn,meta,self.r,tree['canonical_root'],inspection=True)
                        usable=prior['status'] in ('active','paused') and binding['worktree_sha256']==self.c._worktree_fingerprint(tree)
                    response['data'].update(hook_binding=binding,hook_binding_revision=binding['revision'] if binding else 0,
                                            task_run_id=task['task_run_id'],route_usable=usable,
                                            rebind_required=bool(binding) and not usable)
                    response['status']='hook_binding_status'
                return response
            with self.f._owner_guard():
                with self.c.connection(maintenance=True) as conn:
                    self.f._store_check(conn)
                    if self._replay(conn):return response
                with self.c._coordinate(task_id=self.r['task_run_id'],worktree_id=self.r['worktree_id']):
                    try:
                        with self.c.connection(write=True,semantic=True,maintenance=True,publish_unchanged=False) as conn:
                            meta=self.f._store_check(conn)
                            if self._replay(conn):return response
                            task=self._task(conn)
                            self.need(task['context_generation']==self.r['context_generation'] and task['status'] in ('active','paused'),
                                      'REBASE_REQUIRED','Task generation or lifecycle changed.')
                            tree=conn.execute('SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1',(self.r['worktree_id'],)).fetchone()
                            self.need(tree is not None and tree['project_id']==self.r['project_id'] and task['worktree_id']==tree['worktree_id'],
                                      'SCOPE_MISMATCH','Explicit task and worktree differ.')
                            tree=dict(tree);root=Path(tree['canonical_root'])
                            self.need(root.is_dir() and root.resolve()==root and any(root==p or p in root.parents for p in self.c.allowed_roots),
                                      'SCOPE_MISMATCH','Worktree is unavailable or outside allowed roots.')
                            fingerprint=self.c._worktree_fingerprint(tree)
                            self.need(fingerprint==self.r['expected_worktree_sha256'] and
                                      meta.get('pm_run_worktree_'+self.v.digest(task['task_run_id']))==fingerprint,
                                      'REBASE_REQUIRED','Task/worktree observation changed.')
                            scope=domain(meta,self.r,tree);key=PREFIX+self.v.digest(scope)
                            previous=self.v.strict_loads(meta[key]) if key in meta else None
                            revision=previous['revision'] if previous else 0
                            self.need(revision==self.r['expected_binding_revision'],'STALE_REQUEST','Hook binding changed; inspect the exact binding revision.')
                            conn.pm_authorized=True
                            binding={'format':1,'scope':scope,'task_run_id':task['task_run_id'],
                                     'worktree_sha256':fingerprint,'revision':revision+1}
                            result={'hook_binding':binding,'mutation_ready':False,'current_input_confirmed':False}
                            receipt=self._store_receipt(conn,result,{'project_id':self.r['project_id'],'owner':self.f._owner(),'binding_scope':scope})
                            binding['receipt_id']=receipt
                            self.v.set_meta(conn,key,self.v.canonical(binding))
                            conn.execute('UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(self.v.canonical(result),receipt))
                            self.result=result;self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt,)).fetchone())
                            self._check_response_budget(self.tentative_receipt,None)
                            self.c.fault('v621_binding_before_commit',task_run_id=task['task_run_id'])
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed' and self.tentative_receipt:self.receipt=self.tentative_receipt
                        raise
                    else:self.receipt=self.tentative_receipt
            return response

        def decorate(self,response,error=None):
            response=super().decorate(response,error)
            if self.receipt:
                response['data'].update(json.loads(self.receipt['result_json']))
                response['status']='hook_binding_committed' if error is None else 'hook_binding_committed_observation_failed'
            response['data'].update(current_input_confirmed=False,mutation_ready=False)
            return response
    return BindingControl
