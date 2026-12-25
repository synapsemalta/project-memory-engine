# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded per-chat numeric observations; no SQLite, semantic memory or authority.

The command wrapper chains only an explicitly configured argv, never a command
from status-line input. Collection failures do not replace the old command's
input, output or exit status. This module does not install host settings.
"""
from __future__ import annotations
import contextlib
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
from memory_v65_process import spawn, stop
import sys
import tempfile
import threading
import time
from memory_v65_adapter_base import AdapterUnavailable,identifier,integer,unavailable,capacity_baseline
from memory_v65_adapter_claude import normalise_statusline,MAX_INPUT_BYTES,_snapshot
from memory_v65_storage import assert_local_storage

FORMAT=2
MAX_CACHE_BYTES=16384
MAX_SESSIONS=1024
LOCK_SECONDS=0.2


def canonical(value):return json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':'))


def _root(project_root):
    path=Path(project_root).absolute()
    if os.name=='nt':
        import memory_v62_fs as fs
        fs.validate_prefix(path)
    root=path.resolve(strict=True)
    if not root.is_dir():raise AdapterUnavailable('project_root_unavailable')
    return root


def _directory(root,*,create=False):
    memory=root/'project_memory'
    if not memory.is_dir() or memory.is_symlink():raise AdapterUnavailable('project_memory_unavailable')
    if os.name=='nt':
        import memory_v62_fs as fs
        assert_local_storage([memory],windows_validator=fs.validate_prefix)
    else:assert_local_storage([memory])
    current=memory
    for part in ('runtime','host-observations','claude-code'):
        current=current/part
        if create:
            if os.name=='nt':fs.private_directory(current)
            else:
                try:current.mkdir(mode=0o700)
                except FileExistsError:pass
        info=current.lstat()
        if not stat.S_ISDIR(info.st_mode) or current.is_symlink():raise AdapterUnavailable('cache_directory_unsafe')
        if os.name=='nt':fs.validate_private(current,directory=True)
        elif info.st_uid!=os.getuid() or info.st_mode&0o022:raise AdapterUnavailable('cache_directory_not_owned')
    return current


def _filename(session):
    identifier(session,'session_id')
    return hashlib.sha256(('claude-code:'+session).encode()).hexdigest()+'.json'


def _lock_fd(directory_fd):
    # Concurrent O_CREAT without O_EXCL returned ENOENT on the tested Mac even
    # while the pinned directory and the other writer's lock both existed.
    # Distinguish opening from exclusive creation; never replace a lock inode.
    flags=os.O_RDWR|getattr(os,'O_NOFOLLOW',0)
    for _ in range(3):
        try:return os.open('.writer.lock',flags,dir_fd=directory_fd)
        except FileNotFoundError:
            try:return os.open('.writer.lock',flags|os.O_CREAT|os.O_EXCL,0o600,dir_fd=directory_fd)
            except FileExistsError:continue
    raise AdapterUnavailable('cache_lock_changed')


@contextlib.contextmanager
def _writer(directory):
    lock=directory/'.writer.lock';end=time.monotonic()+LOCK_SECONDS
    directory_fd=None
    if os.name=='nt':
        import msvcrt
        import memory_v62_fs as fs
        stream=fs.open_lock(lock)
        if os.fstat(stream.fileno()).st_size==0:stream.write(b'0');stream.flush()
        def acquire():stream.seek(0);msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
        def release():stream.seek(0);msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
    else:
        import fcntl
        expected=directory.lstat()
        directory_fd=os.open(str(directory),os.O_RDONLY|os.O_DIRECTORY|getattr(os,'O_NOFOLLOW',0))
        observed=os.fstat(directory_fd)
        if (expected.st_dev,expected.st_ino)!=(observed.st_dev,observed.st_ino):
            os.close(directory_fd);raise AdapterUnavailable('cache_directory_changed')
        try:fd=_lock_fd(directory_fd)
        except BaseException:os.close(directory_fd);raise
        stream=os.fdopen(fd,'r+b');info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid!=os.getuid() or info.st_mode&0o077:
            stream.close();os.close(directory_fd);raise AdapterUnavailable('cache_lock_unsafe')
        def acquire():fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        def release():fcntl.flock(stream.fileno(),fcntl.LOCK_UN)
    held=False
    try:
        while True:
            try:acquire();held=True;break
            except OSError:
                if time.monotonic()>=end:raise AdapterUnavailable('cache_lock_busy')
                time.sleep(0.005)
        yield directory_fd
    finally:
        if held:release()
        stream.close()
        if directory_fd is not None:os.close(directory_fd)


def _header(payload,root):
    if type(payload) is not dict:raise AdapterUnavailable('invalid_statusline')
    if 'task' in payload or 'parent_session_id' in payload or payload.get('agent_id','root')!='root':
        raise AdapterUnavailable('subagent_statusline_unsupported')
    session=identifier(payload.get('session_id'),'session_id')
    workspace=payload.get('workspace')
    if type(workspace) is not dict:raise AdapterUnavailable('invalid_workspace')
    observed=workspace.get('project_dir')
    if not isinstance(observed,str) or not Path(observed).is_absolute() or _root(observed)!=root:
        raise AdapterUnavailable('project_mismatch')
    return session


def _filtered(payload,root):
    result={k:copy.deepcopy(payload[k]) for k in ('session_id','prompt_id','version','cwd') if k in payload}
    result['workspace']={k:copy.deepcopy(payload['workspace'][k]) for k in ('project_dir','current_dir') if k in payload['workspace']}
    result['workspace']['project_dir']=str(root)
    if 'model' in payload:
        result['model']={'id':payload['model'].get('id')} if type(payload['model']) is dict else copy.deepcopy(payload['model'])
    window=payload.get('context_window')
    if type(window) is dict:
        result['context_window']={k:copy.deepcopy(window[k]) for k in
            ('context_window_size','total_input_tokens','total_output_tokens','used_percentage','remaining_percentage') if k in window}
        usage=window.get('current_usage')
        result['context_window']['current_usage']=({k:copy.deepcopy(usage[k]) for k in
            ('input_tokens','output_tokens','cache_creation_input_tokens','cache_read_input_tokens') if k in usage}
            if type(usage) is dict else usage)
    else:result['context_window']=window
    return result


def _read(path,root,session):
    body,_,_= _snapshot(path)
    fields={'format','host','project_root','session_id','received_ms','sequence','valid','reason','payload'}
    if type(body) is not dict or type(body.get('format')) is not int or body['format'] not in (1,FORMAT):
        raise AdapterUnavailable('invalid_cache_envelope')
    if set(body)!=(fields if body['format']==1 else fields|{'capacity_baseline'}):
        raise AdapterUnavailable('invalid_cache_envelope')
    if body['host']!='claude-code' or body['project_root']!=str(root) or body['session_id']!=session:
        raise AdapterUnavailable('cache_scope_mismatch')
    integer(body['received_ms'],'received_ms');integer(body['sequence'],'sequence',1)
    if type(body['valid']) is not bool:raise AdapterUnavailable('invalid_cache_state')
    baseline=capacity_baseline(None,body.get('capacity_baseline'))
    if body['valid']:
        if body['reason'] is not None:raise AdapterUnavailable('invalid_cache_state')
        normalized=normalise_statusline(body['payload'],session,root,observed_ms=body['received_ms'],sequence=body['sequence'])
        observed=capacity_baseline(normalized.get('sample'),baseline)
        if body['format']==FORMAT and observed!=baseline:raise AdapterUnavailable('invalid_cache_capacity_baseline')
        if body['format']==1:baseline=observed
    elif body['payload'] is not None or type(body['reason']) is not str or not re.fullmatch('[a-zA-Z0-9_]{1,100}',body['reason']):
        raise AdapterUnavailable('invalid_cache_state')
    if len(canonical(body).encode())>MAX_CACHE_BYTES:raise AdapterUnavailable('cache_too_large')
    body['capacity_baseline']=baseline
    return body


def _publish(path,body,*,directory_fd=None):
    data=canonical(body).encode()
    if len(data)>MAX_CACHE_BYTES:raise AdapterUnavailable('cache_too_large')
    if os.name=='nt':
        import memory_v62_fs as fs
        with fs.operation(path.parent):fs.write_bytes(path,data,purpose='artifact')
        return
    import secrets
    if directory_fd is None:raise AdapterUnavailable('cache_directory_not_pinned')
    name='.status-'+secrets.token_hex(16)+'.tmp'
    fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_NOFOLLOW',0),0o600,dir_fd=directory_fd)
    try:
        with os.fdopen(fd,'wb') as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.replace(name,path.name,src_dir_fd=directory_fd,dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
        expected=os.fstat(directory_fd);observed=path.parent.lstat()
        if (expected.st_dev,expected.st_ino)!=(observed.st_dev,observed.st_ino):
            raise AdapterUnavailable('cache_directory_changed')
    finally:
        try:os.unlink(name,dir_fd=directory_fd)
        except FileNotFoundError:pass


def collect(payload,project_root,*,now_ms=None):
    """Explicit observational write, replacing only this chat's latest snapshot."""
    now=int(time.time()*1000) if now_ms is None else now_ms;integer(now,'now_ms')
    if len(canonical(payload).encode())>MAX_INPUT_BYTES:raise AdapterUnavailable('statusline_too_large')
    root=_root(project_root);session=_header(payload,root);safe=_filtered(payload,root)
    reason=None;sample=None
    try:sample=normalise_statusline(safe,session,root,observed_ms=now,sequence=1).get('sample')
    except (AdapterUnavailable,ValueError,TypeError,UnicodeError,OverflowError) as error:
        reason=getattr(error,'reason','invalid_statusline');safe=None
    directory=_directory(root,create=True);path=directory/_filename(session)
    with _writer(directory) as directory_fd:
        count=0;entries=0
        for node in directory.iterdir():
            entries+=1
            if entries>MAX_SESSIONS*4:raise AdapterUnavailable('cache_inventory_limit')
            count+=bool(re.fullmatch(r'[0-9a-f]{64}\.json',node.name))
        previous=_read(path,root,session) if path.exists() or path.is_symlink() else None
        if previous and now<previous['received_ms']:raise AdapterUnavailable('collector_clock_rewound')
        if previous is None and count>=MAX_SESSIONS:raise AdapterUnavailable('cache_session_limit')
        sequence=previous['sequence']+1 if previous else 1;integer(sequence,'sequence',1)
        baseline=previous['capacity_baseline'] if previous else None
        try:baseline=capacity_baseline(sample,baseline)
        except AdapterUnavailable as error:
            reason=error.reason;safe=None
        body={'format':FORMAT,'host':'claude-code','project_root':str(root),'session_id':session,
            'received_ms':now,'sequence':sequence,'valid':reason is None,'reason':reason,'payload':safe,
            'capacity_baseline':baseline}
        _publish(path,body,directory_fd=directory_fd)
    return {'recorded':True,'session_id':session,'sequence':sequence,'valid':reason is None,
        'reason':reason,'bytes':len(canonical(body).encode()),'authority':'observation_only','native_host_qualified':False}


