# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded existing-receipt work and fresh exact-version readback.

No source mutation, request capture or semantic decision is performed here.
Worker calls run outside owner/task locks; final observation and ledger writes
run inside them. Only hashes and counters leave the internal source reader.
"""
import copy
import uuid
from pathlib import Path
from memory_v65_consolidation_batches import read_batch


def service(control,operation,**fields):
    c=control.c;c.remaining();deadline=c.deadline
    child=type(c)(c.L,c.db,c.explicit_direct,clock=c.clock,allowed_roots=c.allowed_roots,
        approval_attestor=c.approval_attestor,fault_hook=c.fault_hook,provider=c.provider)
    child.pm65_recovery_internal=True
    if hasattr(c,'native_request_identity'):child.native_request_identity=c.native_request_identity
    remaining=child.remaining
    def bounded():
        child.deadline=min(child.deadline,deadline)
        return remaining()
    child.remaining=bounded
    request={k:control.r[k] for k in ('project_id','store_epoch','host_session_key','agent_id','task_run_id','context_generation')}
    request.update(api_version=2,request_id=str(uuid.uuid4()),budget={'max_bytes':65536},deadline_ms=10000,**fields)
    request.setdefault('operation_id',str(uuid.uuid5(uuid.UUID(control.r.get('operation_id',control.r['request_id'])),operation)))
    return child.execute(operation,request)


def certificate(control,conn,batch):
    """Authenticate a historical readback marker, never claim current freshness."""
    if batch['read_back_ms'] is None:return None
    v=control.v;proof=v.strict_loads(batch['proof_json']) if batch['proof_json'] else {}
    checked=proof.get('read_back')
    control.need(type(checked) is dict and proof.get('read_back_verified') is True and
        checked.get('verified_ms')==batch['read_back_ms'] and
        checked.get('source_receipt_id')==batch['receipt_id'] and
        checked.get('batch_id')==batch['batch_id'] and
        checked.get('record_manifest_sha256')==proof.get('record_manifest_sha256'),
        'REQUEST_RECOVERY_INCOMPLETE','Batch readback marker lacks its exact proof.')
    receipt=conn.execute('SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=?',
        (control.f._owner(),checked.get('operation_id'))).fetchone()
    control.need(receipt is not None and receipt['operation_type']=='consolidation_follow_up' and
        receipt['task_run_id']==control.r['task_run_id'] and receipt['store_epoch']==control.r['store_epoch'],
        'REQUEST_RECOVERY_INCOMPLETE','Readback receipt is missing or belongs to another task.')
    data=v.strict_loads(receipt['result_json']).get('data',{})
    control.need(data.get('read_back')==checked and data.get('read_back_verified') is True,
        'REQUEST_RECOVERY_INCOMPLETE','Readback marker differs from its immutable receipt.')
    return copy.deepcopy(checked)


class _Rows:
    """The three reads memory_v62_sources.erased_by_the_person makes, on this step's own connection."""
    def __init__(self,conn,v):self.conn,self.json=conn,v.strict_loads
    def rows(self,sql,args,limit):return self.conn.execute(sql+' LIMIT ?',(*args,limit)).fetchall()
    def one(self,sql,args):return self.conn.execute(sql,args).fetchone()


