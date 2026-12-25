# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Journal exact JSON settings fragments without owning the surrounding file."""
from __future__ import annotations
import copy
import json
from pathlib import Path
import re
import uuid
from .system import SetupError,plain,atomic_write,write_json,digest

MAX_DOCUMENT_BYTES=8*1024*1024
MAX_FRAGMENT_BYTES=65536


def canonical(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def document(path):
    path=plain(path)
    if not path.exists():return {},None
    if not path.is_file() or path.stat().st_size>MAX_DOCUMENT_BYTES:
        raise SetupError('SETTINGS_FORMAT','The settings file is not a bounded regular file.')
    with path.open('rb') as stream:raw=stream.read(MAX_DOCUMENT_BYTES+1)
    if len(raw)>MAX_DOCUMENT_BYTES:
        raise SetupError('SETTINGS_FORMAT','The settings file exceeds its read allowance.')
    def pairs(items):
        result={}
        for key,value in items:
            if key in result:raise ValueError('Duplicate settings key.')
            result[key]=value
        return result
    def constant(_):raise ValueError('Non-JSON settings value.')
    try:value=json.loads(raw.decode('utf-8-sig'),object_pairs_hook=pairs,parse_constant=constant)
    except (ValueError,UnicodeError) as error:
        raise SetupError('SETTINGS_FORMAT','The settings file is not valid unambiguous JSON.',
                         'Repair its format before setup; the original file was preserved.') from error
    if type(value) is not dict:raise SetupError('SETTINGS_FORMAT','The settings document must be an object.')
    return value,raw


def _keys(keys):
    if (type(keys) not in (tuple,list) or not 1<=len(keys)<=2 or
            any(type(key) is not str or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,63}',key) for key in keys)):
        raise SetupError('SETTINGS_PATH','Use one exact top-level setting or one existing object member.')
    return list(keys)


def observed(doc,keys):
    if len(keys)==1:return {'present':keys[0] in doc,'value':copy.deepcopy(doc.get(keys[0]))}
    parent=doc.get(keys[0])
    if type(parent) is not dict:
        raise SetupError('SETTINGS_PATH','The setting parent changed or is not an object.')
    return {'present':keys[1] in parent,'value':copy.deepcopy(parent.get(keys[1]))}


def place(doc,keys,value):
    result=copy.deepcopy(doc);parent=result if len(keys)==1 else result[keys[0]]
    if value['present']:parent[keys[-1]]=copy.deepcopy(value['value'])
    else:parent.pop(keys[-1],None)
    return result


def _records(owner):
    records=owner.state.get('settings_fragments',{})
    if type(records) is not dict:raise SetupError('SETTINGS_JOURNAL','Invalid settings ownership journal.')
    return records


def _same(left,right):return canonical(left)==canonical(right)


def _validate(record):
    fields={'owner','path','keys','original','installed','previous_installed','backup','backup_sha256','pending','removing'}
    if (type(record) is not dict or set(record)!=fields or type(record['owner']) is not str or
            type(record['path']) is not str or type(record['pending']) is not bool or type(record['removing']) is not bool):
        raise SetupError('SETTINGS_JOURNAL','Incomplete settings ownership journal.')
    _keys(record['keys'])
    if not Path(record['path']).is_absolute():raise SetupError('SETTINGS_JOURNAL','Saved settings path is not absolute.')
    if record['backup'] is None:
        if record['backup_sha256'] is not None:raise SetupError('SETTINGS_JOURNAL','Invalid settings backup identity.')
    elif (type(record['backup']) is not str or not Path(record['backup']).is_absolute() or
          type(record['backup_sha256']) is not str or not re.fullmatch(r'[0-9a-f]{64}',record['backup_sha256'])):
        raise SetupError('SETTINGS_JOURNAL','Invalid settings backup identity.')
    for field in ('original','installed','previous_installed'):
        value=record[field]
        if type(value) is not dict or set(value)!={'present','value'} or type(value['present']) is not bool:
            raise SetupError('SETTINGS_JOURNAL','Invalid saved settings fragment.')
        if len(canonical(value).encode())>MAX_FRAGMENT_BYTES:
            raise SetupError('SETTINGS_JOURNAL','Saved settings fragment exceeds its bound.')


def validate_journal(owner):
    for record in _records(owner).values():_validate(record)


def install(owner,fragment_id,path,keys,value,host,*,dry_run=False,original=None):
    path=plain(path);keys=_keys(keys)
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,79}',fragment_id):
        raise SetupError('SETTINGS_ID','An exact settings fragment ID is required.')
    target={'present':True,'value':copy.deepcopy(value)}
    if len(canonical(target).encode())>MAX_FRAGMENT_BYTES:
        raise SetupError('SETTINGS_SIZE','The proposed settings fragment exceeds its bound.')
    records=_records(owner);previous=records.get(fragment_id)
    for identity,record in records.items():
        _validate(record)
        if identity==fragment_id:continue
        n=min(len(keys),len(record['keys']))
        if record['path']==str(path) and keys[:n]==record['keys'][:n]:
            raise SetupError('OWNERSHIP_CONFLICT','An overlapping setting belongs to another managed fragment.')
    doc,raw=document(path);current=observed(doc,keys)
    if previous:
        _validate(previous)
        if (previous['owner'],previous['path'],previous['keys'])!=(host,str(path),keys):
            raise SetupError('OWNERSHIP_CONFLICT','This setting belongs to a different owner or location.')
        if previous['removing']:raise SetupError('SETTINGS_REMOVAL_PENDING','Finish the existing settings removal before replacing it.')
        accepted=[previous['installed']]
        if previous['pending']:accepted.append(previous['previous_installed'])
        if not any(_same(current,item) for item in accepted):
            raise SetupError('LOCAL_SETTINGS_CHANGES','The managed setting was changed or removed.',
                             'Review the current setting before updating. Its value and other settings were preserved.')
        if not previous['pending'] and _same(current,target):
            return {'changed':False,'reused':True,'fragment_id':fragment_id}
    if dry_run:return {'changed':not _same(current,target),'fragment_id':fragment_id,'requires_host_review':True}
    if previous:
        record=copy.deepcopy(previous)
    else:
        backup=None
        if raw is not None:
            backup=owner.data/'backups'/('setting-'+str(uuid.uuid4())+'.json')
            atomic_write(backup,raw)
        # 6.6.7 (F44): when the current value is Setup's own earlier wrapper, `original` is
        # the person's command inside it, so removing Project Memory restores that command.
        record={'owner':host,'path':str(path),'keys':keys,'original':copy.deepcopy(original) if original is not None else current,
            'backup':str(backup) if backup else None,'backup_sha256':digest(backup) if backup else None}
    record.update(installed=target,previous_installed=current,pending=True,removing=False)
    owner.state.setdefault('settings_fragments',{})[fragment_id]=record
    write_json(owner.data/'installation.json',owner.state)
    # Re-read after journalling so independently changed, unrelated keys survive.
    latest,_=document(path);now=observed(latest,keys)
    if not (_same(now,current) or _same(now,target)):
        raise SetupError('LOCAL_SETTINGS_CHANGES','The setting changed while setup was preparing it.')
    if not _same(now,target):write_json(path,place(latest,keys,target))
    record.update(pending=False,previous_installed=target)
    write_json(owner.data/'installation.json',owner.state)
    return {'changed':not _same(current,target),'reused':False,'fragment_id':fragment_id}


def current(owner,fragment_id,path,keys,value,host):
    try:
        record=_records(owner).get(fragment_id)
        if record is None:return False
        _validate(record)
        if (record['owner'],record['path'],record['keys'])!=(host,str(plain(path)),_keys(keys)) or record['pending'] or record['removing']:
            return False
        doc,_=document(path);expected={'present':True,'value':value}
        return _same(record['installed'],expected) and _same(observed(doc,record['keys']),expected)
    except (OSError,ValueError,SetupError):return False


def remove(owner,host):
    """Return warnings; unresolved fragments keep the files their command may use."""
    warnings=[];records=_records(owner)
    for identity,record in list(records.items()):
        _validate(record)
        if record['owner']!=host:continue
        path=Path(record['path']);keys=record['keys']
        try:path=plain(path);doc,raw=document(path);value=observed(doc,keys)
        except (OSError,ValueError,SetupError):
            warnings.append('Kept unavailable or changed setting: '+path.name+'/'+'.'.join(keys));continue
        if _same(value,record['original']):
            del records[identity];write_json(owner.data/'installation.json',owner.state);continue
        allowed=[record['installed']]
        if record['pending']:allowed.append(record['previous_installed'])
        if not any(_same(value,item) for item in allowed):
            warnings.append('Kept changed setting: '+path.name+'/'+'.'.join(keys));continue
        record['removing']=True;write_json(owner.data/'installation.json',owner.state)
        latest,_=document(path)
        if not _same(observed(latest,keys),value):
            warnings.append('Kept setting changed during removal: '+path.name+'/'+'.'.join(keys));continue
        restored=place(latest,keys,record['original'])
        if record['backup']:
            backup=plain(Path(record['backup']))
            if not backup.is_file() or digest(backup)!=record['backup_sha256']:
                raise SetupError('BACKUP_MISSING','The original settings backup is missing or changed.')
            original,original_raw=document(backup)
            if _same(restored,original):atomic_write(path,original_raw)
            else:write_json(path,restored)
        elif not restored:path.unlink(missing_ok=True)
        else:write_json(path,restored)
        del records[identity];write_json(owner.data/'installation.json',owner.state)
    return warnings
