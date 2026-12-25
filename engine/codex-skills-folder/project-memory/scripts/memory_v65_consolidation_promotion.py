# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Guarded batch promotion and receipt-derived bookkeeping, in separate planes."""
import copy
from memory_v65_lifecycle import locked
from memory_v65_consolidation_batches import read_batch,check_origins
from memory_v65_consolidation_store import enabled
from memory_v65_consolidation_config import settings,admit


def configure(control):
    original=control.original_request;bid=original.get('consolidation_batch_id')
    if bid is not None:
        control.v.identifier(bid,'consolidation_batch_id')
        control.need(enabled(control),'CONSOLIDATION_DISABLED','Consolidation batches are disabled.')
    elif enabled(control):
        with control.c.connection(plane='continuity',maintenance=True) as conn:
            control.c._assert_continuity(conn)
            has=control.v.table_exists(conn,'pm65_consolidation_anchors') and conn.execute(
                'SELECT 1 FROM pm65_consolidation_anchors WHERE anchor_id=?',(original['checkpoint_id'],)).fetchone()
        control.need(not has,'CONSOLIDATION_BATCH_REQUIRED','A registered consolidation anchor requires its planned batch.')
    control.consolidation_batch_id=bid


def guard_other_source(control):
    """A reserved batch UUID cannot be redirected through commit_memory."""
    with control.c.connection(plane='continuity',maintenance=True) as conn:
        control.c._assert_continuity(conn)
        if not control.v.table_exists(conn,'pm65_consolidation_batches'):return
        row=conn.execute('SELECT batch_id FROM pm65_consolidation_batches WHERE operation_id=?',
            (control.r['operation_id'],)).fetchone()
    control.need(row is None,'CONSOLIDATION_BATCH_REQUIRED','Use the planned checkpoint-promotion route for this batch operation ID.')


def reserve(control):
    bid=control.consolidation_batch_id
    if not bid:return None
    c,v,r=control.c,control.v,control.r
    # Called inside the existing source owner/worktree/task coordination, before
    # opening its durable write transaction. No cross-plane transaction is used.
    with c.connection(maintenance=True) as conn:
        control._inspect_notices(conn);task,_,payload=control._current(conn)
        control._reserved(conn,task,payload);control._context(conn,task)
        lease=c._lease_check(conn,task)
        control.need(lease is not None and lease['fence']>0,'TASK_LEASE_REQUIRED','A live task lease is required for batch promotion.')
        accepted=c._clock_validate(conn)
    with c.connection(plane='continuity',maintenance=True) as conn:
        c._assert_continuity(conn);batch,passed,descriptor,_=read_batch(control,conn,bid)
        control.consolidation_policy=settings(control)
        control.need(control.consolidation_policy['enabled'],'CONSOLIDATION_DISABLED','Consolidation batches are disabled.')
        admit(control,conn,passed,batch_no=batch['batch_no'],policy=control.consolidation_policy)
        control.need(batch['state'] in {'planned','reserved'} and passed['state']=='open',
                     'CONSOLIDATION_BATCH_CLOSED','Inspect the existing operation before another promotion.')
        control.need(batch['operation_id']==r['operation_id'] and batch['anchor_id']==r['checkpoint_id'] and
            r['action_id']==descriptor['action_template']['action_id'] and
            batch['context_generation']==r['context_generation'] and batch['active_request_json']==v.canonical(r['active_request_ref']) and
            descriptor['task_fence']==r.get('task_fence')==passed['task_fence'],
            'STALE_REQUEST','Batch, anchor, current request, generation or task fence changed.')
        source={'items':control.original_request['items'],'output_records':control.original_request['output_records'],
                'dependencies':control.original_request.get('dependencies',[])}
        control.need(v.digest(source)==descriptor['source_sha256'],
                     'IDEMPOTENCY_KEY_REUSE','Source content differs from the immutable batch plan.')
        control.need(control.promotion['payload_sha256']==batch['payload_sha256'],
                     'CHECKPOINT_READBACK_FAILED','Anchor hash differs from the batch.')
        check_origins(control,conn,descriptor['origins'],operation_id=r['operation_id'])
    with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
        c._assert_continuity(conn);conn.pm_authorized=True;c._clock_validate(conn,'continuity',accepted)
        conn.execute("UPDATE pm65_consolidation_batches SET state='reserved',updated_ms=? WHERE batch_id=?",(c.now(),bid))
    proof={'batch_id':bid,'pass_id':batch['pass_id'],'operation_id':batch['operation_id'],
        'descriptor_sha256':batch['descriptor_sha256'],'source_sha256':descriptor['source_sha256'],
        'mutation_keys':[v.digest(item) for item,_ in control.mutations]}
    control.promotion['consolidation']=copy.deepcopy(proof)
    return proof


def guard_size(control,preparation):
    if not getattr(control,'consolidation_batch_id',None):return
    guard_policy(control)
    prepared=preparation[4]
    control.need(len(prepared)<=32 and sum(len(control.v.canonical(p).encode()) for p,_,_,_ in prepared)<=65536,
                 'CONTEXT_INCOMPLETE','The complete promoted record set exceeds32 records or64 KiB.')


