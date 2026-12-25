# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Strict adapter-only release data. Never import supplied code or open a store."""
from __future__ import annotations
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import stat

FORMAT='pm650-adapter-release-v1'
HOSTS=frozenset({'codex','claude-code','cowork'})
PRIMARY={'codex':'memory_v65_adapter_codex.py','claude-code':'memory_v65_adapter_claude_code.py',
         'cowork':'memory_v65_adapter_cowork.py'}
PROJECT_FILES={
    'codex':frozenset({'memory_v65_adapter_codex.py','memory_v65_meter.py'}),
    'claude-code':frozenset({'memory_v65_adapter_claude_code.py','memory_v65_claude_statusline.py','pm_statusline.py'}),
    'cowork':frozenset({'memory_v65_adapter_cowork.py'}),
}
SHARED=frozenset({'memory_v65_adapter_base.py','memory_v65_process.py','memory_v65_windows_job.py'})
APPLICATION_FILES=frozenset({
    'memory_v65_adapter_cowork.py','memory_v65_adapter_base.py','memory_v65_health.py',
    'memory_v65_health_tiers.py','memory_v65_mcp_health.py','pm_cowork_meta_probe.py',
    'project_memory_cowork_server.py','project_memory_cowork_dispatch.py',
    'project_memory_cowork_worker.py','project_memory_cowork_protocol.py',
    'project_memory_cowork_health.py','project_memory_cowork_job.py',
})
MAX_FILE=512*1024
MAX_TOTAL=4*1024*1024


def digest(raw):return hashlib.sha256(raw).hexdigest()


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def plain(path):
    path=Path(path)
    if not path.is_absolute() or path!=path.resolve() or '..' in path.parts:
        raise ValueError('Use an absolute canonical adapter path without symbolic traversal.')
    if any(p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction()) for p in (path,*path.parents)):
        raise ValueError('Adapter paths cannot use symbolic aliases.')
    return path


def read(path,maximum=MAX_FILE):
    path=plain(path)
    fd=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0))
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>maximum:
            raise ValueError('An adapter input must be one bounded regular file without aliases.')
        raw=stream.read(maximum+1)
        after=os.fstat(stream.fileno())
        if (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns):
            raise ValueError('Adapter input changed during inspection.')
        if len(raw)>maximum:raise ValueError('Adapter input exceeded its bound.')
        return raw


def strict_json(raw):
    def pairs(items):
        value={}
        for key,item in items:
            if key in value:raise ValueError('Duplicate adapter metadata key.')
            value[key]=item
        return value
    def invalid(value):raise ValueError('Non-finite adapter metadata is invalid.')
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=invalid)


def version(raw,name='ADAPTER_VERSION'):
    values=[node.value for node in ast.parse(raw).body if isinstance(node,ast.Assign)
        and any(isinstance(target,ast.Name) and target.id==name for target in node.targets)]
    if len(values)!=1:raise ValueError('Expected exactly one literal '+name+'.')
    value=ast.literal_eval(values[0])
    if type(value) is not str or not re.fullmatch(r'[0-9A-Za-z][0-9A-Za-z.+_-]{0,95}',value):
        raise ValueError('Invalid adapter version declaration.')
    return value


def permitted(target,hosts):
    hosts=frozenset(hosts)
    if not hosts or not hosts<=HOSTS:raise ValueError('Select explicit supported adapter hosts.')
    if target=='project':
        names=set().union(*(PROJECT_FILES[host] for host in hosts))
        if hosts==HOSTS:names.update(SHARED)
        return {'scripts/'+name for name in names}
    if target=='application' and hosts=={'cowork'}:
        return {'cowork-server/'+name for name in APPLICATION_FILES}
    raise ValueError('Unsupported adapter target or host combination.')


def load(directory,expected_sha256):
    directory=plain(directory)
    if type(expected_sha256) is not str or not re.fullmatch('[0-9a-f]{64}',expected_sha256):
        raise ValueError('Provide the independently selected manifest SHA-256.')
    raw=read(directory/'ADAPTER-RELEASE.json',65536)
    if digest(raw)!=expected_sha256:raise ValueError('Adapter release manifest checksum mismatch.')
    value=strict_json(raw)
    fields={'format','release_version','engine_version','target','hosts','adapter_versions','files'}
    if type(value) is not dict or set(value)!=fields or value['format']!=FORMAT:
        raise ValueError('Unsupported adapter release metadata.')
    if value['engine_version']!='8.3.1':raise ValueError('This adapter installer requires the exact 8.3.1 core.')
    if type(value['release_version']) is not str or not re.fullmatch(r'8\.3\.1-[0-9A-Za-z._-]{1,80}',value['release_version']):
        raise ValueError('Expected a named 8.3.1 adapter release.')
    hosts=value['hosts']
    if type(hosts) is not list or any(type(host) is not str for host in hosts) or sorted(set(hosts))!=hosts:
        raise ValueError('Adapter hosts must be a sorted unique list.')
    allowed=permitted(value['target'],hosts);members=value['files']
    if type(members) is not dict or not members or not set(members)<=allowed:
        raise ValueError('A package may contain adapter code only, never core, stores, settings or trust files.')
    if type(value['adapter_versions']) is not dict or set(value['adapter_versions'])!=set(hosts):
        raise ValueError('Every affected host needs an adapter version.')
    payload={};total=0
    for name,expected in sorted(members.items()):
        if type(expected) is not str or not re.fullmatch('[0-9a-f]{64}',expected):raise ValueError('Invalid adapter member digest.')
        content=read(directory/'payload'/name);total+=len(content)
        if total>MAX_TOTAL:raise ValueError('Adapter release exceeds the total code bound.')
        if digest(content)!=expected:raise ValueError('Adapter source checksum mismatch: '+name)
        ast.parse(content)  # Syntax inspection only. Supplied code is never run.
        payload[name]=content
    prefix='scripts/' if value['target']=='project' else 'cowork-server/'
    for host in hosts:
        main=prefix+PRIMARY[host]
        if main not in payload or version(payload[main])!=value['adapter_versions'][host]:
            raise ValueError('The declared adapter version must match its bundled entry module.')
    return value,payload
