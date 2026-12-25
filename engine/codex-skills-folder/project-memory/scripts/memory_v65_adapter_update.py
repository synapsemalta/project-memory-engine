# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Offline code-only adapter transactions. No SQLite connection is made.

Callers must stop the selected installation's processes before entering and keep
them stopped until completion. The lock serializes maintenance, not host calls.
The retained journal supports same-operation recovery; it never restores a store
or claims user consent, hook trust, model delivery, or capability qualification.
"""
from __future__ import annotations
import contextlib
import copy
import os
from pathlib import Path
import stat
from memory_v65_adapter_bundle import load as load_bundle, plain, read, strict_json, canonical, digest, version
from memory_v65_adapter_files import prepare, validate_root, kind_class
from memory_v65_adapter_state import (control, load as load_state, verify as verify_state,
    validate as validate_state, host_paths, main_path, operation_id)
from memory_v65_upgrade_files import atomic_write, state
from memory_v65_storage import assert_local_storage


def seal(value):return {**value,'sha256':digest(canonical(value).encode())}


def write_json(path,value):atomic_write(path,(canonical(value)+'\n').encode())


def read_journal(path):
    value=strict_json(read(path,1048576))
    if type(value) is not dict or value.get('sha256')!=digest(canonical({k:v for k,v in value.items() if k!='sha256'}).encode()):
        raise ValueError('Adapter operation journal changed.')
    return value


@contextlib.contextmanager
def maintenance_lock(root,kind):
    directory=control(root,kind)
    if os.name=='nt':
        import memory_v62_fs as fs
        fs.private_directory(directory)
        assert_local_storage([directory],windows_validator=fs.validate_prefix)
    else:
        directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        assert_local_storage([directory])
    path=plain(directory/'maintenance.lock')
    fd=os.open(path,os.O_RDWR|os.O_CREAT|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0),0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:raise ValueError('Invalid adapter maintenance lock.')
        if os.name=='nt':
            import msvcrt
            if info.st_size==0:os.write(fd,b'0');os.fsync(fd)
            os.lseek(fd,0,os.SEEK_SET)
            try:msvcrt.locking(fd,msvcrt.LK_NBLCK,1)
            except OSError as error:raise ValueError('Another adapter maintenance operation is running.') from error
        else:
            import fcntl
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError as error:raise ValueError('Another adapter maintenance operation is running.') from error
        try:yield directory
        finally:
            if os.name=='nt':os.lseek(fd,0,os.SEEK_SET);msvcrt.locking(fd,msvcrt.LK_UNLCK,1)
            else:fcntl.flock(fd,fcntl.LOCK_UN)
    finally:os.close(fd)


def _current(root,kind,op):
    path=control(root,kind)/'STATE.json'
    operations=path.parent/'operations'
    if operations.exists():
        for audit in operations.iterdir():
            plain(audit);operation_id(audit.name)
            if audit.name==op:continue
            if read_journal(audit/'operation.json').get('receipt') is None:
                raise ValueError('Existing adapter operation needs its original operation ID.')
    if not path.exists():
        # The lock can be created before the first operation. An existing
        # journal without STATE is inspected only by its exact recovery path.
        if operations.exists() and any(p.name!=op for p in operations.iterdir()):
            raise ValueError('Existing adapter operation needs its original operation ID.')
        return None
    value=load_state(root,kind);verify_state(root,value);return value


def _activation(root,kind,hosts,release,op,plan,previous):
    entries=copy.deepcopy(previous['hosts']) if previous else {}
    for host in hosts:
        files={}
        for path in sorted(host_paths(kind,host)):
            raw=plan.payloads[path][0] if path in plan.payloads else read(root/path) if (root/path).exists() else None
            if raw is not None:files[path]=digest(raw)
        primary=main_path(kind,host)
        raw=plan.payloads[primary][0] if primary in plan.payloads else read(root/primary)
        entries[host]={'generation':op,'release_version':release,
            'adapter_version':version(raw),'files':files}
    return validate_state({'format':1,'kind':kind,'phase':'ready','operation_id':op,'hosts':entries},kind)


def _raw_state(root,kind):
    path=control(root,kind)/'STATE.json'
    return strict_json(read(path)) if path.exists() else None


def _journal(root,kind,op,request,hosts,release,make_plan):
    audit=control(root,kind)/'operations'/op;path=audit/'operation.json'
    if path.exists():
        saved=read_journal(path)
        if (saved.get('format')!=1 or saved.get('root')!=str(root) or saved.get('kind')!=kind
                or saved.get('operation_id')!=op or saved.get('request')!=request):
            raise ValueError('Operation ID is already bound to different adapter work.')
        return audit,saved
    before=_current(root,kind,op)
    plan=make_plan()
    after=_activation(root,kind,hosts,release,op,plan,before)
    saved={'format':1,'root':str(root),'kind':kind,'operation_id':op,'request':request,
        'hosts':sorted(hosts),'before_state':before,'after_state':after,'files':None,'receipt':None}
    # No adapter or marker is changed before this durable intent. An incomplete
    # backup is resumed only with the same pinned input and operation UUID.
    write_json(path,seal(saved))
    return audit,seal(saved)


def _run(root,kind,op,request,hosts,release,make_plan,step):
    audit,journal=_journal(root,kind,op,request,hosts,release,make_plan)
    path=audit/'operation.json'
    if journal['receipt'] is not None:
        return {**journal['receipt'],'replayed':True,'observation':'historical_committed_operation'}
    after=validate_state(journal['after_state'],kind)
    pending={**after,'phase':'updating'}
    if _raw_state(root,kind) not in (journal['before_state'],pending,after):
        raise ValueError('Adapter activation changed after interruption; preserve and review.')
    if journal['files'] is None:
        plan=make_plan()
        # The declared after-state is fixed before backing up code. A source or
        # retained rollback input cannot change between intent and file plan.
        if _activation(root,kind,hosts,release,op,plan,journal['before_state'])!=after:
            raise ValueError('Adapter input changed before backup completion.')
        journal['files']=plan.backup(audit,resume=True)
        journal.pop('sha256',None);write_json(path,seal(journal));step('backed_up')
    else:plan=kind_class(kind).from_record(root,audit,journal['files'])
    if _raw_state(root,kind)==journal['before_state']:
        plan.verify_record(audit,journal['files'])
        write_json(control(root,kind)/'STATE.json',pending);step('marked_updating')
    plan.install(audit,journal['files']);step('files_installed')
    verify_state(root,after)
    write_json(control(root,kind)/'STATE.json',after);step('activation_ready')
    receipt={'format':1,'operation_id':op,'action':request['action'],'hosts':sorted(hosts),
        'release_version':release,'activation_generation':op,'retained_release':str(audit),
        'code_only':True,'stores_opened':False,'memory_restored':False,'capabilities':'reverification_required',
        'restart_required':True,'cowork_plugin_reimport_required':kind=='application',
        'host_permissions_approved':False,'replayed':False,'observation':'committed_operation'}
    journal['receipt']=receipt;journal.pop('sha256',None);write_json(path,seal(journal));step('receipt_committed')
    return receipt


def update(root,directory,expected_sha256,op,*,quiesced=False,step=lambda event:None):
    operation_id(op)
    if quiesced is not True:raise ValueError('Stop all selected callers first and explicitly assert quiescence.')
    manifest,payload=load_bundle(directory,expected_sha256)
    kind=manifest['target'];root=validate_root(root,kind)
    request={'action':'update','manifest_sha256':expected_sha256}
    with maintenance_lock(root,kind):
        return _run(root,kind,op,request,manifest['hosts'],manifest['release_version'],
                    lambda:prepare(root,manifest,payload),step)


def rollback(root,kind,original_op,op,*,quiesced=False,step=lambda event:None):
    operation_id(original_op);operation_id(op)
    if original_op==op:raise ValueError('Rollback needs its own stable operation UUID.')
    if quiesced is not True:raise ValueError('Stop all selected callers first and explicitly assert quiescence.')
    root=validate_root(root,kind)
    with maintenance_lock(root,kind):
        original_audit=control(root,kind)/'operations'/original_op
        original=read_journal(original_audit/'operation.json')
        if (original.get('receipt') is None or original.get('root')!=str(root) or original.get('kind')!=kind
                or original.get('operation_id')!=original_op):
            raise ValueError('The exact completed adapter operation is required.')
        request={'action':'rollback','original_operation_id':original_op,'original_sha256':original['sha256']}
        def plan():
            current=_raw_state(root,kind)
            if not current or any(current['hosts'].get(h,{}).get('generation')!=original_op for h in original['hosts']):
                raise ValueError('A newer adapter activation exists; roll back the current release first.')
            previous=kind_class(kind).from_record(root,original_audit,original['files'])
            return kind_class(kind)(root,previous.rollback_payloads(original_audit,original['files']),rollback=True)
        return _run(root,kind,op,request,original['hosts'],'8.3.1-rollback-'+op,plan,step)


def status(root,kind,op):
    """Inspect the retained outcome without applying files or opening stores."""
    operation_id(op);root=plain(root)
    value=read_journal(control(root,kind)/'operations'/op/'operation.json')
    if value.get('root')!=str(root) or value.get('kind')!=kind or value.get('operation_id')!=op:
        raise ValueError('Adapter operation target differs.')
    return {'operation_id':op,'committed':value.get('receipt') is not None,'receipt':value.get('receipt'),
        'retry_with_same_operation_id':value.get('receipt') is None,'stores_opened':False}
