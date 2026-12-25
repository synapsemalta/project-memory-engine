# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded Claude integration observations, never effective policy or host trust.

Only selected memory launchers, tool rules and safe scalar settings are hashed.
Credentials and environment values other than MEMORY_DIRECT_IO are omitted.
Sources: Claude Code /docs/en/settings, /docs/en/statusline and /docs/en/env-vars.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import stat
import sys
from memory_v65_compat import digest
from memory_v65_fingerprint import command_shape, setup_powershell_argv, visible_command

MAX_BYTES=1048576
MAX_ITEMS=256
EVENTS={'SessionStart','UserPromptSubmit','PostToolUse','PostToolBatch','Stop',
        'PreCompact','PostCompact','PreModelSwitch','PostModelSwitch'}
ENV_CONTROLS={'CLAUDE_CODE_AUTO_COMPACT_WINDOW','CLAUDE_AUTOCOMPACT_PCT_OVERRIDE',
              'DISABLE_AUTO_COMPACT','DISABLE_COMPACT','CLAUDE_CODE_MAX_CONTEXT_TOKENS'}
READER_FILES=('memory_v65_adapter_base.py','memory_v65_adapter_claude_code.py',
              'memory_v65_adapter_claude.py','memory_v65_claude_statusline.py',
              'memory_v65_claude_fingerprint.py')


def _load(path,*,object_only=True,maximum=MAX_BYTES,expected_sha256=None):
    def pairs(values):
        result={}
        for key,value in values:
            if key in result:raise ValueError('Duplicate configuration key.')
            result[key]=value
        return result
    def invalid(_):raise ValueError('Nonfinite configuration value.')
    try:
        fd=os.open(path,os.O_RDONLY|getattr(os,'O_NONBLOCK',0))
        with os.fdopen(fd,'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):return None,'not_regular'
            raw=stream.read(maximum+1)
        if len(raw)>maximum:return None,'oversized'
        if expected_sha256 is not None and hashlib.sha256(raw).hexdigest()!=expected_sha256:
            return None,'descriptor_changed'
        value=json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,parse_constant=invalid)
        return (value,None) if not object_only or type(value) is dict else (None,'invalid_object')
    except FileNotFoundError:return None,'missing'
    except (OSError,ValueError,UnicodeError,RecursionError):return None,'unavailable_or_invalid'


def _memory(value):
    return isinstance(value,str) and len(value)<=16384 and any(
        x in visible_command(value).lower() for x in ('project-memory','project_memory','project memory','pm_statusline.py'))


def _statusline(value):
    if _memory(value):return True
    if not isinstance(value,str) or len(value)>16384:return False
    try:words=setup_powershell_argv(value) or shlex.split(value)
    except ValueError:return False
    # The installer supports a custom data directory whose name need not
    # contain Project Memory. Identify its descriptor-based wrapper there too.
    return ('--previous-argv-file' in words and '--previous-argv-sha256' in words and
            any(word.replace('\\','/').rsplit('/',1)[-1]=='statusline.py' for word in words))


def _version(value):
    return value if isinstance(value,str) and re.fullmatch(r'[0-9][A-Za-z0-9.+_-]{0,127}',value) else None


def reader_digest(directory=None):
    directory=Path(directory) if directory is not None else Path(__file__).parent
    values={}
    try:
        for name in READER_FILES:
            with (directory/name).open('rb') as stream:raw=stream.read(MAX_BYTES+1)
            if len(raw)>MAX_BYTES:return None
            values[name]=hashlib.sha256(raw).hexdigest()
    except OSError:return None
    return digest(values)


def _prior_command(shape,command):
    tokens=shape.get('tokens',[])
    if not shape.get('available'):return {'state':'unsupported_launcher'},False
    if '--previous-argv-file' not in tokens:
        return ({'state':'invalid_reference'},False) if '--previous-argv-sha256' in tokens else (None,True)
    index=tokens.index('--previous-argv-file')
    if tokens.count('--previous-argv-file')!=1 or index+1==len(tokens):return {'state':'invalid_reference'},False
    target=tokens[index+1]
    if type(target) is not dict or type(target.get('path')) is not str:return {'state':'invalid_reference'},False
    expected=None
    if '--previous-argv-sha256' in tokens:
        # command_shape validated a bounded literal command and omits the pin
        # from its public shape. Use it only to verify the same bytes we parse.
        words=setup_powershell_argv(command) or shlex.split(command)
        if words.count('--previous-argv-sha256')!=1:return {'state':'invalid_digest'},False
        expected=words[words.index('--previous-argv-sha256')+1]
    argv,error=_load(target['path'],object_only=False,maximum=65536,expected_sha256=expected)
    if error:return {'state':error},False
    if type(argv) is not list or len(argv)>128 or not all(type(x) is str for x in argv):
        return {'state':'invalid_argv'},False
    if not argv:return {'state':'no_previous_command'},True
    previous=command_shape(argv[0],argv[1:])
    return previous,previous['available']


