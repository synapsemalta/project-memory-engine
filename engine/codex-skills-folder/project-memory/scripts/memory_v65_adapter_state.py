# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only activation observations. No stores, host settings or trust changes.

The marker describes a local code transaction, never capability qualification.
Every activation, including rollback, has a new generation. Missing or malformed
metadata in an existing control directory is unavailable rather than unmanaged.
"""
from pathlib import Path
import re
import uuid
if __package__:
    from .memory_v65_adapter_bundle import (HOSTS, PROJECT_FILES, SHARED, APPLICATION_FILES,
        PRIMARY, plain, read, strict_json, canonical, digest, version)
else:
    from memory_v65_adapter_bundle import (HOSTS, PROJECT_FILES, SHARED, APPLICATION_FILES,
        PRIMARY, plain, read, strict_json, canonical, digest, version)


def operation_id(value):
    if type(value) is not str or str(uuid.UUID(value))!=value:
        raise ValueError('Use one canonical operation UUID for all retries.')
    return value


def control(root,kind):
    if kind not in ('project','application'):raise ValueError('Unsupported adapter installation kind.')
    return plain(root)/('project_memory/adapter-releases' if kind=='project' else 'adapter-releases')


def host_paths(kind,host):
    if host not in HOSTS:raise ValueError('Unknown adapter host.')
    if kind=='project':
        names=PROJECT_FILES[host]|SHARED
        return {f'project_memory/{folder}/{name}' for folder in ('scripts','mcp-server') for name in names}
    if kind=='application' and host=='cowork':
        return {'cowork-server/'+name for name in APPLICATION_FILES}
    if kind=='plugin' and host=='cowork':return set(APPLICATION_FILES)
    raise ValueError('Unknown adapter activation target.')


def main_path(kind,host):
    return ('project_memory/scripts/' if kind=='project' else 'cowork-server/' if kind=='application' else '')+PRIMARY[host]


def validate(value,kind):
    if (type(value) is not dict or set(value)!={'format','kind','phase','operation_id','hosts'}
            or type(value['format']) is not int or value['format']!=1 or value['kind']!=kind
            or value['phase'] not in ('ready','updating') or type(value['hosts']) is not dict
            or not value['hosts'] or not set(value['hosts'])<=HOSTS):
        raise ValueError('Invalid adapter activation record.')
    operation_id(value['operation_id'])
    for host,item in value['hosts'].items():
        allowed=host_paths(kind,host)
        if type(item) is not dict or set(item)!={'generation','release_version','adapter_version','files'}:
            raise ValueError('Invalid adapter host activation.')
        operation_id(item['generation'])
        # 6.6.0: activations recorded under 6.5.x stay readable after the core upgrade.
        # 6.7.0: and those recorded under 6.7.x (the pattern stopped at 6.6).
        # 7.0.0: and those recorded under 7.x (the pattern stopped at 6.7).
        # 8.0.0: and those recorded under 8.x (the pattern stopped at 7.x, so every adapter update and repair of an
        # 8.0.0 release was refused; a test now holds this release's own version against it).
        if not re.fullmatch(r'(?:6\.[5-9]|[78]\.[0-9]{1,2})\.[0-9]+-[0-9A-Za-z._-]{1,80}',str(item['release_version'])):
            raise ValueError('Invalid adapter release version.')
        if type(item['adapter_version']) is not str or not re.fullmatch(r'[0-9A-Za-z][0-9A-Za-z.+_-]{0,95}',item['adapter_version']):
            raise ValueError('Invalid adapter version.')
        files=item['files']
        if (type(files) is not dict or not files or not set(files)<=allowed or main_path(kind,host) not in files
                or any(type(v) is not str or not re.fullmatch('[0-9a-f]{64}',v) for v in files.values())):
            raise ValueError('Invalid adapter source inventory.')
    return value


def load(root,kind):
    directory=control(root,kind);path=directory/'STATE.json'
    if not directory.exists():return None
    return validate(strict_json(read(path)),kind)


def verify(root,value,host=None):
    root=plain(root);kind=value['kind'];validate(value,kind)
    if value['phase']!='ready':raise ValueError('Adapter transaction is incomplete; resume its original operation.')
    entries=value['hosts'] if host is None else {host:value['hosts'][host]} if host in value['hosts'] else {}
    for name,item in entries.items():
        for relative,expected in item['files'].items():
            if digest(read(root/relative))!=expected:raise ValueError('Adapter code differs from its activation.')
        if version(read(root/main_path(kind,name)))!=item['adapter_version']:
            raise ValueError('Activated adapter version differs from installed code.')


def observe(root,host,kind='project'):
    try:
        root=plain(root)
        if kind=='plugin':
            path=root/'ADAPTER-ACTIVATION.json'
            if not path.exists():
                descriptor=root.parent/'.claude-plugin/plugin.json'
                if descriptor.exists() and '+adapter.' in str(strict_json(read(descriptor)).get('version','')):
                    raise ValueError('A repaired plugin is missing its activation record.')
                return {'available':True,'managed':False,'state':'unmanaged'}
            value=validate(strict_json(read(path)),kind)
        else:value=load(root,kind)
        if value is None:return {'available':True,'managed':False,'state':'unmanaged'}
        verify(root,value,host)
        item=value['hosts'].get(host)
        if item is None:return {'available':True,'managed':False,'state':'unmanaged'}
        return {'available':True,'managed':True,'state':'ready','generation':item['generation'],
            'release_version':item['release_version'],'adapter_version':item['adapter_version'],
            'code_sha256':digest(canonical(item['files']).encode()),'capability_state':'unverified_until_checked'}
    except (OSError,ValueError,KeyError,TypeError,RecursionError,RuntimeError):
        return {'available':False,'managed':True,'state':'unavailable',
            'reason':'adapter_activation_incomplete_or_invalid'}


def attach(observation,activation,label='adapter_activation'):
    """Keep unmanaged historical fingerprints stable; fail closed on bad markers."""
    observation[label]=activation
    components=observation['fingerprint']['components']
    if activation.get('managed'):components[label]=activation
    if not activation['available']:
        observation['active_versions']={**observation.get('active_versions',{}),'available':False,
            'reason':'adapter_activation_incomplete_or_invalid'}
        observation['integration']={**observation['integration'],'integration_observation_complete':False}
        if 'active_versions' in components:
            components['active_versions']={**components['active_versions'],'available':False,
                'reason':'adapter_activation_incomplete_or_invalid'}
    if activation.get('managed'):observation['fingerprint']['sha256']=digest(canonical(components).encode())
    return observation


def plugin_marker(root):
    """Build export data for the generated plugin, never change the live plugin."""
    value=load(root,'application')
    if value is None:return None
    verify(root,value)
    if 'cowork' not in value['hosts']:raise ValueError('No Cowork activation to export.')
    item=value['hosts']['cowork']
    exported={**value,'kind':'plugin','hosts':{'cowork':{**item,'files':{
        Path(name).name:sha for name,sha in item['files'].items()}}}}
    return validate(exported,'plugin')
