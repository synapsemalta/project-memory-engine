# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Attribute an earlier checkpoint promotion without repeating or adopting it.

A promotion row is only a lookup hint. Exact owner/task/epoch receipts, source
versions and follow-up effects supply the proof. No ledger decisions are inferred
from similar text, and a prior receipt never grants current source authority.
"""
import copy
import re
from memory_v65_lifecycle import locked
from memory_v65_consolidation_store import prepare,enabled

FIELDS={'task_run_id','context_generation','active_request_ref','checkpoint_id','payload_sha256','budget'}


def lookup(control,checkpoint_id,payload_sha256):
    """Owner-checked, bounded historical receipt lookup; no job or ledger writes."""
    c,v,r=control.c,control.v,control.r
    prepare(control,checkpoint_id,payload_sha256)
    with c.connection(maintenance=True) as conn:
        control._task(conn)
        promotions=[dict(x) for x in conn.execute('SELECT * FROM checkpoint_promotions WHERE checkpoint_id=? LIMIT 33',(checkpoint_id,))]
        control.need(len(promotions)<=32,'CONTEXT_INCOMPLETE','Earlier promotion exceeds the32-record inspection bound.')
        rows=conn.execute('''SELECT receipt_id,length(validation_manifest_json) AS vm_bytes,length(result_json) AS result_bytes
            FROM pm_commits WHERE owner_key=? AND task_run_id=? AND store_epoch=?
            AND operation_type='promote_task_checkpoint'
            AND json_extract(validation_manifest_json,'$.promotion.checkpoint_id')=? LIMIT 2''',
            (control.f._owner(),r['task_run_id'],r['store_epoch'],checkpoint_id)).fetchall()
        control.need(len(rows)<=1,'REQUEST_RECOVERY_INCOMPLETE','Several receipts claim this checkpoint promotion; do not infer an owner.')
        if not rows:
            control.need(not promotions,'CONSOLIDATION_LOOKUP_UNAVAILABLE','Promotion rows exist without an attributable receipt; do not repeat the source operation.')
            return None
        control.need(rows[0]['vm_bytes']+rows[0]['result_bytes']<=1048576,
            'CONTEXT_INCOMPLETE','Complete earlier receipt exceeds the bounded inspection allowance.')
        row=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(rows[0]['receipt_id'],)).fetchone())
        vm=v.strict_loads(row['validation_manifest_json']);result=v.strict_loads(row['result_json'])
        promotion=vm.get('promotion',{});records=vm.get('source_manifest')
        control.need(vm.get('project_id')==r['project_id'] and vm.get('owner')==control.f._owner() and
            vm.get('source_integration') is True and promotion.get('checkpoint_id')==checkpoint_id and
            promotion.get('payload_sha256')==payload_sha256 and result.get('promotion')==promotion and
            result.get('source_committed') is True and type(records) is list and
            1<=len(records)<=32 and records==result.get('records'),
            'REQUEST_RECOVERY_INCOMPLETE','Earlier receipt does not authenticate the exact checkpoint and source manifest.')
        keys={(x['kind'],x['id']) for x in records}
        control.need(len(keys)==len(records)==len(promotions) and
            keys=={(x['kind'],x['ref_id']) for x in promotions},
            'REQUEST_RECOVERY_INCOMPLETE','Complete checkpoint promotion inventory differs from its source receipt.')
        for item in promotions:
            control.need(type(item['item_key']) is str and re.fullmatch('[0-9a-f]{64}',item['item_key']),
                'REQUEST_RECOVERY_INCOMPLETE','Invalid earlier promotion item key.')
        key_hash=promotion.get('item_keys_sha256')
        if key_hash is not None:
            actual=[{'item_key':x['item_key'],'kind':x['kind'],'id':x['ref_id']} for x in promotions]
            control.need(key_hash==v.digest(sorted(actual,key=lambda x:x['item_key'])),
                'REQUEST_RECOVERY_INCOMPLETE','Promotion item mapping differs from its immutable source hash.')
        item_keys=promotion.get('consolidation',{}).get('mutation_keys')
        if item_keys is not None:
            control.need(type(item_keys) is list and len(item_keys)==len(records) and
                len(set(item_keys))==len(item_keys) and set(item_keys)=={x['item_key'] for x in promotions},
                'REQUEST_RECOVERY_INCOMPLETE','Promotion item keys differ from the immutable source receipt.')
            by_key={x['item_key']:(x['kind'],x['ref_id']) for x in promotions}
            control.need(all(by_key[key]==(record['kind'],record['id']) for key,record in zip(item_keys,records)),
                'REQUEST_RECOVERY_INCOMPLETE','Promotion item-to-record mapping differs from its receipt.')
        # Existing6.4.2 receipts lack normalized item keys. Their exact source
        # versions remain attributable, but stronger item-key proof is not invented.
        observed={'batch':{'operation_id':row['operation_id']},
            'proof':{'receipt_id':row['receipt_id'],'record_manifest_sha256':v.digest(records)},
            'checkpoint_id':checkpoint_id,'payload_sha256':payload_sha256,
            'receipt_sha256':v.digest({'validation':vm,'result':result}),
            'records':copy.deepcopy(records),'item_keys_receipted':item_keys is not None or key_hash is not None,
            'consolidation_batch_id':promotion.get('consolidation',{}).get('batch_id'),
            'promoted_origin_keys':None}
    if observed['consolidation_batch_id'] is not None:
        from memory_v65_consolidation_batches import read_batch
        from memory_v65_consolidation_promotion import verify_receipt
        with c.connection(plane='continuity',maintenance=True) as conn:
            c._assert_continuity(conn)
            batch,_,descriptor,_=read_batch(control,conn,observed['consolidation_batch_id'])
        proof=verify_receipt(control,batch,descriptor)
        control.need(proof['receipt_id']==observed['proof']['receipt_id'],
            'REQUEST_RECOVERY_INCOMPLETE','Prior batch and checkpoint identify different receipts.')
        observed['promoted_origin_keys']=sorted(descriptor['origin_records'])
    return observed


def reject_prior_origins(control,contract):
    """Run under task coordination, before entering the planning transaction."""
    from memory_v65_consolidation_batches import read_pass,check_origins
    with control.c.connection(plane='continuity',maintenance=True) as conn:
        control.c._assert_continuity(conn)
        passed,frozen=read_pass(control,conn,control.r['pass_id']);control._pass_current(passed)
        selected=[x for x in frozen if x['origin_key'] in contract['origin_records']]
        control.need(len(selected)==len(contract['origin_records']),'OWNER_MISMATCH','Batch origins are outside the frozen pass.')
        check_origins(control,conn,selected)
    for cp,sha in sorted({(x['checkpoint_id'],x['payload_sha256']) for x in selected}):
        prior=lookup(control,cp,sha)
        if prior is None:continue
        if prior['promoted_origin_keys'] is None:
            from memory_v65_consolidation_review_prior import saved_review,verify_source
            for origin in [x for x in selected if x['checkpoint_id']==cp]:
                with control.c.connection(plane='continuity',maintenance=True) as conn:
                    control.c._assert_continuity(conn)
                    row=conn.execute('SELECT * FROM pm65_consolidation_items WHERE origin_key=?',(origin['origin_key'],)).fetchone()
                    decision=control.v.strict_loads(row['decision_json']) if row and row['decision_json'] else {}
                    control.need('prior_promotion' in decision,'PRIOR_PROMOTION_REVIEW_REQUIRED',
                        'Review this origin against the earlier ordinary receipt before planning another source effect.')
                    reviewed=saved_review(control,conn,row)
                verify_source(control,reviewed,prior)
                control.need(reviewed['prior_promotion_review']['coverage']=='not_covered' and reviewed['prior_review_current'],
                    'PRIOR_PROMOTION_REVIEW_REQUIRED','Only an explicit current not-covered review permits this remaining origin to be planned.')
            continue
        control.need(not set(prior['promoted_origin_keys'])&{x['origin_key'] for x in selected},'ALREADY_PROMOTED',
            'An origin already has a committed promotion. Repair the original receipt; do not issue a new source operation.')


def control_class(request_module,recovery_module):
    from memory_v65_consolidation_queue import control_class as queue_class
    Queue=queue_class(request_module,recovery_module)
    Recovery=recovery_module.control_class(request_module)
    class Prior(Queue):
        def validate(self):
            Recovery.validate(self)
            self.v.load_module('pm650_prior_checkpoint','memory_v62_checkpoint.py')._ref(self,self.r.get('active_request_ref'))
            self.v.identifier(self.r.get('checkpoint_id'),'checkpoint_id')
            self.need(type(self.r.get('payload_sha256')) is str and re.fullmatch('[0-9a-f]{64}',self.r['payload_sha256']),
                'VALIDATION_ERROR','An exact checkpoint hash is required.')
            self.need(enabled(self),'CONSOLIDATION_DISABLED','Consolidation is disabled.')

        def invoke(self,response):
            from memory_v65_consolidation_follow_up import service,inspect
            self.validate();c,v,r=self.c,self.v,self.r
            with locked(self):
                self._current();prior=lookup(self,r['checkpoint_id'],r['payload_sha256'])
            data={'read_only':True,'mutation_ready':False,'external_action_authorized':False,
                'checkpoint_id':r['checkpoint_id'],'found':prior is not None,
                'source_effect_repeated':False,'ledger_adopted':False,
                'current_request_completion_verified':False,'native_host_qualified':False}
            if prior is not None:
                operation=prior['batch']['operation_id']
                # A real supported status check, outside the owner lock. Missing
                # or unavailable receipt evidence never becomes permission to retry.
                status=service(self,'operation_status',operation_id=operation)
                self.need(status.get('ok') is True,'CONSOLIDATION_LOOKUP_UNAVAILABLE',
                    'The original source operation could not be confirmed; preserve its identity.')
                with locked(self):
                    self._current();fresh=lookup(self,r['checkpoint_id'],r['payload_sha256'])
                    self.need(fresh==prior,'STALE_EVIDENCE','Earlier promotion changed during inspection.')
                    checked=inspect(self,prior)
                data.update(source_operation_id=operation,source_receipt_id=prior['proof']['receipt_id'],
                    operation_status_checked=True,source_committed=True,records=prior['records'],
                    record_manifest_sha256=prior['proof']['record_manifest_sha256'],
                    item_keys_receipted=prior['item_keys_receipted'],consolidation_batch_id=prior['consolidation_batch_id'],
                    promoted_origin_keys=prior['promoted_origin_keys'],
                    historical_versions=checked['historical_versions'],follow_up_complete=checked['follow_up_complete'],
                    pending_jobs=sum(not x['verified'] for x in checked['jobs']),
                    job_observation_sha256=v.digest(checked['jobs']),fresh_observation=True,
                    next_action='consolidation_repair' if prior['consolidation_batch_id'] else 'consolidation_review_prior')
            c.fault('pm65_prior_promotion_read',checkpoint_id=r['checkpoint_id'])
            with locked(self):self._current()
            self.need(self._fits(response,data),'CONTEXT_INCOMPLETE','Complete prior-promotion response exceeds its budget.')
            self.output=data;return response

        def decorate(self,response,error=None):
            response=super().decorate(response,error)
            if error is None and self.output is not None:response['status']='consolidation_prior_promotion'
            return response
    return Prior
