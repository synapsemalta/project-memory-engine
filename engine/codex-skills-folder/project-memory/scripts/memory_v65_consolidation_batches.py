# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Immutable consolidation plans and proof checks; no source effects here."""
import copy
import json
import re
import uuid
from memory_v65_consolidation_store import OWNER_FIELDS,prepare,ingest,inspect_item


def reject_source_uuid(control,conn):
    """Planning reserves source identity even before request_plan_action."""
    if control.v.table_exists(conn,'pm65_consolidation_batches'):
        control.need(conn.execute('SELECT 1 FROM pm65_consolidation_batches WHERE operation_id=?',
            (control.r['operation_id'],)).fetchone() is None,
            'IDEMPOTENCY_KEY_REUSE','Operation ID is reserved for a planned source batch.')


def references(control,values,*,max_items=128):
    control.need(type(values) is list and 1<=len(values)<=32,'VALIDATION_ERROR','One to32 checkpoint references required.')
    prepared=[];keys=set();checkpoints=set()
    for ref in values:
        control.need(type(ref) is dict and set(ref)=={'checkpoint_id','payload_sha256','origin_keys'},
                     'VALIDATION_ERROR','Invalid origin references.')
        control.v.identifier(ref['checkpoint_id'],'checkpoint_id')
        control.need(ref['checkpoint_id'] not in checkpoints,'VALIDATION_ERROR','Duplicate checkpoint reference.')
        checkpoints.add(ref['checkpoint_id']);selected=ref['origin_keys']
        control.need(type(selected) is list and 1<=len(selected)<=128 and all(type(k) is str and
            re.fullmatch('[0-9a-f]{64}',k) for k in selected) and len(selected)==len(set(selected)),
            'VALIDATION_ERROR','Distinct exact origin keys required.')
        value=prepare(control,ref['checkpoint_id'],ref['payload_sha256'])
        available={item['origin_key']:item for item in value['origin']['items']}
        control.need(all(k in available for k in selected),'OWNER_MISMATCH','Missing or transient origin.')
        value['selected']=[available[k] for k in sorted(selected)];prepared.append(value);keys.update(selected)
        control.need(len(keys)<=max_items,'CONSOLIDATION_PASS_LIMIT','Pass exceeds its configured original-item limit.')
    return prepared


def freeze(control,conn,prepared):
    result=[]
    for value in prepared:
        ingest(control,conn,value)
        for item in value['selected']:
            state=inspect_item(control,conn,item)
            control.need(state.get('consolidation_state',state['disposition'])=='undecided' and state['batch_operation_id'] is None,
                         'CONSOLIDATION_ITEM_LOCKED','Pass origins must be undecided and unbatched.')
            result.append({'origin_key':item['origin_key'],'checkpoint_id':item['checkpoint_id'],
                'payload_sha256':item['payload_sha256'],'decision_revision':state['decision_revision'],
                'decision_sha256':control.v.digest(state['decision'])})
    return sorted(result,key=lambda x:x['origin_key'])


def read_pass(control,conn,pass_id):
    row=conn.execute('SELECT * FROM pm65_consolidation_passes WHERE pass_id=?',(pass_id,)).fetchone()
    control.need(row is not None,'CONSOLIDATION_PASS_MISSING','The exact pass is unavailable.')
    control.need(all(row[k]==control.r[k] for k in OWNER_FIELDS),'OWNER_MISMATCH','Pass belongs to another owner/task.')
    row=dict(row);origins=json.loads(row['origins_json'])
    control.need(type(origins) is list and 1<=len(origins)<=128 and control.v.digest(origins)==row['origins_sha256'],
                 'REQUEST_RECOVERY_INCOMPLETE','Frozen origin list changed.')
    receipt=conn.execute('SELECT result_json FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=? AND operation_type=?',
        (control.f._owner(),row['begin_operation_id'],'consolidation_begin')).fetchone()
    control.need(receipt is not None,'REQUEST_RECOVERY_INCOMPLETE','Pass receipt is missing.')
    data=control.v.strict_loads(receipt[0]).get('data',{})
    control.need(data.get('pass_id')==pass_id and data.get('origins_sha256')==row['origins_sha256'] and
        data.get('task_fence')==row['task_fence'],'REQUEST_RECOVERY_INCOMPLETE','Pass differs from its receipt.')
    from memory_v65_consolidation_config import pinned
    limits=pinned(control,conn,row)
    control.need(len(origins)<=limits['max_items_per_pass'] and
        row['next_batch_no']<=limits['max_batches_per_pass']+1,
        'REQUEST_RECOVERY_INCOMPLETE','Stored pass exceeds its original receipted limits.')
    from memory_v65_consolidation_retire import certificate
    certificate(control,conn,row)
    return row,origins


