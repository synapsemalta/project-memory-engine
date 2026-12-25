# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""M2 complete request-aware mutation contexts and durable context reset.

Input/intent readiness is independent of business-output completion. A valid
context permits only explicit request-bound operations; it never dispatches an
external effect or treats incomplete jobs as completed.
"""
from __future__ import annotations

from memory_v65_features import feature_enabled
import copy
import time
import json
import uuid
import struct

FIELDS = {
    'prepare_context': {'task_run_id','context_generation','active_request_ref','query','intent','exact_refs','max_records','task_fence','budget','source_receipt_ids','input_mode','response_format'},
    'context_reset': {'task_run_id','context_generation','previous_context_generation','reason','observed_host_generation','task_fence','budget','hook_event_identity'},
}


def semantic_reason(error,elapsed,allowed):
    """6.7.2 (M1): why the question could not be searched by meaning (keywords still ran).
    search_model_slow: it used up its share of the read (a model still loading, or busy);
    search_model_mismatch: it answered with vectors of another shape (not the project's model);
    search_model_unreachable: no answer (the local model service is not running, or the model
    is not installed); search_model_error: anything else."""
    code=getattr(error,'code',None)
    if code=='STORAGE_BUSY' or elapsed>=0.9*allowed:return 'search_model_slow'
    if code=='PROVIDER_INVALID':return 'search_model_mismatch'
    if code=='PROVIDER_UNAVAILABLE':return 'search_model_unreachable'
    return 'search_model_error'


def control_class(request_module, recovery_module):
    Recovery = recovery_module.control_class(request_module)

    class ContextControl(Recovery):
        def __init__(self, foundation):
            super().__init__(foundation)
            self.prepared_context = None
            self.prepared_committed = False
            self.tentative_context = None
            self.continuity_ack_state = "not_committed"

        def validate(self):
            super().validate()
            if self.f.operation == 'context_reset':
                self.v.uuid_field(self.r.get('operation_id'),'operation_id')
                self._int(self.r.get('previous_context_generation'),'previous_context_generation')
                self.need(self.r.get('reason') in {'compaction','resume','uncertain','host_restart'},
                          'VALIDATION_ERROR','Unsupported reset reason; scope changes remain unavailable.')
                if 'observed_host_generation' in self.r:
                    self._int(self.r['observed_host_generation'],'observed_host_generation')
                if 'task_fence' in self.r:self._int(self.r['task_fence'],'task_fence',1)
                if 'hook_event_identity' in self.r:
                    event=self.r['hook_event_identity']
                    self.need(type(event) is dict and set(event)=={'event_name','event_id','trigger','count'},'VALIDATION_ERROR','Exact lifecycle hook identity required.')
                    self.need(event['event_name'] in {'SessionStart','SubagentStart','PreCompact','PostCompact','Stop','SessionEnd'},'VALIDATION_ERROR','Only supported lifecycle events may reset context.')
                    for field in ('event_name','event_id','trigger'):self._text(event[field],'hook_event_identity.'+field,200)
                    self._int(event['count'],'hook_event_identity.count')
                return
            self.need(self.r.get('input_mode','auto') in {'auto','current_request','human_confirmation'},
                      'VALIDATION_ERROR','Unknown input mode.')
            self.need(self.r.get('response_format','compact') in {'full','compact'},
                      'VALIDATION_ERROR','Unknown context response format.')
            ref=self.r.get('active_request_ref')
            self.need(type(ref) is dict and set(ref)=={'id','intent_revision','record_version','binding_revision','input_revision'},
                      'REQUEST_BINDING_REQUIRED','Complete exact current active_request_ref required.')
            self._reqid(ref['id'])
            for key in ('intent_revision','record_version','binding_revision'):self._int(ref[key],key,1)
            self._int(ref['input_revision'],'input_revision')
            self._text(self.r.get('query'),'query',8000)
            self.need(self.r.get('intent','auto') in {'auto','exact','conceptual','history','implementation'},
                      'VALIDATION_ERROR','Unknown retrieval intent.')
            self.c._refs(self.r.get('exact_refs',[]),50,versions=False)
            self.v.integer(self.r.get('max_records',24),0,50,'max_records')
            if 'task_fence' in self.r:self._int(self.r['task_fence'],'task_fence',1)

        def _gate(self, snapshot):
            self.need(not snapshot['pending_event_ids'],'REQUEST_CAPTURE_PENDING','Capture or clarify newer input before context preparation.')
            selected=snapshot.get('selected_request')
            self.need(selected is not None,'REQUEST_BINDING_REQUIRED','An explicit selected current request is required.')
            self.need(selected['lifecycle']=='active','REQUEST_'+selected['lifecycle'].upper(),'The selected request is not active.')
            self.need(self._json_equal(selected['ref'],self.r['active_request_ref']),'STALE_REQUEST','The exact current request reference changed.')
            return selected

        def _prepare_query(self):
            # Only the explicit retrieval query crosses the provider boundary.
            # Captured request bodies, checkpoints and action evidence do not.
            intent=self.r.get('intent','auto');query=self.r['query']
            self.query_route=('direct' if self.r.get('exact_refs') or intent=='exact' else
                'hybrid' if intent in {'conceptual','history','implementation'} or (intent=='auto' and len(query.split())>2) else 'lexical')
            self.query_vector=None;self.query_provider=copy.deepcopy(self.c._provider_identity())
            # 8.3.0: the question's other wordings (a saved search's "also"), each with its vector; none for a context.
            others=list(getattr(self,'other_wordings',()));self.other_vectors=[]
            self.query_semantic='not_requested';self.query_provider_called=False;self.query_reason=None
            if self.query_route!='hybrid':return
            if self.c.embedding_config['mode']=='off':self.query_semantic='disabled';return
            self.query_provider_called=True;original_deadline=self.c.deadline
            # 6.6.7 (F38): a search model that is still loading must not use up the whole read
            # (Cowork on an 8 GB Mac got STORAGE_BUSY): the query embedding gets at most half
            # of the time left, and the search goes on by keywords, reporting semantic unavailable.
            self.c.deadline=min(original_deadline,time.monotonic()+max(0.5,(original_deadline-time.monotonic())*0.5))
            started=time.monotonic();allowed=self.c.deadline-started
            try:
                # 6.6.7 (F31): a question gets its model's retrieval instruction, when it has one.
                vectors=self.c._provider_embed([self.c._query_text(text) for text in (query,*others)],self.query_provider)
                self.query_vector,self.other_vectors=vectors[0],list(vectors[1:])
                self.query_semantic='available'
            except Exception as error:
                # 6.7.2 (M1): say why, so a person hears "still warming up" rather than a bare
                # "unavailable" (seen in a first Cowork search, with the model loaded).
                self.query_reason=semantic_reason(error,time.monotonic()-started,allowed)
                self.c.deadline=original_deadline
                self.c.remaining()  # Provider fallback cannot create more time than the read had.
                self.query_semantic='unavailable'
            finally:
                self.c.deadline=original_deadline;self.c.remaining()
            self._configuration()

        def _knowledge(self, conn, scope):
            required,items,sha=self.c._required(conn,scope)
            refs=self.c._refs(self.r.get('exact_refs',[]),50,versions=False)
            for ref in refs:
                head,payload=self.c._head(conn,ref['kind'],ref['id'],ref.get('version'))
                self.need(payload is not None,'STALE_DEPENDENCY','An exact requested source revision is unavailable.')
                self.need(self.c._scope_matches(payload['scope'],scope),'SCOPE_MISMATCH','Exact requested source is outside task scope.')
                if 'payload_sha256' in ref:self.need(self.v.digest(payload)==ref['payload_sha256'],'STALE_DEPENDENCY','Exact requested source hash differs.')
            intent=self.r.get('intent','auto');query=self.r['query'];route=self.query_route
            keyword='not_requested';semantic=self.query_semantic;vector_proofs={};excluded_vectors=0
            if refs:candidates=[(x['kind'],x['id'],x.get('version')) for x in refs]
            elif route=='direct':candidates=[(x['kind'],x['record_id'],None) for x in conn.execute('SELECT kind,record_id FROM pm_records WHERE record_id=? ORDER BY kind',(query.strip(),))]
            else:
                # 8.3.0: words and meaning make one number, averaged over the question's wordings (memory_v830_ranking).
                ranking=self.v.load_module('pm830_ranking','memory_v830_ranking.py')
                held=[]
                for text in (query,*getattr(self,'other_wordings',())):
                    shares,keyword=self.c._word_shares(conn,text,ranking);held.append(shares)
                wanted={ref for shares in held for ref in shares}
                vectors=[self.query_vector,*getattr(self,'other_vectors',())] if self.query_vector is not None else []
                likenesses=[{} for _ in vectors]
                if vectors:
                    rows=conn.execute('SELECT DISTINCT h.kind,h.record_id FROM pm_vectors v JOIN pm_records h ON h.kind=v.kind AND h.record_id=v.record_id AND h.current_version=v.record_version WHERE h.deleted_at_ms IS NULL ORDER BY h.kind,h.record_id')
                    for row in rows:
                        self.c.remaining();head,payload=self.c._head(conn,row['kind'],row['record_id'])
                        if payload is None or payload.get('authority')=='user_intent' or not self.c._scope_matches(payload['scope'],scope):continue
                        if payload['status'] in {'deleted','rejected','superseded','retired','withdrawn'} and intent!='history':continue
                        target={'kind':row['kind'],'id':row['record_id'],'version':payload['version'],
                            'input_sha256':self.v.digest(self.c._embedding_input(payload).encode())}
                        try:vector=self.c._existing_vector(conn,target,self.query_provider)
                        except Exception:
                            self.c.remaining();excluded_vectors+=1;continue
                        if vector is None or vector['dimension']!=len(self.query_vector):excluded_vectors+=1;continue
                        values=struct.unpack('<%df'%vector['dimension'],vector['vector']);least=self.c.embedding_config['vector_min_cos']
                        ref=(row['kind'],row['record_id'])
                        for asked,found in zip(vectors,likenesses):found[ref]=self.c.L._cosine(asked,values)
                        if max(found[ref] for found in likenesses)>=least:
                            wanted.add(ref)
                            vector_proofs[ref]={'target':target,'vector_sha256':self.v.digest(bytes(vector['vector'])),
                                'provider_fingerprint':vector['provider_fingerprint']}
                    if excluded_vectors:semantic='available_with_incompatible_vectors_omitted'
                likenesses=likenesses or [{} for _ in held]
                candidates=[(k,i,None) for (k,i),_ in ranking.ordered([(found or None,ranking.usual(found.values()),shares)
                    for found,shares in zip(likenesses,held)]) if (k,i) in wanted]
            inputs=getattr(conn,'read_inputs',None)
            if inputs is not None:
                inputs.prefetch_heads([(k,i) for k,i,_ in candidates])
                inputs.prefetch_versions([(k,i,v) for k,i,v in candidates if v is not None])
            relevant=[];dependencies=[];seen={(x['kind'],x['id'],x['version']) for x in items};used_vectors=[];total=0
            for kind,rid,version in candidates:
                self.c.remaining();head,payload=self.c._head(conn,kind,rid,version)
                if payload is None or not self.c._scope_matches(payload['scope'],scope):continue
                key=(kind,rid,payload['version'])
                if key in seen:continue
                seen.add(key)
                if payload['status'] in {'deleted','rejected','superseded','retired','withdrawn'} and intent!='history' and version is None:continue
                if payload.get('authority')=='user_intent':continue
                total+=1
                if len(relevant)<self.r.get('max_records',24):
                    relevant.append(self.c._item(payload,head=head))
                    if (kind,rid) in vector_proofs:used_vectors.append(vector_proofs[kind,rid])
                    if head['current_version']==payload['version'] and head['deleted_at_ms'] is None:dependencies.append(self.c._manifest_ref(head))
            high=conn.execute('SELECT COALESCE(MAX(change_id),0) FROM pm_changes').fetchone()[0]
            degraded=semantic in {'disabled','unavailable','available_with_incompatible_vectors_omitted'} or keyword=='unavailable_lexical_fallback'
            # 6.7.2 (M1): no saved records (requests aside) means nothing to find by meaning or by
            # keywords among them yet; checkpoint notes are reported on their own. Only a saved search
            # reports it (memory_v62_search): a context's reply stays the size it was, since recovery
            # budgets are measured against it.
            empty=conn.execute("SELECT 1 FROM pm_records WHERE deleted_at_ms IS NULL AND authority!='user_intent' LIMIT 1").fetchone() is None
            return {'manifest':required,'items':items,'sha':sha,'no_saved_records':empty,'dependencies':dependencies,'relevant':relevant,'high':high,
                'query_sha256':self.v.digest(self.query_vector) if self.query_vector is not None else None,'vector_proofs':used_vectors,
                'retrieval':{'route':route,'keyword_status':keyword,'semantic_status':semantic,'degraded':degraded,
                    'reason':(self.query_reason or semantic) if semantic=='unavailable' else semantic if degraded else None,
                    'provider_called':self.query_provider_called,
                    'incompatible_vectors_omitted':excluded_vectors,'candidate_count':len(candidates),
                    'returned_count':len(relevant),'omitted_optional_count':total-len(relevant)}}

        def _validate_query_vectors(self,conn,knowledge):
            self.need(self._json_equal(self.query_provider,self.c._provider_identity())
                and knowledge['query_sha256']==(self.v.digest(self.query_vector) if self.query_vector is not None else None),
                'STALE_DURING_PREPARE','Query vector or provider configuration changed during preparation.')
            for proof in knowledge['vector_proofs']:
                self.c.remaining();vector=self.c._existing_vector(conn,proof['target'],self.query_provider)
                self.need(vector is not None and vector['provider_fingerprint']==proof['provider_fingerprint']
                    and self.v.digest(bytes(vector['vector']))==proof['vector_sha256'],
                    'STALE_DURING_PREPARE','A selected optional semantic source changed before context registration.')

        def _configuration(self, *, initial=False):
            path=self.f._safe_path(self.c.directory/'config.yaml')
            self.need(path.is_file() and path.stat().st_size<=65536,'RECOVERY_REQUIRED','Configuration is missing or exceeds the bounded context reader.')
            sha=self.f._file_sha(path)
            if initial:
                interface=self.v.read_interface(path)
                self.need(self.f._file_sha(path)==sha,'STALE_DURING_PREPARE','Configuration changed while reading.')
                self.context_configuration=(sha,copy.deepcopy(interface))
                self.c.interface=interface
                self.c.embedding_config=self.c.L.embed_config(str(self.c.directory))
                self.context_embedding_config=copy.deepcopy(self.c.embedding_config)
                self.c.policy_hash=self.v.digest({k:v for k,v in interface.items() if k not in {'logging','context','jobs','runtime_attestation'}})
                self.context_policy_hash=self.c.policy_hash
            else:
                self.need(sha==self.context_configuration[0] and self.c.interface==self.context_configuration[1]
                          and self.c.policy_hash==self.context_policy_hash and self.c.embedding_config==self.context_embedding_config,'STALE_DURING_PREPARE','Configuration changed during context preparation.')

        def _context_data(self, first, selected, signature, candidate, knowledge, rec, checked):
            input_hash=self.v.digest({'project_id':self.r['project_id'],'store_epoch':self.r['store_epoch'],
                'owner_key':self.f._owner(),'task_run_id':self.r['task_run_id'],
                'input_revision':first['input_revision'],'pending_event_ids':[],
                'capture_event_ids':selected['request']['origin']['capture_event_ids'],
                'coverage_revision':rec.coverage_revision})
            manifest={'task_run_id':self.r['task_run_id'],'context_generation':self.r['context_generation'],
                'active_request_ref':copy.deepcopy(selected['ref']),'request':copy.deepcopy(selected['request']),
                'condition_manifest':copy.deepcopy(selected['request']['completion_conditions']),
                'snapshot_sha256':signature,'input_set_hash':input_hash,
                'input_confirmation':copy.deepcopy(rec.result['input_confirmation'])}
            observation={'context_kind':'request_mutation_m2','request_manifest':manifest,
                'evidence_reconciliation':copy.deepcopy(rec.result),
                'source_observations':copy.deepcopy(checked['source_observations']),
                'source_reservation_observations':copy.deepcopy(checked['source_reservation_observations']),
                'provisional_checkpoint_inspected':True,'required_jobs_observed':checked['required_jobs_observed'],
                'checkpoint_observation_sha256':self.v.digest(checked['checkpoint']),
                'mutation_ready':True,'recovery_complete':True}
            data={'context_id':candidate,'mutation_context_id':candidate,'context_prepared':True,
                'task_run_id':self.r['task_run_id'],'context_generation':self.r['context_generation'],
                'active_request_ref':copy.deepcopy(selected['ref']),'selected_request':copy.deepcopy(selected),
                'request_manifest':copy.deepcopy(manifest),'input_set_hash':input_hash,
                'required_complete':True,'required':knowledge['items'],'required_set_hash':knowledge['sha'],
                'relevant':knowledge['relevant'],'retrieval':copy.deepcopy(knowledge['retrieval']),
                'snapshot_change_id':knowledge['high'],'cursor':knowledge['cursor'],
                'baseline_required':False,'current_input_confirmed':rec.confirmed,
                'current_request_bound':rec.current_request_bound,
                'input_basis':rec.result['input_basis'],'unseen_host_queue_verified':False,
                'context_kind':'request_mutation_m2','mutation_ready':True,'recovery_complete':True,
                'completion_state':'unverified','fresh_evidence':copy.deepcopy(rec.result),
                'next_action':'Use this exact request-bound context for authorized memory changes. It grants no external-action permission.'}
            data['checkpoint']=copy.deepcopy(checked['checkpoint'])
            data.update({k:copy.deepcopy(checked[k]) for k in ('source_observations',
                'source_reservation_observations','source_diagnostics_complete','source_diagnostics_scope','required_jobs_observed')})
            compact=self.r.get('response_format','compact' if rec.input_meta['coverage'] in {'mcp_current_request','cowork_standing_grant','claude_code_standing_grant','openclaw_standing_grant'} else 'full')=='compact'
            if compact:
                # One authoritative copy of the saved request and conditions.
                data['selected_request'].pop('request',None)
                data['selected_request']['request_path']='request_manifest.request'
                data['request_manifest'].pop('condition_manifest',None)
                data['request_manifest']['condition_manifest_path']='request_manifest.request.completion_conditions'
                data['response_format']='compact-v1'
            projection=getattr(self.c,'pm65_recovery_project',None)
            if projection is not None:
                projection(self,data)
                if data.get('required_representation'):
                    from memory_v65_details_rule import summary_refs
                    observation['required_summary_refs']=summary_refs(data)
            delivery=getattr(self.c,'pm65_recovery_delivery',None)
            if delivery is not None:observation['recovery_delivery']=copy.deepcopy(delivery)
            return data,manifest,observation,input_hash

        def _fit_context(self,response,data,knowledge):
            # Optional search results never prevent a complete required baseline.
            # 6.7.4: sized against the budget sent, each time (preview and final).
            self.limit=getattr(self,'asked_limit',self.limit);self.smart_budget=None
            data.pop('budget_note',None)
            optional=data['relevant'];soft_limit=min(self.limit,262144)
            recovery_target=getattr(self.c,'pm65_recovery_optional_target',None)
            if recovery_target is not None:
                self.need(type(recovery_target) is int and recovery_target>=0,
                    'VALIDATION_ERROR','Invalid private recovery optional target.')
                soft_limit=min(soft_limit,recovery_target)
            sizing=None
            raw=self.c.L.read_config_block(str(self.c.directory),'continuity')
            if feature_enabled(self.c, 'v65_recovery_enabled', raw):
                module=self.v.load_module('pm650_context_sizing','memory_v65_context_sizing.py')
                sizing=module.optional_target(self,raw)
                if sizing is not None:soft_limit=min(soft_limit,sizing['optional_target_bytes'])
            data.pop('optional_context_sizing',None)
            if sizing is not None:
                # Include this metadata in preflight, not after measuring it.
                data['optional_context_sizing']=sizing
            while True:
                trial=copy.deepcopy(response);trial['data'].update(data)
                compact_recovery=(getattr(self.c,'pm65_recovery_internal',False)
                    and data.get('response_format')=='compact-recovery-v2'
                    and self.reconciler.input_meta['coverage'] in {'mcp_current_request','cowork_standing_grant','claude_code_standing_grant','openclaw_standing_grant'})
                if compact_recovery:
                    from memory_v65_context_bound import upper_bound
                    required_bytes=upper_bound(response,data,self.byte_ceiling,self.token_limit,self.v.canonical)
                else:required_bytes=len(self.v.canonical(trial).encode())+2400
                if required_bytes<=soft_limit or not optional:break
                optional.pop();data['retrieval']['returned_count']=len(optional)
                data['retrieval']['omitted_optional_count']+=1
                knowledge['retrieval']=copy.deepcopy(data['retrieval'])
            if required_bytes>self.limit and not compact_recovery and request_module.smart_budget_allowed(self):
                # 6.7.4: the must-haves come in full past the budget, up to the catch-up size
                # (7.0: the person's setting, 262,144 bytes unless lowered), and say so. Every optional
                # result is already out: extras only use the budget's room.
                # Measured with the longest note, then the real one (never longer).
                ceiling=request_module.smart_budget_ceiling(self,'prepare_context')
                data['budget_note']=request_module.smart_budget_note('prepare_context',self.limit,ceiling,self.token_limit,ceiling)
                trial=copy.deepcopy(response);trial['data'].update(data)
                bound=len(self.v.canonical(trial).encode())+2400
                if bound<=ceiling:
                    data['budget_note']=request_module.smart_budget_note('prepare_context',self.limit,bound,self.token_limit,ceiling)
                    self.smart_budget=copy.deepcopy(data['budget_note'])
                    self.limit=required_bytes=bound
                else:
                    del data['budget_note']
            if required_bytes>self.limit:
                # 6.7.3 (F68): say which budget fits, like a long request (F67). A real chat once sent
                # 16,000 bytes; its required context was 67,305.
                fits=min(1048576,-(-required_bytes//16384)*16384)
                retry={}
                if required_bytes<=1048576:
                    retry['retry_with']={'budget':{key:max(fits,self.r.get('budget',{}).get(key,0)) for key in
                                                   ('max_bytes',*(['max_tokens'] if self.token_limit is not None else []))}}
                self.f.fail('CONTEXT_INCOMPLETE',
                    'Complete required context exceeds the byte/token budget. No form was requested and no context was registered.'+
                    (' Retry with the budget in retry_with.' if retry else ''),
                    minimum_required_bytes=required_bytes,max_bytes=self.byte_ceiling,
                    max_tokens=self.token_limit,token_accounting='conservative_utf8_byte_upper_bound',
                    checkpoint_details_bytes=data['checkpoint'].get('details_bytes',0),**retry)
            data['budget_usage']={'response_bytes_upper_bound':required_bytes,
                'max_bytes':self.byte_ceiling,'max_tokens':self.token_limit,
                'token_upper_bound':required_bytes,'token_accounting':'conservative_utf8_byte_upper_bound',
                'remaining_model_context_known':False,'required_records_omitted':0}
            if self.smart_budget is not None:
                # 6.7.4: max_bytes/max_tokens stay the budget sent; this is the room the must-haves used.
                data['budget_usage'].update(past_requested_budget=True,granted_max_bytes=self.limit)
            preview=getattr(self.c,'pm65_recovery_preview',None)
            if preview is not None:
                previous=getattr(self.c,'pm65_required_baseline_preflight',False)
                self.c.pm65_required_baseline_preflight=True
                try:preview(self,required_bytes)
                finally:self.c.pm65_required_baseline_preflight=previous

        def _prepare(self,response):
            self._configuration(initial=True)
            first,signature=self._snapshot();selected=self._gate(first)
            current=getattr(self.c,'current_request_observer',None)
            if current is not None and self.r.get('input_mode')!='human_confirmation':
                self.c.recovery_input_attestor=current
            if self.r.get('input_mode')=='current_request':
                self.need(current is not None,'CURRENT_REQUEST_CAPTURE_REQUIRED',
                          'A native current-turn capture is required; no confirmation form was requested.')
            self.need(getattr(self.c,'recovery_input_attestor',None) is not None,'REQUEST_RECOVERY_INCOMPLETE',
                      'A request-bound native input provider is unavailable. Continue independently authorized work under host policy.')
            module=self.v.load_module('pm62_context_reconcile','memory_v62_reconcile.py')
            rec=module.Reconciliation(self,first,signature,request_module)
            rec.prepare('initial');self.c.request=self.r;self._configuration()
            self._prepare_query()
            with self.c.connection(maintenance=True) as conn:
                with self.v.read_phase(self.c,conn) as view:
                    task,_,scope=self._read_task(view);knowledge=self._knowledge(view,scope)
                    knowledge['cursor']=self.c._cursor(self.v.metadata(view),task,knowledge['high'])
            self.c.fault('m2_context_snapshot_prepared',task_run_id=self.r['task_run_id'])
            candidate='CTX-'+str(uuid.uuid4())
            self.reconciler=rec
            checked,current_signature=self._snapshot();self._gate(checked)
            self.need(signature==current_signature,'STALE_DURING_PREPARE','Request, input or action changed during preflight.')
            # Check size before any human form; reserve final proof envelope space.
            preview,_,_,_=self._context_data(first,selected,signature,candidate,knowledge,rec,checked)
            self._fit_context(response,preview,knowledge)
            rec.confirm('initial');rec.prepare('final');rec.confirm('final')
            self.c.request=self.r;self._configuration()
            self.c.fault('m2_context_confirmation_prepared',task_run_id=self.r['task_run_id'])
            rec.remaining();self.reconciler=rec
            checked,current_signature=self._snapshot();self._gate(checked)
            self.need(signature==current_signature,'STALE_DURING_PREPARE','Request, input or action changed before registration.')
            self.need(first.get('checkpoint')==checked.get('checkpoint'),'STALE_DURING_PREPARE',
                      'Working checkpoint changed during context preparation.')
            data,manifest,observation,input_hash=self._context_data(first,selected,signature,candidate,knowledge,rec,checked)
            self._fit_context(response,data,knowledge)
            evidence_hash=self.v.digest(rec.result)
            self.c.fault('m2_context_budget_prepared',context_id=candidate)
            with self.f._owner_guard():
                with self.c._coordinate(task_id=task['task_id'],worktree_id=task['worktree_id']):
                    checkpoint=self.v.load_module('pm62_context_checkpoint','memory_v62_checkpoint.py').inspect_checkpoint(
                        self,self.snapshot_task,checked.get('selected_request'))
                    self.need(checkpoint==checked['checkpoint'],'STALE_DURING_PREPARE',
                              'Working checkpoint changed before context registration.')
                    try:
                        with self.c.connection(write=True,maintenance=True,publish_unchanged=False) as conn:
                            with self.v.read_phase(self.c,conn) as view:
                                self._configuration()
                                final,latest=self._snapshot_locked(view);self._gate(final)
                                self.need(self.v.digest(rec.result)==evidence_hash,'STALE_DURING_PREPARE','Fresh evidence changed before context registration.')
                                self.need(signature==latest,'STALE_DURING_PREPARE','Request, input, action or task changed during context preparation.')
                                fresh,_,fresh_scope=self._read_task(view)
                                required,_,sha=self.c._required(view,fresh_scope,with_items=False)
                                self.need(required==knowledge['manifest'] and sha==knowledge['sha'],'STALE_DURING_PREPARE','Required knowledge changed during context preparation.')
                                self.c._validate_dependencies(view,knowledge['dependencies']);self._validate_query_vectors(view,knowledge);self.c._lease_check(view,fresh)
                            conn.pm_authorized=True;self.c._clock_check(conn);rec.remaining()
                            self.c._register_context(conn,fresh,required,sha,knowledge['dependencies'],knowledge['high'],observation,candidate)
                            conn.execute('UPDATE pm_contexts SET active_request_id=?,intent_revision=?,request_record_version_at_prepare=?,input_revision=?,input_set_hash=?,request_binding_revision=? WHERE context_id=?',
                                         (selected['ref']['id'],selected['ref']['intent_revision'],selected['ref']['record_version'],first['input_revision'],input_hash,selected['ref']['binding_revision'],candidate))
                            conn.execute('UPDATE pm_task_runs SET baseline_required=0,request_recovered_generation=?,request_recovery_hash=? WHERE task_run_id=?',
                                         (fresh['context_generation'],self.v.digest(manifest),fresh['task_run_id']))
                            self.tentative_context=data
                            self.c.fault('m2_context_registered',context_id=candidate)
                            rec.remaining()
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed':
                            self.prepared_context=data;self.prepared_committed=True
                        raise
                    else:self.prepared_context=data;self.prepared_committed=True
            self.c.fault('m2_context_committed',context_id=candidate)
            try:self._acknowledge_baseline(candidate)
            except Exception as error:
                if getattr(error,'plane',None)=='continuity' and getattr(error,'commit_state',None) in {'committed','unknown'}:
                    self.continuity_ack_state=error.commit_state
                self.prepared_context['continuity_acknowledged']=False
                response['warnings'].append({'code':'CONTINUITY_UNAVAILABLE','message':'Durable context committed; continuity baseline acknowledgement remains pending.'})
            else:
                self.continuity_ack_state='committed'
                self.prepared_context['continuity_acknowledged']=True
            return response

        def _acknowledge_baseline(self,context_id):
            # Keep input/task coordination across sequential plane connections;
            # never hold two SQLite ownership guards at once.
            with self.f._owner_guard(planned=True) as targets:
                route=targets['routing'] or {}
                with self.c._coordinate(task_id=route.get('task_id'),worktree_id=route.get('worktree_id')):
                    with self.c.connection(maintenance=True) as conn:
                        with self.v.read_phase(self.c,conn) as view:
                            task,_,_=self._read_task(view)
                            self.v.load_module('pm62_phase_transfer','memory_v62_transfer.py').check_plan(self,view,targets)
                            binding,payload=self._target(view,self._bindings(view),task)
                            # This same call delivers the context; its recovery
                            # accounting is recorded after this acknowledgement
                            # (as in recovery finish). Later mutations still
                            # require the completed delivery.
                            validate_mutation_context(self,view,task,binding,payload,context_id,
                                                      allow_pending_recovery_delivery=True)
                            ref=self._ref(binding,payload,task['input_revision'])
                    with self.c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                        self.c._assert_continuity(conn);conn.pm_authorized=True;self.c._ensure_task_state(conn,task)
                        conn.execute('UPDATE pm_task_state SET resume_read_generation=?,recovered_generation=?,resume_required=0,active_request_id=?,request_intent_revision=?,request_record_version=?,request_input_revision=?,request_binding_revision=?,request_reconciled_generation=?,updated_at_ms=? WHERE task_run_id=? AND context_generation=?',
                            (task['context_generation'],task['context_generation'],ref['id'],ref['intent_revision'],ref['record_version'],ref['input_revision'],ref['binding_revision'],task['context_generation'],self.c.now(),task['task_run_id'],task['context_generation']))


        def _reset(self,response):
            with self.f._owner_guard():
                with self.c.connection(maintenance=True) as conn:
                    stable=self._task(conn)
                    if self._replay(conn):return response
                with self.c._coordinate(task_id=stable['task_id'],worktree_id=stable['worktree_id']):
                    try:
                        with self.c.connection(write=True,semantic=True,maintenance=True,publish_unchanged=False) as conn:
                            task=self._task(conn)
                            if self._replay(conn):return response
                            self.need(task['status'] in {'active','paused'},'OWNER_MISMATCH','Closed task run cannot reset context.')
                            conn.pm_authorized=True;self.c._clock_check(conn)
                            observed=self.r.get('observed_host_generation');key='pm62_context_reset_host_'+self.v.digest({'task_run_id':task['task_run_id'],'reason':self.r['reason']})
                            stored=self.v.metadata(conn).get(key);prior=self.v.strict_loads(stored) if stored else None
                            if prior is not None:
                                self.need(type(prior) is dict and set(prior)=={'observed_host_generation','effect_generation'},'RECOVERY_REQUIRED','Stored reset event is malformed.')
                                self._stored_int(prior['observed_host_generation']);self._stored_int(prior['effect_generation'])
                                if observed is not None:self.need(observed>=prior['observed_host_generation'],'REBASE_REQUIRED','Observed host generation moved backwards.')
                            duplicate=observed is not None and prior is not None and observed==prior['observed_host_generation']
                            conn.pm_authorized=True
                            if not duplicate:
                                task=self._task(conn,mutable=True)
                                self.need(task['context_generation']==self.r['context_generation']==self.r['previous_context_generation'],
                                          'REBASE_REQUIRED','Reset requires the exact current and previous generation.')
                                generation=task['context_generation']+1;self._int(generation,'new context_generation')
                                conn.execute('UPDATE pm_task_runs SET context_generation=?,baseline_required=1,request_recovered_generation=NULL,request_recovery_hash=NULL,updated_at_ms=? WHERE task_run_id=?',
                                             (generation,self.c.now(),task['task_run_id']))
                                conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE task_run_id=? AND revoked_at_ms IS NULL',(self.c.now(),task['task_run_id']))
                                if observed is not None:self.v.set_meta(conn,key,self.v.canonical({'observed_host_generation':observed,'effect_generation':generation}))
                                effect_generation=generation
                            else:generation=task['context_generation'];effect_generation=prior['effect_generation']
                            result={'task_run_id':task['task_run_id'],'context_generation':generation,'effect_generation':effect_generation,
                                    'baseline_required':True,'deduplicated_host_event':duplicate,'reason':self.r['reason'],
                                    'continuity_delivery':'pending','reset_scope':'durable_context_revocation_and_request_continuity',
                                    'mutation_ready':False,'recovery_complete':False,'completion_state':'unverified','changed_requests':[]}
                            validation={'project_id':self.r['project_id'],'owner':self.f._owner(),'task_run_id':task['task_run_id'],
                                        'previous_context_generation':self.r['previous_context_generation'],'observed_host_generation':observed}
                            rid=self._store_receipt(conn,result,validation)
                            fresh_task=dict(conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(task['task_run_id'],)).fetchone())
                            bindings=self._bindings(conn);selected=[b for b in bindings if b['selected']]
                            extra={}
                            if selected:
                                _,current=self.c._head(conn,'task',selected[0]['active_request_id'])
                                extra['active_request_ref']=self._ref(selected[0],current,fresh_task['input_revision'])
                            job=self.c._task_delivery(conn,rid,fresh_task,'context_reset',extra)
                            result['follow_up']={'job_ids':[job],'state':'pending'}
                            conn.execute('UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(self.v.canonical(result),rid))
                            self.c._event(conn,rid,0,'context_reset_replayed' if duplicate else 'context_reset',after=json.loads(task['scope_json']),extra=result)
                            self.result=result;self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(rid,)).fetchone())
                            self.c.fault('m2_context_reset_written',receipt_id=rid)
                            self.c.remaining()
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed':self.receipt=self.tentative_receipt
                        raise
                    else:self.receipt=self.tentative_receipt
            self.c.fault('m2_context_reset_committed',receipt_id=self.receipt['receipt_id'])
            return response

        def invoke(self,response):
            self.validate()
            return self._reset(response) if self.f.operation=='context_reset' else self._prepare(response)

        def decorate(self,response,error=None):
            if self.f.operation=='context_reset':
                response=request_module.RequestControl.decorate(self,response,error)
                if self.receipt is not None:
                    response['data'].update(copy.deepcopy(self.result))
                    if (response.get('error') or {}).get('code')!='CONTEXT_INCOMPLETE':
                        response['status']='context_reset_committed' if error is None else 'context_reset_committed_observation_failed'
                response['data'].update(context_prepared=False,mutation_ready=False,recovery_complete=False,completion_state='unverified',
                                        milestone_boundary='request_context_reset')
                response=request_module.RequestControl._bound(self,response)
                response['data'].update(context_prepared=False,mutation_ready=False,recovery_complete=False,completion_state='unverified',effect_executed=False,external_action_authorized=False)
                return response
            response['data'].update(context_prepared=False,required_complete=False,current_input_confirmed=False,
                                    mutation_ready=False,recovery_complete=False,completion_state='unverified',
                                    context_id=None,mutation_context_id=None,baseline_required=True,
                                    milestone_boundary='durable_inspection_context_only')
            if self.prepared_committed:
                response['data'].update(copy.deepcopy(self.prepared_context))
                response['durable_committed']=True;response['commit_state']='committed';response['retry_safe']=False
                response['status']='context_prepared' if error is None else 'context_prepared_observation_failed'
            elif error is not None and getattr(error,'commit_state',None)=='unknown':
                response['data']['context_publication']='unknown';response['durable_committed']=None;response['commit_state']='unknown'
            response['continuity_committed']={'committed':True,'unknown':None,'not_committed':False}[self.continuity_ack_state]
            response['data']['continuity_acknowledgement_outcome']=self.continuity_ack_state
            if not response.get('ok'):
                # A persisted context is historical commitment evidence. A failed
                # invocation must not present it as freshly granted authority.
                response['data'].update(mutation_ready=False,recovery_complete=False,mutation_context_id=None)
            response['same_request_retry_safe']=False
            return response

    return ContextControl


def validate_mutation_context(control,conn,task,binding,payload,context_id,*,allow_pending_recovery_delivery=False):
    """Acceptance-time current intent/input guard, independent of progress CAS.

    Caller owns ingress and task guards and has reconciled pending input. This
    repeats the baseline's durable predicates immediately before a source write.
    The context never authorizes external dispatch.
    """
    c,v=control.c,control.v
    control.need(task['context_generation']==control.r['context_generation'], 'REBASE_REQUIRED','Context generation changed.')
    control.need(not control._pending_rows(conn),'REQUEST_CAPTURE_PENDING','New input requires capture.')
    for path in control.f._pending_for_owner():
        _,body=control.f._lookup_notice(path.stem)
        if body['first_observation']['task_run_id'] not in (None,task['task_run_id']):continue
        row=conn.execute('SELECT state,envelope_sha256 FROM pm_input_events WHERE event_id=?',(path.stem,)).fetchone()
        control.need(row is not None and row['state'] not in {'pending','ambiguous'} and row['envelope_sha256']==v.digest(body),
                     'REQUEST_CAPTURE_PENDING','Pending input must be reconciled before mutation.')
    ticket=c._ticket(conn,task,context_id)
    observation=v.strict_loads(ticket['continuity_observation_json'])
    if 'recovery_delivery' in observation and not allow_pending_recovery_delivery:
        from memory_v65_recovery_tag import require_delivered
        require_delivered(control,observation)
    manifest=observation.get('request_manifest',{})
    current=control._ref(binding,payload,task['input_revision'])
    prepared=manifest.get('active_request_ref',{})
    for key in ('id','intent_revision','input_revision','binding_revision'):
        control.need(control._json_equal(prepared.get(key),current[key]),'STALE_REQUEST','Current request/input binding differs from prepared context.')
    control.need(ticket['active_request_id']==current['id'] and ticket['intent_revision']==current['intent_revision']
                 and ticket['input_revision']==current['input_revision'] and ticket['request_binding_revision']==current['binding_revision']
                 and ticket['input_set_hash']==manifest.get('input_set_hash')
                 and observation.get('context_kind')=='request_mutation_m2' and observation.get('mutation_ready') is True
                 and observation.get('recovery_complete') is True and manifest.get('task_run_id')==task['task_run_id']
                 and manifest.get('context_generation')==task['context_generation']
                 and task['request_recovered_generation']==task['context_generation'],
                 'REBASE_REQUIRED','A complete current request baseline is required.')
    confirmation=manifest.get('input_confirmation',{})
    if confirmation.get('coverage')=='mcp_current_request':
        native=getattr(c,'native_request_identity',None)
        observed=confirmation.get('native_identity')
        control.need(native is not None and native==observed,'REBASE_REQUIRED',
                     'Prepare a fresh current-request context in this native chat turn.')
    elif confirmation.get('coverage') in {'cowork_standing_grant','claude_code_standing_grant','openclaw_standing_grant'}:
        grants=control.v.load_module('pm651_standing_grant','memory_v651_standing_grant.py')
        control.need(grants.require_active(c,confirmation),'REBASE_REQUIRED',grants.off_message(confirmation['coverage']))
    saved=manifest.get('request',{});now=payload['content']['request']
    immutable=('request_format','active_request_id','workflow_id','objective','date_scope','scope','required_outputs','completion_conditions','intent_revision','origin')
    control.need(all(control._json_equal(saved.get(k),now.get(k)) for k in immutable),
                 'STALE_REQUEST','Captured intent differs from prepared request baseline.')
    control.need(binding['selected']==1 and binding['binding_state']=='active' and now['lifecycle']=='active',
                 'STALE_REQUEST','Only the active selected request can mutate.')
    c._lease_check(conn,task)
    return ticket