def read_meter(project_root,session,cursor=None,*,now_ms=None,stale_after_ms=600000):
    try:
        now=int(time.time()*1000) if now_ms is None else now_ms;integer(now,'now_ms')
        integer(stale_after_ms,'stale_after_ms',1,86400000)
        root=_root(project_root);body=_read(_directory(root)/_filename(session),root,session)
        next_cursor={'session_id':session,'project_root':str(root),'sequence':body['sequence']}
        if cursor is not None:
            if type(cursor) is not dict or set(cursor)!=set(next_cursor):raise AdapterUnavailable('invalid_numeric_cursor')
            if cursor['session_id']!=session or cursor['project_root']!=str(root):raise AdapterUnavailable('cursor_scope_mismatch')
            integer(cursor['sequence'],'cursor_sequence',1)
            if body['sequence']<cursor['sequence']:raise AdapterUnavailable('cache_sequence_rewound')
        if body['received_ms']>now+5000:raise AdapterUnavailable('sample_clock_ahead')
        if body['valid']:
            result=normalise_statusline(body['payload'],session,root,observed_ms=body['received_ms'],sequence=body['sequence'])
        else:result=unavailable(body['reason'],sample=None,host='claude-code')
        age=max(0,now-body['received_ms'])
        result.update(cursor=next_cursor,sample_changed=cursor!=next_cursor,fresh=bool(result.get('available') and age<=stale_after_ms),
            sample_age_ms=age,caught_up=True,bytes_read=len(canonical(body).encode()),
            source='claude_statusline_collector',recorded_cli_version=result.get('reported_cli_version'),
            native_identity_verified=False,native_host_qualified=False)
        if result.get('available') and not result['fresh']:result['reason']='stale_collector_sample'
        return result
    except (OSError,ValueError,TypeError,UnicodeError,OverflowError) as error:
        return unavailable(getattr(error,'reason','collector_read_'+type(error).__name__),sample=None,cursor=None,
            fresh=False,host='claude-code',native_identity_verified=False,native_host_qualified=False)


