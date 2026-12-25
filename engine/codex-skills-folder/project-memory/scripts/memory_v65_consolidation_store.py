# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Working-store item ledger and anchor provenance; no durable record writes.

Only guarded callers may use these functions inside their existing transaction.
Fresh checkpoint integrity is not a semantic attestation. Dispositions remain
provisional, and committed promotion state can never be overwritten here.
"""

from memory_v65_features import feature_enabled
import copy
import re
from memory_v65_consolidation_items import catalog
from memory_v65_schema import ensure

CHOICES={'kept_provisional','rejected','superseded','conflict','undecided'}
OWNER_FIELDS=('project_id','store_epoch','task_run_id','host_session_key','agent_id')


def enabled(control):
    raw=control.c.L.read_config_block(str(control.c.directory),'continuity')
    return feature_enabled(control.c, 'v65_consolidation_enabled', raw)


def prepare(control,checkpoint_id,payload_sha256):
    reader=control.v.load_module('pm650_consolidation_readback','memory_v62_checkpoint.py')
    saved=reader.read_exact(control,checkpoint_id)
    control.need(saved['checkpoint']['payload_sha256']==payload_sha256,
                 'CHECKPOINT_READBACK_FAILED','The supplied checkpoint hash differs from exact readback.')
    control.need(saved['payload'].get('context_generation',-1)<=control.r['context_generation'],
                 'REQUEST_RECOVERY_INCOMPLETE','Future-generation origins cannot be reviewed.')
    try:
        origin=catalog(checkpoint_id,payload_sha256,saved['payload'],
            project_id=control.r['project_id'],task_run_id=control.r['task_run_id'])
    except (ValueError,TypeError,UnicodeError):
        control.need(False,'REQUEST_RECOVERY_INCOMPLETE','Checkpoint catalog integrity failed.')
    return {'checkpoint_id':checkpoint_id,'payload_sha256':payload_sha256,'origin':origin}


def _transaction(control,conn):
    control.need(conn.in_transaction,'VALIDATION_ERROR','Consolidation needs the caller\'s transaction.')


def _header(control,conn,checkpoint_id):
    row=conn.execute('SELECT * FROM pm65_consolidation_checkpoints WHERE checkpoint_id=?',(checkpoint_id,)).fetchone()
    if row is None:return None
    control.need(all(row[k]==control.r[k] for k in OWNER_FIELDS),'OWNER_MISMATCH','Origin ledger owner differs.')
    return dict(row)


def _immutable(control,row,item,category):
    control.need(all(row[k]==item[k] for k in ('checkpoint_id','field','entry_sha256','occurrences')) and
        row['entry_json']==control.v.canonical(item['value']) and row['category']==category,
        'REQUEST_RECOVERY_INCOMPLETE','Immutable origin ledger fields differ from the checkpoint.')


def ingest(control,conn,prepared):
    _transaction(control,conn);ensure(conn);c,v,r=control.c,control.v,control.r
    cp=prepared['checkpoint_id'];origin=prepared['origin'];now=c.now()
    current=conn.execute('SELECT payload_sha256 FROM checkpoints WHERE checkpoint_id=?',(cp,)).fetchone()
    control.need(current is not None and current[0]==prepared['payload_sha256'],
                 'CHECKPOINT_READBACK_FAILED','Checkpoint changed before ledger registration.')
    expected={**{k:r[k] for k in OWNER_FIELDS},'payload_sha256':prepared['payload_sha256'],
        'context_generation':origin['context_generation'],'active_request_json':v.canonical(origin['active_request_ref']),
        'scope_sha256':origin['scope_sha256']}
    header=_header(control,conn,cp)
    if header:
        control.need(all(header[k]==value for k,value in expected.items()),
                     'REQUEST_RECOVERY_INCOMPLETE','Immutable checkpoint registration differs.')
    else:
        c._insert(conn,'pm65_consolidation_checkpoints',{'checkpoint_id':cp,**expected,
            'verified_ms':now,'verification_basis':'exact_checkpoint_integrity_readback'})
    from memory_v65_consolidation_lineage import policy
    anchor_policy=policy(control,conn,cp)
    derived=bool(anchor_policy and anchor_policy['mode']=='derived_only')
    for category,items in (('candidate',origin['items']),('transient',origin['transient_items'])):
        for item in items:
            row=conn.execute('SELECT * FROM pm65_consolidation_items WHERE origin_key=?',(item['origin_key'],)).fetchone()
            if row:_immutable(control,row,item,category)
            else:c._insert(conn,'pm65_consolidation_items',{
                'origin_key':item['origin_key'],'checkpoint_id':cp,'field':item['field'],
                'entry_sha256':item['entry_sha256'],'entry_json':v.canonical(item['value']),
                'occurrences':item['occurrences'],'category':category,
                'disposition':'undecided' if category=='candidate' and not derived else 'kept_provisional',
                'decision_revision':0,'created_ms':now,'updated_ms':now})
    # A freshly verified current head is later than every earlier checkpoint of
    # this exact task, even when their timestamps tie. No payload is deleted.
    latest=conn.execute('''SELECT s.last_checkpoint_id FROM pm_task_state s
        JOIN pm65_consolidation_checkpoints v ON v.checkpoint_id=s.last_checkpoint_id
        WHERE s.task_run_id=? AND v.project_id=? AND v.store_epoch=?
        AND v.host_session_key=? AND v.agent_id=?''',
        (r['task_run_id'],r['project_id'],r['store_epoch'],r['host_session_key'],r['agent_id'])).fetchone()
    if latest:
        conn.execute('''UPDATE pm65_consolidation_items SET disposition='transient',decision_json=?,updated_ms=?
            WHERE category='transient' AND disposition='kept_provisional' AND checkpoint_id!=?
            AND checkpoint_id IN (SELECT checkpoint_id FROM pm65_consolidation_checkpoints
                WHERE task_run_id=? AND project_id=? AND store_epoch=? AND host_session_key=? AND agent_id=?)''',
            (v.canonical({'basis':'newer_verified_current_checkpoint','checkpoint_id':latest[0],
                          'semantic_decision':False}),now,latest[0],r['task_run_id'],r['project_id'],r['store_epoch'],r['host_session_key'],r['agent_id']))
    return origin


def inspect_item(control,conn,item):
    from memory_v65_consolidation_lineage import derived_status,carried
    if not control.v.table_exists(conn,'pm65_consolidation_items'):return None
    row=conn.execute('SELECT * FROM pm65_consolidation_items WHERE origin_key=?',(item['origin_key'],)).fetchone()
    if row is None:return derived_status(control,conn,item)
    header=_header(control,conn,item['checkpoint_id'])
    control.need(header is not None and header['payload_sha256']==item['payload_sha256'],
                 'REQUEST_RECOVERY_INCOMPLETE','Origin checkpoint registration is missing or changed.')
    _immutable(control,row,item,'candidate')
    derived=derived_status(control,conn,item,row)
    if derived:return derived
    if row['batch_operation_id'] is not None:
        from memory_v65_consolidation_batches import batch_item
        return batch_item(control,conn,row,item)
    lineage=carried(control,conn,row)
    previous='undecided' if lineage else row['disposition']
    decision=control.v.strict_loads(row['decision_json']) if row['decision_json'] else None
    if decision and 'prior_promotion' in decision:
        from memory_v65_consolidation_review_prior import saved_review
        return saved_review(control,conn,row)
    if row['decision_revision']:
        history=conn.execute('SELECT * FROM pm65_consolidation_decisions WHERE origin_key=? AND revision=?',
            (item['origin_key'],row['decision_revision'])).fetchone()
        control.need(history is not None and history['decision_json']==row['decision_json'] and
            history['disposition']==previous and history['operation_id']==(decision or {}).get('operation_id'),
            'REQUEST_RECOVERY_INCOMPLETE','Disposition history is missing or differs from the current item.')
        receipt=conn.execute('SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=?',
            (control.f._owner(),history['operation_id'])).fetchone()
        control.need(receipt is not None and receipt['operation_type']=='consolidation_disposition' and
            receipt['task_run_id']==control.r['task_run_id'] and receipt['store_epoch']==control.r['store_epoch'],
            'REQUEST_RECOVERY_INCOMPLETE','Disposition receipt is missing or belongs to another scope.')
        result=control.v.strict_loads(receipt['result_json']);data=result.get('data',{})
        matches=[x for x in data.get('items',[]) if x.get('origin_key')==item['origin_key']]
        control.need(len(matches)==1 and matches[0]=={'origin_key':item['origin_key'],
            'disposition':previous,'decision_revision':row['decision_revision'],
            'decision_sha256':control.v.digest(decision)} and
            data.get('active_request_ref')==decision.get('active_request_ref') and
            data.get('context_generation')==decision.get('context_generation'),
            'REQUEST_RECOVERY_INCOMPLETE','Disposition does not match its immutable receipt.')
    else:
        control.need(previous=='undecided' and decision is None,
                     'REQUEST_RECOVERY_INCOMPLETE','An undecided origin cannot claim an unreceipted disposition.')
    return {'disposition':row['disposition'],'disposition_persisted':True,
        'consolidation_state':previous,'lineage':lineage,
        'decision_revision':row['decision_revision'],
        'decision':decision,
        'batch_operation_id':row['batch_operation_id']}


def decide(control,conn,item,decision,*,ref=None):
    _transaction(control,conn);current=inspect_item(control,conn,item)
    control.need(current is not None,'REQUEST_RECOVERY_INCOMPLETE','Origin was not registered.')
    control.need(not current.get('derived_anchor'),'CONSOLIDATION_DERIVED_ANCHOR',
        'Derived-only anchor content is provisional support; record independent facts in a reviewable checkpoint.')
    control.need(current['disposition'] in CHOICES and current['batch_operation_id'] is None,
                 'CONSOLIDATION_ITEM_LOCKED','A batched, promoted or transient item cannot be reclassified here.')
    control.need(current['decision_revision']==decision['expected_revision'],
                 'STALE_DISPOSITION','The origin disposition changed; read the current queue.')
    control.need(decision['disposition'] in CHOICES,'VALIDATION_ERROR','Unsupported provisional disposition.')
    revision=current['decision_revision']+1;now=control.c.now()
    record={'operation_id':control.r['operation_id'],'reason':decision['reason'],
        'active_request_ref':copy.deepcopy(ref or control.r['active_request_ref']),
        'context_generation':control.r['context_generation'],'semantic_decision_by':'host_ai',
        'current_input_confirmed':False,'durable_effect':False}
    encoded=control.v.canonical(record)
    conn.execute('DELETE FROM pm65_consolidation_lineage WHERE origin_key=?',(item['origin_key'],))
    control.c._insert(conn,'pm65_consolidation_decisions',{'origin_key':item['origin_key'],
        'revision':revision,'operation_id':control.r['operation_id'],'disposition':decision['disposition'],
        'decision_json':encoded,'decided_ms':now})
    conn.execute('''UPDATE pm65_consolidation_items SET disposition=?,decision_revision=?,decision_json=?,updated_ms=?
        WHERE origin_key=?''',(decision['disposition'],revision,encoded,now,item['origin_key']))
    return {'origin_key':item['origin_key'],'disposition':decision['disposition'],'decision_revision':revision,
            'decision_sha256':control.v.digest(record)}


def prepare_anchor(control):
    control.need(enabled(control),'CONSOLIDATION_DISABLED','Consolidation provenance is not enabled.')
    control.need(control.r.get('trigger') in {'consolidation_anchor','post_recovery_anchor'},
                 'VALIDATION_ERROR','Origin provenance requires an explicit anchor trigger.')
    mode=control.r.get('anchor_content','review_required')
    control.need(type(mode) is str and mode in {'derived_only','review_required'},
        'VALIDATION_ERROR','Anchor content must be derived_only or review_required.')
    refs=control.r.get('consolidates')
    control.need(type(refs) is list and 1<=len(refs)<=32,'VALIDATION_ERROR','Anchor needs one to32 checkpoint references.')
    prepared=[];seen=set();all_keys=set()
    for ref in refs:
        control.need(type(ref) is dict and set(ref)=={'checkpoint_id','payload_sha256','origin_keys'},
                     'VALIDATION_ERROR','Invalid checkpoint provenance reference.')
        control.v.identifier(ref['checkpoint_id'],'checkpoint_id')
        control.need(ref['checkpoint_id'] not in seen,'VALIDATION_ERROR','Duplicate provenance checkpoint.')
        seen.add(ref['checkpoint_id']);keys=ref['origin_keys']
        control.need(type(keys) is list and 1<=len(keys)<=128 and all(type(k) is str and
            re.fullmatch('[0-9a-f]{64}',k) for k in keys) and len(keys)==len(set(keys)),
            'VALIDATION_ERROR','Origin keys must be distinct exact hashes.')
        all_keys.update(keys);control.need(len(all_keys)<=128,'VALIDATION_ERROR','Anchor provenance exceeds128 origins.')
        value=prepare(control,ref['checkpoint_id'],ref['payload_sha256'])
        items={item['origin_key']:item for item in value['origin']['items']}
        control.need(all(key in items for key in keys),'OWNER_MISMATCH','Provenance references a missing or transient origin.')
        value['selected']=[items[key] for key in sorted(keys)];prepared.append(value)
    return prepared


def record_anchor(control,conn,checkpoint_id,payload,prepared):
    _transaction(control,conn);ensure(conn)
    selected=[]
    for value in prepared:
        ingest(control,conn,value)
        for item in value['selected']:
            state=inspect_item(control,conn,item)
            control.need(state.get('consolidation_state',state['disposition'])=='undecided' and state['batch_operation_id'] is None,
                         'CONSOLIDATION_ITEM_LOCKED','Only undecided, unbatched origins may enter a fresh anchor.')
            selected.append((item['origin_key'],state['decision_revision']))
    provenance=sorted(key for key,_ in selected)
    row={'anchor_id':checkpoint_id,**{k:control.r[k] for k in OWNER_FIELDS},
        'payload_sha256':control.v.digest(payload),'context_generation':control.r['context_generation'],
        'active_request_json':control.v.canonical(control.r['active_request_ref']),
        'operation_id':control.r['operation_id'],'provenance_sha256':control.v.digest(provenance),
        'created_ms':control.c.now()}
    control.c._insert(conn,'pm65_consolidation_anchors',row)
    for key,revision in selected:
        control.c._insert(conn,'pm65_consolidation_anchor_items',{'anchor_id':checkpoint_id,
            'origin_key':key,'origin_decision_revision':revision})
    from memory_v65_consolidation_lineage import record
    lineage=record(control,conn,checkpoint_id,payload,prepared)
    return {'anchor_id':checkpoint_id,'origin_count':len(selected),'provenance_sha256':row['provenance_sha256'],
            'durable_effect':False,'origins_settled':False,**lineage}
