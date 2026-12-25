# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded integration metadata for S3 fingerprints; never hash secret fields."""
from pathlib import Path
import base64
import json
import os
import re
import shlex
import stat
from memory_v65_capacity import read_codex_config
from memory_v65_compat import active_versions, fingerprint, digest

MAX_FILE = 1048576
# Project Memory Setup writes every Windows hook and status-line command in this
# one form (pmsetup.integrations.hook_command), so cmd and PowerShell read it alike.
SETUP_POWERSHELL_PREFIX = 'powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand '
_SETUP_POWERSHELL_HEAD = "$ErrorActionPreference = 'Stop'; & "
_SETUP_POWERSHELL_TAIL = '; exit $LASTEXITCODE'


def _setup_powershell(argv):
    quoted = ["'" + value.replace("'", "''") + "'" for value in argv]
    script = _SETUP_POWERSHELL_HEAD + ' '.join(quoted) + _SETUP_POWERSHELL_TAIL
    return SETUP_POWERSHELL_PREFIX + base64.b64encode(script.encode('utf-16le')).decode('ascii')


def setup_powershell_argv(command):
    """The literal argv inside Setup's own Windows wrapper, else None (6.6.5).

    Only the exact form Setup writes decodes: the fixed prefix, strict base64 of
    UTF-16LE "$ErrorActionPreference = 'Stop'; & 'a' 'b' ...; exit $LASTEXITCODE"
    with single quotes doubled inside values, re-encoding to the same text. Any
    other wrapper, statement or spelling stays opaque, exactly as before.
    """
    if (not isinstance(command, str) or len(command) > 16384 or
            not command.startswith(SETUP_POWERSHELL_PREFIX)):
        return None
    encoded = command[len(SETUP_POWERSHELL_PREFIX):]
    if not re.fullmatch(r'[A-Za-z0-9+/]+={0,2}', encoded):
        return None
    try:
        raw = base64.b64decode(encoded, validate=True)
        script = raw.decode('utf-16-le') if len(raw) % 2 == 0 else None
    except (ValueError, UnicodeDecodeError):
        return None
    if (script is None or not script.startswith(_SETUP_POWERSHELL_HEAD) or
            not script.endswith(_SETUP_POWERSHELL_TAIL)):
        return None
    body = script[len(_SETUP_POWERSHELL_HEAD):len(script) - len(_SETUP_POWERSHELL_TAIL)]
    argv, index = [], 0
    while index < len(body):
        if body[index] != "'":
            return None
        index += 1
        parts = []
        while True:
            end = body.find("'", index)
            if end < 0:
                return None
            parts.append(body[index:end])
            if body[end + 1:end + 2] == "'":
                parts.append("'"); index = end + 2
                continue
            index = end + 1
            break
        argv.append(''.join(parts))
        if index < len(body):
            if body[index] != ' ':
                return None
            index += 1
    if not argv or len(argv) > 128 or any(any(c in value for c in '\0\r\n') for value in argv):
        return None
    return argv if _setup_powershell(argv) == command else None


def visible_command(command):
    """Text to search for Project Memory markers: Setup's decoded argv, else the command."""
    argv = setup_powershell_argv(command)
    return ' '.join(argv) if argv is not None else command