def _environment(value):
    if value is None:return {},True
    if type(value) is not dict or len(value)>MAX_ITEMS:return {'state':'invalid'},False
    selected={'control_names':sorted(ENV_CONTROLS.intersection(value))}
    if 'MEMORY_DIRECT_IO' in value:
        direct=str(value['MEMORY_DIRECT_IO'])
        selected['MEMORY_DIRECT_IO']=direct if direct in ('0','1') else '<invalid>'
    return selected,selected.get('MEMORY_DIRECT_IO')!='<invalid>'


def _servers(value):
    if value is None:return {},True
    if type(value) is not dict or len(value)>MAX_ITEMS:return {'state':'invalid'},False
    result={};complete=True
    for name,server in value.items():
        if not _memory(name):continue
        if type(server) is not dict:
            result[name]={'state':'invalid'};complete=False;continue
        args=server.get('args',[])
        shape=command_shape(server.get('command'),args) if type(args) is list else {
            'available':False,'reason':'invalid_arguments'}
        env,valid=_environment(server.get('env'));complete=complete and valid and shape['available']
        kind=server.get('type','stdio');enabled=server.get('enabled',True)
        if kind not in ('stdio','http','sse'):kind='<unknown>';complete=False
        if type(enabled) is not bool:enabled='<invalid>';complete=False
        # Remote URLs/headers are not fingerprinted; supported host-side store
        # access needs its own proof. The embedding bridge is not a memory server.
        result[name]={'launcher':shape,'environment':env,'type':kind,'enabled':enabled,
                      'embedding_only':'bridge' in name.lower()}
        if kind!='stdio':complete=False
    return result,complete


def _settings(body):
    selected={'hooks':{},'permissions':{}};complete=True
    hooks=body.get('hooks',{})
    if type(hooks) is not dict or len(hooks)>MAX_ITEMS:
        hooks={};complete=False
    for event,groups in hooks.items():
        if event not in EVENTS:continue
        if type(groups) is not list or len(groups)>MAX_ITEMS:complete=False;continue
        accepted=[]
        for group in groups:
            if type(group) is not dict:complete=False;continue
            entries=group.get('hooks',[])
            if type(entries) is not list or len(entries)>MAX_ITEMS:complete=False;continue
            for hook in entries:
                if type(hook) is not dict:complete=False;continue
                if not _memory(hook.get('command')):continue
                shape=command_shape(hook['command']);complete=complete and shape['available']
                item={'command':shape}
                matcher=group.get('matcher')
                if matcher is None or isinstance(matcher,str) and len(matcher)<=1024:item['matcher']=matcher
                else:item['matcher']='<invalid>';complete=False
                for key in ('type','timeout','enabled','async'):
                    value=hook.get(key)
                    if value is None or type(value) is bool or type(value) is int and 0<=value<=600000:
                        item[key]=value
                    elif key=='type' and value in ('command','prompt','agent'):item[key]=value
                    else:item[key]='<invalid>';complete=False
                accepted.append(item)
        if accepted:selected['hooks'][event]=accepted
    status=body.get('statusLine')
    if status is not None:
        if type(status) is dict and status.get('type')=='command' and _statusline(status.get('command')):
            shape=command_shape(status['command']);selected['statusline']={'launcher':shape}
            prior,valid=_prior_command(shape,status['command']);selected['statusline']['previous_argv']=prior
            complete=complete and shape['available'] and valid
        else:selected['statusline']={'project_memory':False}
    for key in ('disableAllHooks','allowManagedHooksOnly','enableAllProjectMcpServers'):
        if key in body:
            value=body[key];selected[key]=value if type(value) is bool else '<invalid>'
            complete=complete and type(value) is bool
    permissions=body.get('permissions',{})
    if type(permissions) is not dict:permissions={};complete=False
    for kind in ('allow','ask','deny'):
        rules=permissions.get(kind,[])
        if type(rules) is not list or len(rules)>MAX_ITEMS:complete=False;continue
        kept=[]
        for rule in rules:
            if not _memory(rule):continue
            if isinstance(rule,str) and len(rule)<=512 and re.fullmatch(r'mcp__[A-Za-z0-9_.*:-]+',rule):kept.append(rule)
            else:complete=False
        selected['permissions'][kind]=sorted(kept)
    if 'defaultMode' in permissions:
        mode=permissions['defaultMode']
        if mode not in ('default','acceptEdits','plan','bypassPermissions','auto','dontAsk'):mode='<unknown>';complete=False
        selected['permissions']['defaultMode']=mode
    plugins=body.get('enabledPlugins',{})
    if type(plugins) is not dict or len(plugins)>MAX_ITEMS:plugins={};complete=False
    selected['plugins']={name:value if type(value) is bool else '<invalid>'
        for name,value in plugins.items() if _memory(name)}
    complete=complete and all(type(value) is bool for value in selected['plugins'].values())
    selected['environment'],valid=_environment(body.get('env'));complete=complete and valid
    return selected,complete


