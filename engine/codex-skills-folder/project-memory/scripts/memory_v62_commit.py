# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""API-2 source commits bound atomically to an immutable reserved request action.

All business versions, events, the complete job contract, source receipt and
request/action observation share one durable transaction. Provider work runs only
after that transaction and never establishes request completion by itself.
"""
from __future__ import annotations

from memory_v65_features import feature_enabled
import contextlib
import copy
import json
import importlib.util
from pathlib import Path

OPERATIONS = {'commit_memory'}
FIELDS = {'commit_memory': {'task_run_id','context_generation','task_fence','active_request_ref',
    'action_id','expected_observation_revision','context_id','mutations','output_records',
    'dependencies','wait_for','continuity_update','budget'}}


def control_class(request_module, action_module=None):
    if action_module is None:
        # Standalone compatibility callers still load freshly observed source.
        path=Path(__file__).with_name('memory_v62_actions.py')
        spec=importlib.util.spec_from_file_location('pm62_commit_actions',path)
        action_module=importlib.util.module_from_spec(spec)
        exec(compile(path.read_bytes(),str(path),'exec',dont_inherit=True),action_module.__dict__)
    ActionControl = action_module.control_class(request_module)

    class CommitControl(ActionControl):
        def validate(self):
            # Share strict identity/ref validation without invoking the progress parser.
            for key in ('project_id','store_epoch','host_session_key','agent_id','task_run_id'):
                self.f._privacy_identifier(self.r.get(key),key)
            self.f._privacy_path(self.c.db)
            self.v.uuid_field(self.r.get('operation_id'),'operation_id')
            self._int(self.r.get('context_generation'),'context_generation')
            if self.r.get('task_fence') is not None:self._int(self.r['task_fence'],'task_fence',1)
            ref=self.r.get('active_request_ref')
            self.need(isinstance(ref,dict) and set(ref)=={'id','intent_revision','record_version','binding_revision','input_revision'},
                      'REQUEST_BINDING_REQUIRED','Exact current active_request_ref is required.')
            self._reqid(ref['id'])
            for key in ('intent_revision','record_version','binding_revision'):self._int(ref[key],key,1)
            self._int(ref['input_revision'],'input_revision')
            self._action_id(self.r.get('action_id'))
            self._int(self.r.get('expected_observation_revision'),'expected_observation_revision')
            self.v.identifier(self.r.get('context_id'),'context_id')
            budget=self.r.get('budget',{})
            self.need(isinstance(budget,dict) and not(set(budget)-{'max_bytes'}),'VALIDATION_ERROR','Unsupported budget.')
            # A complete source receipt (e.g. a consolidation promotion) must not be
            # refused for size by default; callers may still ask for less.
            self.limit=budget.get('max_bytes',65536);self.v.integer(self.limit,2048,65536,'budget.max_bytes')
            self.need(len(self.v.canonical(self.r).encode())<=65536,'VALIDATION_ERROR','Source request exceeds bound.')
            self.need(self.r.get('wait_for','saved') in {'saved','follow_up'},'VALIDATION_ERROR','Invalid wait_for.')
            outputs=self.r.get('output_records')
            self.need(isinstance(outputs,dict) and 1<=len(outputs)<=32,'VALIDATION_ERROR','Explicit bounded source/output relationships are required.')
            for oid,refs in outputs.items():
                self.f._privacy_identifier(oid,'output_id')
                self.need(isinstance(refs,list) and 1<=len(refs)<=64,'VALIDATION_ERROR','Each output needs bounded exact source identities.')
                seen=set()
                for ref in refs:
                    self.need(isinstance(ref,dict) and set(ref)=={'kind','id'},'VALIDATION_ERROR','Output records use exact kind/id pairs.')
                    self.v.identifier(ref['id'],'record id')
                    self.c._kind(ref['kind'])
                    key=(ref['kind'],ref['id']);self.need(key not in seen,'VALIDATION_ERROR','Duplicate output record.');seen.add(key)
            update=self.r.get('continuity_update',{})
            self.need(isinstance(update,dict) and not(set(update)-{'checkpoint','checkpoint_id'}) and len(update)<=1,
                      'VALIDATION_ERROR','Continuity update takes one checkpoint or checkpoint_id.')
            self.need(len(self.v.canonical(update).encode())<=65536,'VALIDATION_ERROR','Continuity update exceeds bound.')

        def _receipt_hash(self):
            # Waiting and response budgets do not change the source operation.
            return self.v.digest({'operation':self.f.operation,'request':{k:v for k,v in self.r.items()
                if k not in {'request_id','deadline_ms','budget','wait_for'}}})

        def _replay(self,conn):
            row=self._one(conn,'SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?', (self.f._owner(),self.r['operation_id']))
            self.lookup_complete=True
            if row is None:return None
            self.need(row['operation_type']==self.f.operation and row['request_sha256']==self._receipt_hash(),
                      'IDEMPOTENCY_KEY_REUSE','Operation UUID belongs to different source content.')
            self.need(row['task_run_id']==self.r['task_run_id'] and row['store_epoch']==self.r['store_epoch'],
                      'OWNER_MISMATCH','Source receipt belongs to a different run or epoch.')
            vm=self.v.strict_loads(row['validation_manifest_json']);result=self.v.strict_loads(row['result_json'])
            self.need(vm.get('project_id')==self.r['project_id'] and vm.get('owner')==self.f._owner()
                      and vm.get('action_id')==self.r['action_id'] and vm.get('source_integration') is True
                      and self._json_equal(vm.get('active_request_ref'),self.r['active_request_ref']),
                      'RECOVERY_REQUIRED','Source receipt identity is not authenticated.')
            self.need(isinstance(result,dict) and self._json_equal(result.get('records'),vm.get('source_manifest')),
                      'RECOVERY_REQUIRED','Source receipt and immutable manifest differ.')
            for ref in vm['source_manifest']:
                _,payload=self.c._head(conn,ref['kind'],ref['id'],ref['version'])
                self.need(payload is not None and self.v.digest(payload)==ref['payload_sha256'],
                          'RECOVERY_REQUIRED','Historical source revision is unavailable.')
            for ref in result.get('changed_requests',[]):
                _,payload=self.c._head(conn,'task',ref['id'],ref['record_version'])
                self.need(payload is not None and payload['provenance'].get('progress_observation',{}).get('operation_id')==row['operation_id'],
                          'RECOVERY_REQUIRED','Historical request observation is unavailable.')
            # Preserve known historical commitment if stricter action validation now
            # refuses current authority. No source/job/control row is changed on replay.
            self.receipt=dict(row);self.result=result;self.replayed=True
            try:
                self._action(conn,self.r['action_id'],request_id=self.r['active_request_ref']['id'])
                task=self._task(conn);bindings=self._bindings(conn)
                binding=next((b for b in bindings if b['active_request_id']==self.r['active_request_ref']['id']),None)
                _,payload=self.c._head(conn,'task',self.r['active_request_ref']['id'])
                current=self._ref(binding,payload,task['input_revision']) if binding and payload else {}
                self.applicable=bool(binding and binding['selected']==1 and binding['binding_state']=='active'
                    and payload['content']['request']['lifecycle']=='active' and not self._pending_rows(conn)
                    and all(current.get(k)==self.r['active_request_ref'][k] for k in ('id','intent_revision','binding_revision','input_revision')))
            except Exception:
                self.action_history_refused=True;self.applicable=False;raise
            return self.receipt

        def _configuration(self,initial=False):
            path=self.f._safe_path(self.c.directory/'config.yaml')
            self.need(path.is_file() and path.stat().st_size<=65536,'RECOVERY_REQUIRED','Bounded current configuration required.')
            sha=self.f._file_sha(path)
            if initial:
                self.c.interface=self.v.read_interface(path)
                self.c.embedding_config=self.c.L.embed_config(str(self.c.directory))
                self.need(self.f._file_sha(path)==sha,'STALE_DURING_PREPARE','Configuration changed while reading.')
                self.c.policy_hash=self.v.digest({k:v for k,v in self.c.interface.items() if k not in {'logging','context','jobs','runtime_attestation'}})
                self.config_sha=sha;self.provider=copy.deepcopy(self.c._provider_identity())
            else:
                self.need(sha==self.config_sha and self._json_equal(self.c._provider_identity(),self.provider),
                          'STALE_DURING_PREPARE','Configuration changed before source acceptance.')

        def _reserved(self,conn,task,payload):
            row,data=self._action_values(conn,self.r['action_id']);body=payload['content']['request']
            self.need(row['action_type']=='source_operation' and row['operation_id']==self.r['operation_id'],
                      'IDEMPOTENCY_KEY_REUSE','Source must use the exact reserved original operation UUID.')
            self.need(row['intent_revision']==body['intent_revision'],'STALE_REQUEST','Reserved action belongs to an earlier intent.')
            self.need(row['state'] in {'planned','unknown'} and row['observation_revision']==self.r['expected_observation_revision'],
                      'STALE_ACTION','Source action has another outcome; inspect its exact original operation.')
            a=data['reservation']['action']
            self.need(set(self.r['output_records'])==set(a['output_refs']),'COMPLETION_EVIDENCE_INCOMPLETE','Source must cover every reserved output exactly.')
            return row,data,a

        def _context(self,conn,task):
            ticket=self.c._ticket(conn,task,self.r['context_id'])
            ref=self.r['active_request_ref'];inputs=self.v.phase_inputs(conn)
            visit=inputs.operands(('context-strict-object',self._context.__func__.__code__),ticket['continuity_observation_json'],self.v.strict_loads, share_document=True) if inputs is not None else contextlib.nullcontext(None)
            with visit as values:
                if values is None:observation=self.v.strict_loads(ticket['continuity_observation_json'])
                else:
                    # Decode/strict-object refusal remains before the binding
                    # comparisons; keys are pure operands, never confirmation.
                    values.keys();observation=values
                delivery=observation.get('recovery_delivery')
                if delivery is not None:
                    from memory_v65_recovery_tag import require_delivered
                    require_delivered(self,{'recovery_delivery':delivery})
                self.need(ticket['active_request_id']==ref['id'] and ticket['intent_revision']==ref['intent_revision']
                          and ticket['input_revision']==ref['input_revision'] and ticket['request_binding_revision']==ref['binding_revision']
                          and observation.get('mutation_ready') is True and observation.get('recovery_complete') is True,
                          'REBASE_REQUIRED','Complete request-aware mutation context is required.')
                confirmation=observation.get('request_manifest',{}).get('input_confirmation',{})
                if confirmation.get('coverage')=='mcp_current_request':
                    self.need(getattr(self.c,'native_request_identity',None)==confirmation.get('native_identity')
                              and confirmation.get('native_identity') is not None,
                              'REBASE_REQUIRED','Prepare a fresh current-request context in this native chat turn.')
                elif confirmation.get('coverage') in {'cowork_standing_grant','claude_code_standing_grant','openclaw_standing_grant'}:
                    grants=self.v.load_module('pm651_standing_grant','memory_v651_standing_grant.py')
                    self.need(grants.require_active(self.c,confirmation),'REBASE_REQUIRED',
                              grants.off_message(confirmation['coverage']))
            return ticket

        def _prepared(self,conn,task):
            # Reuse the exact inherited per-item payload, approval, scope and CAS
            # validators. Controlled request records cannot be overwritten here.
            prepared=[];targets=set()
            from memory_v65_details_rule import unread,message,CODE
            observation=self.v.strict_loads(self.c._ticket(conn,task,self.r['context_id'],validate=False)['continuity_observation_json'])
            for item,approval in self.mutations:
                self.need(item.get('id') is not None,'VALIDATION_ERROR','Bound source writes require explicit record IDs.')
                head,old=self.c._head(conn,item['kind'],item['id'])
                if old is not None:self.need(not unread(observation,item['kind'],item['id']),CODE,message(item['id']))
                self.need(not item['id'].startswith('REQ-') and not(old and old.get('authority')=='user_intent'),
                          'REQUEST_BINDING_REQUIRED','Use request controls for captured intent.')
                self.need((head['current_version'] if head else 0)==item['expected_version'],'STALE_RECORD','Target source version changed.')
                payload=self.c._payload_for(item,old,task,approval)
                prepared.append((payload,old,item['action'],approval));targets.add((payload['kind'],payload['id']))
            mapped={(ref['kind'],ref['id']) for refs in self.r['output_records'].values() for ref in refs}
            self.need(mapped==targets,'COMPLETION_EVIDENCE_INCOMPLETE','Every requested business record needs an explicit output relationship.')
            for payload,old,action,approval in list(prepared):
                for predecessor in payload['supersedes']:
                    self.need(not unread(observation,predecessor['kind'],predecessor['id']),CODE,message(predecessor['id']))
                    ref=(predecessor['kind'],predecessor['id'])
                    self.need(ref not in targets and ref!=(payload['kind'],payload['id']),'VALIDATION_ERROR','Duplicate, cyclic or self supersession.')
                    phead,previous=self.c._head(conn,*ref)
                    self.need(previous is not None and phead['current_version']==predecessor['version'],'STALE_RECORD','Supersession predecessor changed.')
                    self.need(previous.get('authority')!='user_intent','REQUEST_BINDING_REQUIRED','Request history cannot be superseded by ordinary source writes.')
                    self.need(payload['status'] in {'accepted','approved'} and approval is not None,'VALIDATION_ERROR','Supersession requires an approved successor.')
                    self.need(previous['scope']==payload['scope'],'SCOPE_MISMATCH','Supersession scopes differ.')
                    pending=list(previous.get('supersedes',[]));visited=set()
                    while pending:
                        link=pending.pop();key=(link['kind'],link['id']);self.need(key!=(payload['kind'],payload['id']),'VALIDATION_ERROR','Supersession cycle.')
                        if key in visited:continue
                        visited.add(key);_,ancestor=self.c._head(conn,*key,link['version'])
                        if ancestor:pending.extend(ancestor.get('supersedes',[]))
                    retired=copy.deepcopy(previous);retired.update(version=previous['version']+1,status='superseded',authority='reference',created_at=self.c._timestamp())
                    retired['provenance']=dict(retired['provenance'],approval_attestation=approval,trust='adapter_attested',superseded_by={'kind':payload['kind'],'id':payload['id'],'version':payload['version']})
                    prepared.append((retired,previous,'supersede',approval));targets.add(ref)
            return prepared

        def _prepare_transaction(self,view,task,binding,payload):
            # Every exported draft owns its values. The caller expires the raw
            # input segment before authorization, local writes or fault hooks.
            row,data,action=self._reserved(view,task,payload);ticket=self._context(view,task)
            prepared=self._prepared(view,task);extra=self.c._validate_dependencies(view,self.dependencies)
            by_key={(p['kind'],p['id']):p for p,_,_,_ in prepared}
            for oid,refs in self.r['output_records'].items():
                expected=action['expected']['outputs'][oid]
                for ref in refs:
                    source=by_key[(ref['kind'],ref['id'])]
                    self.need(all(k in source['content'] and self._json_equal(source['content'][k],v) for k,v in expected.items()),
                              'COMPLETION_EVIDENCE_INCOMPLETE','Saved content differs from reserved output predicates.')
            update=copy.deepcopy(self.prepared_continuity)
            if update:
                module=self._dependency(view,'pm62_source_checkpoint','memory_v62_checkpoint.py')
                update=module.validate_source_continuity_update(self,view,task,binding,payload,update)
            body=payload['content']['request'];conditions=data['reservation']['captured_conditions']
            receipt_conditions=[x for x in conditions if x['validator']=='receipt_complete']
            disabled=self.c.embedding_config['mode']=='off' or (self.c.interface.get('jobs') or {}).get('enabled',True) is False
            blocked_allowed=bool(receipt_conditions) and all(x.get('expected',{}).get('embeddings')=='disabled_allowed' for x in receipt_conditions)
            # 8.0.1: a record a tidy-up pass saved follows the project's own search setting (see memory_v801_tidy_up).
            if not receipt_conditions:
                from memory_v801_tidy_up import blocked_vectors_allowed
                blocked_allowed=blocked_vectors_allowed(action)
            return row,data,action,ticket,prepared,extra,update,body,disabled,blocked_allowed

        def _transaction(self,conn,task,binding,payload,preparation=None):
            if preparation is None:
                with self.v.read_phase(self.c,conn) as view:
                    preparation=self._prepare_transaction(view,task,binding,payload)
            row,data,action,ticket,prepared,extra,update,body,disabled,blocked_allowed=preparation
            result={'records':[],'actions':[],'active_request_ref':None,'changed_requests':[],
                    'source_committed':True,'source_action_atomic_integration':True,'effect_executed':False,
                    'completion_state':'unverified','follow_up':{'job_ids':[],'state':'pending','worker_state':'not_started'}}
            validation={'project_id':self.r['project_id'],'owner':self.f._owner(),'active_request_ref':copy.deepcopy(self.r['active_request_ref']),
                'context_generation':self.r['context_generation'],'task_fence':self.r.get('task_fence'),'action_id':row['action_id'],
                'source_integration':True,'business_write_authorized':True,
                'request_binding':{'workflow_id':body['workflow_id'],'date_scope':copy.deepcopy(body['date_scope']),
                    'scope':copy.deepcopy(action['expected']['scope']),'output_refs':copy.deepcopy(action['output_refs']),
                    'condition_refs':copy.deepcopy(action['condition_refs']),'reservation_sha256':row['payload_sha256']},
                'output_records':copy.deepcopy(self.r['output_records']),'source_manifest':[], 'expected_jobs':[],
                'provider_contract':{'identity':self.provider,'embeddings_enabled':not disabled,'blocked_allowed':blocked_allowed,
                    'config_sha256':self.config_sha,'policy_config_hash':self.c.policy_hash},
                'required_manifest':json.loads(ticket['required_manifest_json']),
                'dependencies':json.loads(ticket['dependency_manifest_json'])+extra}
            confirmation=self.v.strict_loads(ticket['continuity_observation_json']).get('request_manifest',{}).get('input_confirmation',{})
            if confirmation.get('coverage') in {'cowork_standing_grant','claude_code_standing_grant','openclaw_standing_grant'}:
                # A save made under a standing grant says so (and for which host) in its own receipt.
                validation['input_basis']={'coverage':confirmation['coverage'],'grant':copy.deepcopy(confirmation.get('grant'))}
            receipt=self._store_receipt(conn,result,validation)
            conn.execute('UPDATE pm_commits SET context_id=? WHERE receipt_id=?',(self.r['context_id'],receipt))
            jobs=[];ordinal=0
            for source,old,kind,approval in prepared:
                self.c.fault('source_write',ordinal=ordinal)
                sha=self.c._write_version(conn,source,self.c._actor(),self.r['operation_id']);self.c.fault('after_source_write',ordinal=ordinal)
                impact=self.c._required_candidate(source) or bool(old and self.c._required_candidate(old))
                event={'create':'created','update':'updated','accept':'accepted','reject':'rejected','delete':'deleted','supersede':'superseded'}[kind]
                if old and old['scope']!=source['scope']:event='scope_changed'
                self.c._event(conn,receipt,ordinal,event,source['kind'],source['id'],source['version'],old['scope'] if old else None,source['scope'],impact,
                    {'supersedes':source['supersedes'],'reason':source.get('reason'),'active_request_ref':self.r['active_request_ref'],'action_id':row['action_id']});ordinal+=1
                result['records'].append({k:source[k] for k in ('kind','id','version','authority','status')}|{'payload_sha256':sha})
                if source['status'] not in {'deleted','superseded'}:
                    text=self.c._embedding_input(source)
                    target={'kind':source['kind'],'id':source['id'],'version':source['version'],'input_sha256':self.v.digest(text.encode()),'provider':self.provider}
                    jobs.append(self.c._enqueue(conn,receipt,'embedding',target,{'text':text},state='blocked' if disabled else 'queued'))
            self.c.fault('after_events')
            validation['source_manifest']=copy.deepcopy(result['records'])
            proofs=[]
            for oid,refs in self.r['output_records'].items():
                keys={(ref['kind'],ref['id']) for ref in refs}
                proofs.append({'type':'source_receipt','output_id':oid,'receipt_id':receipt,'original_operation_id':self.r['operation_id'],
                    'records':[copy.deepcopy(x) for x in result['records'] if (x['kind'],x['id']) in keys],
                    'source_manifest_sha256':self.v.digest(result['records'])})
            reason='Source versions and required follow-up jobs committed atomically.'
            observation={'action_id':row['action_id'],'payload_sha256':row['payload_sha256'],'observation_revision':row['observation_revision']+1,
                         'state':'committed','evidence':proofs,'reason':reason}
            data.update(current_evidence=proofs,last_reason=reason)
            conn.execute('UPDATE pm_request_actions SET state=?,observation_revision=?,evidence_json=?,last_observation_operation=? WHERE active_request_id=? AND action_id=? AND observation_revision=?',
                ('committed',observation['observation_revision'],self.v.canonical(data),self.r['operation_id'],payload['id'],row['action_id'],row['observation_revision']))
            new=copy.deepcopy(payload);new['version']+=1;new['created_at']=self.c._timestamp()
            progress=new['content']['request']['progress'];progress['action_ids']=sorted(set(progress['action_ids'])|{row['action_id']})
            progress['evidence_refs']=[x for x in progress['evidence_refs'] if x.get('action_id')!=row['action_id']]+[
                {'action_id':row['action_id'],'observation_revision':observation['observation_revision'],'evidence_sha256':self.v.digest(proofs)}]
            new['provenance']['progress_observation']={'operation_id':self.r['operation_id'],'actor':self.c._actor(),
                'active_request_ref':copy.deepcopy(self.r['active_request_ref']),'observations':[observation],'external_action_authorized':False}
            self.need(len(self.v.canonical(new['content']['request']).encode())<=request_module.MAX_REQUEST_BYTES,'CONTEXT_INCOMPLETE','Bound request progress exceeds limit.')
            self._write_payload(conn,new)
            self.c._event(conn,receipt,ordinal,'commit_memory','task',new['id'],new['version'],after=new['scope'],
                          extra={'active_request_id':new['id'],'action_ids':[row['action_id']]})
            result['actions']=[{k:observation[k] for k in ('action_id','payload_sha256','observation_revision','state')}]
            result['active_request_ref']=self._ref(binding,new,task['input_revision']);result['changed_requests']=[copy.deepcopy(result['active_request_ref'])]
            self.c.L._mark_index_dirty(conn,'v6.2:source_commit')
            jobs.append(self.c._enqueue(conn,receipt,'projection_refresh',{'target':'INDEX.md'},{'revision':self.c.L._index_projection_state(conn)['source_revision']}))
            jobs.append(self.c._task_delivery(conn,receipt,task,'source_commit',{'durable_receipt_id':receipt,'continuity_update':update,
                'active_request_ref':result['active_request_ref'],'source_acceptance_ref':copy.deepcopy(self.r['active_request_ref']),'action_id':row['action_id'],
                **({'promotion_checkpoint_id':self.promotion['checkpoint_id']} if getattr(self,'promotion',None) else {})}))
            for job_id in jobs:
                job=dict(conn.execute('SELECT * FROM pm_jobs WHERE job_id=?',(job_id,)).fetchone())
                validation['expected_jobs'].append({'job_id':job_id,'kind':job['kind'],'target':json.loads(job['target_json']),
                    'payload':json.loads(job['payload_json']),'input_sha256':job['input_sha256'],'dedupe_key':job['dedupe_key']})
            result['follow_up']['job_ids']=jobs
            result['snapshot_change_id']=conn.execute('SELECT COALESCE(MAX(change_id),0) FROM pm_changes').fetchone()[0]
            conn.execute('UPDATE pm_commits SET validation_manifest_json=?,result_json=? WHERE receipt_id=?',
                         (self.v.canonical(validation),self.v.canonical(result),receipt))
            self.result=result;self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt,)).fetchone())
            self._check_response_budget(self.tentative_receipt,None)
            self.c.fault('m2_source_action_written',receipt_id=receipt);self.c.fault('after_jobs')

        def invoke(self,response):
            self.validate();original_deadline=self.c.deadline
            with self.f._owner_guard(planned=True) as targets:
                with self.c.connection(maintenance=True) as conn:
                    with self.v.read_phase(self.c,conn) as view:
                        transfer=self._dependency(view,'pm62_source_preflight_transfer','memory_v62_transfer.py')
                        self.need(self._json_equal(targets['origins'],transfer.origins(self,view)),
                                  'STALE_REQUEST','Transfer or original input changed while acquiring owner guards.')
                        self._task(view)
                        if self._replay(view):return response
                        self._inspect_notices(view)
                        task,binding,payload=self._current(view);self._reserved(view,task,payload)
            # Trusted approval callback and config reads run outside all owner/database guards.
            self._configuration(initial=True)
            self.mutations=self.c._mutations(self.r.get('mutations'))
            self.c.request=self.r;self.c.deadline=min(original_deadline,self.c.deadline);self.c.remaining()
            self.dependencies=self.c._refs(self.r.get('dependencies',[]),field='dependencies')
            self.prepared_continuity=copy.deepcopy(self.r.get('continuity_update',{}))
            if self.prepared_continuity:
                module=self.v.load_module('pm62_source_checkpoint_prepare','memory_v62_checkpoint.py')
                self.prepared_continuity=module.prepare_source_continuity_update(self,self.prepared_continuity)
            with self.f._owner_guard(planned=True) as targets:
                self._inspect_notices()
                route=targets['routing'] or {}
                with self.c._coordinate(task_id=route.get('task_id'),worktree_id=route.get('worktree_id')):
                    if hasattr(self,'_before_source_transaction'):self._before_source_transaction()
                    elif feature_enabled(self.c, 'v65_consolidation_enabled', self.c.L.read_config_block(str(self.c.directory),'continuity')):
                        self.v.load_module('pm650_other_source_guard','memory_v65_consolidation_promotion.py').guard_other_source(self)
                    try:
                        with self.c.connection(write=True,semantic=True,maintenance=True,publish_unchanged=False) as conn:
                            self.f._store_check(conn)
                            if self._replay(conn):return response
                            with self.v.read_phase(self.c,conn) as view:
                                task,binding,payload=self._current(view)
                                self._dependency(view,'pm62_phase_transfer','memory_v62_transfer.py').check_plan(self,view,targets)
                                self._configuration();self.c.remaining()
                                preparation=self._prepare_transaction(view,task,binding,payload)
                            conn.pm_authorized=True;self._transaction(conn,task,binding,payload,preparation)
                            self.c._lease_check(conn,task);self.c._clock_check(conn);self._configuration();self.c.remaining()
                            self.c.fault('m2_source_before_commit');self.c.remaining()
                            if hasattr(self,'_before_source_commit'):self._before_source_commit()
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed' and self.tentative_receipt:self.receipt=self.tentative_receipt
                        raise
                    else:self.receipt=self.tentative_receipt
            self.applicable=True;self.c.fault('m2_source_after_commit',receipt_id=self.receipt['receipt_id'])
            if self.r.get('wait_for')=='follow_up':
                # Inherited worker admission/fencing/deadline logic; final request
                # completion is an independent stored validation, never this status.
                worker={'receipt_id':self.receipt['receipt_id'],'follow_up':copy.deepcopy(self.result['follow_up']),'warnings':[]}
                self.c._wait_for_jobs(worker);response['follow_up']=worker['follow_up'];response['warnings'].extend(worker['warnings'])
            return response

        def decorate(self,response,error=None):
            response=request_module.RequestControl.decorate(self,response,error)
            response['data'].update(milestone_boundary='atomic_request_source_binding',source_action_atomic_integration=True,
                effect_executed=False,external_action_authorized=False,completion_state='unverified',mutation_ready=False,speed_enabled=False)
            if self.receipt is not None:
                response['data'].update(historical_operation_only=self.replayed,applies_to_active_request=self.applicable,
                    current_action_authorized=False,original_operation_id=self.receipt['operation_id'])
                response['follow_up']=response.get('follow_up') or copy.deepcopy(self.result['follow_up'])
                response['status']='source_saved_pending_completion' if error is None else 'source_committed_observation_failed'
            return self._bound(response)
    return CommitControl