def _read(path, parser):
    try:
        path = Path(path)
        fd=os.open(path,os.O_RDONLY|getattr(os,'O_NONBLOCK',0))
        with os.fdopen(fd,'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):return None,'not_regular'
            raw=stream.read(MAX_FILE+1)
        if len(raw)>MAX_FILE:return None,'oversized'
        data = parser(raw.decode('utf-8'))
        if not isinstance(data, dict):
            return None, 'invalid_object'
        return data, None
    except FileNotFoundError:
        return None, 'missing'
    except (OSError, ValueError, UnicodeError):
        return None, 'unavailable_or_invalid'


def command_shape(command, args=None):
    """Fingerprint literal supported launchers, never credential/env values.

    Unknown shell syntax or arguments are opaque and make the observation
    incomplete. They are not executed, hashed, or guessed into a safe launcher.
    Environment assignments are represented by name only, except DIRECT_IO.
    """
    if not isinstance(command, str) or len(command) > 16384:
        return {'available': False, 'reason': 'invalid_command'}
    decoded = setup_powershell_argv(command) if args is None else None
    try:
        words = decoded if decoded is not None else (shlex.split(command) if args is None else [command] + list(args))
    except (ValueError, TypeError):
        return {'available': False, 'reason': 'invalid_command'}
    if not words or len(words) > 128 or any(not isinstance(w, str) or len(w) > 4096 for w in words):
        return {'available': False, 'reason': 'invalid_arguments'}
    # Quoted shell substitutions also remain opaque. This deliberately trades
    # coverage of arbitrary custom launchers for not hashing embedded secrets.
    if any(any(c in w for c in '`$;|&<>\n\r') for w in words):
        return {'available': False, 'reason': 'nonliteral_launcher'}
    shape, complete, expect = ([{'wrapper': 'setup_powershell'}] if decoded is not None else []), True, None
    for word in words:
        assignment = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_]*)=(.*)', word)
        if assignment:
            key, value = assignment.groups()
            shape.append({'env': key, 'value': value if key == 'MEMORY_DIRECT_IO' and value in ('0','1') else '<omitted>'})
            continue
        if expect:
            if expect == 'path' and (word.startswith(('/', './', '../')) or re.match(r'^[A-Za-z]:[\\/]', word)) and not any(c in word for c in '?@='):
                shape.append({'path': word})
            elif expect == 'host' and word in ('codex','claude','claude-code','cowork'):
                shape.append(word)
            elif expect == 'sha256' and re.fullmatch('[0-9a-f]{64}',word):
                # A command descriptor can contain environment secrets. Check
                # its pin separately; do not fingerprint a digest of secrets.
                shape.append('<sha256>')
            else:
                shape.append('<opaque-value>'); complete = False
            expect = None
        elif word in ('--root', '--db-path', '--project-root', '--data-dir', '--previous-argv-file'):
            shape.append(word); expect = 'path'
        elif word == '--previous-argv-sha256':
            shape.append(word); expect = 'sha256'
        elif word == '--host':
            shape.append(word); expect = 'host'
        elif word in ('env','python','python3','sh','bash','node','pwsh','powershell','-u','-B','-I',
                      '--compact-tools','--direct-io','--no-direct-io','--'):
            shape.append(word)
        elif (word.startswith(('/', './', '../')) or re.match(r'^[A-Za-z]:[\\/]', word)) and not any(c in word for c in '?@=') and (
                word.endswith(('.py','.sh','.ps1','.exe')) or re.fullmatch(r'python[0-9.]*|sh|bash|node|env', word.replace('\\','/').rsplit('/',1)[-1])):
            shape.append({'program': word})
        else:
            shape.append('<opaque-argument>'); complete = False
    return {'available': complete and expect is None, 'tokens': shape,
            'reason': None if complete and expect is None else 'unsupported_launcher_arguments'}


def _select_hooks(hooks):
    """Project Memory command hooks in one hooks.json object, structure only."""
    selected_hooks, complete = {}, True
    if hooks is None:
        return selected_hooks, complete, None
    if not isinstance(hooks.get('hooks'), dict):
        return selected_hooks, False, 'invalid_hooks_object'
    for name, groups in hooks['hooks'].items():
        if not isinstance(groups, list):
            complete = False
            continue
        accepted = []
        for group in groups:
            if not isinstance(group, dict):
                complete = False
                continue
            entries = group.get('hooks', [])
            if not isinstance(entries, list):
                complete = False
                continue
            for hook in entries:
                if not isinstance(hook, dict):
                    complete = False
                    continue
                command = hook.get('command')
                if not isinstance(command, str) or not any(
                        mark in visible_command(command).lower() for mark in ('project_memory', 'project-memory', 'project memory')):
                    continue
                # Only configured integration structure, never result/prompt
                # contents or arbitrary environment mappings.
                shape = command_shape(command)
                complete = complete and shape['available']
                item = {'command': shape, 'matcher': group.get('matcher')}
                for key in ('type','timeout','enabled','additionalContextLimit'):
                    value = hook.get(key)
                    if value is None or type(value) in (str, int, bool):
                        item[key] = value
                    else:
                        complete = False; item[key] = '<invalid>'
                if item['matcher'] is not None and not isinstance(item['matcher'], str):
                    complete = False; item['matcher'] = '<invalid>'
                accepted.append(item)
        if accepted:
            selected_hooks[name] = accepted
    return selected_hooks, complete, None


REQUIRED_HOOK_EVENTS = ('UserPromptSubmit', 'PostToolUse')


def _covers(selected):
    return all(any(h.get('enabled') is not False and h.get('type') == 'command' for h in selected.get(name, []))
               for name in REQUIRED_HOOK_EVENTS)