def guard_policy(control):
    if not getattr(control,'consolidation_batch_id',None):return
    control.need(settings(control)==control.consolidation_policy,'CONSOLIDATION_POLICY_CHANGED',
        'Consolidation settings changed before the source commit; inspect the original operation before replanning.')


def _status(control,operation):
    from memory_v65_consolidation_follow_up import service
    with control.c.connection(maintenance=True) as conn:task=control._task(conn)
    return service(control,'operation_status',operation_id=operation,context_generation=task['context_generation'])


def verify_receipt(control,batch,descriptor):
    c,v,r=control.c,control.v,control.r
    with c.connection(maintenance=True) as conn:
        control._task(conn)
        row=conn.execute('SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?',
            (control.f._owner(),batch['operation_id'])).fetchone()
        control.need(row is not None and row['operation_type']=='promote_task_checkpoint' and
            row['task_run_id']==r['task_run_id'] and row['store_epoch']==r['store_epoch'],
            'REQUEST_RECOVERY_INCOMPLETE','Exact promotion receipt is missing or belongs to another operation.')
        vm=v.strict_loads(row['validation_manifest_json']);result=v.strict_loads(row['result_json'])
        promotion=vm.get('promotion',{});proof=promotion.get('consolidation',{})
        control.need(vm.get('project_id')==r['project_id'] and vm.get('owner')==control.f._owner() and
            vm.get('source_integration') is True and vm.get('active_request_ref')==descriptor['active_request_ref'] and
            vm.get('context_generation')==descriptor['context_generation'] and
            promotion.get('checkpoint_id')==batch['anchor_id'] and promotion.get('payload_sha256')==batch['payload_sha256'] and
            proof.get('batch_id')==batch['batch_id'] and proof.get('pass_id')==batch['pass_id'] and
            proof.get('operation_id')==batch['operation_id'] and proof.get('descriptor_sha256')==batch['descriptor_sha256'] and
            proof.get('source_sha256')==descriptor['source_sha256'] and result.get('promotion')==promotion,
            'REQUEST_RECOVERY_INCOMPLETE','Promotion receipt does not authenticate this exact batch.')
        records=result.get('records',[]);by_key={(x['kind'],x['id']):x for x in records}
        control.need(records==vm.get('source_manifest') and 1<=len(records)<=32 and len(by_key)==len(records),
                     'REQUEST_RECOVERY_INCOMPLETE','Complete source record manifest is missing or changed.')
        for target,key in zip(descriptor['targets'],proof.get('mutation_keys',[])):
            record=by_key.get((target['kind'],target['id']))
            control.need(record is not None and record['version']==target['expected_version']+1,
                         'REQUEST_RECOVERY_INCOMPLETE','Committed target/version differs from the plan.')
            promoted=conn.execute('SELECT * FROM checkpoint_promotions WHERE checkpoint_id=? AND item_key=?',
                (batch['anchor_id'],key)).fetchone()
            control.need(promoted is not None and promoted['kind']==record['kind'] and promoted['ref_id']==record['id'],
                         'REQUEST_RECOVERY_INCOMPLETE','Checkpoint promotion row is missing or differs.')
        control.need(len(proof.get('mutation_keys',[]))==len(descriptor['targets']),
                     'REQUEST_RECOVERY_INCOMPLETE','Promotion item proof is incomplete.')
        refs={}
        for origin,targets in descriptor['origin_records'].items():
            refs[origin]=[copy.deepcopy(by_key[(t['kind'],t['id'])]) for t in targets]
        return {'receipt_id':row['receipt_id'],'operation_id':batch['operation_id'],
            'committed_at_ms':row['committed_at_ms'],
            'request_sha256':row['request_sha256'],'record_manifest_sha256':v.digest(records),
            'active_request_ref':copy.deepcopy(result['active_request_ref']),
            'records_by_origin':refs,'follow_up':copy.deepcopy(result.get('follow_up',{})),
            'read_back_verified':False}


def inspect_operation(control,batch_id):
    with control.c.connection(plane='continuity',maintenance=True) as conn:
        control.c._assert_continuity(conn);batch,_,descriptor,_=read_batch(control,conn,batch_id)
    status=_status(control,batch['operation_id'])
    if status.get('ok'):
        proof=verify_receipt(control,batch,descriptor)
        return {'batch':batch,'descriptor':descriptor,'state':'committed','proof':proof,'operation_status_checked':True}
    control.need((status.get('error') or {}).get('code')=='NOT_FOUND',
                 'CONSOLIDATION_LOOKUP_UNAVAILABLE','Operation outcome is not established; preserve the batch and retry inspection.')
    control.need(batch['state'] in {'planned','reserved','stale'},
                 'REQUEST_RECOVERY_INCOMPLETE','A previously committed batch lost its source receipt.')
    return {'batch':batch,'descriptor':descriptor,'state':'stale','proof':None,'operation_status_checked':True}


