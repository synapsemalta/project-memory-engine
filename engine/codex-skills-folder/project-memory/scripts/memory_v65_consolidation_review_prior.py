# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Explicit same-AI origin review of an existing ordinary promotion.

Only working decisions and their receipt are written. The source operation keeps
its original identity; covered records are freshly read back, never saved again.
"""
import copy
import json
import re
from memory_v65_lifecycle import locked
from memory_v65_consolidation_store import OWNER_FIELDS,enabled,prepare,ingest,inspect_item
from memory_v65_consolidation_items import digest as item_digest

FIELDS={'task_run_id','context_generation','active_request_ref','task_fence','checkpoint_id',
        'payload_sha256','source_receipt_id','source_operation_id','items','budget'}
INTENT_FIELDS=('id','intent_revision','binding_revision','input_revision')


def current_review(control,decision):
    ref=decision.get('active_request_ref',{})
    return decision.get('context_generation')==control.r['context_generation'] and all(
        ref.get(k)==control.r.get('active_request_ref',{}).get(k) for k in INTENT_FIELDS)


def saved_review(control,conn,row):
    """Authenticate historical working evidence without granting new authority."""
    v,r=control.v,control.r
    decision=v.strict_loads(row['decision_json']) if row['decision_json'] else {}
    proof=decision.get('prior_promotion')
    control.need(type(proof) is dict,'REQUEST_RECOVERY_INCOMPLETE','Prior-promotion decision proof is missing.')
    header=conn.execute('SELECT * FROM pm65_consolidation_checkpoints WHERE checkpoint_id=?',(row['checkpoint_id'],)).fetchone()
    control.need(header is not None and all(header[k]==r[k] for k in OWNER_FIELDS),
        'OWNER_MISMATCH','Review checkpoint belongs to another owner/task.')
    value=json.loads(row['entry_json'])
    origin={'origin_key':row['origin_key'],'checkpoint_id':row['checkpoint_id'],'payload_sha256':header['payload_sha256'],
        'field':row['field'],'entry_sha256':row['entry_sha256'],'value':value,'occurrences':row['occurrences']}
    coverage=proof.get('coverage');expected='read_back' if coverage=='covered' else 'undecided'
    from memory_v65_consolidation_lineage import carried
    lineage=carried(control,conn,row)
    control.need(row['category']=='candidate' and row['entry_sha256']==item_digest(value) and
        row['origin_key']==item_digest([row['checkpoint_id'],row['field'],value]) and
        proof.get('origin_sha256')==v.digest(origin) and proof.get('checkpoint_id')==row['checkpoint_id'] and
        proof.get('payload_sha256')==header['payload_sha256'] and coverage in {'covered','not_covered','unresolved'} and
        row['disposition']==('superseded' if lineage else expected) and row['batch_operation_id'] is None,
        'REQUEST_RECOVERY_INCOMPLETE','Prior-promotion review differs from its exact origin or state.')
    history=conn.execute('SELECT * FROM pm65_consolidation_decisions WHERE origin_key=? AND revision=?',
        (row['origin_key'],row['decision_revision'])).fetchone()
    control.need(history is not None and history['decision_json']==row['decision_json'] and
        history['disposition']==expected and history['operation_id']==decision.get('operation_id'),
        'REQUEST_RECOVERY_INCOMPLETE','Prior-promotion decision history is missing or changed.')
    receipt=conn.execute('SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=?',
        (control.f._owner(),history['operation_id'])).fetchone()
    control.need(receipt is not None and receipt['operation_type']=='consolidation_review_prior' and
        receipt['task_run_id']==r['task_run_id'] and receipt['store_epoch']==r['store_epoch'],
        'REQUEST_RECOVERY_INCOMPLETE','Prior-promotion review receipt is missing or foreign.')
    data=v.strict_loads(receipt['result_json']).get('data',{})
    summary={'origin_key':row['origin_key'],'disposition':expected,'decision_revision':row['decision_revision'],
        'decision_sha256':v.digest(decision),'coverage':coverage}
    matches=[x for x in data.get('items',[]) if x.get('origin_key')==row['origin_key']]
    control.need(matches==[summary] and data.get('active_request_ref')==decision.get('active_request_ref') and
        data.get('context_generation')==decision.get('context_generation') and
        data.get('source_receipt_id')==proof.get('source_receipt_id') and
        data.get('source_operation_id')==proof.get('source_operation_id'),
        'REQUEST_RECOVERY_INCOMPLETE','Prior review differs from its immutable working receipt.')
    refs=json.loads(row['record_refs_json']) if row['record_refs_json'] else []
    mark=proof.get('read_back')
    control.need(refs==proof.get('record_refs') and
        (coverage=='covered' and 1<=len(refs)<=32 and type(mark) is dict and
         mark.get('source_receipt_id')==proof.get('source_receipt_id') and
         mark.get('record_manifest_sha256')==proof.get('record_manifest_sha256') or
         coverage!='covered' and refs==[] and mark is None),
        'REQUEST_RECOVERY_INCOMPLETE','Covered origin lacks complete historical readback evidence.')
    return {'origin_key':row['origin_key'],'disposition':row['disposition'],'consolidation_state':expected,
        'disposition_persisted':True,'decision_revision':row['decision_revision'],'decision':decision,
        'batch_operation_id':None,'lineage':lineage,'record_refs':refs,'read_back':mark,
        'read_back_is_historical':bool(mark),'receipt_id':proof['source_receipt_id'],
        'prior_promotion_review':proof,'prior_review_current':current_review(control,decision),
        'prior_receipt_validation_required':True}


def verify_source(control,status,prior=None):
    from memory_v65_consolidation_prior import lookup
    proof=status['prior_promotion_review']
    prior=prior or lookup(control,proof['checkpoint_id'],proof['payload_sha256'])
    control.need(prior is not None and prior['consolidation_batch_id'] is None and
        prior['proof']['receipt_id']==proof['source_receipt_id'] and prior['batch']['operation_id']==proof['source_operation_id'] and
        prior['receipt_sha256']==proof['source_receipt_sha256'] and prior['proof']['record_manifest_sha256']==proof['record_manifest_sha256'],
        'REQUEST_RECOVERY_INCOMPLETE','Earlier source receipt changed or is no longer attributable.')
    control.need(all(ref in prior['records'] for ref in status['record_refs']),
        'REQUEST_RECOVERY_INCOMPLETE','Reviewed records differ from the original source manifest.')
    return status


def record_review(control,conn,origin,choice,prior,checked):
    c,v,r=control.c,control.v,control.r;state=inspect_item(control,conn,origin)
    control.need(state is not None and not state.get('derived_anchor') and state['batch_operation_id'] is None and
        state['consolidation_state']=='undecided','CONSOLIDATION_ITEM_LOCKED','Review only independent, undecided and unbatched origins.')
    control.need(state['decision_revision']==choice['expected_revision'],'STALE_DISPOSITION','Origin decision changed before review.')
    by_key={(x['kind'],x['id'],x['version'],x['payload_sha256']):x for x in prior['records']}
    selected=[]
    for ref in choice['record_refs']:
        key=(ref['kind'],ref['id'],ref['version'],ref['payload_sha256'])
        control.need(key in by_key,'CONSOLIDATION_READBACK_FAILED','Covered origin references a version outside this exact source receipt.')
        selected.append(copy.deepcopy(by_key[key]))
    selected.sort(key=lambda x:(x['kind'],x['id'],x['version']))
    coverage=choice['coverage'];mark=None
    if coverage=='covered':
        control.need(checked['follow_up_complete'],'CONSOLIDATION_FOLLOW_UP_PENDING',
            'Finish the original receipt jobs and exact readback before adopting covered origins.')
        mark={'source_receipt_id':prior['proof']['receipt_id'],'verified_ms':checked['verified_ms'],
            'record_manifest_sha256':checked['record_manifest_sha256'],'record_count':checked['records_read'],
            'job_observation_sha256':v.digest(checked['jobs']),'basis':'fresh_exact_versions_and_receipt_effects'}
    proof={'checkpoint_id':origin['checkpoint_id'],'payload_sha256':origin['payload_sha256'],
        'origin_sha256':v.digest(origin),'source_receipt_id':prior['proof']['receipt_id'],
        'source_operation_id':prior['batch']['operation_id'],'source_receipt_sha256':prior['receipt_sha256'],
        'record_manifest_sha256':prior['proof']['record_manifest_sha256'],
        'item_keys_receipted':prior['item_keys_receipted'],'coverage':coverage,'record_refs':selected,'read_back':mark}
    decision={'operation_id':r['operation_id'],'reason':choice['reason'],'active_request_ref':copy.deepcopy(r['active_request_ref']),
        'context_generation':r['context_generation'],'semantic_decision_by':'host_ai',
        'current_input_confirmed':False,'durable_effect':False,'prior_promotion':proof}
    revision=state['decision_revision']+1;disposition='read_back' if coverage=='covered' else 'undecided'
    # Explicit re-review replaces the provisional carry pointer, while all earlier
    # immutable anchor links and original checkpoint/generation remain intact.
    conn.execute('DELETE FROM pm65_consolidation_lineage WHERE origin_key=?',(origin['origin_key'],))
    c._insert(conn,'pm65_consolidation_decisions',{'origin_key':origin['origin_key'],'revision':revision,
        'operation_id':r['operation_id'],'disposition':disposition,'decision_json':v.canonical(decision),'decided_ms':c.now()})
    conn.execute('UPDATE pm65_consolidation_items SET disposition=?,decision_revision=?,decision_json=?,record_refs_json=?,updated_ms=? WHERE origin_key=?',
        (disposition,revision,v.canonical(decision),v.canonical(selected) if selected else None,c.now(),origin['origin_key']))
    return {'origin_key':origin['origin_key'],'disposition':disposition,'decision_revision':revision,
        'decision_sha256':v.digest(decision),'coverage':coverage}


def control_class(request_module,recovery_module):
    from memory_v65_consolidation_control import control_class as pass_class
    Base=pass_class(request_module,recovery_module)
    class Review(Base):
        def _current(self,**kwargs):
            task,body=super()._current(**kwargs)
            with self.c.connection(maintenance=True) as conn:
                self.lease_expires_ms=self.c._lease_check(conn,task)['expires_at_ms']
            return task,body

        def validate(self):
            super().validate();v,r=self.v,self.r
            for key in ('checkpoint_id','source_receipt_id'):v.identifier(r.get(key),key)
            v.uuid_field(r.get('source_operation_id'),'source_operation_id')
            self.need(type(r.get('payload_sha256')) is str and re.fullmatch('[0-9a-f]{64}',r['payload_sha256']),
                'VALIDATION_ERROR','An exact checkpoint hash is required.')
            items=r.get('items');self.need(type(items) is list and 1<=len(items)<=10,'VALIDATION_ERROR','Review one to ten origins.')
            seen=set()
            for choice in items:
                self.need(type(choice) is dict and set(choice)=={'origin_key','expected_revision','coverage','record_refs','reason'},
                    'VALIDATION_ERROR','Invalid prior-promotion review item.')
                key=choice['origin_key'];self.need(type(key) is str and re.fullmatch('[0-9a-f]{64}',key) and key not in seen,
                    'VALIDATION_ERROR','Distinct exact origin keys required.');seen.add(key)
                self._int(choice['expected_revision'],'expected_revision')
                self.need(type(choice['coverage']) is str and choice['coverage'] in {'covered','not_covered','unresolved'},'VALIDATION_ERROR','Choose explicit item coverage.')
                self._text(choice['reason'],'reason',1000)
                self.need(len(choice['reason'].encode())<=1000,'VALIDATION_ERROR','Reason exceeds1000 UTF-8 bytes.')
                refs=choice['record_refs'];self.need(type(refs) is list and (1<=len(refs)<=32 if choice['coverage']=='covered' else not refs),
                    'VALIDATION_ERROR','Covered origins require exact record references; other choices require none.')
                refs_seen=set()
                for ref in refs:
                    self.need(type(ref) is dict and set(ref)=={'kind','id','version','payload_sha256'},'VALIDATION_ERROR','Use exact saved record versions and hashes.')
                    self.c._kind(ref['kind']);v.identifier(ref['id'],'record id');self._int(ref['version'],'record version',1)
                    self.need(type(ref['payload_sha256']) is str and re.fullmatch('[0-9a-f]{64}',ref['payload_sha256']),
                        'VALIDATION_ERROR','Exact record hash required.')
                    target=(ref['kind'],ref['id']);self.need(target not in refs_seen,'VALIDATION_ERROR','Duplicate covered record.');refs_seen.add(target)
            self.need(len(v.canonical(r).encode())<=65536,'CONTEXT_INCOMPLETE','Complete review request exceeds64 KiB.')

        def invoke(self,response):
            from memory_v65_consolidation_batches import reject_source_uuid
            from memory_v65_consolidation_prior import lookup
            from memory_v65_consolidation_follow_up import service,inspect
            self.validate();c,v,r=self.c,self.v,self.r
            with c.connection(plane='continuity',maintenance=True) as conn:
                c._assert_continuity(conn);replay=c._receipt(conn,self.mode,plane='continuity')
                if not replay:reject_source_uuid(self,conn)
            if replay:self.output=replay;self.committed=True;return response
            self.need(enabled(self),'CONSOLIDATION_DISABLED','Consolidation is disabled.')
            with locked(self):
                self._current();prior=lookup(self,r['checkpoint_id'],r['payload_sha256'])
                self.need(prior is not None and prior['consolidation_batch_id'] is None,
                    'CONSOLIDATION_REPAIR_REQUIRED','Use original batch repair for batched promotions; a prior ordinary receipt is required.')
                self.need(prior['proof']['receipt_id']==r['source_receipt_id'] and prior['batch']['operation_id']==r['source_operation_id'],
                    'OWNER_MISMATCH','Review must name the exact original source receipt and operation.')
            status=service(self,'operation_status',operation_id=r['source_operation_id'])
            self.need(status.get('ok') is True,'CONSOLIDATION_LOOKUP_UNAVAILABLE','Original operation outcome is unavailable; do not adopt or repeat it.')
            c.fault('pm65_prior_review_observed')
            with locked(self):
                self._current();fresh=lookup(self,r['checkpoint_id'],r['payload_sha256'])
                self.need(fresh==prior,'STALE_EVIDENCE','Prior source changed during review.')
                checked=inspect(self,prior);prepared=prepare(self,r['checkpoint_id'],r['payload_sha256'])
                origins={x['origin_key']:x for x in prepared['origin']['items']}
                self.need(all(x['origin_key'] in origins for x in r['items']),'OWNER_MISMATCH','A reviewed origin is missing, foreign or transient.')
                c.fault('pm65_prior_review_before_write');self._current()
                self.need(enabled(self),'CONSOLIDATION_DISABLED','Consolidation was disabled during review.')
                self.need(lookup(self,r['checkpoint_id'],r['payload_sha256'])==prior,'STALE_EVIDENCE','Source receipt changed before adoption.')
                checked=inspect(self,prior)
                try:
                    with c.connection(write=True,semantic=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                        c._assert_continuity(conn);replay=c._receipt(conn,self.mode,plane='continuity')
                        if replay:self.output=replay;self.committed=True;return response
                        conn.pm_authorized=True;c._clock_validate(conn,'continuity',self.accepted_ms);ingest(self,conn,prepared)
                        results=[record_review(self,conn,origins[x['origin_key']],x,prior,checked) for x in r['items']]
                        data={'items':results,'active_request_ref':copy.deepcopy(r['active_request_ref']),
                            'context_generation':r['context_generation'],'source_operation_id':r['source_operation_id'],
                            'source_receipt_id':r['source_receipt_id'],'source_effect_repeated':False,
                            'request_version_changed':False,'operation_status_checked':True,
                            'covered_origins':sum(x['coverage']=='covered' for x in results),
                            'uncovered_origins':sum(x['coverage']=='not_covered' for x in results),
                            'unresolved_origins':sum(x['coverage']=='unresolved' for x in results),
                            'current_input_confirmed':False,'current_request_completion_verified':False}
                        self._write_receipt(conn,response,data)
                        self.need(self.lease_expires_ms>c.now(),'FENCE_EXPIRED','Review lease expired before acceptance.')
                        c.remaining()
                except Exception as error:
                    if getattr(error,'commit_state',None)=='committed':self.committed=True
                    else:self.output=None
                    raise
                else:self.committed=True
            c.fault('pm65_prior_review_committed');return response

        def decorate(self,response,error=None):
            response=super().decorate(response,error)
            if response.get('replayed'):response['data'].update(historical_receipt_replay=True,fresh_observation=False)
            return response
    return Review