def integration_config(project_root, home=None):
    root, home = Path(project_root), Path.home() if home is None else Path(home)
    hooks, error = _read(root/'.codex/hooks.json', json.loads)
    selected_hooks, complete, shape_error = _select_hooks(hooks)
    error = error or shape_error
    # Setup installs one global dispatcher in the user's Codex hooks file. It
    # runs only for projects Setup registered; count it as configured entries.
    global_path = home/'.codex/hooks.json'
    same = False
    try:
        same = global_path.resolve() == (root/'.codex/hooks.json').resolve()
    except OSError:
        pass
    global_hooks, global_error = (None, 'missing') if same else _read(global_path, json.loads)
    global_selected, global_complete, global_shape_error = _select_hooks(global_hooks)
    global_error = global_error or global_shape_error
    if global_selected:
        complete = complete and global_complete
    config_parts, errors = {}, {}
    try:
        import memory_v65_toml as tomllib
    except ImportError:
        tomllib = None
    for label, path in (('global', home/'.codex/config.toml'), ('project', root/'.codex/config.toml')):
        data, failure = _read(path, tomllib.loads) if tomllib else (None, 'toml_parser_unavailable')
        if data is None:
            config_parts[label], errors[label] = None, failure
            continue
        servers = {}
        raw = data.get('mcp_servers', {})
        if not isinstance(raw,dict):
            servers={'state':'invalid_server_container'};complete=False
        if isinstance(raw, dict):
            for name, server in raw.items():
                if not any(mark in name.lower() for mark in ('project-memory','project_memory')):
                    continue
                if not isinstance(server, dict):
                    servers[name]={'state':'invalid_server'};complete=False
                    continue
                args = server.get('args', [])
                shape = command_shape(server.get('command'), args) if isinstance(args, list) else {'available':False,'reason':'invalid_arguments'}
                complete = complete and shape['available']
                item = {'launcher':shape}
                for key in ('enabled','enabled_tools','disabled_tools','tool_timeout_sec'):
                    value = server.get(key)
                    if value is None or type(value) in (str, int, bool) or (type(value) is list and all(isinstance(x,str) for x in value)):
                        item[key] = value
                    else:
                        item[key] = '<invalid>'; complete = False
                env = server.get('env')
                if env is not None and not isinstance(env,dict):
                    item['environment']={'state':'invalid_environment'};complete=False
                if isinstance(env, dict) and 'MEMORY_DIRECT_IO' in env:
                    value = str(env['MEMORY_DIRECT_IO'])
                    item['environment'] = {'MEMORY_DIRECT_IO': value if value in ('0','1') else '<invalid>'}
                servers[name] = item
        approval, sandbox = data.get('approval_policy'), data.get('sandbox_mode')
        if approval not in (None,'untrusted','on-failure','on-request','never'):
            approval,complete = '<unrecognised>',False
        if sandbox not in (None,'read-only','workspace-write','danger-full-access'):
            sandbox,complete = '<unrecognised>',False
        config_parts[label] = {'memory_servers':servers,'approval_policy':approval,'sandbox_mode':sandbox}
    combined = {name: selected_hooks.get(name, []) + global_selected.get(name, [])
                for name in set(selected_hooks) | set(global_selected)}
    if global_selected and _covers(combined):
        # The global dispatcher (with any project entries) is configured; a
        # missing project hooks file is then expected, not a failure.
        present = True
        if error == 'missing':
            error = None
    else:
        present = (False if error == 'missing' else None) if hooks is None or error else _covers(selected_hooks)
    observation_complete=complete and error is None and not any(v != 'missing' for v in errors.values())
    hashes={'project_memory_hooks':digest(selected_hooks) if hooks is not None else None,
            'project_memory_mcp_and_approval':digest(config_parts),
            'integration_observation':digest({'complete':observation_complete,
                'hook_config_reason':error,'config_read_errors':errors})}
    # Present only when the global file has Project Memory entries, so an
    # unchanged project-only setup keeps its existing fingerprint.
    if global_selected:
        hashes['global_project_memory_hooks']=digest(global_selected)
    return {'hashes':hashes,
            'hook_entries_present':present, 'hook_config_reason':error,
            'integration_observation_complete':observation_complete,
            'config_read_errors':errors, 'selected_hook_events':sorted(combined),
            'hook_sources':{'project':sorted(selected_hooks),'global':sorted(global_selected),
                            'global_config_reason':global_error if global_error!='missing' else None},
            'observation_scope':'selected integration fields in files; trust/effective runtime policy unknown'}


def current(project_root, adapter_version, *, recorded_cli_version=None, home=None,
            active_observer=None):
    home = Path.home() if home is None else Path(home)
    integration = integration_config(project_root,home)
    active = (active_observer or active_versions)()
    versions = {
        'app':{'version':active.get('app_version'),'source':'observed_process_files' if active.get('available') else 'unknown'},
        'cli':{'version':active.get('cli_version'),'source':'observed_process_files' if active.get('available') else 'unknown'},
        'active_runtime_version':None}
    configs = [read_codex_config(home/'.codex/config.toml'),
               read_codex_config(Path(project_root)/'.codex/config.toml')]
    # A transcript header is historical evidence, not part of current runtime
    # identity. Hook and MCP callers must compute the same fingerprint.
    value = fingerprint(adapter_version, versions, configs, None,
                        active, integration['hashes'])
    from memory_v62 import VERSION
    from memory_v65_qualification import reader_digest
    value['components'].update(engine_version=VERSION, plugin_version=None,meter_reader_sha256=reader_digest())
    value['sha256']=digest(value['components'])
    from memory_v65_adapter_state import attach, observe
    return attach({'fingerprint':value,'integration':integration,'active_versions':active,
            'config_observations':configs,'recorded_transcript_cli_version':recorded_cli_version,
            'scope':'read-only host/config observations, not native qualification'},observe(Path(project_root).resolve(),'codex'))
