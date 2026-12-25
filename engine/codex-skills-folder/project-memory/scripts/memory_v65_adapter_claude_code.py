# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Claude Code observations, from documented status-line and hook interfaces.

No model, database or host setting is touched. JSON observations never establish
trusted MCP identity, hook delivery, scheduler permission or native qualification.
Sources: https://code.claude.com/docs/en/statusline and /docs/en/hooks.
"""
from __future__ import annotations
import hashlib
import json
import math
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
import stat
import time
import uuid
from memory_v65_adapter_base import AdapterUnavailable, identifier, integer, usage_pair, unavailable, capacity_baseline

ADAPTER_VERSION='6.5.0-s7.9'
MAX_INPUT_BYTES=65536
EVENTS={'SessionStart','UserPromptSubmit','PostToolUse','PostToolBatch','PreCompact','PostCompact','Stop',
        'PreModelSwitch','PostModelSwitch'}
TOKEN_FIELDS=('input_tokens','cache_creation_input_tokens','cache_read_input_tokens','output_tokens')


# 7.7.0: Claude Code hands some of its own notices to the prompt hook as if the person had typed them. Two shapes:
# - a background command or agent that finished, or a monitor's event: one or more <task-notification> blocks, each
#   starting with <task-id> and carrying a <summary> (other inner tags seen: tool-use-id, output-file, status, note,
#   result, event, usage);
# - a message from another agent of the same session (a subagent's hand-back, or one agent writing to another): the
#   line "Another Claude session sent a message:", one <agent-message from="..."> block, then Claude Code's own fixed
#   one-line paragraph that starts 'That "other Claude session" is an agent'. 8.3.0: while the chat is at work the
#   same message arrives as the bare block, without that line and that paragraph; and a message from another chat of
#   the person comes in a <cross-session-message from="..."> block, with a paragraph of its own.
# Only a prompt made of nothing but these is Claude Code's own; any other text in it is the person's words, and the
# whole prompt is then always treated as theirs.
HOST_NOTICE_KINDS=('task_notification','agent_message')
HOST_NOTICE_MAX_CHARS=262144
_NOTICE_BLOCK=re.compile(r'<task-notification>(.*?)</task-notification>',re.S)
_AGENT_HEAD='Another Claude session sent a message'
_AGENT_BLOCKS=('<agent-message from="','<cross-session-message from="')
_AGENT_UNIT=re.compile(r'(?:'+_AGENT_HEAD+r'(?: while you were working)?:[ \t]*\n?\s*)?'
                       r'<(agent-message|cross-session-message) from="[^"<>\n]{1,200}"(?: [a-z-]{1,40}="[^"<>\n]{0,400}"){0,6}>(.*?)</\1>'
                       r'(?:\s*(?:That ["\u201c]other Claude session["\u201d] is an agent|This came from another Claude session)[^\n]{0,1500})?'
                       r'(?=\s*(?:'+_AGENT_HEAD+r'|<system-reminder>|<task-notification>|'+'|'.join(_AGENT_BLOCKS)+r'|\Z))',re.S)
_REMINDER=re.compile(r'<system-reminder>.*?</system-reminder>',re.S)


def host_notice(prompt):
    """'task_notification' or 'agent_message' when this prompt is only Claude Code's own notices, else None. Reads
    the prompt inside the hook process only; nothing of it is returned or kept."""
    if type(prompt) is not str or not prompt or len(prompt)>HOST_NOTICE_MAX_CHARS:return None
    text=prompt.strip();kinds=[];at=0
    while at<len(text):
        rest=text[at:]
        if rest.startswith('<task-notification>'):
            block=_NOTICE_BLOCK.match(rest)
            inner=block.group(1).strip() if block else ''
            if (not block or not inner.startswith('<task-id>') or '</task-id>' not in inner or '<summary>' not in inner
                    or '<task-notification>' in inner):return None
            kinds.append('task_notification')
        elif rest.startswith((_AGENT_HEAD,)+_AGENT_BLOCKS):
            block=_AGENT_UNIT.match(rest)
            if not block or '<'+block.group(1) in block.group(2):return None
            kinds.append('agent_message')
        elif rest.startswith('<system-reminder>'):   # 8.3.0: the app's own note beside one; alone it says nothing here
            block=_REMINDER.match(rest)
            if not block:return None
        else:
            return None
        at+=block.end()
        while at<len(text) and text[at].isspace():at+=1
    return kinds[0] if kinds else None


def _object(value,name):
    if type(value) is not dict:raise AdapterUnavailable('invalid_'+name)
    return value


def _path(value,name):
    value=identifier(value,name,4096)
    path=PureWindowsPath(value) if (value.startswith('\\\\') or (len(value)>1 and value[1]==':')) else PurePosixPath(value)
    if not path.is_absolute() or '..' in path.parts:raise AdapterUnavailable('invalid_'+name)
    return path


def _prompt(value):
    value=identifier(value,'prompt_id',128)
    try:
        if str(uuid.UUID(value))!=value:raise ValueError('Noncanonical prompt ID')
    except (ValueError,TypeError,AttributeError) as error:raise AdapterUnavailable('invalid_prompt_id') from error
    return value


def _percent(value,name,expected):
    if value is None:return
    if type(value) not in (int,float) or not 0<=value<=100 or not math.isfinite(value):
        raise AdapterUnavailable('invalid_'+name)
    # Hosts may round their display percentage to a whole number.
    if abs(value-expected)>0.51:raise AdapterUnavailable('inconsistent_'+name)


def normalise_statusline(payload,expected_session,expected_project_root,*,observed_ms,sequence):
    """Read current components, never cumulative totals or percentage as a fallback."""
    _object(payload,'statusline');integer(observed_ms,'observed_ms');integer(sequence,'sequence')
    session=identifier(payload.get('session_id'),'session_id')
    if session!=identifier(expected_session,'expected_session'):raise AdapterUnavailable('session_mismatch')
    workspace=_object(payload.get('workspace'),'workspace')
    root=_path(workspace.get('project_dir'),'project_dir')
    if root!=_path(str(expected_project_root),'expected_project_root'):raise AdapterUnavailable('project_mismatch')
    if payload.get('cwd') is not None:_path(payload['cwd'],'cwd')
    if workspace.get('current_dir') is not None:_path(workspace['current_dir'],'current_dir')
    version=identifier(payload['version'],'version',128) if payload.get('version') is not None else None
    prompt=_prompt(payload['prompt_id']) if payload.get('prompt_id') is not None else None
    model=payload.get('model');model_id=None
    if model is not None:model_id=identifier(_object(model,'model').get('id'),'model_id',256)
    common={'contract_version':1,'host':'claude-code','host_session_key':'claude-code:'+session,
        'session_id':session,'project_root':str(root),'authority':'observation_only',
        'quality':'observed_unqualified','reported_cli_version':version,'prompt_id':prompt,
        'native_identity_verified':False,'native_host_qualified':False}
    window=_object(payload.get('context_window'),'context_window')
    capacity=integer(window.get('context_window_size'),'context_window_size',8000,10000000)
    current=window.get('current_usage')
    if current is None:
        return {**common,'available':False,'reason':'current_usage_unavailable','sample':None,
            'window_tokens':capacity,'fresh':False,'compaction_confirmed':False}
    current=_object(current,'current_usage')
    counts={name:integer(current.get(name),name) for name in TOKEN_FIELDS}
    incoming=sum(counts[name] for name in TOKEN_FIELDS[:-1]);outgoing=counts['output_tokens']
    used,_=usage_pair(incoming+outgoing,capacity)
    for name,total in (('total_input_tokens',incoming),('total_output_tokens',outgoing)):
        if name in window and integer(window[name],name)!=total:
            raise AdapterUnavailable('inconsistent_'+name)
    pct=incoming*100/capacity
    _percent(window.get('used_percentage'),'used_percentage',pct)
    _percent(window.get('remaining_percentage'),'remaining_percentage',100-pct)
    return {**common,'available':True,'reason':None,'fresh':True,'window_tokens':capacity,
        'sample':{'used_tokens':used,'window_tokens':capacity,'timestamp_ms':observed_ms,
            'sequence':sequence,'model':model_id,'source':'claude_statusline_current_usage'},
        'input_tokens_in_context':incoming,'output_tokens_last_response':outgoing,
        'meter_includes_output_tokens':True,'display_input_percentage':pct,
        'compaction_confirmed':False}


def normalise_hook(event,expected_session=None):
    _object(event,'hook');session=identifier(event.get('session_id'),'session_id')
    if expected_session is not None and session!=expected_session:raise AdapterUnavailable('session_mismatch')
    name=event.get('hook_event_name')
    if name not in EVENTS:raise AdapterUnavailable('unsupported_event')
    out={'contract_version':1,'host':'claude-code','event':name,'session_id':session,
        'host_session_key':'claude-code:'+session,'agent_id':identifier(event.get('agent_id','root'),'agent_id'),
        'authority':'observation_only'}
    if event.get('prompt_id') is not None:out['turn_id']=_prompt(event['prompt_id'])
    for key in ('transcript_path','cwd'):
        if event.get(key) is not None:
            path=_path(event[key],key)
            if key=='transcript_path':out[key]=str(path)
    if name=='SessionStart':
        if event.get('source') not in {'startup','resume','clear','compact','fork'}:
            raise AdapterUnavailable('unsupported_session_source')
        out['source']=event['source']
        if event.get('model') is not None:out['model']=identifier(event['model'],'model',256)
    if name in {'PreCompact','PostCompact'}:
        if event.get('trigger') not in {'manual','auto'}:raise AdapterUnavailable('unsupported_trigger')
        out['trigger']=event['trigger']
    if name=='UserPromptSubmit':
        notice=host_notice(event.get('prompt'))
        if notice:
            # 7.7.0: Claude Code's own notice, not the person's message: no importance cue, no priority checkpoint.
            out['host_notice']=notice
        else:
            # 6.6.8 (F62): one closed importance code; the prompt itself is never kept.
            from memory_v65_priority import cue
            code=cue(event.get('prompt'))
            if code:out['priority_cue']=code
    if name=='Stop':
        if type(event.get('stop_hook_active')) is not bool:raise AdapterUnavailable('invalid_stop_hook_active')
        out['stop_hook_active']=event['stop_hook_active']
    if name=='PostToolUse':
        out['tool_name']=identifier(event.get('tool_name'),'tool_name',256)
        if event.get('tool_use_id') is not None:out['tool_use_id']=identifier(event['tool_use_id'],'tool_use_id',256)
        try:out['tool_response_bytes']=len(json.dumps(event.get('tool_response'),ensure_ascii=False,allow_nan=False,separators=(',',':')).encode())
        except (ValueError,TypeError,UnicodeError) as error:raise AdapterUnavailable('invalid_tool_response') from error
    if name=='PostToolBatch':
        calls=event.get('tool_calls')
        if type(calls) is not list or not 1<=len(calls)<=128:raise AdapterUnavailable('invalid_tool_batch')
        tools=[];seen=set()
        for call in calls:
            _object(call,'tool_call')
            item=normalise_hook({'session_id':session,'hook_event_name':'PostToolUse',**{
                k:call[k] for k in ('tool_name','tool_use_id','tool_response') if k in call}},session)
            identity=identifier(item.get('tool_use_id'),'tool_use_id',256)
            if identity in seen:raise AdapterUnavailable('duplicate_tool_identity')
            seen.add(identity);tools.append({k:item[k] for k in ('tool_use_id','tool_name','tool_response_bytes')})
        out['tools']=sorted(tools,key=lambda item:item['tool_use_id'])
        out['tool_response_bytes']=sum(item['tool_response_bytes'] for item in tools)
    if name in {'PreModelSwitch','PostModelSwitch'}:
        sources={'command','picker','sdk'}|({'auto','resume'} if name=='PostModelSwitch' else set())
        if event.get('source') not in sources:raise AdapterUnavailable('unsupported_model_switch_source')
        out.update(source=event['source'],from_model=identifier(event.get('from_model'),'from_model'),
            to_model=identifier(event.get('to_model'),'to_model'))
    return out


def hook_context(text,*,event='PostToolUse',max_bytes=2000,continue_turn=False,stop_hook_active=None):
    """Format a caller-authorized delivery; this function is not a scheduler."""
    integer(max_bytes,'max_bytes',1,9000)
    if type(text) is not str or not text or len(text.encode('utf-8'))>max_bytes:
        raise AdapterUnavailable('hook_context_budget_exceeded')
    if event not in {'SessionStart','SubagentStart','UserPromptSubmit','PostToolUse','PostToolBatch','PostModelSwitch','Stop'}:
        raise AdapterUnavailable('event_has_no_context_delivery_contract')
    if type(continue_turn) is not bool:raise AdapterUnavailable('invalid_continuation')
    if event=='Stop':
        if not continue_turn or stop_hook_active is not False:raise AdapterUnavailable('stop_continuation_not_authorized')
    elif continue_turn:raise AdapterUnavailable('unexpected_continuation')
    return {'hookSpecificOutput':{'hookEventName':event,'additionalContext':text}}


# 7.8.0: the recovery card may be as long as continuity recovery_card_max_bytes allows (up to 9,000 bytes,
# memory_v65_recovery_budget.MAX_CARD_BYTES). The card the engine accounted is printed whole up to that size; every
# other hook message keeps the 2,000-byte ceiling.
CARD_MAX_BYTES=9000


def _accounted_card(result,message):
    """True when the message is exactly the recovery card the engine accounted for this hook."""
    operation=result.get('operation_result') if isinstance(result,dict) else None
    data=operation.get('data') if isinstance(operation,dict) else None
    card=data.get('recovery_card') if isinstance(data,dict) else None
    return (isinstance(card,dict) and card.get('card_status')=='accounted_before_output'
            and type(card.get('card_payload_bytes')) is int and card['card_payload_bytes']==len(message.encode('utf-8')))


def format_result(result,event,*,max_bytes=2000):
    """Only actual delivery channels emit instructions; never control a model switch."""
    name=event.get('hook_event_name');message=(result or {}).get('message')
    if not message or name in {'PreCompact','PostCompact','PreModelSwitch'}:return None
    continuing=bool((result or {}).get('continue_turn'))
    if name=='Stop' and (not continuing or event.get('stop_hook_active') is not False):return None
    if isinstance(message,str) and _accounted_card(result,message):max_bytes=max(max_bytes,CARD_MAX_BYTES)
    try:return hook_context(message,event=name,max_bytes=max_bytes,continue_turn=continuing,
        stop_hook_active=event.get('stop_hook_active'))
    except AdapterUnavailable:
        # No partial saved request/card is passed off as a complete recovery.
        # Stop must remain quiet rather than cause a diagnostic-only continuation.
        if name=='Stop':return None
        return hook_context('PROJECT MEMORY HOOK OUTPUT UNAVAILABLE. Read memory_health_status and resume the exact task before dependent memory writes.',
            event=name,max_bytes=2000)


def _snapshot(path):
    path=Path(path);before=path.lstat()
    if not stat.S_ISREG(before.st_mode) or path.is_symlink():raise AdapterUnavailable('snapshot_not_regular')
    if before.st_size>MAX_INPUT_BYTES:raise AdapterUnavailable('snapshot_too_large')
    descriptor=os.open(str(path),os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0))
    with os.fdopen(descriptor,'rb') as stream:
        opened=os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode):raise AdapterUnavailable('snapshot_not_regular')
        raw=stream.read(MAX_INPUT_BYTES+1);after=os.fstat(stream.fileno())
    def identity(s):return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns
    if len(raw)>MAX_INPUT_BYTES:raise AdapterUnavailable('snapshot_too_large')
    if identity(before)!=identity(opened) or identity(opened)!=identity(after) or identity(after)!=identity(path.lstat()):
        raise AdapterUnavailable('snapshot_changed_during_read')
    def pairs(items):
        out={}
        for key,value in items:
            if key in out:raise AdapterUnavailable('duplicate_json_key')
            out[key]=value
        return out
    def constant(value):raise AdapterUnavailable('nonfinite_json_number')
    return json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,parse_constant=constant),after.st_mtime_ns,len(raw)


def read_meter(path,expected_session,expected_project_root,cursor=None,*,now_ms=None,stale_after_ms=600000):
    """Read an exact supplied snapshot; no recursive search, cache write or DB open."""
    now_ms=int(time.time()*1000) if now_ms is None else now_ms
    safe_cursor=None
    try:
        integer(now_ms,'now_ms');integer(stale_after_ms,'stale_after_ms',1,600000)
        root=str(_path(str(expected_project_root),'expected_project_root'))
        baseline=None
        if cursor is not None:
            legacy={'session_id','project_root','mtime_ns','projection_sha256','sequence'}
            if type(cursor) is not dict or set(cursor) not in (legacy,legacy|{'capacity_baseline'}):
                raise AdapterUnavailable('invalid_numeric_cursor')
            if cursor['session_id']!=expected_session or cursor['project_root']!=root:
                raise AdapterUnavailable('cursor_scope_mismatch')
            integer(cursor['mtime_ns'],'cursor_mtime_ns',0,2**63-1)
            integer(cursor['sequence'],'cursor_sequence')
            if type(cursor['projection_sha256']) is not str or not re.fullmatch('[0-9a-f]{64}',cursor['projection_sha256']):
                raise AdapterUnavailable('invalid_numeric_cursor')
            baseline=capacity_baseline(None,cursor.get('capacity_baseline'))
            safe_cursor={**cursor,'capacity_baseline':baseline}
        payload,stamp,size=_snapshot(path)
        when=stamp//1000000
        if when>now_ms+5000:raise AdapterUnavailable('sample_clock_ahead')
        out=normalise_statusline(payload,expected_session,expected_project_root,observed_ms=when,sequence=when)
        # Only the normalized numeric/identity projection is hashed, never raw
        # prompts, transcript content, cost data or unknown status-line fields.
        projection={k:v for k,v in out.items() if k not in {'fresh','quality'}}
        digest=hashlib.sha256(json.dumps(projection,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
        next_cursor={'session_id':expected_session,'project_root':root,
            'mtime_ns':stamp,'projection_sha256':digest,'sequence':when,'capacity_baseline':baseline}
        if cursor is not None:
            if stamp<cursor['mtime_ns']:raise AdapterUnavailable('snapshot_rewound')
            changed=stamp!=cursor['mtime_ns'] or digest!=cursor['projection_sha256']
            next_cursor['sequence']=integer(cursor['sequence']+int(changed),'next_sequence')
        try:next_cursor['capacity_baseline']=capacity_baseline(out.get('sample'),baseline)
        except AdapterUnavailable as error:
            out.update(available=False,fresh=False,sample=None,reason=error.reason)
        if out.get('sample'):out['sample']['sequence']=next_cursor['sequence']
        out.update(sample_changed=cursor!=next_cursor,cursor=next_cursor,bytes_read=size,caught_up=True,
            sample_age_ms=max(0,now_ms-when),sample_time_basis='snapshot_file_mtime_not_host_attested',
            fresh=bool(out['available'] and now_ms-when<=stale_after_ms),native_host_qualified=False)
        if out['available'] and not out['fresh']:out['reason']='stale_snapshot'
        return out
    except (AdapterUnavailable,OSError,ValueError,TypeError,UnicodeError,OverflowError) as error:
        return unavailable(error.reason if isinstance(error,AdapterUnavailable) else 'snapshot_read_'+type(error).__name__,
            host='claude-code',sample=None,fresh=False,cursor=safe_cursor,native_identity_verified=False,native_host_qualified=False)


def probe(path,session,project_root):
    from memory_v65_capacity import resolve_capacity
    first=read_meter(path,session,project_root)
    repeat=read_meter(path,session,project_root,first.get('cursor'))
    return {'scope':'S7 read-only supplied Claude Code status-line snapshot; no host execution or automatic-save proof.',
        'host':'claude-code','adapter_version':ADAPTER_VERSION,'session_id':session,
        'meter':{k:v for k,v in first.items() if k!='cursor'},'capacity':resolve_capacity(first.get('window_tokens')),
        'incremental_repeat':{k:repeat.get(k) for k in ('available','bytes_read','sample_changed','fresh')},
        'capabilities':{'meter':'unverified' if first.get('available') else 'unavailable',
            'hook_execution':'unknown','model_visible_delivery':'unknown','mcp_connection':'unknown',
            'native_identity':'unverified','checkpoint_readback':'unknown','recovery':'unknown'},
        'scheduler_integrated':False,'statusline_collector_installed':False,
        'host_settings_changed':False,'memory_stores_opened':False,'native_host_qualified':False}


def main():
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--statusline-json',type=Path,required=True)
    parser.add_argument('--session-id',required=True)
    parser.add_argument('--project-root',type=Path,required=True)
    args=parser.parse_args()
    result=probe(args.statusline_json,args.session_id,args.project_root.absolute())
    print(json.dumps(result,sort_keys=True,ensure_ascii=False))
    return 0 if result['meter'].get('available') and result['meter'].get('fresh') else 1


if __name__=='__main__':raise SystemExit(main())
