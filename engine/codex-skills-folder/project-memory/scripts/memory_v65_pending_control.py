# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Content-free pending-input metadata for an exhausted recovery diagnostic.

The existing diagnostic ceiling and ledger still apply. This view never returns
intent, grants authority, closes recovery, or truncates the pending input set.
"""
import re
import uuid

# Up to 64 pending IDs are valid (see valid()). The control reply that carries
# them is content-free metadata: IDs, a set hash and revisions. A fixed 2,048-byte
# ceiling held at most 7 IDs, so a chat with more uncaptured input could never
# learn the IDs it must capture. This ceiling fits the full 64-ID set.
MAX_PENDING_IDS = 64
CONTROL_MAX_BYTES = 5120


def _uuid(value, prefix=''):
    if type(value) is not str or not value.startswith(prefix):return False
    raw=value[len(prefix):]
    try:return str(uuid.UUID(raw))==raw
    except (ValueError,TypeError,AttributeError):return False


def valid(value):
    fields={'task_run_id','context_generation','input_revision','binding_revision',
            'pending_event_ids','pending_set_sha256','active_request_ref','episode_id'}
    if type(value) is not dict or set(value)!=fields:return False
    if not _uuid(value['task_run_id']) or not _uuid(value['episode_id']):return False
    for name in ('context_generation','input_revision','binding_revision'):
        if type(value[name]) is not int or not 0<=value[name]<=2**53:return False
    ids=value['pending_event_ids']
    if (type(ids) is not list or not 1<=len(ids)<=MAX_PENDING_IDS or
            any(not _uuid(item,'EVT-') for item in ids) or len(set(ids))!=len(ids)):return False
    if type(value['pending_set_sha256']) is not str or not re.fullmatch('[0-9a-f]{64}',value['pending_set_sha256']):return False
    ref=value['active_request_ref']
    if ref is None:return True
    if type(ref) is not dict or set(ref)!={'id','intent_revision','record_version','binding_revision','input_revision'}:return False
    if not _uuid(ref['id'],'REQ-'):return False
    if any(type(ref[k]) is not int or not 1<=ref[k]<=2**53 for k in ('intent_revision','record_version','binding_revision')):return False
    return (type(ref['input_revision']) is int and ref['input_revision']==value['input_revision']
            and ref['binding_revision']<=value['binding_revision'])


def snapshot(control,episode_id):
    """Re-use typed ownership, transfer and immutable-notice validation."""
    if control.f.operation!='request_status' or 'recovery_episode_id' in control.r:return None
    with control.f._owner_guard():
        with control.c.connection(maintenance=True) as owned:
            with control.v.read_phase(control.c,owned) as conn:
                control._inspect_notices(conn)
                task=control._task(conn);bindings=control._bindings(conn)
                pending=control._pending_rows(conn)
                if not pending:return None
                selected=next((b for b in bindings if b['selected']),None)
                requested=control.r.get('active_request_id')
                control.need(requested is None or (selected is not None and selected['active_request_id']==requested),
                             'REQUEST_BINDING_REQUIRED','Pending control requires the selected request.')
                ref=None
                if selected is not None:
                    _,payload=control.c._head(conn,'task',selected['active_request_id'])
                    control.need(payload is not None and payload['provenance'].get('current_run')==task['task_run_id'],
                                 'OWNER_MISMATCH','Selected request is not owned by this task.')
                    ref=control._ref(selected,payload,task['input_revision'])
                value={'task_run_id':task['task_run_id'],'context_generation':task['context_generation'],
                       'input_revision':task['input_revision'],'binding_revision':control._binding_revision(bindings),
                       'pending_event_ids':[row['event_id'] for row in pending],
                       'pending_set_sha256':control._pending_hash(pending),'active_request_ref':ref,'episode_id':episode_id}
                control.need(valid(value),'RECOVERY_REQUIRED','Pending control metadata is invalid.')
                return value
