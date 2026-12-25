# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Explicit host observation dispatch. No inherited Codex proof for Claude."""
from __future__ import annotations

from memory_v65_features import feature_enabled
from memory_v65_adapter_base import AdapterUnavailable


def enabled(core,host):
    if host=='codex':return True
    if host not in ('claude-code','openclaw'):return False
    raw=core.L.read_config_block(str(core.directory),'continuity')
    # 7.7.0: OpenClaw (through Project Memory's own OpenClaw plugin) has a switch of its own
    return feature_enabled(core, 'v65_claude_enabled' if host=='claude-code' else 'v65_openclaw_enabled', raw)


def read_openclaw(control,event,cursor,*,now_ms):
    """7.7.0: how full an OpenClaw chat is, from the counts OpenClaw reported (memory_v65_adapter_openclaw)."""
    if event.get('host')!='openclaw' or event.get('host_session_key')!=control.r['host_session_key']:
        raise AdapterUnavailable('host_observation_mismatch')
    from memory_v65_adapter_openclaw import read_meter
    return read_meter(event,cursor,now_ms=now_ms)


def openclaw_fingerprint(control):
    from memory_v65_adapter_openclaw import fingerprint
    return fingerprint(control.c.directory.parent)


def read_claude(control,event,cursor,*,now_ms,stale_after_ms=600000,state=None):
    if event.get('host')!='claude-code' or event.get('host_session_key')!=control.r['host_session_key']:
        raise AdapterUnavailable('host_observation_mismatch')
    from memory_v65_claude_statusline import read_meter
    meter=read_meter(control.c.directory.parent,event['session_id'],cursor,now_ms=now_ms,stale_after_ms=stale_after_ms)
    if state is not None:
        pending=state.get('claude_pending_model')
        if event['event']=='PostModelSwitch' and (not pending or pending['model']!=event['to_model']):
            previous=state.get('cursor') or {}
            pending={'model':event['to_model'],'after_sequence':previous.get('sequence',0)}
            state['claude_pending_model']=pending
        if pending:
            sample=meter.get('sample') or {}
            if (sample.get('model')==pending['model'] and
                    sample.get('sequence',0)>pending['after_sequence'] and meter.get('fresh')):
                state.pop('claude_pending_model',None)
            else:
                meter.update(available=False,fresh=False,sample=None,reason='model_change_not_observed')
    return meter


TRANSCRIPT_TAIL_BYTES=1048576


def _iso_ms(value):
    from datetime import datetime
    try:
        text=value[:-1]+'+00:00' if isinstance(value,str) and value.endswith('Z') else value
        return int(datetime.fromisoformat(text).timestamp()*1000)
    except (TypeError,ValueError,OverflowError):
        return None