def apply_repair(control,conn,observation):
    from memory_v65_consolidation_follow_up import certificate
    from memory_v65_consolidation_lineage import carried
    c,v=control.c,control.v;old=observation['batch'];batch,_,descriptor,_=read_batch(control,conn,old['batch_id'])
    control.need(batch['descriptor_sha256']==old['descriptor_sha256'] and batch['state']==old['state'],
                 'STALE_DISPOSITION','Batch changed during receipt inspection.')
    state=observation['state'];proof=copy.deepcopy(observation['proof']);mark=certificate(control,conn,batch)
    if mark:
        control.need(proof is not None and mark['source_receipt_id']==proof['receipt_id'] and
            mark['record_manifest_sha256']==proof['record_manifest_sha256'],
            'REQUEST_RECOVERY_INCOMPLETE','Readback does not match the authenticated source receipt.')
        proof.update(read_back_verified=True,read_back=mark)
    c._clock_validate(conn,'continuity',proof['committed_at_ms'] if proof else 0)
    if state=='stale':
        for item in descriptor['origins']:
            row=conn.execute('SELECT * FROM pm65_consolidation_items WHERE origin_key=?',(item['origin_key'],)).fetchone()
            if row is not None and row['batch_operation_id']==batch['operation_id']:
                lineage=carried(control,conn,row)
                control.need(row['disposition']==('superseded' if lineage else 'planned'),
                    'REQUEST_RECOVERY_INCOMPLETE','Uncommitted batch origin state differs.')
                conn.execute('UPDATE pm65_consolidation_items SET disposition=?,batch_operation_id=NULL,updated_ms=? WHERE origin_key=?',
                    ('superseded' if lineage else 'undecided',c.now(),item['origin_key']))
    else:
        for item in descriptor['origins']:
            row=conn.execute('SELECT * FROM pm65_consolidation_items WHERE origin_key=?',(item['origin_key'],)).fetchone()
            lineage=carried(control,conn,row) if row is not None else None
            if lineage:control.need(lineage['anchor_id']==batch['anchor_id'],'REQUEST_RECOVERY_INCOMPLETE','Promotion lineage anchor differs.')
            control.need(row is not None and row['decision_revision']==item['decision_revision'] and
                row['batch_operation_id']==batch['operation_id'] and
                row['disposition'] in ({'superseded'} if lineage else {'read_back'} if mark else {'planned','promoted'}),
                'REQUEST_RECOVERY_INCOMPLETE','Committed origin projection cannot be reconciled.')
            conn.execute('UPDATE pm65_consolidation_items SET disposition=?,record_refs_json=?,updated_ms=? WHERE origin_key=?',
                ('superseded' if lineage else 'read_back' if mark else 'promoted',v.canonical(proof['records_by_origin'][item['origin_key']]),c.now(),item['origin_key']))
    conn.execute('UPDATE pm65_consolidation_batches SET state=?,receipt_id=?,proof_json=?,updated_ms=? WHERE batch_id=?',
        (state,proof['receipt_id'] if proof else None,v.canonical(proof) if proof else None,c.now(),batch['batch_id']))
    return {'batch_id':batch['batch_id'],'state':state,'source_operation_id':batch['operation_id'],
        'source_receipt_id':proof['receipt_id'] if proof else None,'operation_status_checked':True,
        'source_effect_repeated':False,'read_back_verified':bool(mark),
        'active_request_ref':proof['active_request_ref'] if proof else None}


def after_commit(control):
    bid=control.original_request.get('consolidation_batch_id')
    if not bid:return None
    control.c.fault('pm65_promotion_before_ledger',batch_id=bid)
    with locked(control):
        observation=inspect_operation(control,bid)
        control.need(observation['state']=='committed','REQUEST_RECOVERY_INCOMPLETE','Committed promotion receipt could not be recovered.')
        with control.c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
            control.c._assert_continuity(conn);conn.pm_authorized=True
            result=apply_repair(control,conn,observation)
            control.c.fault('pm65_promotion_ledger_written',batch_id=bid)
    return result


def validate_queue_item(control,status):
    if status.get('prior_receipt_validation_required'):
        from memory_v65_consolidation_review_prior import verify_source
        verify_source(control,status)
    if not status.get('batch_receipt_validation_required'):return status
    with control.c.connection(plane='continuity',maintenance=True) as conn:
        control.c._assert_continuity(conn);batch,_,descriptor,_=read_batch(control,conn,status['batch_id'])
    proof=verify_receipt(control,batch,descriptor)
    control.need(status['receipt_id']==proof['receipt_id'],'REQUEST_RECOVERY_INCOMPLETE','Projected receipt changed.')
    if status.get('read_back'):
        control.need(status['read_back']['record_manifest_sha256']==proof['record_manifest_sha256'],
            'REQUEST_RECOVERY_INCOMPLETE','Readback manifest differs from source receipt.')
    expected=proof['records_by_origin'].get(status['origin_key'])
    control.need(status['record_refs']==expected,'REQUEST_RECOVERY_INCOMPLETE','Origin record references differ from the source receipt.')
    return {k:v for k,v in status.items() if k!='batch_receipt_validation_required'}