def integration_config(project_root,home=None,*,environment=None):
    root=Path(project_root);home=Path.home() if home is None else Path(home)
    environment=os.environ if environment is None else environment
    override=environment.get('CLAUDE_CONFIG_DIR');config=Path(override).expanduser() if override else home/'.claude'
    settings={};errors={};complete=True
    for scope,path in [('user',config/'settings.json'),('project',root/'.claude/settings.json'),
                       ('local',root/'.claude/settings.local.json')]:
        body,error=_load(path);errors[scope]=error
        if body is None:
            settings[scope]=None;complete=complete and error=='missing';continue
        settings[scope],valid=_settings(body);complete=complete and valid
    # The config directory override never enters the hash as an environment
    # value. Only the selected safe contents are compared.
    servers={}
    for scope,path in [('project',root/'.mcp.json'),('user',config/'.claude.json' if override else home/'.claude.json')]:
        body,error=_load(path);errors[scope+'_mcp']=error
        if body is None:servers[scope]=None;complete=complete and error=='missing';continue
        servers[scope],valid=_servers(body.get('mcpServers'));complete=complete and valid
        if scope=='user':
            projects=body.get('projects',{})
            if type(projects) is not dict:complete=False;continue
            local=projects.get(str(root.resolve()),{})
            if type(local) is not dict:complete=False;continue
            servers['user_project'],valid=_servers(local.get('mcpServers'));complete=complete and valid
    observed=[x for x in settings.values() if x is not None]
    events=sorted({event for value in observed for event,hooks in value['hooks'].items()
        if any(h.get('type')=='command' and h.get('enabled') is not False for h in hooks)})
    status=next((settings[x]['statusline'] for x in ('local','project','user')
        if settings.get(x) and 'statusline' in settings[x]),None)
    present='UserPromptSubmit' in events and bool({'PostToolUse','PostToolBatch'}.intersection(events))
    controls=sorted(set(ENV_CONTROLS.intersection(environment)).union(*[
        set(value['environment'].get('control_names',[])) for value in observed]))
    return {'hashes':{'selected_claude_settings':digest(settings),'selected_memory_mcp':digest(servers),
                     'unhashed_environment_control_names':digest(controls),
                     'integration_observation':digest({'complete':complete,'config_read_errors':errors})},
        # Missing selected definitions do not prove absence of plugin/managed
        # hooks. Independent command activity can diagnose actual hook silence.
        'hook_entries_present':True if present else None,'selected_hook_entries_present':present,
        'selected_hook_events':events,
        'statusline_entry_present':bool(status and status.get('launcher',{}).get('available')),
        'core_server_entries_present':any(type(entries) is dict and any(type(x) is dict and
            x.get('type')=='stdio' and x.get('enabled') is True and not x.get('embedding_only') and
            x.get('launcher',{}).get('available') for x in entries.values()) for entries in servers.values()),
        'integration_observation_complete':complete,'config_read_errors':errors,
        'unhashed_environment_controls':controls,'effective_settings_verified':False,
        'unobserved_sources':['managed_policy','session_overrides','plugin_expansion','repository_local_resolution'],
        'observation_scope':'selected file definitions only; effective runtime policy and host trust unknown'}


def current(project_root,*,meter=None,session_id=None,home=None,now_ms=None,environment=None):
    from memory_v65_adapter_claude_code import ADAPTER_VERSION
    from memory_v62 import VERSION
    if meter is None and session_id:
        from memory_v65_claude_statusline import read_meter
        meter=read_meter(project_root,session_id,now_ms=now_ms)
    meter=meter or {};fresh=meter.get('fresh') is True
    reported=_version(meter.get('reported_cli_version')) if fresh else None
    integration=integration_config(project_root,home,environment=environment)
    plugin,error=_load(Path(project_root)/'project_memory/.claude-plugin/plugin.json')
    plugin_version=_version(plugin.get('version')) if plugin and plugin.get('name')=='project-memory' else None
    components={'contract_version':1,'host':'claude-code','adapter_version':ADAPTER_VERSION,
        'engine_version':VERSION,'plugin_version':plugin_version,
        'platform':{'system':platform.system(),'release':platform.release(),'machine':platform.machine()},
        'interpreter':{'path':sys.executable,'version':platform.python_version()},
        'reported_cli_version':reported,'runtime_version_verified':False,
        'meter_reader_sha256':reader_digest(),
        'integration_config_hashes':integration['hashes'],
        'integration_config_observation':'selected_file_definitions_only'}
    from memory_v65_adapter_state import attach, observe
    return attach({'fingerprint':{'sha256':digest(components),'components':components},'integration':integration,
        'active_versions':{'available':False,'reason':'claude_process_version_not_verified'},
        'version_observation':{'reported_cli_version':reported,'source':'fresh_statusline_report' if reported else 'unknown',
            'app_version':None,'plugin_version':plugin_version,'plugin_manifest_state':error or 'observed'},
        'scope':'Read-only reported-version/config observations; no trusted identity or native qualification'},
        observe(Path(project_root).resolve(),'claude-code'))