def read_batch(control,conn,batch_id):
    row=conn.execute('SELECT * FROM pm65_consolidation_batches WHERE batch_id=?',(batch_id,)).fetchone()
    control.need(row is not None,'CONSOLIDATION_BATCH_MISSING','The exact batch is unavailable.')
    row=dict(row);passed,frozen=read_pass(control,conn,row['pass_id'])
    descriptor=control.v.strict_loads(row['descriptor_json'])
    control.need(control.v.digest(descriptor)==row['descriptor_sha256'],
                 'REQUEST_RECOVERY_INCOMPLETE','Batch descriptor changed.')
    control.need(all(descriptor.get(k)==row[k] for k in ('pass_id','anchor_id','payload_sha256','context_generation','batch_no')) and
        control.v.canonical(descriptor.get('active_request_ref'))==row['active_request_json'],
        'REQUEST_RECOVERY_INCOMPLETE','Batch routing fields differ from the immutable descriptor.')
    frozen_by_key={x['origin_key']:x for x in frozen}
    control.need(type(descriptor.get('origins')) is list and
        all(frozen_by_key.get(x.get('origin_key'))==x for x in descriptor['origins']) and
        {x['origin_key'] for x in descriptor['origins']}==set(descriptor['origin_records']),
        'REQUEST_RECOVERY_INCOMPLETE','Batch origins differ from the frozen pass.')
    expected=str(uuid.uuid5(uuid.UUID(control.r['project_id']),control.v.canonical([
        control.r['task_run_id'],row['anchor_id'],row['payload_sha256'],
        sorted(descriptor['origin_records']),row['batch_no']])))
    control.need(row['operation_id']==expected and row['batch_id']=='CB-'+expected,
                 'REQUEST_RECOVERY_INCOMPLETE','Batch operation identity changed.')
    receipt=conn.execute('SELECT result_json FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=? AND operation_type=?',
        (control.f._owner(),row['plan_operation_id'],'consolidation_plan')).fetchone()
    control.need(receipt is not None,'REQUEST_RECOVERY_INCOMPLETE','Batch planning receipt is missing.')
    result=control.v.strict_loads(receipt[0]).get('data',{}).get('batch',{})
    control.need(result.get('batch_id')==batch_id and result.get('descriptor_sha256')==row['descriptor_sha256'],
                 'REQUEST_RECOVERY_INCOMPLETE','Batch does not match its planning receipt.')
    return row,passed,descriptor,frozen


def source_contract(control,request):
    items=request.get('items');outputs=request.get('output_records');mapping=request.get('origin_records')
    control.need(type(items) is list and 1<=len(items)<=32,'VALIDATION_ERROR','A batch has at most32 source items.')
    targets=[];seen=set()
    for item in items:
        control.need(type(item) is dict,'VALIDATION_ERROR','Source item must be an object.')
        control.c._kind(item.get('kind'));control.v.identifier(item.get('id'),'record id')
        control._int(item.get('expected_version'),'expected_version')
        key=(item['kind'],item['id']);control.need(key not in seen,'VALIDATION_ERROR','Duplicate source target.')
        seen.add(key);targets.append({k:item[k] for k in ('kind','id','expected_version')})
    def refs(values):
        control.need(type(values) is list and 1<=len(values)<=32,'VALIDATION_ERROR','Bounded exact record references required.')
        found=[]
        for ref in values:
            control.need(type(ref) is dict and set(ref)=={'kind','id'},'VALIDATION_ERROR','Use exact kind/id record pairs.')
            control.c._kind(ref['kind']);control.v.identifier(ref['id'],'record id');found.append((ref['kind'],ref['id']))
        control.need(len(found)==len(set(found)),'VALIDATION_ERROR','Duplicate record mapping.')
        return set(found)
    control.need(type(outputs) is dict and 1<=len(outputs)<=32,'VALIDATION_ERROR','Explicit declared output mapping required.')
    output_targets=set()
    for key,value in outputs.items():control.v.identifier(key,'output id');output_targets.update(refs(value))
    control.need(output_targets==seen,'COMPLETION_EVIDENCE_INCOMPLETE','Every source target needs its declared output.')
    control.need(type(mapping) is dict and 1<=len(mapping)<=128,'VALIDATION_ERROR','Explicit origin-to-record mapping required.')
    origin_targets=set()
    for key,value in mapping.items():
        control.need(type(key) is str and re.fullmatch('[0-9a-f]{64}',key),'VALIDATION_ERROR','Invalid origin key.')
        selected=refs(value);control.need(selected<=seen,'VALIDATION_ERROR','Origin points outside the batch.');origin_targets.update(selected)
    control.need(origin_targets==seen,'VALIDATION_ERROR','Every source target must trace to an original item.')
    dependencies=request.get('dependencies',[]);control.c._refs(dependencies,field='dependencies')
    content={'items':items,'output_records':outputs,'dependencies':dependencies}
    control.need(len(control.v.canonical(content).encode())<=65536,'VALIDATION_ERROR','Batch source content exceeds64 KiB.')
    return {'source_sha256':control.v.digest(content),'targets':targets,
            'output_records':copy.deepcopy(outputs),'origin_records':copy.deepcopy(mapping)}