def read_claude_transcript(path,session,*,now_ms,max_bytes=TRANSCRIPT_TAIL_BYTES):
    """7.3.0: how full a Claude Code chat is, from its own transcript.

    The desktop app runs no status line, so read_claude finds nothing there (7.2.1: no
    reading ever, the panel said 0%). The hook names this chat's transcript, a file named
    after its session. The newest main-chain reply's usage (input, cache creation, cache
    read and output tokens, as the status line counts them) is the reading; subagent
    (sidechain) replies are skipped. After a compaction with no reply yet, Claude Code's own
    marker gives the size it left (postTokens); the newest auto compaction's preTokens is the
    most the chat held, its room (auto_compaction_pre_tokens). Only the file's tail is read
    and only these numbers, the model and the version are kept. No window is reported here.
    Never authority, identity or a host qualification.
    """
    import json
    import os
    import stat
    from pathlib import Path
    from memory_v65_adapter_base import ADAPTER_CONTRACT,identifier,integer,unavailable
    from memory_v65_adapter_claude_code import TOKEN_FIELDS
    base={'host':'claude-code','sample':None,'cursor':None,'fresh':False,'source':'claude_transcript_usage',
          'native_identity_verified':False,'native_host_qualified':False}
    try:
        identifier(session,'session_id');integer(now_ms,'now_ms')
        p=Path(path) if isinstance(path,str) and path else None
        if p is None or not p.is_absolute() or '..' in p.parts:raise AdapterUnavailable('transcript_path_invalid')
        if p.name!=session+'.jsonl':raise AdapterUnavailable('transcript_not_this_chat')
        if os.name=='nt' and stat.S_ISLNK(os.lstat(str(p)).st_mode):
            # 7.3.0 Windows build (W35): Windows has no O_NOFOLLOW, so a link named like this chat's transcript
            # was read through (a hosted test run); it is refused here as O_NOFOLLOW refuses it elsewhere.
            raise OSError('The transcript is a link: never read through one.')
        fd=os.open(str(p),os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0))
        with os.fdopen(fd,'rb') as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):raise AdapterUnavailable('transcript_not_regular')
            start=max(0,info.st_size-max_bytes);stream.seek(start);raw=stream.read(info.st_size-start)
    except AdapterUnavailable as error:
        return unavailable(error.reason,**base)
    except FileNotFoundError:
        return unavailable('transcript_missing',**base)
    except (OSError,ValueError) as error:
        return unavailable('transcript_read_'+type(error).__name__,**base)
    first=raw.find(b'\n')+1 if start else 0           # a line cut by the tail is left out
    end=raw.rfind(b'\n')+1                            # so is a line still being written
    records,offset=[],start+first
    for line in raw[first:end].split(b'\n')[:-1] if end>first else []:
        offset+=len(line)+1;records.append((offset,line))
    found,room=None,None
    for offset,line in reversed(records):
        # only replies and compaction markers are parsed: prompts and tool output are skipped unread
        marker=b'"compact_boundary"' in line
        if not marker and (found is not None or b'"assistant"' not in line):continue
        try:record=json.loads(line)
        except (ValueError,UnicodeDecodeError):continue
        if type(record) is not dict or record.get('isSidechain') is True:continue
        if record.get('sessionId') not in (None,session):return unavailable('session_mismatch',**base)
        version=record.get('version') if isinstance(record.get('version'),str) and 0<len(record['version'])<128 else None
        stamp=_iso_ms(record.get('timestamp'))
        stamp=now_ms if stamp is None or stamp>now_ms else stamp
        if record.get('type')=='system' and record.get('subtype')=='compact_boundary':
            meta=record.get('compactMetadata') if type(record.get('compactMetadata')) is dict else {}
            pre,post=meta.get('preTokens'),meta.get('postTokens')
            if found is None:
                if type(post) is not int or not 0<=post<=10000000:
                    return unavailable('awaiting_post_compaction',**base)
                found=(offset,post,None,version,stamp,'claude_transcript_compaction')
            if meta.get('trigger')=='auto' and type(pre) is int and 8000<=pre<=10000000:
                room=pre;break
            continue
        message=record.get('message')
        if found is not None or record.get('type')!='assistant' or type(message) is not dict or type(message.get('usage')) is not dict:
            continue
        try:
            used=sum(integer(message['usage'].get(name) or 0,name) for name in TOKEN_FIELDS)
            integer(used,'used_tokens',0,10000000)
            model=identifier(message['model'],'model',256) if message.get('model') is not None else None
        except AdapterUnavailable as error:
            return unavailable(error.reason,**base)
        found=(offset,used,model,version,stamp,'claude_transcript_usage')
    if found is None:
        return unavailable('no_usage_in_transcript_tail',**base)
    offset,used,model,version,stamp,source=found
    # Read fresh at every hook event: the scheduler judges its age by the reply's own time.
    return {**base,'contract_version':ADAPTER_CONTRACT,'available':True,'reason':None,'authority':'observation_only',
        'fresh':True,'sample_age_ms':now_ms-stamp,'reported_cli_version':version,'recorded_cli_version':version,
        'auto_compaction_pre_tokens':room,
        'sample':{'used_tokens':used,'window_tokens':None,'timestamp_ms':stamp,'sequence':offset,
                  'model':model,'source':source}}


def claude_fingerprint(control,meter):
    from memory_v65_claude_fingerprint import current
    return current(control.c.directory.parent,meter=meter)
