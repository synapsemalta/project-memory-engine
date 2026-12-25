# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded bookkeeping for overlapping single-tool and batch observations.

Only numeric deltas and a hash of actual tool identity survive. This is not
semantic memory, a transport attestation or a new source-authority mechanism.
"""
import copy
import hashlib
from memory_v65_adapter_base import identifier,integer,AdapterUnavailable
from memory_v65_scheduler import memory_tool

MAX_RECENT=256


def validate(tools):
    if type(tools) is not list or not 1<=len(tools)<=128:raise AdapterUnavailable('invalid_tool_batch')
    ids=[]
    for item in tools:
        if type(item) is not dict or set(item)!={'tool_use_id','tool_name','tool_response_bytes'}:
            raise AdapterUnavailable('invalid_tool_observation')
        ids.append(identifier(item['tool_use_id'],'tool_use_id'))
        identifier(item['tool_name'],'tool_name');integer(item['tool_response_bytes'],'tool_response_bytes')
    if len(set(ids))!=len(ids):raise AdapterUnavailable('duplicate_tool_identity')


def account(state,event):
    """Called inside the watch transaction; single and batch count an ID once."""
    effective=copy.deepcopy(event)
    if event['event'] not in {'PostToolUse','PostToolBatch'}:return effective
    if event['event']=='PostToolBatch':tools=event['tools'];validate(tools)
    elif event.get('tool_use_id'):
        tools=[{k:event[k] for k in ('tool_use_id','tool_name','tool_response_bytes')}];validate(tools)
    else:
        # No invented per-tool identity: the eventual identified batch can count
        # it. Numeric growth can still trigger on the single-tool observation.
        effective.update(tool_count=0,tool_response_bytes=0,tool_identity_available=False)
        return effective
    recent=copy.deepcopy(state.get('claude_tool_credits',[]))
    if type(recent) is not list or len(recent)>MAX_RECENT:raise AdapterUnavailable('invalid_tool_credit_state')
    seen={}
    for item in recent:
        if (type(item) is not list or len(item)!=3 or type(item[0]) is not str or len(item[0])!=64 or
                any(c not in '0123456789abcdef' for c in item[0]) or item[0] in seen or type(item[2]) is not bool):
            raise AdapterUnavailable('invalid_tool_credit_state')
        integer(item[1],'credited_bytes');seen[item[0]]=item
    count=byte_count=0;has_normal=False
    for tool in tools:
        key=hashlib.sha256(tool['tool_use_id'].encode()).hexdigest();is_memory=memory_tool(tool['tool_name'])
        previous=seen.get(key);size=tool['tool_response_bytes']
        if previous and previous[2]!=is_memory:raise AdapterUnavailable('tool_identity_conflict')
        if not is_memory:
            has_normal=True;count+=int(previous is None)
            byte_count+=max(0,size-(previous[1] if previous else 0))
        if previous:recent.remove(previous)
        value=[key,max(size,previous[1] if previous else 0),is_memory]
        recent.append(value);seen[key]=value
    state['claude_tool_credits']=recent[-MAX_RECENT:]
    effective.update(tool_count=count,tool_response_bytes=byte_count,tool_identity_available=True)
    if event['event']=='PostToolBatch':
        effective['tool_name']='ClaudeToolBatch' if has_normal else 'project_memory_batch'
    return effective