def check_origins(control,conn,origins,*,operation_id=None):
    for frozen in origins:
        row=conn.execute('SELECT * FROM pm65_consolidation_items WHERE origin_key=?',(frozen['origin_key'],)).fetchone()
        control.need(row is not None and row['checkpoint_id']==frozen['checkpoint_id'] and
            row['decision_revision']==frozen['decision_revision'] and
            control.v.digest(control.v.strict_loads(row['decision_json']) if row['decision_json'] else None)==frozen['decision_sha256'],
            'STALE_DISPOSITION','A frozen origin decision changed.')
        from memory_v65_consolidation_lineage import available
        available(control,conn,row,anchor_id=control.r.get('anchor_id') or control.r.get('checkpoint_id'),operation_id=operation_id)


def batch_item(control,conn,row,item):
    from memory_v65_consolidation_follow_up import certificate
    from memory_v65_consolidation_lineage import carried
    batch=conn.execute('SELECT batch_id FROM pm65_consolidation_batches WHERE operation_id=?',(row['batch_operation_id'],)).fetchone()
    control.need(batch is not None,'REQUEST_RECOVERY_INCOMPLETE','Origin batch is missing.')
    batch,passed,descriptor,_=read_batch(control,conn,batch[0])
    frozen=next((x for x in descriptor['origins'] if x['origin_key']==item['origin_key']),None)
    control.need(frozen is not None and frozen['checkpoint_id']==item['checkpoint_id'] and
        frozen['payload_sha256']==item['payload_sha256'] and frozen['decision_revision']==row['decision_revision'] and
        frozen['decision_sha256']==control.v.digest(control.v.strict_loads(row['decision_json']) if row['decision_json'] else None),
        'REQUEST_RECOVERY_INCOMPLETE','Batched origin differs from its immutable plan.')
    mark=certificate(control,conn,batch)
    lineage=carried(control,conn,row)
    if lineage:control.need(lineage['anchor_id']==batch['anchor_id'],'REQUEST_RECOVERY_INCOMPLETE','Batch differs from carry-forward anchor.')
    expected='planned' if batch['state'] in {'planned','reserved'} else ('read_back' if mark else 'promoted') if batch['state']=='committed' else None
    control.need(expected is not None and row['disposition']==('superseded' if lineage else expected),
                 'REQUEST_RECOVERY_INCOMPLETE','Origin state differs from its batch.')
    return {'disposition':row['disposition'],'disposition_persisted':True,'decision_revision':row['decision_revision'],
        'consolidation_state':expected,'lineage':lineage,
        'decision':control.v.strict_loads(row['decision_json']) if row['decision_json'] else None,
        'batch_operation_id':batch['operation_id'],'batch_id':batch['batch_id'],
        'origin_key':item['origin_key'],'record_refs':json.loads(row['record_refs_json']) if row['record_refs_json'] else None,
        'read_back':mark,'read_back_is_historical':bool(mark),
        'receipt_id':batch['receipt_id'],'batch_receipt_validation_required':batch['state']=='committed'}
