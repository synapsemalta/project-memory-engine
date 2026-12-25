# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Deterministic checkpoint item identities, without semantic promotion.

The guarded caller must independently verify store, owner, task and immutable
checkpoint metadata. Hash equality is integrity evidence, not current intent.
"""
import copy
import hashlib
import json
import re

CANDIDATE_FIELDS=('evidence','user_constraints','last_completed','provisional_hypotheses','open_questions')
TRANSIENT_FIELDS=('current_subtask','exact_next_action','working_files','test_state','active_subagents')


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def catalog(checkpoint_id,payload_sha256,payload,*,project_id,task_run_id):
    if type(checkpoint_id) is not str or not re.fullmatch(r'CP-[A-Za-z0-9-]{1,96}',checkpoint_id):
        raise ValueError('An exact checkpoint identity is required.')
    if (type(payload) is not dict or payload.get('payload_version')!=3 or
            payload.get('project_id')!=project_id or payload.get('task_run_id')!=task_run_id):
        raise ValueError('Only this task\'s request-bound checkpoint can supply origins.')
    encoded=canonical(payload).encode('utf-8')
    if len(encoded)>65536 or hashlib.sha256(encoded).hexdigest()!=payload_sha256:
        raise ValueError('The complete checkpoint must match its immutable hash and limit.')
    items=[];transient=[]
    for field in CANDIDATE_FIELDS+TRANSIENT_FIELDS:
        value=payload.get(field,[])
        entries=value if isinstance(value,list) else [value]
        destination=items if field in CANDIDATE_FIELDS else transient
        seen={}
        for entry in entries:
            key=digest([checkpoint_id,field,entry])
            if key in seen:
                seen[key]['occurrences']+=1
                continue
            item={'origin_key':key,'checkpoint_id':checkpoint_id,'payload_sha256':payload_sha256,
                  'field':field,'entry_sha256':digest(entry),'value':copy.deepcopy(entry),'occurrences':1}
            seen[key]=item;destination.append(item)
    return {'items':items,'transient_items':transient,
            'active_request_ref':copy.deepcopy(payload.get('active_request_ref')),
            'context_generation':payload.get('context_generation'),'scope_sha256':digest(payload.get('scope'))}
