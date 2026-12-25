# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Explicit old-epoch notice preservation and a new semantic-recapture barrier.

The original envelope/epoch is never changed or adopted as current meaning. A
completed paired restore plus explicit owner confirmation records a new pending
barrier. Its body is persisted with the control receipt before sidecar repair, so
an interruption cannot erase the need to recapture the actual user instruction.
"""
from __future__ import annotations
import copy
import os
import uuid


def validate_barrier(control,conn,event,body):
    """Authenticate the synthetic barrier from preserved receipt-bound metadata."""
    v=control.v
    resolution=v.strict_loads(event['epoch_resolution_json'])
    control.need(type(resolution) is dict and set(resolution)=={'kind','original_event_id','original_epoch','original_envelope_sha256',
        'original_envelope','restore_receipt_id','restore_operation_id','resolution_operation_id','requires_new_semantic_capture'}
        and resolution['kind']=='restored_epoch_recapture_barrier' and resolution['requires_new_semantic_capture'] is True,
        'REQUEST_RECOVERY_INCOMPLETE','Invalid restore recapture provenance.')
    original=control.f._validate_notice_body(resolution['original_envelope'],resolution['original_event_id'],require_owner=False)
    control.need(v.digest(original)==resolution['original_envelope_sha256'] and original['first_observation']['store_epoch']==resolution['original_epoch']
        and resolution['original_epoch'] is not None and resolution['original_epoch']!=event['store_epoch']
        and original['immutable']['ingress_owner_key']==event['ingress_owner_key']
        and original['first_observation']['task_run_id'] in {None,event['task_run_id']},
        'REQUEST_RECOVERY_INCOMPLETE','Original restore input identity differs.')
    expected='EVT-'+str(uuid.uuid5(uuid.NAMESPACE_URL,v.canonical(['restore-recapture',resolution['original_event_id'],resolution['restore_operation_id'],event['task_run_id']])))
    i,o=body['immutable'],body['first_observation']
    control.need(event['event_id']==expected and i['identity_namespace']=='restore-recapture-v1' and i['host']=='portable'
        and i['event_kind']=='user_correction' and i['native_event_id'] is None and i['host_order_token'] is None and i['predecessor_event_id'] is None
        and o['store_epoch']==event['store_epoch'] and o['task_run_id']==event['task_run_id'] and o['content_available'] is False,
        'REQUEST_RECOVERY_INCOMPLETE','Restore barrier differs from its deterministic metadata.')
    restore=conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(resolution['restore_receipt_id'],)).fetchone()
    control.need(restore is not None and restore['operation_type']=='restore_project' and restore['operation_id']==resolution['restore_operation_id']
        and restore['store_epoch']==event['store_epoch'],'REQUEST_RECOVERY_INCOMPLETE','Restore barrier lacks its paired restore receipt.')
    rr=v.strict_loads(restore['result_json']);rv=v.strict_loads(restore['validation_manifest_json'])
    control.need(rr.get('previous_epoch')==resolution['original_epoch'] and rr.get('new_epoch')==event['store_epoch']
        and rv.get('project_id')==event['project_id'] and rv.get('owner')==restore['owner_key'],
        'REQUEST_RECOVERY_INCOMPLETE','Restore receipt provenance differs.')
    receipt=conn.execute('SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?',(event['ingress_owner_key'],resolution['resolution_operation_id'])).fetchone()
    control.need(receipt is not None and receipt['operation_type']=='notice_resolve_epoch' and receipt['store_epoch']==event['store_epoch']
        and receipt['task_run_id']==event['task_run_id'],'REQUEST_RECOVERY_INCOMPLETE','Restore barrier lacks its explicit control receipt.')
    request={'api_version':2,'operation_id':resolution['resolution_operation_id'],'project_id':event['project_id'],'store_epoch':event['store_epoch'],
        'host_session_key':event['host_session_key'],'agent_id':event['agent_id'],'event_id':resolution['original_event_id'],
        'expected_envelope_sha256':resolution['original_envelope_sha256'],'task_run_id':event['task_run_id'],
        'reason':'operator_reconciled_restored_epoch','restore_receipt_id':resolution['restore_receipt_id'],'confirmed':True}
    expected_result={'event_id':resolution['original_event_id'],'capture_state':'pending','mutation_ready':False,
        'recapture_event_id':expected,'recapture_envelope_sha256':v.digest(body),'epoch_resolution':resolution,'original_notice_adopted':False}
    control.need(receipt['request_sha256']==v.digest({'operation':'notice_resolve_epoch','request':request})
        and control._json_equal(v.strict_loads(receipt['validation_manifest_json']),{'event_id':resolution['original_event_id'],'envelope_sha256':resolution['original_envelope_sha256']})
        and control._json_equal(v.strict_loads(receipt['result_json']),expected_result),
        'REQUEST_RECOVERY_INCOMPLETE','Restore barrier and exact control receipt disagree.')
    return dict(receipt)


def resolve(f,response):
    r,c,v=f.request,f.c,f.v
    f._need(r.get('confirmed') is True,'CONFIRMATION_REQUIRED','Explicit restored-epoch reconciliation required.')
    f.event_id=f._event_id(r.get('event_id'))
    f._privacy_identifier(r.get('task_run_id'),'task_run_id')
    f._privacy_identifier(r.get('restore_receipt_id'),'restore_receipt_id')
    with f._owner_guard():
        # Historical commitment is authenticated before mutable sidecars or
        # current barrier state. Later corruption can refuse repair, not erase it.
        with c.connection(maintenance=True) as conn:
            f._store_check(conn);historical=f._control_replay(conn)
        if historical is not None:
            f._accept_control_replay(historical)
            stored=v.strict_loads(historical['result_json'])
            original=f._validate_notice_body(stored['epoch_resolution']['original_envelope'],f.event_id)
            f._need(v.digest(original)==r['expected_envelope_sha256'],'RECOVERY_REQUIRED','Historical original envelope differs.')
            paths=(*f._notice_paths(f.event_id),*f._legacy_notice_paths(f.event_id))
            if any(path.exists() for path in paths):
                original_path,existing=f._lookup_notice(f.event_id)
                f._need(existing==original,'INPUT_IDENTITY_CONFLICT','Retained original notice differs from its receipt.')
            else:
                original_path=f._notice_paths(f.event_id)[1];f._write_json(original_path,original,exclusive=True,purpose='notice')
        else:original_path,original=f._lookup_notice(f.event_id)
        f._ensure_notice_durable(original_path)
        digest=v.digest(original)
        f._need(r.get('expected_envelope_sha256')==digest,'INPUT_IDENTITY_CONFLICT','Confirm the exact original envelope.')
        old_epoch=original['first_observation']['store_epoch']
        f._need(old_epoch is not None and old_epoch!=r['store_epoch'],'EPOCH_CHANGED','This route requires a known earlier epoch.')
        with f._notice_control_write(durability_floor='FULL' if os.name=='nt' else None) as conn:
            replay=f._control_replay(conn)
            if replay is not None:
                result=v.strict_loads(replay['result_json'])
                row=conn.execute('SELECT * FROM pm_input_events WHERE event_id=?',(result.get('recapture_event_id'),)).fetchone()
                f._need(row is not None and row['store_epoch']==r['store_epoch'] and row['task_run_id']==r['task_run_id']
                    and row['ingress_owner_key']==f._owner(),'RECOVERY_REQUIRED','Stored recapture barrier is unavailable.')
                body=v.strict_loads(row['metadata_json'])
                f._need(row['envelope_sha256']==v.digest(body)==result.get('recapture_envelope_sha256')
                    and row['event_sha256']==body['immutable_sha256'],'RECOVERY_REQUIRED','Stored recapture barrier differs.')
                resolution=v.strict_loads(row['epoch_resolution_json'])
                f._need(resolution==result.get('epoch_resolution'),'RECOVERY_REQUIRED','Stored restore reconciliation differs.')
                f._accept_control_replay(replay)
            else:
                task=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(r['task_run_id'],)).fetchone()
                f._need(task is not None and task['host_session_key']==r['host_session_key'] and task['agent_id']==r['agent_id'],
                    'OWNER_MISMATCH','Restored task belongs to another owner.')
                f._need(task['request_mode']=='restored_unbound' and task['status'] in {'active','paused'} and task['baseline_required']==1,
                    'REQUEST_CAPTURE_PENDING','This control is only available before new restored-request meaning is captured.')
                f._need(original['first_observation']['task_run_id'] in {None,r['task_run_id']},'OWNER_MISMATCH','Notice belongs to another task run.')
                journal=f._read_json(c.directory/'runtime/restore-v8.json')
                receipt=conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(r['restore_receipt_id'],)).fetchone()
                f._need(receipt is not None and receipt['operation_type']=='restore_project' and receipt['store_epoch']==r['store_epoch']
                    and journal['stage']==6 and journal['operation_id']==receipt['operation_id']
                    and journal['new_epoch']==r['store_epoch'] and journal['previous_epoch']==old_epoch
                    and journal['owner']==receipt['owner_key'] and journal['project_id']==r['project_id'],
                    'RECOVERY_REQUIRED','Exact completed restore proof does not cover this original epoch.')
                restore_result=v.strict_loads(receipt['result_json']);restore_validation=v.strict_loads(receipt['validation_manifest_json'])
                f._need(restore_result.get('new_epoch')==r['store_epoch'] and restore_result.get('previous_epoch')==old_epoch
                    and restore_validation.get('project_id')==r['project_id'] and restore_validation.get('owner')==receipt['owner_key'],
                    'RECOVERY_REQUIRED','Restore receipt identity is inconsistent.')
                event='EVT-'+str(uuid.uuid5(uuid.NAMESPACE_URL,v.canonical(['restore-recapture',f.event_id,receipt['operation_id'],r['task_run_id']])))
                f._need(conn.execute('SELECT 1 FROM pm_input_events WHERE event_id=?',(event,)).fetchone() is None,
                    'IDEMPOTENCY_KEY_REUSE','This notice already has a restore reconciliation; retry its original operation UUID.')
                old=conn.execute('SELECT * FROM pm_input_events WHERE event_id=?',(f.event_id,)).fetchone()
                if old is not None:
                    f._need(old['store_epoch']==old_epoch and old['envelope_sha256']==digest and old['event_sha256']==original['immutable_sha256']
                        and old['ingress_owner_key']==f._owner() and old['task_run_id'] in {None,r['task_run_id']},
                        'INPUT_IDENTITY_CONFLICT','Original imported notice does not match its preserved envelope.')
                pending=conn.execute("SELECT count(*) FROM pm_input_events WHERE ingress_owner_key=? AND state IN ('pending','ambiguous')",(f._owner(),)).fetchone()[0]
                f._need(pending-(1 if old is not None and old['state'] in {'pending','ambiguous'} else 0)<64,
                    'REQUEST_RECOVERY_INCOMPLETE','Pending capture capacity is exhausted.')
                i={'event_id':event,'project_id':r['project_id'],'ingress_owner_key':f._owner(),'host':'portable',
                    'host_session_key':r['host_session_key'],'agent_id':r['agent_id'],'identity_namespace':'restore-recapture-v1',
                    'native_event_id':None,'event_kind':'user_correction','predecessor_event_id':None,'host_order_token':None}
                o={'store_path':c.db,'store_epoch':r['store_epoch'],'observed_at_ms':c.now(),'task_run_id':r['task_run_id'],
                    'worktree_id':task['worktree_id'],'context_generation':task['context_generation'],'turn_id':None,'content_available':False,'redacted':True}
                body={'format_version':1,'immutable':i,'immutable_sha256':v.digest(i),'first_observation':o}
                f._validate_notice_body(body,event)
                resolution={'kind':'restored_epoch_recapture_barrier','original_event_id':f.event_id,'original_epoch':old_epoch,
                    'original_envelope_sha256':digest,'original_envelope':copy.deepcopy(original),'restore_receipt_id':receipt['receipt_id'],'restore_operation_id':receipt['operation_id'],
                    'resolution_operation_id':r['operation_id'],'requires_new_semantic_capture':True}
                result={'event_id':f.event_id,'capture_state':'pending','mutation_ready':False,'recapture_event_id':event,
                    'recapture_envelope_sha256':v.digest(body),'epoch_resolution':resolution,'original_notice_adopted':False}
                seq=conn.execute('SELECT COALESCE(MAX(arrival_seq),0)+1 FROM pm_input_events').fetchone()[0]
                c._insert(conn,'pm_input_events',{'event_id':event,'project_id':r['project_id'],'store_epoch':r['store_epoch'],
                    'host':i['host'],'host_session_key':r['host_session_key'],'agent_id':r['agent_id'],'ingress_owner_key':f._owner(),
                    'task_run_id':r['task_run_id'],'worktree_id':task['worktree_id'],'native_event_id':None,'identity_namespace':i['identity_namespace'],
                    'host_order_token':None,'predecessor_event_id':None,'arrival_seq':seq,'state':'pending','event_sha256':body['immutable_sha256'],
                    'metadata_json':v.canonical(body),'envelope_sha256':v.digest(body),'content_available':0,'redacted':1,'observed_at_ms':o['observed_at_ms'],
                    'affected_runs_json':v.canonical([r['task_run_id']]),'epoch_resolution_json':v.canonical(resolution)})
                f._control_store(conn,result)
                if old is not None and old['state'] in {'pending','ambiguous'}:
                    conn.execute("UPDATE pm_input_events SET state='classified',resolution_operation=?,resolution_receipt=?,resolved_request_refs_json='[]' WHERE event_id=?",
                        (r['operation_id'],f.control_pending_receipt['receipt_id'],f.event_id))
                conn.execute('UPDATE pm_task_runs SET input_revision=input_revision+1 WHERE task_run_id=?',(r['task_run_id'],))
                c.fault('m2_restore_notice_before_commit',event_id=f.event_id);c.remaining()
        f.notice_imported=True
        c.fault('m2_restore_notice_committed',event_id=f.event_id)
        # A durable DB pending row is already a fail-closed barrier if sidecar
        # finalization fails. Exact replay repairs its original stored bytes.
        f._archive_notice(f.event_id,restore_control=f.control_receipt['receipt_id'])
        event=result['recapture_event_id'];pending,processed=f._notice_paths(event)
        if pending.exists() or processed.exists():
            path,saved=f._lookup_notice(event)
            f._need(saved==body,'INPUT_IDENTITY_CONFLICT','Recapture envelope changed.')
            f._ensure_notice_durable(path)
        else:f._write_json(pending,body,exclusive=True,purpose='notice')
        f._archive_notice(event,restore_control=f.control_receipt['receipt_id'])
        response['status']='notice_pending_semantic_recapture';response['data'].update(copy.deepcopy(result))
        return response
