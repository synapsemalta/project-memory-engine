# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Receipt-backed anchor content policy and older-generation provenance.

Superseded describes the original checkpoint's lineage, not successful promotion.
The batch state separately records whether consolidation is still unfinished.
No payload, original generation or semantic decision history is rewritten.
"""
import json
from memory_v65_consolidation_items import catalog

OWNER=('project_id','store_epoch','task_run_id','host_session_key','agent_id')


def anchor(control,conn,anchor_id):
    v,r=control.v,control.r
    row=conn.execute('SELECT * FROM pm65_consolidation_anchors WHERE anchor_id=?',(anchor_id,)).fetchone()
    control.need(row is not None and all(row[k]==r[k] for k in OWNER),
        'OWNER_MISMATCH','Anchor lineage belongs to another task or is missing.')
    receipt=conn.execute('SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=?',
        (control.f._owner(),row['operation_id'])).fetchone()
    control.need(receipt is not None and receipt['operation_type']=='checkpoint_task' and
        receipt['task_run_id']==r['task_run_id'] and receipt['store_epoch']==r['store_epoch'],
        'REQUEST_RECOVERY_INCOMPLETE','Explicit anchor checkpoint receipt is missing.')
    data=v.strict_loads(receipt['result_json']).get('data',{});saved=data.get('consolidation',{})
    links={x['origin_key']:x['origin_decision_revision'] for x in conn.execute(
        'SELECT * FROM pm65_consolidation_anchor_items WHERE anchor_id=? LIMIT 129',(anchor_id,))}
    control.need(1<=len(links)<=128,'REQUEST_RECOVERY_INCOMPLETE','Anchor provenance exceeds its bounded original-item set.')
    cp=conn.execute('SELECT payload_json,payload_sha256 FROM checkpoints WHERE checkpoint_id=?',(anchor_id,)).fetchone()
    control.need(cp is not None and len(cp['payload_json'].encode())<=65536,
        'CHECKPOINT_READBACK_FAILED','Anchor payload is missing or oversized.')
    body=v.strict_loads(cp['payload_json'])
    control.need(v.digest(body)==cp['payload_sha256']==row['payload_sha256']==data.get('payload_sha256') and
        data.get('checkpoint_id')==anchor_id and body.get('context_generation')==row['context_generation'] and
        body.get('active_request_ref')==v.strict_loads(row['active_request_json']) and
        body.get('project_id')==r['project_id'] and body.get('task_run_id')==r['task_run_id'] and
        saved.get('anchor_id')==anchor_id and saved.get('origin_count')==len(links) and
        v.digest(sorted(links))==row['provenance_sha256']==saved.get('provenance_sha256'),
        'REQUEST_RECOVERY_INCOMPLETE','Anchor payload, provenance or receipt differs.')
    return dict(row),saved,links,body


def policy(control,conn,checkpoint_id):
    v=control.v
    if not v.table_exists(conn,'pm65_consolidation_anchor_policy'):return None
    row=conn.execute('SELECT * FROM pm65_consolidation_anchor_policy WHERE anchor_id=?',(checkpoint_id,)).fetchone()
    if row is None:return None
    header,saved,_,body=anchor(control,conn,checkpoint_id)
    keys=json.loads(row['candidate_keys_json'])
    actual=catalog(checkpoint_id,header['payload_sha256'],body,
        project_id=control.r['project_id'],task_run_id=control.r['task_run_id'])
    expected=sorted(x['origin_key'] for x in actual['items'])
    proof={'mode':row['content_mode'],'candidate_keys_sha256':row['candidate_keys_sha256'],'candidate_count':len(expected)}
    control.need(keys==expected and v.digest(keys)==row['candidate_keys_sha256'] and saved.get('anchor_content')==proof,
        'REQUEST_RECOVERY_INCOMPLETE','Anchor content classification differs from its checkpoint receipt.')
    return proof


def carried(control,conn,row):
    v=control.v
    if not v.table_exists(conn,'pm65_consolidation_lineage'):return None
    link=conn.execute('SELECT * FROM pm65_consolidation_lineage WHERE origin_key=?',(row['origin_key'],)).fetchone()
    if link is None:return None
    header,saved,links,_=anchor(control,conn,link['anchor_id'])
    original=conn.execute('SELECT * FROM pm65_consolidation_checkpoints WHERE checkpoint_id=?',(row['checkpoint_id'],)).fetchone()
    control.need(original is not None and all(original[k]==control.r[k] for k in OWNER) and
        original['context_generation']==link['origin_generation']<link['anchor_generation']==header['context_generation'] and
        row['disposition']=='superseded' and row['decision_revision']==link['decision_revision']==links.get(row['origin_key']) and
        row['origin_key'] in saved.get('superseded_origin_keys',[]),
        'REQUEST_RECOVERY_INCOMPLETE','Older-generation lineage differs from its authenticated anchor.')
    return {'anchor_id':link['anchor_id'],'origin_generation':link['origin_generation'],
        'anchor_generation':link['anchor_generation'],'origin_key':row['origin_key'],
        'basis':'host_ai_current_anchor','supersession_proves_source_save':False}


def derived_status(control,conn,item,row=None):
    classification=policy(control,conn,item['checkpoint_id'])
    if not classification or classification['mode']!='derived_only':return None
    control.need(row is None or (row['disposition']=='kept_provisional' and row['decision_revision']==0 and
        row['decision_json'] is None and row['batch_operation_id'] is None),
        'REQUEST_RECOVERY_INCOMPLETE','Derived anchor item acquired an independent disposition.')
    return {'disposition':'kept_provisional','consolidation_state':'kept_provisional',
        'disposition_persisted':row is not None,'decision_revision':0,'decision':None,'batch_operation_id':None,
        'derived_anchor':True,'independent_origin':False,'anchor_content':classification,
        'classification_basis':'explicit_anchor_contract','original_items_settled':False}


def record(control,conn,checkpoint_id,payload,prepared):
    c,v,r=control.c,control.v,control.r
    mode=r.get('anchor_content','derived_only' if r['trigger']=='consolidation_anchor' else 'review_required')
    values=catalog(checkpoint_id,v.digest(payload),payload,project_id=r['project_id'],task_run_id=r['task_run_id'])
    keys=sorted(x['origin_key'] for x in values['items'])
    c._insert(conn,'pm65_consolidation_anchor_policy',{'anchor_id':checkpoint_id,'content_mode':mode,
        'candidate_keys_json':v.canonical(keys),'candidate_keys_sha256':v.digest(keys)})
    superseded=[]
    for value in prepared:
        generation=value['origin']['context_generation']
        if generation>=r['context_generation']:continue
        for item in value['selected']:
            key=item['origin_key'];row=conn.execute('SELECT * FROM pm65_consolidation_items WHERE origin_key=?',(key,)).fetchone()
            conn.execute('''INSERT INTO pm65_consolidation_lineage
                (origin_key,anchor_id,origin_generation,anchor_generation,decision_revision) VALUES(?,?,?,?,?)
                ON CONFLICT(origin_key) DO UPDATE SET anchor_id=excluded.anchor_id,
                anchor_generation=excluded.anchor_generation,decision_revision=excluded.decision_revision''',
                (key,checkpoint_id,generation,r['context_generation'],row['decision_revision']))
            conn.execute("UPDATE pm65_consolidation_items SET disposition='superseded',updated_ms=? WHERE origin_key=?",(c.now(),key))
            superseded.append(key)
    return {'anchor_content':{'mode':mode,'candidate_keys_sha256':v.digest(keys),'candidate_count':len(keys)},
        'superseded_origin_keys':sorted(superseded),'supersession_is_source_commit':False}


def available(control,conn,row,*,anchor_id=None,operation_id=None):
    lineage=carried(control,conn,row)
    expected='superseded' if lineage else 'undecided' if operation_id is None else 'planned'
    control.need(row['disposition']==expected and row['batch_operation_id']==operation_id,
        'CONSOLIDATION_ITEM_LOCKED','Origin is already batched or settled.')
    if lineage and anchor_id is not None:
        control.need(lineage['anchor_id']==anchor_id,'CONSOLIDATION_ANCHOR_REQUIRED','Carry-forward origin needs this exact current anchor.')
    return lineage


def settled(control,conn,row):
    lineage=carried(control,conn,row)
    if not lineage and row['disposition']=='read_back' and row['batch_operation_id'] is None:
        from memory_v65_consolidation_review_prior import saved_review
        reviewed=saved_review(control,conn,row)
        return reviewed['prior_promotion_review']['coverage']=='covered' and bool(reviewed['read_back'])
    if not lineage:return row['disposition'] in {'kept_provisional','rejected','superseded','conflict','read_back'}
    if row['batch_operation_id'] is None:return False
    from memory_v65_consolidation_follow_up import certificate
    from memory_v65_consolidation_batches import read_batch
    batch=conn.execute('SELECT batch_id FROM pm65_consolidation_batches WHERE operation_id=?',(row['batch_operation_id'],)).fetchone()
    control.need(batch is not None,'REQUEST_RECOVERY_INCOMPLETE','Carried origin batch is missing.')
    batch,_,descriptor,_=read_batch(control,conn,batch[0])
    control.need(row['origin_key'] in descriptor['origin_records'] and batch['anchor_id']==lineage['anchor_id'],
        'REQUEST_RECOVERY_INCOMPLETE','Carried origin batch lineage differs.')
    return batch['state']=='committed' and certificate(control,conn,batch) is not None