def inspect(control,observation):
    """Read all committed versions and bounded job effects on fresh connections.

    8.1.0: the person may answer, correct, delete or erase a record in the control panel before it could be read back
    (the search model was still loading, the call was cut off). The version that was saved is still read back; its
    vector went with the click and is not owed any more, and the words of an erased one can't be compared."""
    c,v,r=control.c,control.v,control.r;batch=observation['batch'];proof=observation['proof']
    sources=v.load_module('pm650_follow_up_effects','memory_v62_sources.py');snapshot=sources.prepare_effects(control)
    with c.connection(maintenance=True) as conn:
        task=control._task(conn);scope=v.strict_loads(task['scope_json']);c._clock_validate(conn)
        row=conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(proof['receipt_id'],)).fetchone()
        control.need(row is not None and row['operation_id']==batch['operation_id'] and
            row['task_run_id']==r['task_run_id'] and row['owner_key']==control.f._owner() and row['store_epoch']==r['store_epoch'],
            'REQUEST_RECOVERY_INCOMPLETE','Source receipt changed during fresh readback.')
        vm=v.strict_loads(row['validation_manifest_json']);result=v.strict_loads(row['result_json'])
        records=vm.get('source_manifest',[])
        control.need(records==result.get('records') and v.digest(records)==proof['record_manifest_sha256'],
            'REQUEST_RECOVERY_INCOMPLETE','Source manifest changed during readback.')
        total=0;by_key={};historical=0;replaced=set();wiped=set();rows=_Rows(conn,v)
        for ref in records:
            c.remaining();key=(ref['kind'],ref['id'],ref['version'])
            raw=conn.execute('SELECT * FROM pm_versions WHERE kind=? AND record_id=? AND version=?',key).fetchone()
            control.need(raw is not None and raw['operation_id']==batch['operation_id'],
                'CONSOLIDATION_READBACK_FAILED','Exact committed record version is unavailable.')
            total+=len(raw['payload_json'].encode())
            control.need(total<=65536,'CONTEXT_INCOMPLETE','Complete record readback exceeds64 KiB.')
            head,payload=c._head(conn,*key)
            if head is not None and head['current_version']!=ref['version']:
                replaced.add(key[:2]);latest=c._head(conn,*key[:2])[1]
                if latest is not None and sources.erased_by_the_person(control,rows,head,latest,key):wiped.add(key[:2])
            control.need(payload is not None and (v.digest(payload)==ref['payload_sha256'] or key[:2] in wiped) and
                all(payload.get(k)==ref[k] for k in ('kind','id','version','authority','status')) and
                payload['authority']!='user_intent' and c._scope_matches(payload['scope'],scope),
                'CONSOLIDATION_READBACK_FAILED','Committed record bytes, scope or authority differ.')
            control.need(v.strict_loads(raw['author_json'])=={k:r[k] for k in ('host_session_key','agent_id','task_run_id')},
                'CONSOLIDATION_READBACK_FAILED','Committed record author differs from its task.')
            by_key[key[:2]]=payload;historical+=int(head['current_version']!=ref['version'])
        expected=vm.get('expected_jobs');listed=result.get('follow_up',{}).get('job_ids')
        jobs=[dict(j) for j in conn.execute('SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY job_id LIMIT 35',(proof['receipt_id'],))]
        control.need(type(expected) is list and type(listed) is list and 2<=len(jobs)<=34 and
            len(expected)==len(listed)==len(set(listed))==len(jobs) and
            set(listed)=={j['job_id'] for j in jobs}=={j['job_id'] for j in expected},
            'CONSOLIDATION_READBACK_FAILED','Exact receipt job inventory is incomplete or enlarged.')
        pins={j['job_id']:j for j in expected};provider=vm.get('provider_contract',{})
        current=snapshot.get('provider_contract',{})
        same_provider=all(current.get(k)==provider.get(k) for k in ('identity','config_sha256','policy_config_hash','embeddings_enabled'))
        config=(c.directory/'config.yaml').stat()
        control.need(tuple(current.get('signature',()))==(config.st_dev,config.st_ino,config.st_size,config.st_mtime_ns,config.st_ctime_ns),
            'STALE_EVIDENCE','Configuration changed during follow-up inspection.')
        observed=[]
        for job in jobs:
            c.remaining();target=v.strict_loads(job['target_json']);data=v.strict_loads(job['payload_json'])
            actual={'job_id':job['job_id'],'kind':job['kind'],'target':target,'payload':data,
                'input_sha256':job['input_sha256'],'dedupe_key':job['dedupe_key']}
            pin=pins[job['job_id']];textless=job['kind']=='embedding' and (target.get('kind'),target.get('id')) in wiped
            control.need(job['store_epoch']==r['store_epoch'] and ({**actual,'payload':None}=={**pin,'payload':None} if textless else actual==pin and
                v.digest(data)==job['input_sha256'] and v.digest({'kind':job['kind'],'target':target,'payload':data,'receipt':proof['receipt_id']})==job['dedupe_key']),
                'CONSOLIDATION_READBACK_FAILED','Receipt job differs from its immutable contract.')
            done=False;basis='pending'
            if job['kind']=='embedding':
                source=by_key.get((target.get('kind'),target.get('id')))
                control.need(source is not None and source['version']==target.get('version') and
                    target.get('provider')==provider.get('identity') and
                    (textless or data=={'text':c._embedding_input(source)} and v.digest(data['text'].encode())==target.get('input_sha256')),
                    'CONSOLIDATION_READBACK_FAILED','Embedding target differs from committed source.')
                if (target['kind'],target['id']) in replaced:
                    # the write of the later version took this one's vector with it, or the job runs after it and ends as obsolete
                    done=job['state'] in {'succeeded','obsolete','blocked'} or c._vector_owed(job,provider)
                    basis='replaced_by_a_later_version' if done else 'pending'
                elif same_provider and job['state']=='blocked' and provider.get('embeddings_enabled') is False and provider.get('blocked_allowed') is True:
                    done=True;basis='explicit_disabled_contract'
                elif same_provider and job['state']=='succeeded':
                    done=c._existing_vector(conn,target,provider['identity']) is not None;basis='exact_vector' if done else 'vector_missing'
                elif same_provider and c._vector_owed(job,provider):
                    done=True;basis='owed_until_this_computer_has_a_search_model'      # 8.1.0
            elif job['kind']=='projection_refresh':
                if job['state']=='succeeded' and snapshot.get('available'):
                    st=Path(snapshot['path']).stat()
                    done=tuple(snapshot['signature'])==(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns) and c._projection_covers(c.L._index_projection_state(conn),job,snapshot['config'],snapshot['content_sha256'])
                    basis='current_projection' if done else 'projection_changed'
            elif job['kind']=='continuity_delivery':
                ack=v.strict_loads(job['result_json']) if job['result_json'] else {}
                inbox=snapshot.get('continuity_inbox',{}).get(job['job_id'])
                done=bool(job['state'] in {'succeeded','obsolete'} and inbox is not None and
                    inbox['task_run_id']==r['task_run_id'] and inbox['payload_sha256']==job['input_sha256'] and
                    ack.get('task_run_id')==r['task_run_id'] and ack.get('context_generation')==vm['context_generation'] and
                    ack.get('state') in {'applied','obsolete'} and
                    all(ack.get(k)==value for k,value in v.strict_loads(inbox['result_json']).items()))
                basis='exact_delivery_acknowledgement' if done else 'delivery_pending'
            else:control.need(False,'CONSOLIDATION_READBACK_FAILED','Unexpected receipt job kind.')
            observed.append({'job_id':job['job_id'],'kind':job['kind'],'state':job['state'],'verified':bool(done),'basis':basis})
        return {'records_read':len(records),'record_bytes':total,'historical_versions':historical,
            'record_manifest_sha256':proof['record_manifest_sha256'],'jobs':observed,
            'follow_up_complete':all(j['verified'] for j in observed),'verified_ms':c.now()}


