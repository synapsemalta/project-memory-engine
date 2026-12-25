# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Adapter-scoped use of the retained file preservation transaction primitives."""
from pathlib import Path
from memory_v65_adapter_bundle import (HOSTS, permitted, plain, read, version)
from memory_v65_upgrade_files import FileBundle, PROTECTED, state

PROJECT_PATHS=frozenset('project_memory/'+path for path in permitted('project',HOSTS))
PROJECT_PATHS|=frozenset(path.replace('/scripts/','/mcp-server/') for path in PROJECT_PATHS)
APPLICATION_PATHS=frozenset(permitted('application',{'cowork'}))


class ProjectAdapterFiles(FileBundle):
    allowed=staticmethod(lambda relative:relative in PROJECT_PATHS)

    def protected(self):
        core=('memory_v62.py','memory_v65_schema.py','memory_v65_features.py','memory_v65_runtime.py')
        names=[*PROTECTED,'AGENTS.md','.codex/config.toml','project_memory/RELEASE-SCOPE.json']
        names += ['project_memory/'+folder+'/'+name for folder in ('scripts','mcp-server') for name in core]
        return {name:state(self.project/name) for name in names}


class ApplicationAdapterFiles(FileBundle):
    allowed=staticmethod(lambda relative:relative in APPLICATION_PATHS)

    def protected(self):
        return {name:state(self.project/name) for name in
            ('pmsetup/__init__.py','activate.py','release.json','hook.py','statusline.py')}


def kind_class(kind):
    if kind=='project':return ProjectAdapterFiles
    if kind=='application':return ApplicationAdapterFiles
    raise ValueError('Unknown adapter installation kind.')


def validate_root(root,kind):
    root=plain(root)
    if not root.is_dir() or any(node.suffix.lower()=='.app' for node in (root,*root.parents)):
        raise ValueError('Use an installed project or host runtime, never a signed app bundle.')
    declaration=root/('project_memory/scripts/memory_v62.py' if kind=='project' else 'pmsetup/__init__.py')
    field='VERSION' if kind=='project' else 'ENGINE_VERSION'
    if version(read(declaration),field)!='8.3.1':
        raise ValueError('Adapter repair requires an existing exact 8.3.1 installation; no core upgrade is inferred.')
    if kind=='project':
        server=root/'project_memory/mcp-server'
        if server.exists() and version(read(server/'memory_v62.py'),'VERSION')!='8.3.1':
            raise ValueError('The existing server and script core versions differ.')
    return root


def prepare(root,manifest,payload):
    kind=manifest['target'];root=validate_root(root,kind)
    allowed=permitted(kind,manifest['hosts'])
    if set(payload)!=set(manifest['files']) or not set(payload)<=allowed:
        raise ValueError('Use the exact inspected adapter release.')
    values={}
    for name,raw in payload.items():
        targets=['project_memory/'+name] if kind=='project' else [name]
        if kind=='project' and (root/'project_memory/mcp-server').is_dir():
            targets.append('project_memory/mcp-server/'+Path(name).name)
        for relative in targets:
            observed=state(root/relative)
            if not observed['exists']:
                raise ValueError('Adapter repair cannot create a missing integration: '+relative)
            values[relative]=(raw,observed['mode'])
    return kind_class(kind)(root,values)


def control_directory(root,kind):
    return plain(root)/('project_memory/adapter-releases' if kind=='project' else 'adapter-releases')
