# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""M2 checkpoint 04: reservations and evidenced progress, never effect dispatch.

The only trust boundary added is an embedding application's immutable mapping
``Core.action_evidence_registry``. It is NOT populated from a model request. No
native adapter is registered here; tests supply synthetic independent witnesses.
"""
from __future__ import annotations
import contextlib
import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import uuid

OPERATIONS = {'request_plan_action', 'request_progress'}
BASE = {'task_run_id','context_generation','task_fence','active_request_ref','budget'}
FIELDS = {'request_plan_action': BASE | {'action','action_sha256'},
          'request_progress': BASE | {'progress','action_observations'}}
MAX_ACTIONS, MAX_OBSERVATIONS, MAX_ARTIFACT_BYTES = 64, 16, 262144


def control_class(request_module):
    class ActionControl(request_module.RequestControl):
        def __init__(self, foundation):
            super().__init__(foundation)
            self.files = {}
            self.prepared_external = {}
            self.applicable = False
            self.duplicate_slot = False
            self.action_history_refused = False
            self.prepared_head = None

        def _sha(self, value, field):
            self.need(isinstance(value,str) and re.fullmatch(r'[0-9a-f]{64}',value),
                      'VALIDATION_ERROR',field+' must be an exact SHA-256.')
            return value

        def _action_id(self, value):
            self.need(isinstance(value,str) and value.startswith('ACT-'),'VALIDATION_ERROR','Canonical ACT UUID required.')
            self.v.uuid_field(value[4:],'action_id')
            self.need(value=='ACT-'+str(uuid.UUID(value[4:])), 'VALIDATION_ERROR','Noncanonical action ID.')
            return value

        def _ids(self, value, field, *, minimum=0, maximum=32):
            self.need(isinstance(value,list) and minimum<=len(value)<=maximum and
                      all(isinstance(x,str) for x in value) and len(set(value))==len(value),
                      'VALIDATION_ERROR',field+' must be a bounded unique identifier list.')
            for x in value:self.f._privacy_identifier(x,field)
            return value

        def validate(self):
            for k in ('project_id','store_epoch','host_session_key','agent_id','task_run_id'):
                self.f._privacy_identifier(self.r.get(k),k)
            self.f._privacy_path(self.c.db)
            self.v.uuid_field(self.r.get('operation_id'),'operation_id')
            self._int(self.r.get('context_generation'),'context_generation')
            if self.r.get('task_fence') is not None:self._int(self.r['task_fence'],'task_fence',1)
            ref=self.r.get('active_request_ref')
            self.need(isinstance(ref,dict) and set(ref)=={'id','intent_revision','record_version','binding_revision','input_revision'},
                      'REQUEST_BINDING_REQUIRED','Exact active_request_ref required.')
            self._reqid(ref['id'])
            for k in ('intent_revision','record_version','binding_revision'):self._int(ref[k],k,1)
            self._int(ref['input_revision'],'input_revision')
            b=self.r.get('budget',{})
            self.need(isinstance(b,dict) and not(set(b)-{'max_bytes'}),'VALIDATION_ERROR','Unsupported budget.')
            self.limit=b.get('max_bytes',65536);self.v.integer(self.limit,2048,65536,'budget.max_bytes')
            self.need(len(self.v.canonical(self.r).encode())<=65536,'VALIDATION_ERROR','Bounded request exceeded.')
            if self.f.operation=='request_plan_action':
                a=self.r.get('action')
                self.need(isinstance(a,dict) and set(a)=={'action_id','action_type','output_refs','condition_refs',
                    'original_operation_id','external_key','may_external_effect','expected'},'VALIDATION_ERROR','Exact action reservation fields required.')
                self._action_id(a['action_id'])
                self.need(a['action_type'] in {'artifact','source_operation','external_operation'},'UNSUPPORTED_EVIDENCE','Unsupported action type.')
                self._ids(a['output_refs'],'output_refs',minimum=1);self._ids(a['condition_refs'],'condition_refs')
                external=a['action_type']=='external_operation'
                self.need(type(a['may_external_effect']) is bool and a['may_external_effect']==external,'VALIDATION_ERROR','External-effect declaration mismatch.')
                if external:
                    self.need(a['original_operation_id'] is None,'VALIDATION_ERROR','External reservation uses its stable external key.')
                    self.f._privacy_identifier(a['external_key'],'external_key')
                else:
                    self.v.uuid_field(a['original_operation_id'],'original_operation_id')
                    self.need(a['external_key'] is None,'VALIDATION_ERROR','Local reservation uses its original operation UUID.')
                    self.need(a['original_operation_id']!=self.r['operation_id'],'IDEMPOTENCY_KEY_REUSE','Reserve and future source/effect operation must differ.')
                e=a['expected']
                self.need(isinstance(e,dict) and set(e)=={'workflow_id','date_scope','scope','outputs'},'VALIDATION_ERROR','Explicit workflow/date/scope/output predicates required.')
                self._safe_json(a)
                # 6.6.6 (F18): when the caller leaves action_sha256 out, the engine computes it
                # (agents with no scripting runtime on the PATH could not); a supplied digest
                # must still match the exact action.
                if self.r.get('action_sha256') is None:self.r['action_sha256']=self.v.digest(a)
                self._sha(self.r.get('action_sha256'),'action_sha256')
                self.need(self.v.digest(a)==self.r['action_sha256'],'IDEMPOTENCY_KEY_REUSE','Action digest differs from exact request.')
            else:
                p=self.r.get('progress');obs=self.r.get('action_observations')
                self.need(isinstance(p,dict) and set(p)=={'completed_stages','remaining_stages','next_action'},'VALIDATION_ERROR','Progress cannot set lifecycle or invent completion.')
                self._ids(p['completed_stages'],'completed_stages');self._ids(p['remaining_stages'],'remaining_stages')
                self._text(p['next_action'],'next_action',2000)
                self.need(isinstance(obs,list) and len(obs)<=MAX_OBSERVATIONS,'VALIDATION_ERROR','Too many observations.')
                seen=set()
                for o in obs:
                    self.need(isinstance(o,dict) and set(o)=={'action_id','expected_observation_revision','state','evidence','reason'},'VALIDATION_ERROR','Unsupported action observation fields.')
                    self._action_id(o['action_id']);self.need(o['action_id'] not in seen,'VALIDATION_ERROR','Repeated action observation.');seen.add(o['action_id'])
                    self._int(o['expected_observation_revision'],'expected_observation_revision')
                    self.need(o['state'] in {'unknown','committed','verified','failed'},'UNSUPPORTED_EVIDENCE','Observation does not dispatch/cancel or complete the request.')
                    self._text(o['reason'],'observation reason',500)
                    self.need(isinstance(o['evidence'],list) and len(o['evidence'])<=32,'VALIDATION_ERROR','Invalid evidence list.')
                    self.need((o['state']=='unknown' and not o['evidence']) or (o['state']!='unknown' and bool(o['evidence'])),
                              'COMPLETION_EVIDENCE_INCOMPLETE','Unknown is not success; other outcomes require evidence.')
                    for e in o['evidence']:self._evidence_shape(e)

        def _evidence_shape(self,e):
            self.need(isinstance(e,dict),'VALIDATION_ERROR','Evidence must be typed.')
            typ=e.get('type')
            if typ=='artifact':
                self.need(not(set(e)-{'type','output_id','path','sha256','reuse_from'}) and {'output_id','path','sha256'}<=set(e),'VALIDATION_ERROR','Unknown artifact fields.')
                self._sha(e['sha256'],'artifact hash');self._relative(e['path'])
                if 'reuse_from' in e:
                    x=e['reuse_from'];self.need(isinstance(x,dict) and set(x)=={'active_request_id','intent_revision','action_id','payload_sha256'},'VALIDATION_ERROR','Explicit source action required for reuse.')
                    self._reqid(x['active_request_id']);self._action_id(x['action_id']);self._int(x['intent_revision'],'intent_revision',1);self._sha(x['payload_sha256'],'reservation hash')
            elif typ=='external_witness':
                self.need(set(e)=={'type','output_id','verifier_id','witness_id','witness_sha256'},'VALIDATION_ERROR','Exact independent witness reference required.')
                self.f._privacy_identifier(e['verifier_id'],'verifier_id');self.f._privacy_identifier(e['witness_id'],'witness_id');self._sha(e['witness_sha256'],'witness hash')
            elif typ=='source_receipt':
                self.need(set(e)=={'type','output_id','receipt_id','original_operation_id','records','source_manifest_sha256'},'VALIDATION_ERROR','Exact atomic source evidence required.')
                self.f._privacy_identifier(e['receipt_id'],'receipt_id');self.v.uuid_field(e['original_operation_id'],'original_operation_id')
                self._sha(e['source_manifest_sha256'],'source manifest')
                self.need(isinstance(e['records'],list) and 1<=len(e['records'])<=64,'VALIDATION_ERROR','Bounded source references required.')
                self.need(all(isinstance(r,dict) and {'kind','id','version'}<=set(r) for r in e['records']),'VALIDATION_ERROR','Exact source identities required.')
                self.c._refs([{k:r[k] for k in ('kind','id','version')} for r in e['records']])
            elif typ in {'source_record','action_observation'}:
                self.f.fail('EVIDENCE_TYPE_UNAVAILABLE','Use the original atomic source receipt or explicit delegated action binding; an isolated record or observation is insufficient.')
            else:self.f.fail('UNSUPPORTED_EVIDENCE','Unregistered evidence type.')
            self.f._privacy_identifier(e.get('output_id'),'output_id')

        def _relative(self,value):
            self.need(isinstance(value,str) and value and len(value)<=1024,'VALIDATION_ERROR','Bounded relative artifact path required.')
            self.f._privacy_path(value)
            p=PurePosixPath(value)
            self.need(not p.is_absolute() and '..' not in p.parts and '.' not in p.parts and '\\' not in value and ':' not in value,
                      'SCOPE_MISMATCH','Artifact path must be a canonical relative path.')
            self.need(p.as_posix()==value and 'project_memory' not in p.parts,'SCOPE_MISMATCH','No internal-memory evidence or noncanonical paths.')
            return p

        def _current(self,conn,*,mutable=True):
            task=self._task(conn,mutable=mutable);bindings=self._bindings(conn)
            self.need(not self._pending_rows(conn),'REQUEST_CAPTURE_PENDING','Newer observed input has unresolved meaning.')
            target,payload=self._target(conn,bindings,task)
            body=payload['content']['request']
            self.need(task['request_mode']=='enforced' and task['status']=='active','REQUEST_BINDING_REQUIRED','Active enforced task required.')
            self.need(target['selected']==1 and target['binding_state']=='active','STALE_REQUEST','Request must be explicitly active and selected.')
            self.need(body['lifecycle']=='active','REQUEST_'+body['lifecycle'].upper(),'Paused/cancelled/superseded requests cannot acquire current-work progress.')
            self.need(body['active_request_id']==target['active_request_id'] and payload['provenance']['current_run']==task['task_run_id'],
                      'OWNER_MISMATCH','Delegated request actions are not supported by this slice.')
            return task,target,payload

        def _applicability(self,conn):
            try:
                t=self._task(conn);rows=self._bindings(conn);ref=json.loads(self.receipt['validation_manifest_json'])['active_request_ref']
                b=next(x for x in rows if x['active_request_id']==ref['id']);_,p=self.c._head(conn,'task',ref['id'])
                return bool(b['selected'] and b['binding_state']=='active' and p['content']['request']['lifecycle']=='active'
                    and p['content']['request']['intent_revision']==ref['intent_revision'] and b['binding_revision']==ref['binding_revision']
                    and t['input_revision']==ref['input_revision'] and t['context_generation']==json.loads(self.receipt['validation_manifest_json'])['context_generation']
                    and not self._pending_rows(conn) and not self.f._pending_for_owner())
            except Exception:return False

        def _replay(self,conn):
            # Authentication is deliberately separate from current action validity.
            # The parent checks owner/operation/content, task/epoch, project and
            # referenced immutable request revisions before retaining a receipt.
            try:
                result=super()._replay(conn)
                if result:
                    v=json.loads(self.receipt['validation_manifest_json'])
                    self.need(self._json_equal(v.get('active_request_ref'),self.r['active_request_ref']),'IDEMPOTENCY_KEY_REUSE','Stored request binding differs.')
            except Exception:
                # A partially checked or foreign row is not historical evidence.
                self.receipt=None;self.result=None;self.replayed=False
                raise
            if result:
                try:
                    for link in self.result.get('actions',[]):
                        row=self._action(conn,link['action_id'],request_id=v['active_request_ref']['id'])
                        self.need(row['payload_sha256']==link['payload_sha256'],'RECOVERY_REQUIRED','Historical reservation is missing or changed.')
                except Exception:
                    # An older writer may have genuinely committed a reservation
                    # now rejected by stricter validation. Keep that exact fact,
                    # but never make it permission for current work or repair it.
                    self.applicable=False
                    self.action_history_refused=True
                    raise
                self.applicable=self._applicability(conn)
            return result

        def _action(self,conn,aid,*,request_id=None):
            rid=request_id or self.r['active_request_ref']['id']
            row=self._one(conn,'SELECT * FROM pm_request_actions WHERE active_request_id=? AND action_id=?',(rid,aid))
            self.need(row is not None,'COMPLETION_EVIDENCE_INCOMPLETE','Exact action reservation is missing.')
            return authenticate_action(self,conn,dict(row),rid)

        def _action_values(self,conn,aid,*,request_id=None):
            rid=request_id or self.r['active_request_ref']['id']
            row=self._one(conn,'SELECT * FROM pm_request_actions WHERE active_request_id=? AND action_id=?',(rid,aid))
            self.need(row is not None,'COMPLETION_EVIDENCE_INCOMPLETE','Exact action reservation is missing.')
            return _authenticate_action_values(self,conn,dict(row),rid)

        def _reservation(self,task,payload):
            a=copy.deepcopy(self.r['action']);b=payload['content']['request'];expected=a['expected']
            self.need(self._json_equal(expected, {**expected,'workflow_id':b['workflow_id'],'date_scope':b['date_scope'],'scope':b['scope']}),
                      'STALE_REQUEST','Expected workflow/date/scope must equal captured intent.')
            # 8.0.1: a tidy-up pass's own output needs no declaration, and only that pass's planned batch may
            # reserve it (checked in _prepare, outside the durable transaction).
            self.need((set(a['output_refs'])<=set(b['required_outputs']) or getattr(self,'tidy_batch_action',False))
                      and set(expected['outputs'])==set(a['output_refs']),
                      'COMPLETION_EVIDENCE_INCOMPLETE','Declared output IDs required.')
            conditions={x['condition_id']:x for x in b['completion_conditions']}
            self.need(set(a['condition_refs'])<=set(conditions),'COMPLETION_EVIDENCE_INCOMPLETE','Unknown condition reference.')
            self.need(all(conditions[c].get('output_id') in (None,*a['output_refs']) for c in a['condition_refs']),
                      'COMPLETION_EVIDENCE_INCOMPLETE','Condition belongs to another output.')
            for oid in a['output_refs']:
                pred=expected['outputs'][oid];self.need(isinstance(pred,dict),'VALIDATION_ERROR','Expected output predicates must be an object.')
                for k in pred:self.f._privacy_identifier(k,'predicate')
                relevant=[x for x in conditions.values() if x.get('output_id')==oid]
                self.need(all(x['condition_id'] in a['condition_refs'] for x in relevant),'COMPLETION_EVIDENCE_INCOMPLETE','Do not omit an output condition.')
                for cond in relevant:
                    if cond['validator']=='manifest_fields_equal':
                        self.need(all(k in pred and self._json_equal(pred[k],v) for k,v in cond['expected'].items()),'COMPLETION_EVIDENCE_INCOMPLETE','Action cannot weaken captured predicates.')
            core={'project_id':self.r['project_id'],'store_epoch':self.r['store_epoch'],'task_run_id':task['task_run_id'],
                'owner_key':self.f._owner(),'active_request_id':b['active_request_id'],'creating_intent_revision':b['intent_revision'],'action':a,
                'captured_conditions':[copy.deepcopy(conditions[cid]) for cid in a['condition_refs']]}
            return {**core,'semantic_sha256':self.v.digest(core),'creating_request_ref':copy.deepcopy(self.r['active_request_ref']),
                    'creating_context_generation':self.r['context_generation'],'external_action_authorized':False}

        def _record_result(self,conn,result,payload,*,reservation=None,observations=None):
            validation={'project_id':self.r['project_id'],'owner':self.f._owner(),'active_request_ref':copy.deepcopy(self.r['active_request_ref']),
              'context_generation':self.r['context_generation'],'task_fence':self.r.get('task_fence'),
              'workflow_id':payload['content']['request']['workflow_id'],'source_integration':False,'business_write_authorized':False}
            receipt=self._store_receipt(conn,result,validation)
            if reservation is not None:
                reservation['reservation_receipt_id']=receipt  # Outside the immutable reservation object.
            self.c._event(conn,receipt,0,self.f.operation,'task',payload['id'],payload['version'],after=payload['scope'],
                          extra={'active_request_id':payload['id'],'action_ids':[x['action_id'] for x in result['actions']]})
            return receipt

        def _reserve(self,conn,task,binding,payload):
            immutable=self._reservation(task,payload);a=immutable['action'];aid=a['action_id'];rid=payload['id']
            old=conn.execute('SELECT * FROM pm_request_actions WHERE active_request_id=? AND action_id=?',(rid,aid)).fetchone()
            if old is not None:
                row=self._action(conn,aid);self.need(row['request_sha256']==immutable['semantic_sha256'],'IDEMPOTENCY_KEY_REUSE','Action slot belongs to a different intent/effect.')
                evidence=json.loads(row['evidence_json']);receipt=conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(evidence['reservation_receipt_id'],)).fetchone()
                self.need(receipt is not None and receipt['owner_key']==self.f._owner() and receipt['operation_type']=='request_plan_action'
                          and receipt['store_epoch']==self.r['store_epoch'] and receipt['task_run_id']==task['task_run_id'],
                          'RECOVERY_REQUIRED','Original reservation receipt unavailable.')
                self.receipt=dict(receipt);self.result=json.loads(receipt['result_json']);self.replayed=True;self.duplicate_slot=True
                self.need(any(x['action_id']==aid and x['payload_sha256']==row['payload_sha256'] for x in self.result['actions']),
                          'RECOVERY_REQUIRED','Reservation result does not bind the slot.')
                self.applicable=self._applicability(conn);return
            count=conn.execute('SELECT count(*) FROM pm_request_actions WHERE active_request_id=?',(rid,)).fetchone()[0]
            self.need(count<MAX_ACTIONS,'CONTEXT_INCOMPLETE','Bounded action capacity reached.')
            op=a['original_operation_id'];key=a['external_key']
            collision=conn.execute('SELECT 1 FROM pm_request_actions WHERE store_epoch=? AND ((operation_id=? AND ? IS NOT NULL) OR (external_key=? AND ? IS NOT NULL))',
                                  (self.r['store_epoch'],op,op,key,key)).fetchone()
            self.need(collision is None,'IDEMPOTENCY_KEY_REUSE','Original effect identity is already reserved; do not resend under another slot.')
            if op is not None:
                self.need(conn.execute('SELECT 1 FROM pm_commits WHERE operation_id=? AND store_epoch=?',(op,self.r['store_epoch'])).fetchone() is None,
                          'IDEMPOTENCY_KEY_REUSE','Cannot reserve an already committed operation as a future effect.')
            sha=self.v.digest(immutable)
            result={'actions':[{'action_id':aid,'payload_sha256':sha,'observation_revision':0,'state':'planned'}],
                'active_request_ref':copy.deepcopy(self.r['active_request_ref']),'changed_requests':[],
                'reservation_only':True,'effect_executed':False,'completion_state':'unverified','follow_up':{'job_ids':[],'state':'not_required'}}
            data={'reservation':immutable,'current_evidence':[],'last_reason':None}
            receipt=self._record_result(conn,result,payload,reservation=data)
            self.c._insert(conn,'pm_request_actions',{'active_request_id':rid,'action_id':aid,'intent_revision':immutable['creating_intent_revision'],
                'output_refs_json':self.v.canonical(a['output_refs']),'condition_refs_json':self.v.canonical(a['condition_refs']),
                'action_type':a['action_type'],'request_sha256':immutable['semantic_sha256'],'operation_id':op,'external_key':key,
                'project_id':self.r['project_id'],'store_epoch':self.r['store_epoch'],'task_run_id':task['task_run_id'],'state':'planned',
                'observation_revision':0,'evidence_json':self.v.canonical(data),'payload_sha256':sha,'last_observation_operation':None})
            self.c.fault('m2_action_reserved',action_id=aid)
            self.result=result;self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt,)).fetchone())
            self._check_response_budget(self.tentative_receipt,None)

        def _file_path(self,root,relative):
            p=Path(root).joinpath(*self._relative(relative).parts)
            prefixes=getattr(self,'artifact_scope',{}).get('path_prefixes',[])
            self.need(not prefixes or any(p==Path(root)/q or Path(root)/q in p.parents for q in prefixes),
                      'SCOPE_MISMATCH','Artifact is outside this task scope.')
            self.need(p==p.resolve() and Path(root) in p.parents,'SCOPE_MISMATCH','No escaping or symbolic artifact paths.')
            for n in [p,*p.parents]:
                self.need(not n.is_symlink(),'SCOPE_MISMATCH','Artifact path has a symbolic component.')
                if n==Path(root):break
            return p

        def _signature(self,st):return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)

        def _read_artifact(self,root,e):
            path=self._file_path(root,e['path']);self.c.remaining()
            if os.name=='nt':
                raw,signature=self.c.L._windows_fs().artifact_snapshot(path,MAX_ARTIFACT_BYTES)
            else:
                fd=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
                try:
                    before=os.fstat(fd);self.need(stat.S_ISREG(before.st_mode) and before.st_size<=MAX_ARTIFACT_BYTES,'COMPLETION_EVIDENCE_INCOMPLETE','Only bounded regular JSON artifacts are supported.')
                    with os.fdopen(fd,'rb',closefd=False) as f:raw=f.read(MAX_ARTIFACT_BYTES+1)
                    after=os.fstat(fd)
                finally:os.close(fd)
                self.need(self._signature(before)==self._signature(after) and len(raw)==before.st_size,'STALE_EVIDENCE','Artifact changed while reading.')
                signature=self._signature(after)
            self.need(hashlib.sha256(raw).hexdigest()==e['sha256'],'STALE_EVIDENCE','Artifact hash differs.')
            value=self.v.strict_loads(raw)
            self.need(isinstance(value.get('memory_action'),dict) and isinstance(value.get('content'),dict),'COMPLETION_EVIDENCE_INCOMPLETE','Artifact must carry exact action provenance and output fields.')
            self.need(set(value)=={'memory_action','content'},'VALIDATION_ERROR','Unknown artifact envelope fields.')
            self._safe_json(value['content']);self._safe_metadata(value['memory_action'])
            return {'path':path,'relative':e['path'],'signature':signature,'body':value,'sha256':e['sha256']}

        def _safe_metadata(self, value):
            self.need(isinstance(value,dict),'VALIDATION_ERROR','Object metadata required.')
            if 'intent_revision' in value:self._int(value['intent_revision'],'evidence intent_revision',1)
            for key,item in value.items():
                if key=='owner_key':self._sha(item,'owner_key')
                else:self._safe_json({key:item})

        def _prepare(self,task,actions):
            if self.f.operation=='request_plan_action':
                from memory_v801_tidy_up import reserved_for_batch
                self.tidy_batch_action=reserved_for_batch(self,self.r['action'])
            if self.f.operation!='request_progress':return
            with self.c.connection(maintenance=True) as conn:
                wt=conn.execute('SELECT * FROM pm_worktrees WHERE worktree_id=?',(task['worktree_id'],)).fetchone()
                self.need(wt is not None,'SCOPE_MISMATCH','Worktree missing.');root=wt['canonical_root']
            self.artifact_root=root
            self.artifact_scope=json.loads(task['scope_json'])
            for o in self.r['action_observations']:
                row=actions[o['action_id']];a=json.loads(row['evidence_json'])['reservation']['action']
                for e in o['evidence']:
                    if e['type']=='artifact':
                        self.need(a['action_type']=='artifact' and o['state']=='verified','UNSUPPORTED_EVIDENCE','Artifacts cannot prove an external effect or source commitment.')
                        self.files[(e['path'],e['sha256'])]=self._read_artifact(root,e)
                    elif e['type']=='external_witness':
                        self.need(a['action_type']=='external_operation','UNSUPPORTED_EVIDENCE','External witness requires an external reservation.')
                        registry=getattr(self.c,'action_evidence_registry',{})
                        registration=registry.get(e['verifier_id']) if isinstance(registry,dict) else None
                        self.need(isinstance(registration,dict) and set(registration)=={'source_sha256','witnesses'},'EVIDENCE_ADAPTER_UNAVAILABLE','No independent witness adapter is registered; leave effect unknown.')
                        self._sha(registration['source_sha256'],'verifier source hash')
                        w=registration['witnesses'].get(e['witness_id'])
                        self.need(isinstance(w,dict) and self.v.digest(w)==e['witness_sha256'],'COMPLETION_EVIDENCE_INCOMPLETE','Independent witness missing or mismatched.')
                        self.need(len(registration['witnesses'])<=64 and len(self.v.canonical(registration).encode())<=65536,
                                  'CONTEXT_INCOMPLETE','Independent local witness registry exceeds bound.')
                        self.need(set(w)=={'witness_id','binding','external_key','outcome','outputs','result_sha256'},'VALIDATION_ERROR','Unknown witness fields.')
                        self._safe_metadata(w['binding']);self._safe_json({k:v for k,v in w.items() if k not in {'binding','result_sha256'}})
                        self._sha(w['result_sha256'],'result_sha256')
                        self.prepared_external[(e['verifier_id'],e['witness_id'])]={'witness':copy.deepcopy(w),'source_sha256':registration['source_sha256'],
                            'registry_snapshot_sha256':self.v.digest(registration),'identity':registration}
            self.source_effect_snapshot=self.v.load_module('pm62_action_sources','memory_v62_sources.py').prepare_effects(self)
            self.c.fault('m2_action_evidence_prepared')

        def _stable_artifact(self,obj):
            path=self._file_path(self.artifact_root,obj['relative']);self.c.remaining()
            if os.name=='nt':
                raw,signature=self.c.L._windows_fs().artifact_snapshot(path,MAX_ARTIFACT_BYTES)
                self.need(signature==obj['signature'] and hashlib.sha256(raw).hexdigest()==obj['sha256'],
                          'STALE_EVIDENCE','Prepared artifact changed before acceptance.')
            else:
                st=path.stat()
                self.need(stat.S_ISREG(st.st_mode) and self._signature(st)==obj['signature'],
                          'STALE_EVIDENCE','Prepared artifact changed before acceptance.')

        def _stable_files(self):
            for obj in self.files.values():self._stable_artifact(obj)
            for (vid,wid),item in self.prepared_external.items():
                # Local bounded identity check only; never call a provider/validator under a guard.
                reg=getattr(self.c,'action_evidence_registry',{}).get(vid)
                self.need(reg is item['identity'] and self.v.digest(reg)==item['registry_snapshot_sha256'],'STALE_EVIDENCE','Independent local witness registration changed.')

        def _proof(self,conn,row,e,state):
            reservation=json.loads(row['evidence_json'])['reservation'];a=reservation['action'];oid=e['output_id']
            self.need(oid in a['output_refs'],'COMPLETION_EVIDENCE_INCOMPLETE','Witness output is not reserved.')
            if e['type']=='source_receipt':
                self.need(a['action_type']=='source_operation' and state in {'committed','verified'},'UNSUPPORTED_EVIDENCE','Source evidence requires its reserved source action.')
                task=self._task(conn);binding,payload=self._target(conn,self._bindings(conn),task)
                inspected=self.v.load_module('pm62_action_sources','memory_v62_sources.py').inspect_bound_source(self,conn,task,binding,payload,row,e['receipt_id'],require_complete=state=='verified')
                receipt=self._one(conn,'SELECT * FROM pm_commits WHERE receipt_id=?', (e['receipt_id'],))
                vm=json.loads(receipt['validation_manifest_json'])
                identities={(r['kind'],r['id']) for r in vm['output_records'][oid]}
                expected={'type':'source_receipt','output_id':oid,'receipt_id':receipt['receipt_id'],'original_operation_id':receipt['operation_id'],
                          'records':[r for r in vm['source_manifest'] if (r['kind'],r['id']) in identities],'source_manifest_sha256':self.v.digest(vm['source_manifest'])}
                self.need(self._json_equal(e,expected) and inspected['applies_to_active_request'],'STALE_EVIDENCE','Source proof differs from original atomic binding.')
                return copy.deepcopy(expected)
            # User acceptance is independently checked at recovery/completion; an
            # artifact or external witness never grants it.
            supported={'artifact_verified','manifest_fields_equal','user_acceptance'} if e['type']=='artifact' else {'action_reconciled','manifest_fields_equal','user_acceptance'}
            self.need(all(c['validator'] in supported for c in reservation['captured_conditions'] if c.get('output_id') in (None,oid)),
                      'EVIDENCE_TYPE_UNAVAILABLE','A captured condition needs an unavailable independent validator.')
            origin=reservation;origin_action=a
            reuse=e.get('reuse_from')
            if reuse:
                other=self._action(conn,reuse['action_id'],request_id=reuse['active_request_id']);other_data=json.loads(other['evidence_json'])
                self.need(self._json_equal(other['intent_revision'],reuse['intent_revision']) and other['payload_sha256']==reuse['payload_sha256'] and other['state']=='verified',
                          'STALE_EVIDENCE','Explicit reused action is not verified under its exact original identity.')
                self.need(any(x.get('type')=='artifact' and x.get('sha256')==e['sha256'] and x.get('path')==e['path'] and x.get('output_id')==oid for x in other_data['current_evidence']),
                          'COMPLETION_EVIDENCE_INCOMPLETE','Prior action never recorded this exact artifact.')
                origin=other_data['reservation'];origin_action=origin['action']
            meta_expected={'project_id':row['project_id'],'store_epoch':row['store_epoch'],'task_run_id':row['task_run_id'],
                'owner_key':origin['owner_key'],'active_request_id':origin['active_request_id'],'intent_revision':origin['creating_intent_revision'],
                'action_id':origin_action['action_id'],'original_operation_id':origin_action['original_operation_id'],'workflow_id':a['expected']['workflow_id'],'output_id':oid,
                'date_scope':a['expected']['date_scope'],'scope':a['expected']['scope']}
            if e['type']=='artifact':
                obj=self.files[(e['path'],e['sha256'])];value=obj['body']
                self.need(self._json_equal(value['memory_action'],meta_expected),'COMPLETION_EVIDENCE_INCOMPLETE','Artifact owner/request/action/workflow/date/scope mismatch.')
                self.need(all(k in value['content'] and self._json_equal(value['content'][k],v) for k,v in a['expected']['outputs'][oid].items()),
                          'COMPLETION_EVIDENCE_INCOMPLETE','Artifact output conditions differ.')
                return {**copy.deepcopy(e),'evidence_scope':'current_request' if not reuse else 'explicit_reuse',
                        'checked_predicates_sha256':self.v.digest(a['expected']),'source_metadata_sha256':self.v.digest(value['memory_action'])}
            item=self.prepared_external[(e['verifier_id'],e['witness_id'])];w=item['witness']
            self.need(set(w)=={'witness_id','binding','external_key','outcome','outputs','result_sha256'},'COMPLETION_EVIDENCE_INCOMPLETE','Unknown independent witness shape.')
            self.need(w['witness_id']==e['witness_id'] and self._json_equal(w['binding'],meta_expected) and w['external_key']==row['external_key'] and w['outcome']==state,
                      'COMPLETION_EVIDENCE_INCOMPLETE','Witness does not authenticate this exact effect.')
            self._sha(w['result_sha256'],'external result hash')
            self.need(isinstance(w['outputs'],dict) and all(k in w['outputs'] and self._json_equal(w['outputs'][k],v) for k,v in a['expected']['outputs'][oid].items()),
                      'COMPLETION_EVIDENCE_INCOMPLETE','External result differs from reserved output.')
            return {**copy.deepcopy(e),'verifier_source_sha256':item['source_sha256'],'attested_observation':copy.deepcopy(w),
                    'evidence_scope':'current_request','external_action_authorized':False}

        def _progress(self,conn,task,binding,payload):
            body=payload['content']['request'];old_actions={}
            rows=conn.execute('SELECT action_id FROM pm_request_actions WHERE active_request_id=? ORDER BY action_id LIMIT 65',(payload['id'],)).fetchall()
            self.need(len(rows)<=MAX_ACTIONS,'CONTEXT_INCOMPLETE','Action inventory exceeds bound.')
            for r in rows:old_actions[r[0]]=self._action(conn,r[0])
            obs_changes=[];changed_links=[]
            for o in self.r['action_observations']:
                row=old_actions.get(o['action_id']);self.need(row is not None,'COMPLETION_EVIDENCE_INCOMPLETE','Unreserved action.')
                self.need(row['intent_revision']==body['intent_revision'],'STALE_REQUEST','Old creating intent cannot be edited into current work.')
                self.need(row['observation_revision']==o['expected_observation_revision'],'STALE_ACTION','Action observation changed.')
                self.need(row['state']!='cancelled','STALE_ACTION','Cancelled action cannot be revived.')
                proofs=[self._proof(conn,row,e,o['state']) for e in o['evidence']]
                self.need(len({e['output_id'] for e in proofs})==len(proofs),'COMPLETION_EVIDENCE_INCOMPLETE','Duplicate output witnesses.')
                if o['state'] in {'verified','committed','failed'}:
                    self.need({e['output_id'] for e in proofs}==set(json.loads(row['output_refs_json'])),'COMPLETION_EVIDENCE_INCOMPLETE','Complete reserved output witness set required.')
                data=json.loads(row['evidence_json']);data.update(current_evidence=proofs,last_reason=o['reason'])
                new_revision=row['observation_revision']+1
                conn.execute('UPDATE pm_request_actions SET state=?,observation_revision=?,evidence_json=?,last_observation_operation=? WHERE active_request_id=? AND action_id=? AND observation_revision=?',
                    (o['state'],new_revision,self.v.canonical(data),self.r['operation_id'],payload['id'],o['action_id'],o['expected_observation_revision']))
                row.update(state=o['state'],observation_revision=new_revision,evidence_json=self.v.canonical(data))
                obs_changes.append({'action_id':row['action_id'],'payload_sha256':row['payload_sha256'],'observation_revision':new_revision,
                                    'state':o['state'],'evidence':proofs,'reason':o['reason']})
                changed_links.append({k:row[k] for k in ('action_id','payload_sha256','observation_revision','state')})
                self.c.fault('m2_action_observation_written',action_id=row['action_id'])
            progress=copy.deepcopy(self.r['progress']);complete=set(progress['completed_stages']);remaining=set(progress['remaining_stages'])
            self.need(not complete&remaining and complete|remaining==set(body['required_outputs']),'VALIDATION_ERROR','Progress must account for each declared output exactly once.')
            # Completed stages in this call require freshly prepared evidence, never a
            # stale cached action label. Callers can reobserve existing artifacts.
            proved=set()
            for o in obs_changes:
                if o['state']=='verified':proved.update(e['output_id'] for e in o['evidence'])
            self.need(complete<=proved,'COMPLETION_EVIDENCE_INCOMPLETE','Completed stages need current independently checked evidence in this operation.')
            progress['action_ids']=sorted(old_actions)
            progress['evidence_refs']=[{'action_id':x['action_id'],'observation_revision':x['observation_revision'],'evidence_sha256':self.v.digest(x['evidence'])} for x in obs_changes]
            new=copy.deepcopy(payload);new['version']+=1;new['created_at']=self.c._timestamp()
            new['content']['request']['progress']=progress
            new['provenance']=copy.deepcopy(payload['provenance']);new['provenance']['progress_observation']={'operation_id':self.r['operation_id'],'actor':self.c._actor(),
                'active_request_ref':copy.deepcopy(self.r['active_request_ref']),'observations':obs_changes,'external_action_authorized':False}
            self.need(len(self.v.canonical(new['content']['request']).encode())<=request_module.MAX_REQUEST_BYTES,'CONTEXT_INCOMPLETE','Progress exceeds the preserved request bound.')
            self._write_payload(conn,new)
            result={'actions':changed_links,'active_request_ref':self._ref(binding,new,task['input_revision']),
                'changed_requests':[self._ref(binding,new,task['input_revision'])],'intent_revision_unchanged':True,
                'effect_executed':False,'completion_state':'unverified','progress_recorded':True,'follow_up':{'job_ids':[],'state':'pending'}}
            receipt=self._record_result(conn,result,new,observations=obs_changes)
            job=self.c._enqueue(conn,receipt,'projection_refresh',{'target':'INDEX.md'},{'revision':self.c.L._index_projection_state(conn)['source_revision']})
            result['follow_up']['job_ids']=[job];conn.execute('UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(self.v.canonical(result),receipt))
            self.result=result;self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt,)).fetchone())
            self._check_response_budget(self.tentative_receipt,None)
            self.c.fault('m2_progress_written',record_id=new['id'],version=new['version'])

        def invoke(self,response):
            self.validate()
            # Authenticate historical receipt before revisiting mutable evidence.
            with self.f._owner_guard():
                with self.c.connection(maintenance=True) as conn:
                    self._task(conn)
                    if self._replay(conn):
                        self.c.fault('m2_action_historical_receipt_authenticated');return response
                self._inspect_notices()
                with self.c.connection(maintenance=True) as conn:
                    task,binding,payload=self._current(conn)
                    self.prepared_head=self.v.digest(payload)
                    actions={o['action_id']:self._action(conn,o['action_id']) for o in self.r.get('action_observations',[])}
            self._prepare(task,actions)  # No owner/task/database guard during large reads.
            with self.f._owner_guard():
                self._inspect_notices()
                with self.c._coordinate(task_id=task['task_id'],worktree_id=task['worktree_id']):
                    try:
                        with self.c.connection(write=True,semantic=True,maintenance=True,publish_unchanged=False) as conn:
                            self.f._store_check(conn)
                            if self._replay(conn):return response
                            task,binding,payload=self._current(conn);conn.pm_authorized=True
                            self.need(self.v.digest(payload)==self.prepared_head,'STALE_REQUEST','Request changed during evidence preparation.')
                            self._stable_files()
                            if self.f.operation=='request_plan_action':self._reserve(conn,task,binding,payload)
                            else:self._progress(conn,task,binding,payload)
                            if not self.duplicate_slot:
                                self._stable_files();self.c._lease_check(conn,task);self.c._clock_check(conn)
                                self.c.fault('m2_action_before_commit')
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed' and self.tentative_receipt:self.receipt=self.tentative_receipt
                        raise
                    else:
                        if self.tentative_receipt:self.receipt=self.tentative_receipt
            self.applicable=True
            self.c.fault('m2_action_after_commit',receipt_id=self.receipt['receipt_id'])
            return response

        def decorate(self,response,error=None):
            response=super().decorate(response,error)
            if self.receipt is not None and not response['data'].get('persisted_operation_result_omitted'):
                response['data'].update(historical_operation_only=self.replayed,applies_to_active_request=self.applicable,
                    deduplicated_reservation=self.duplicate_slot,original_operation_id=self.receipt['operation_id'])
                response['status']='action_control_committed' if error is None else 'action_control_committed_observation_failed'
                if self.action_history_refused:
                    response['status']='action_control_committed_current_validation_failed'
                    response['data'].update(action_history_validation='refused',
                        current_action_authorized=False,applies_to_active_request=False)
            elif error is not None:response['status']='action_control_incomplete'
            response['data'].update(milestone_boundary='reservation_and_validated_progress_only',effect_executed=False,
                mutation_ready=False,request_recovery_available=False,completion_state='unverified',speed_enabled=False,
                source_action_atomic_integration=False,external_action_authorized=False)
            return self._bound(response)
    return ActionControl


def _tidy_action(action):
    """8.0.1: a reserved save of a tidy-up pass (its own output, which no request declares)."""
    from memory_v801_tidy_up import blocked_vectors_allowed
    return action.get('action_type')=='source_operation' and blocked_vectors_allowed(action)


def _stored_int(control, value, field, minimum=0):
    control.need(type(value) is int and minimum <= value <= 2**53,
                 'RECOVERY_REQUIRED','Stored '+field+' must retain its exact integer type/range.')


def authenticate_action(control, conn, a, request_id):
    """Preserve the public row-only authentication return contract."""
    return _authenticate_action_values(control, conn, a, request_id, owned_result=False)[0]


def _authenticate_action_values(control, conn, a, request_id, *, owned_result=True):
    """Read-only identity authentication shared by all action readers.

    The index is an acceleration structure, not authority for creating intent.
    Validate the immutable reservation, its receipt, and observation history
    before reporting current applicability. Never repair a damaged row here.
    """
    try:
        inputs=control.v.phase_inputs(conn)
        visit=inputs.operands(('action-strict-object',_authenticate_action_values.__code__),a['evidence_json'],control.v.strict_loads, share_document=True) if inputs is not None else contextlib.nullcontext(None)
        with visit as operands:
            data=operands.value() if operands is not None else control.v.strict_loads(a['evidence_json']);b=data.get('reservation')
            control.need(isinstance(b,dict) and (operands.facet(('reservation-digest',control.v.digest),lambda:control.v.digest(b)) if operands is not None else control.v.digest(b))==a['payload_sha256'],
                         'RECOVERY_REQUIRED','Immutable action payload hash mismatch.')
            fields={'project_id','store_epoch','task_run_id','owner_key','active_request_id','creating_intent_revision',
                    'action','captured_conditions','semantic_sha256','creating_request_ref','creating_context_generation','external_action_authorized'}
            control.need(set(operands.facet(('reservation-fields',),lambda:tuple(b)))==fields if operands is not None else set(b)==fields,'RECOVERY_REQUIRED','Incomplete original reservation.')
            core={k:b[k] for k in fields-{'semantic_sha256','creating_request_ref','creating_context_generation','external_action_authorized'}}
            control.need((operands.facet(('semantic-digest',control.v.digest),lambda:control.v.digest(core)) if operands is not None else control.v.digest(core))==b['semantic_sha256'],'RECOVERY_REQUIRED','Original semantic reservation hash mismatch.')
            transfer=control.v.load_module('pm62_action_transfer','memory_v62_transfer.py')
            control.need(a['project_id']==control.r['project_id'] and a['store_epoch']==control.r['store_epoch'] and
                         transfer.is_authorized_origin(control,conn,request_id,b['owner_key'],a['task_run_id']),
                         'OWNER_MISMATCH','Foreign action reservation.')
            for field,minimum in [('intent_revision',1),('observation_revision',0)]:_stored_int(control,a[field],field,minimum)
            _stored_int(control,b['creating_intent_revision'],'creating intent',1)
            _stored_int(control,b['creating_context_generation'],'creating context')
            ref=b['creating_request_ref']
            control.need(isinstance(ref,dict) and set(ref)=={'id','intent_revision','record_version','binding_revision','input_revision'},
                         'RECOVERY_REQUIRED','Original request binding is incomplete.')
            for field,minimum in [('intent_revision',1),('record_version',1),('binding_revision',1),('input_revision',0)]:_stored_int(control,ref[field],field,minimum)
            control.need(ref['id']==request_id==b['active_request_id'] and ref['intent_revision']==b['creating_intent_revision']
                         and b['external_action_authorized'] is False,'RECOVERY_REQUIRED','Original creating request differs.')
            expected={'project_id':b['project_id'],'store_epoch':b['store_epoch'],'task_run_id':b['task_run_id'],
                'active_request_id':b['active_request_id'],'action_id':b['action']['action_id'],
                'intent_revision':b['creating_intent_revision'],'action_type':b['action']['action_type'],
                'operation_id':b['action']['original_operation_id'],'external_key':b['action']['external_key'],
                'request_sha256':b['semantic_sha256'],'output_refs_json':(operands.facet(('output-refs-json',control.v.canonical),lambda:control.v.canonical(b['action']['output_refs'])) if operands is not None else control.v.canonical(b['action']['output_refs'])),
                'condition_refs_json':(operands.facet(('condition-refs-json',control.v.canonical),lambda:control.v.canonical(b['action']['condition_refs'])) if operands is not None else control.v.canonical(b['action']['condition_refs']))}
            control.need(all(control._json_equal(a[k],v) for k,v in expected.items()),
                         'RECOVERY_REQUIRED','Indexed action identity differs from immutable payload.')
            # A pre-correction reservation may have been admitted by Python's
            # bool/number equality. Recheck its preserved creating revision rather
            # than treating a matching digest as semantic permission. Do not rewrite it.
            _,original=control.c._head_readonly(conn,'task',request_id,ref['record_version'])
            control.need(original is not None,'RECOVERY_REQUIRED','Original request revision is missing.')
            body=original['content']['request'];_stored_int(control,body['intent_revision'],'original request intent',1)
            control.need(body['active_request_id']==request_id and body['intent_revision']==b['creating_intent_revision']
                         and original['provenance']['project_id']==b['project_id'] and original['provenance']['store_epoch']==b['store_epoch']
                         and (original['provenance']['creating_run']==b['task_run_id'] or transfer.is_authorized_origin(control,conn,request_id,b['owner_key'],b['task_run_id'])),
                         'RECOVERY_REQUIRED','Original request provenance differs from reservation.')
            action=b['action'];expected=action['expected']
            control.need(all(control._json_equal(expected[k],body[k]) for k in ('workflow_id','date_scope','scope')),
                         'RECOVERY_REQUIRED','Original request scope differs from reserved predicates.')
            conditions={x['condition_id']:x for x in body['completion_conditions']}
            control.need(control._json_equal(b['captured_conditions'],[conditions[k] for k in action['condition_refs']])
                         and (set(action['output_refs'])<=set(body['required_outputs']) or _tidy_action(action)) and set(expected['outputs'])==set(action['output_refs']),
                         'RECOVERY_REQUIRED','Original output/condition references differ.')
            for oid in action['output_refs']:
                pred=expected['outputs'][oid]
                for cond in body['completion_conditions']:
                    if cond.get('output_id')!=oid:continue
                    control.need(cond['condition_id'] in action['condition_refs'],'RECOVERY_REQUIRED','Reserved output omitted a captured condition.')
                    if cond['validator']=='manifest_fields_equal':
                        control.need(all(k in pred and control._json_equal(pred[k],v) for k,v in cond['expected'].items()),
                                     'RECOVERY_REQUIRED','Stored reservation weakened original typed predicates.')
            validate_observation(control,conn,a,data)
            # Row-only authentication discards evidence; do not materialize an
            # escaping copy that its caller will immediately throw away.
            return a,(operands.export() if operands is not None else data) if owned_result else None
    except (KeyError,TypeError,ValueError):
        control.f.fail('RECOVERY_REQUIRED','Action identity or immutable observation is malformed; no repair performed.')


def validate_observation(control,conn,a,data):
    """Cross-check mutable observation mirrors with their immutable revision/receipt."""
    transfer=control.v.load_module('pm62_observation_transfer','memory_v62_transfer.py')
    reservation=control._one(conn,'SELECT * FROM pm_commits WHERE receipt_id=?',(data.get('reservation_receipt_id'),))
    control.need(reservation is not None and reservation['operation_type']=='request_plan_action'
                 and transfer.is_authorized_origin(control,conn,a['active_request_id'],reservation['owner_key'],reservation['task_run_id'])
                 and reservation['task_run_id']==a['task_run_id']
                 and reservation['store_epoch']==a['store_epoch'],'RECOVERY_REQUIRED','Original reservation receipt is missing or foreign.')
    rr=control._json_owned(conn,reservation['result_json'],strict=False);vm=control._json_owned(conn,reservation['validation_manifest_json'],strict=False)
    _stored_int(control,vm.get('context_generation'),'receipt context')
    for k,v in vm.get('active_request_ref',{}).items():
        if k!='id':_stored_int(control,v,'receipt '+k,0 if k=='input_revision' else 1)
    for link in rr.get('actions',[]):_stored_int(control,link.get('observation_revision'),'reservation observation')
    initial={'action_id':a['action_id'],'payload_sha256':a['payload_sha256'],'observation_revision':0,'state':'planned'}
    control.need(any(control._json_equal(initial,x) for x in rr.get('actions',[])) and control._json_equal(vm.get('active_request_ref'),data['reservation']['creating_request_ref'])
                 and control._json_equal(vm.get('context_generation'),data['reservation']['creating_context_generation']),
                 'RECOVERY_REQUIRED','Reservation differs from its committed original receipt.')
    if a['observation_revision']==0:
        control.need(a['state']=='planned' and a['last_observation_operation'] is None and not data['current_evidence'],
                     'RECOVERY_REQUIRED','Unexpected unobserved action state.')
        return
    candidates=control._acquired_rows(conn,'SELECT * FROM pm_commits WHERE operation_id=?', (a['last_observation_operation'],))
    candidates=[r for r in candidates if transfer.is_authorized_origin(control,conn,a['active_request_id'],r['owner_key'],r['task_run_id'])]
    control.need(len(candidates)==1,'RECOVERY_REQUIRED','Action observation receipt ownership is ambiguous or unavailable.')
    receipt=candidates[0]
    control.need(receipt is not None and receipt['operation_type'] in {'request_progress','commit_memory','promote_task_checkpoint'} and transfer.is_authorized_origin(control,conn,a['active_request_id'],receipt['owner_key'],receipt['task_run_id'])
                 and receipt['store_epoch']==a['store_epoch'],'RECOVERY_REQUIRED','Action observation receipt is missing.')
    if receipt['operation_type'] in {'commit_memory','promote_task_checkpoint'}:
        vm=control._json_owned(conn,receipt['validation_manifest_json'],strict=False)
        control.need(vm.get('source_integration') is True and vm.get('action_id')==a['action_id']
            and vm.get('project_id')==a['project_id'] and vm.get('owner')==receipt['owner_key']
            and receipt['operation_id']==a['operation_id'] and a['state']=='committed',
            'RECOVERY_REQUIRED','Atomic source observation identity differs.')
        _,accepted=control.c._head_readonly(conn,'task',a['active_request_id'],vm['active_request_ref']['record_version'])
        control.need(accepted is not None and accepted['content']['request']['intent_revision']==a['intent_revision']
            and vm['active_request_ref']['id']==a['active_request_id'], 'RECOVERY_REQUIRED','Source acceptance intent differs.')
        manifest=vm.get('source_manifest');outputs=vm.get('output_records')
        control.need(isinstance(manifest,list) and isinstance(outputs,dict) and set(outputs)==set(json.loads(a['output_refs_json'])),
                     'RECOVERY_REQUIRED','Atomic source output map differs.')
        inputs=control.v.phase_inputs(conn)
        def manifest_digest():
            if inputs is None:return control.v.digest(manifest)
            with inputs.operands(('action-receipt-json',validate_observation.__code__),receipt['validation_manifest_json'],json.loads, share_document=True) as values:
                return values.facet(('source-manifest-digest',control.v.digest),lambda:control.v.digest(manifest))
        proofs=[]
        for oid,refs in sorted(outputs.items()):
            identities={(r['kind'],r['id']) for r in refs}
            proofs.append({'type':'source_receipt','output_id':oid,'receipt_id':receipt['receipt_id'],'original_operation_id':receipt['operation_id'],
                'records':[r for r in manifest if (r['kind'],r['id']) in identities],'source_manifest_sha256':manifest_digest()})
        control.need(control._json_equal(proofs,data['current_evidence']), 'RECOVERY_REQUIRED','Source observation evidence differs from committed manifest.')
    result=control._json_owned(conn,receipt['result_json'],strict=False)
    link={k:a[k] for k in ('action_id','payload_sha256','observation_revision','state')}
    control.need(any(control._json_equal(link,x) for x in result['actions']),'RECOVERY_REQUIRED','Action mirror disagrees with receipt.')
    refs=[r for r in result['changed_requests'] if r['id']==a['active_request_id']]
    control.need(len(refs)==1,'RECOVERY_REQUIRED','Progress revision reference missing.')
    for k,v in refs[0].items():
        if k!='id':_stored_int(control,v,'observation '+k,0 if k=='input_revision' else 1)
    for item in result['actions']:_stored_int(control,item.get('observation_revision'),'receipt observation')
    _,p=control.c._head_readonly(conn,'task',a['active_request_id'],refs[0]['record_version'])
    control.need(p is not None,'RECOVERY_REQUIRED','Immutable progress revision missing.')
    witnesses=p['provenance'].get('progress_observation',{}).get('observations',[])
    for item in witnesses:_stored_int(control,item.get('observation_revision'),'immutable observation')
    matches=[o for o in witnesses if o['action_id']==a['action_id'] and o['observation_revision']==a['observation_revision']]
    control.need(len(matches)==1 and matches[0]['state']==a['state'] and control._json_equal(matches[0]['evidence'],data['current_evidence'])
                 and matches[0]['reason']==data['last_reason'],'RECOVERY_REQUIRED','Action evidence mirror disagrees with immutable progress.')


def status_actions(control,conn,request_id,current_intent):
    """Bounded read-only inventory. Stored observations are historical, not revalidation."""
    rows=control._fixed_rows(conn,'SELECT * FROM pm_request_actions WHERE active_request_id=? ORDER BY action_id LIMIT 65',(request_id,))
    control.need(len(rows)<=MAX_ACTIONS,'CONTEXT_INCOMPLETE','Action inventory too large.')
    _stored_int(control,current_intent,'current request intent',1)
    result=[]
    for row in rows:
        a,d=_authenticate_action_values(control,conn,dict(row),request_id)
        b=d['reservation']
        result.append({'action_id':a['action_id'],'creating_intent_revision':a['intent_revision'],'observation_revision':a['observation_revision'],
            'state':a['state'],'reservation':b,'payload_sha256':a['payload_sha256'],
            'reservation_receipt_id':d['reservation_receipt_id'],'last_observation_operation':a['last_observation_operation'],
            'current_evidence':d['current_evidence'],'applies_to_current_intent':a['intent_revision']==current_intent,
            'evidence_freshness':'stored_historical_observation_not_revalidated','external_action_authorized':False})
    return result