def write_result(control,conn,observation,checked):
    from memory_v65_consolidation_lineage import carried
    c,v,r=control.c,control.v,control.r;batch,_,descriptor,_=read_batch(control,conn,r['batch_id'])
    control.need(batch['state']=='committed' and batch['descriptor_sha256']==observation['batch']['descriptor_sha256'],
        'STALE_DISPOSITION','Batch changed before follow-up bookkeeping.')
    prior=certificate(control,conn,batch)
    result={'batch_id':batch['batch_id'],'source_operation_id':batch['operation_id'],
        'source_receipt_id':observation['proof']['receipt_id'],'source_effect_repeated':False,
        'records_read':checked['records_read'],'historical_versions':checked['historical_versions'],
        'follow_up_complete':checked['follow_up_complete'],'pending_jobs':sum(not j['verified'] for j in checked['jobs']),
        'job_observation_sha256':v.digest(checked['jobs']),'read_back_verified':bool(prior),'read_back':prior,
        'fresh_observation':True,'read_back_is_historical':bool(prior),'current_request_completion_verified':False}
    if not checked['follow_up_complete']:return result
    proof=copy.deepcopy(observation['proof']);mark={'operation_id':r['operation_id'],'batch_id':batch['batch_id'],
        'source_receipt_id':proof['receipt_id'],'verified_ms':checked['verified_ms'],
        'record_manifest_sha256':checked['record_manifest_sha256'],'record_count':checked['records_read'],
        'job_observation_sha256':result['job_observation_sha256'],'basis':'fresh_exact_versions_and_receipt_effects'}
    proof.update(read_back_verified=True,read_back=mark)
    for item in descriptor['origins']:
        row=conn.execute('SELECT * FROM pm65_consolidation_items WHERE origin_key=?',(item['origin_key'],)).fetchone()
        lineage=carried(control,conn,row) if row is not None else None
        if lineage:control.need(lineage['anchor_id']==batch['anchor_id'],'REQUEST_RECOVERY_INCOMPLETE','Readback lineage anchor differs.')
        control.need(row is not None and row['batch_operation_id']==batch['operation_id'] and
            row['decision_revision']==item['decision_revision'] and row['disposition'] in ({'superseded'} if lineage else {'promoted','read_back'}) and
            v.strict_loads('{"refs":'+row['record_refs_json']+'}')['refs']==proof['records_by_origin'][item['origin_key']],
            'REQUEST_RECOVERY_INCOMPLETE','Promoted origin differs before readback.')
        conn.execute('UPDATE pm65_consolidation_items SET disposition=?,updated_ms=? WHERE origin_key=?',
            ('superseded' if lineage else 'read_back',c.now(),item['origin_key']))
    conn.execute('UPDATE pm65_consolidation_batches SET proof_json=?,read_back_ms=?,updated_ms=? WHERE batch_id=?',
        (v.canonical(proof),mark['verified_ms'],c.now(),batch['batch_id']))
    result.update(read_back_verified=True,read_back=mark,read_back_is_historical=False);return result