def run_statusline(project_root,*,input_stream=None,previous_argv=None):
    """Bound collection while streaming all original input to the prior argv."""
    stream=input_stream or sys.stdin.buffer;raw=stream.read(MAX_INPUT_BYTES+1)
    def pairs(items):
        out={}
        for key,value in items:
            if key in out:raise ValueError('Duplicate status-line field.')
            out[key]=value
        return out
    def constant(value):raise ValueError('Nonfinite status-line number.')
    try:
        if len(raw)<=MAX_INPUT_BYTES:collect(json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,parse_constant=constant),project_root)
    except Exception:pass  # Observation failure never blocks the approved status line.
    if not previous_argv:return 0
    if type(previous_argv) is not list or not 1<=len(previous_argv)<=32 or not previous_argv[0] or any(
        type(x) is not str or '\0' in x or len(x)>16384 for x in previous_argv):
        raise ValueError('Explicit bounded previous-command argv required.')
    child=spawn(previous_argv)
    prior_handlers={}
    def cancelled(signum,frame):raise SystemExit(128+signum)
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGINT,signal.SIGTERM):
            prior_handlers[signum]=signal.getsignal(signum);signal.signal(signum,cancelled)
    try:
        try:
            child.stdin.write(raw)
            while True:
                block=stream.read(65536)
                if not block:break
                child.stdin.write(block)
            child.stdin.close()
        except BrokenPipeError:
            try:child.stdin.close()
            except BrokenPipeError:pass
        return child.wait()
    except BaseException:
        stop(child)
        raise
    finally:
        for signum,handler in prior_handlers.items():signal.signal(signum,handler)
