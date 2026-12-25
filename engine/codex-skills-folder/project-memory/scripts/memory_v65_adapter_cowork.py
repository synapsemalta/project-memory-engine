# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only Cowork adapter observations; no identity or source authority.

Plugin layout: https://code.claude.com/docs/en/plugins-reference
Installed app metadata is not proof of the active app or VM runtime version.
Only selected public launch/config fields and product code enter fingerprints.
"""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shlex
import stat
import sys

ADAPTER_VERSION='6.5.0-cowork-6'
COWORK_HOST_BOOTSTRAP=('import sys;sys.path.insert(0,sys.argv[1]);'
    'from project_memory_cowork_server import main;raise SystemExit(main(sys.argv[2:]))')
MAX_BYTES=1048576
MAX_ITEMS=256
MAX_SOURCES=16
EVENTS={'SessionStart','UserPromptSubmit','PostToolUse','PostToolBatch','Stop',
        'PreCompact','PostCompact','PreModelSwitch','PostModelSwitch'}
CODE_FILES=('project_memory_cowork_server.py','project_memory_cowork_worker.py',
    'project_memory_cowork_dispatch.py','project_memory_cowork_protocol.py',
    'project_memory_cowork_roots.py','pm_cowork_storage.py','pm_cowork_windows_fs.py',
    'pm_cowork_meta_probe.py','project_memory_cowork_health.py','memory_v65_adapter_base.py',
    'memory_v65_health.py','memory_v65_health_tiers.py','memory_v65_mcp_health.py',
    'memory_v65_adapter_cowork.py','project_memory_cowork_job.py',
    'memory_v65_adapter_state.py','memory_v65_adapter_bundle.py')


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()


def _read(path):
    try:
        fd=os.open(path,os.O_RDONLY|getattr(os,'O_NONBLOCK',0)|getattr(os,'O_NOFOLLOW',0))
        with os.fdopen(fd,'rb') as stream:
            before=os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):return None,'not_regular'
            raw=stream.read(MAX_BYTES+1);after=os.fstat(stream.fileno())
        if (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns):
            return None,'changed_during_read'
        return (raw,None) if len(raw)<=MAX_BYTES else (None,'oversized')
    except FileNotFoundError:return None,'missing'
    except OSError:return None,'unavailable'


def _json(path):
    raw,error=_read(path)
    if error:return None,error
    def pairs(items):
        out={}
        for key,value in items:
            if key in out:raise ValueError('Duplicate key.')
            out[key]=value
        return out
    def invalid(value):raise ValueError('Nonfinite number.')
    try:
        value=json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,parse_constant=invalid)
        return (value,None) if type(value) is dict else (None,'invalid_object')
    except (ValueError,UnicodeError,RecursionError):return None,'invalid_json'


def _version(value):
    return value if isinstance(value,str) and re.fullmatch(r'[0-9][A-Za-z0-9.+_-]{0,127}',value) else None


def _safe_name(value):
    return value if isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9_.*|: -]{1,256}',value) else '<invalid>'


def launcher(command,args=None):
    """Select supported literal launch structure; opaque values are not hashed."""
    if not isinstance(command,str) or len(command)>16384:return {'available':False,'reason':'invalid_command'}
    try:words=shlex.split(command) if args is None else [command]+list(args)
    except (ValueError,TypeError):return {'available':False,'reason':'invalid_arguments'}
    if not words or len(words)>128 or any(not isinstance(w,str) or len(w)>4096 for w in words):
        return {'available':False,'reason':'invalid_arguments'}
    builtin=(args is not None and len(words)>=6 and words[1:4]==['-I','-B','-c'] and words[4]==COWORK_HOST_BOOTSTRAP)
    out=[];complete=True;path_next=False
    for index,word in enumerate(words):
        if builtin and index==4:
            # Recognize only the installer's exact public bootstrap, not arbitrary
            # inline code or a caller-provided secret-bearing string.
            out.append({'builtin':'cowork_host_bootstrap_v1'});path_next=True;continue
        if builtin and index==3:
            out.append('-c');continue
        # Supported plugin interpolation is recorded symbolically, never resolved
        # by a shell and never confused with arbitrary environment expansion.
        normalized=word.replace('${CLAUDE_PLUGIN_ROOT}','/project-memory-plugin')
        if any(c in normalized for c in '`$;|&<>\n\r'):
            out.append('<opaque>');complete=False;continue
        if word in ('uvx','uv','tool','run','python','python3','node','sh','bash','-I','-B','-u','--isolated'):
            out.append(word)
        elif word in ('--from','--registry-file','--plugin-root'):
            out.append(word);path_next=True;continue
        elif word in ('project-memory-cowork-host','project-memory-bridge'):
            out.append(word)
        elif (normalized.startswith(('/','./')) or re.match(r'^[A-Za-z]:[\\/]',normalized)) and not any(c in normalized for c in '?@='):
            leaf=normalized.replace('\\','/').rsplit('/',1)[-1]
            if path_next or leaf.endswith(('.py','.sh','.exe')) or re.fullmatch(r'python[0-9.]*|uvx|uv|node',leaf):
                out.append({'path':normalized})
            else:out.append('<opaque>');complete=False
        else:out.append('<opaque>');complete=False
        path_next=False
    return {'available':complete and not path_next,'tokens':out}


def _component(root,value):
    if type(value) is dict:return value,None
    if not isinstance(value,str) or not value.startswith('./') or len(value)>4096:return None,'unsupported_reference'
    try:
        target=(root/value).resolve();target.relative_to(root.resolve())
    except (OSError,ValueError,RuntimeError):return None,'outside_plugin'
    return _json(target)


def _sources(root,manifest,key,default):
    result=[];states={};body,error=_component(root,'./'+default);states['default']=error or 'observed'
    if body is not None:result.append(body)
    values=manifest.get(key,[]);values=values if type(values) is list else [values]
    if len(values)>MAX_SOURCES:return result,{'default':states['default'],'supplemental':'too_many'},False
    complete=error in (None,'missing')
    for index,value in enumerate(values):
        body,error=_component(root,value);states['supplemental_'+str(index)]=error or 'observed'
        if body is not None:result.append(body)
        complete=complete and error is None
    return result,states,complete


def integration_config(plugin_root):
    if plugin_root is None:return {'hashes':{},'hook_entries_present':None,'integration_observation_complete':False,
        'reason':'plugin_root_unknown','effective_settings_verified':False}
    try:
        root=Path(plugin_root)
        valid=root.is_absolute() and len(str(root))<=4096 and '\x00' not in str(root)
    except TypeError:valid=False
    if not valid:return {'hashes':{},'hook_entries_present':None,'integration_observation_complete':False,
        'reason':'plugin_root_invalid','effective_settings_verified':False}
    manifest,error=_component(root,'./.claude-plugin/plugin.json')
    manifest=manifest or {};complete=error is None
    hooks,hstates,valid=_sources(root,manifest,'hooks','hooks/hooks.json');complete=complete and valid
    servers,mstates,valid=_sources(root,manifest,'mcpServers','.mcp.json');complete=complete and valid
    selected_hooks={};selected_servers={}
    for source in hooks:
        raw=source.get('hooks',{});
        if type(raw) is not dict or len(raw)>MAX_ITEMS:complete=False;continue
        for event,groups in raw.items():
            if event not in EVENTS:continue
            if type(groups) is not list or len(groups)>MAX_ITEMS:complete=False;continue
            for group in groups:
                entries=group.get('hooks',[]) if type(group) is dict else None
                if type(entries) is not list or len(entries)>MAX_ITEMS:complete=False;continue
                for hook in entries:
                    if type(hook) is not dict:complete=False;continue
                    shape=launcher(hook.get('command'));complete=complete and shape['available']
                    enabled=hook.get('enabled',True);timeout=hook.get('timeout')
                    kind=hook.get('type');matcher=group.get('matcher')
                    item={'launcher':shape,'type':kind if kind in ('command','prompt','agent') else '<unknown>',
                        'enabled':enabled if type(enabled) is bool else '<invalid>',
                        'timeout':timeout if timeout is None or type(timeout) is int and 0<=timeout<=600000 else '<invalid>',
                        'matcher':None if matcher is None else _safe_name(matcher)}
                    complete=complete and all(v not in ('<invalid>','<unknown>') for v in item.values() if type(v) is str)
                    selected_hooks.setdefault(event,[]).append(item)
    for source in servers:
        raw=source.get('mcpServers',source)
        if type(raw) is not dict or len(raw)>MAX_ITEMS:complete=False;continue
        for name,server in raw.items():
            if not isinstance(name,str) or 'project-memory' not in name.lower():continue
            if _safe_name(name)=='<invalid>' or type(server) is not dict:complete=False;continue
            args=server.get('args',[]);shape=launcher(server.get('command'),args) if type(args) is list else {'available':False}
            env=server.get('env',{});direct=env.get('MEMORY_DIRECT_IO') if type(env) is dict else None
            direct=str(direct) if direct is not None else None
            kind=server.get('type','stdio');enabled=server.get('enabled',True)
            selected_servers[name]={'launcher':shape,'type':kind if kind in ('stdio','http','sse') else '<unknown>',
                'enabled':enabled if type(enabled) is bool else '<invalid>',
                'MEMORY_DIRECT_IO':direct if direct in (None,'0','1') else '<invalid>',
                'embedding_only':'bridge' in name.lower()}
            complete=complete and shape['available'] and kind=='stdio' and type(enabled) is bool and direct in (None,'0','1') and type(env) is dict
    events=sorted(k for k,v in selected_hooks.items() if any(x['type']=='command' and x['enabled'] is True for x in v))
    present='UserPromptSubmit' in events and bool({'PostToolUse','PostToolBatch'}.intersection(events))
    return {'hashes':{'selected_hooks':digest(selected_hooks),'selected_mcp':digest(selected_servers)},
        'plugin_version':_version(manifest.get('version')),'plugin_manifest_state':error or 'observed',
        'hook_entries_present':True if present else None,'selected_hook_entries_present':present,
        'selected_hook_events':events,'core_server_entries_present':any(v['type']=='stdio' and v['enabled'] is True
            and v['launcher']['available'] and not v['embedding_only'] for v in selected_servers.values()),
        'integration_observation_complete':complete,'effective_settings_verified':False,
        'config_read_states':{'hooks':hstates,'mcp':mstates},
        'observation_scope':'Selected plugin definitions only; app policy, plugin enablement and hook trust unknown'}


def _profile(*,engine_version,plugin_root=None,app_bundle=None,environment=None):
    environment=os.environ if environment is None else environment
    plugin_root=plugin_root or environment.get('PROJECT_MEMORY_COWORK_PLUGIN_ROOT') or environment.get('CLAUDE_PLUGIN_ROOT')
    integration=integration_config(plugin_root);app_version=None;app_build=None;app_state='unknown'
    bundle=Path(app_bundle) if app_bundle is not None else (Path('/Applications/Claude.app') if sys.platform=='darwin' else None)
    if bundle is not None:
        raw,error=_read(bundle/'Contents/Info.plist');app_state=error or 'observed'
        if raw is not None:
            try:
                meta=plistlib.loads(raw)
                if meta.get('CFBundleIdentifier')=='com.anthropic.claudefordesktop':
                    app_version=_version(meta.get('CFBundleShortVersionString'));app_build=_version(meta.get('CFBundleVersion'))
                else:app_state='different_bundle'
            except Exception:app_state='invalid_metadata'
    runtime={}
    for package in ('mcp','anyio'):
        try:runtime[package]=_version(importlib.metadata.version(package))
        except importlib.metadata.PackageNotFoundError:runtime[package]=None
    transport={};directory=environment.get('PROJECT_MEMORY_COWORK_TRANSPORT_DIR');code_complete=False
    if directory:
        code_complete=True
        for name in CODE_FILES:
            raw,error=_read(Path(directory)/name);transport[name]=hashlib.sha256(raw).hexdigest() if raw is not None else error
            if error:code_complete=False
    own,error=_read(Path(__file__))
    components={'contract_version':1,'host':'cowork','adapter_version':ADAPTER_VERSION,'engine_version':engine_version,
        'adapter_sha256':hashlib.sha256(own).hexdigest() if own is not None else None,
        'installed_app_version':app_version,'installed_app_build':app_build,'app_metadata_state':app_state,
        'active_app_version':None,'agent_runtime_version':None,'agent_platform':None,
        'plugin_version':integration.get('plugin_version'),'integration_config_hashes':integration['hashes'],
        'plugin_manifest_state':integration.get('plugin_manifest_state','unknown'),
        'integration_observation_complete':integration['integration_observation_complete'],
        'integration_read_states':integration.get('config_read_states'),
        'platform':{'system':platform.system(),'release':platform.release(),'machine':platform.machine()},
        'interpreter':{'path':sys.executable,'version':platform.python_version()},'transport_dependencies':runtime,
        'transport_code_sha256':digest(transport) if directory else None,
        'transport_code_complete':code_complete,
        'direct_io':environment.get('MEMORY_DIRECT_IO') if environment.get('MEMORY_DIRECT_IO') in ('0','1') else None}
    result={'fingerprint':{'sha256':digest(components),'components':components},'integration':integration,
        'active_versions':{'available':False,'reason':'active_app_and_agent_runtime_unverified'},
        'version_observation':{'installed_app_version':app_version,'installed_app_build':app_build,'app_metadata_state':app_state,
            'app_source':'installed_bundle_metadata' if app_version else 'unknown',
            'active_process_verified':False,'agent_runtime_version':None,'agent_platform':None},
        'scope':'Read-only file/runtime observations; no native identity or capability qualification'}
    if directory:
        from memory_v65_adapter_state import attach, observe
        # Imported plugin code carries its own activation, independently of an
        # installed application that may since have been repaired or rolled back.
        attach(result,observe(Path(directory).resolve(),'cowork','plugin'),'transport_adapter_activation')
    return result


def current(project_root,*,plugin_root=None,app_bundle=None,environment=None):
    # The isolated project worker supplies its actual approved engine module.
    from memory_v62 import VERSION
    from memory_v65_adapter_state import attach, observe
    return attach(_profile(engine_version=VERSION,plugin_root=plugin_root,app_bundle=app_bundle,environment=environment),
        observe(Path(project_root).resolve(),'cowork'))


def transport_profile(*,plugin_root=None,app_bundle=None,environment=None):
    # A multi-root connection has no selected engine at startup. Observe only
    # public app/plugin/process files, never import an engine or open a store.
    result=_profile(engine_version=None,plugin_root=plugin_root,app_bundle=app_bundle,environment=environment)
    result.update(project_selected=False,store_accessed=False,native_host_qualified=False,
                  scope='Public connection profile only; exact project health is checked on its explicit root call.')
    return result
