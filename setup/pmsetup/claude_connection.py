# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Prepare a project-bound Claude connection before changing its memory helpers.

Compatible existing connections retain their exact bytes and interpreter path.
This structural check is not a runtime probe, host approval or native proof.
"""
from __future__ import annotations
from dataclasses import dataclass, field
import copy
import json
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
import stat
import time

from .system import SetupError, plain, atomic_write

NAME = 'project-memory'
# 6.6.8 (F58): up to 6.6.7 the connection was named "project-memory-621", and Claude Code showed
# "6.2.1" in every tool line (6.6.7 kept it so Claude Code would not ask again). An update renames
# Setup's own entry, and carry_approvals() gives the person's approvals for the old name to the new
# one, so nothing asks again. A project where another server already has the plain name, or where
# a server of that name in ~/.claude.json would take its place, keeps the old name.
OLD_NAMES = ('project-memory-621',)
APPROVAL_KEYS = ('enabledMcpjsonServers', 'disabledMcpjsonServers')
RULE_KINDS = ('allow', 'ask', 'deny')
CLAUDE_STATE_LIMIT = 64 * 1024 * 1024


def _read(path):
    path=plain(path)
    try:fd=os.open(path,os.O_RDONLY|getattr(os,'O_NONBLOCK',0)|getattr(os,'O_NOFOLLOW',0))
    except FileNotFoundError:return None
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
            raise SetupError('MCP_CONFIG_INVALID','The Claude configuration must be one regular file without aliases.')
        if info.st_size>1048576:raise SetupError('MCP_CONFIG_INVALID','The Claude configuration exceeds the inspection bound.')
        raw=stream.read(1048577)
        if len(raw)>1048576:raise SetupError('MCP_CONFIG_INVALID','The Claude configuration exceeds the inspection bound.')
        return raw


@dataclass
class ConnectionPlan:
    path: Path
    action: str
    runtime: str
    original: bytes | None = field(repr=False)
    replacement: bytes | None = field(repr=False)
    name: str = NAME
    renamed_from: str | None = None

    def public(self):
        return {'action': self.action, 'runtime': self.runtime, 'name': self.name,
                **({'renamed_from': self.renamed_from} if self.renamed_from else {}),
                'runtime_verified': False, 'native_host_qualified': False}

    def apply(self):
        path=plain(self.path)
        current=_read(path)
        if current!=self.original:
            raise SetupError('MCP_CHANGED','The Claude connection changed during setup. Preserve it and review before retrying.')
        if self.action=='preserve': return
        atomic_write(path,self.replacement)


def _object(pairs):
    value={}
    for key,item in pairs:
        if key in value:raise ValueError('Duplicate configuration key.')
        value[key]=item
    return value


def _strict(raw):
    def invalid_constant(value):raise ValueError('Invalid JSON constant.')
    return json.loads(raw,object_pairs_hook=_object,parse_constant=invalid_constant)


def _older_release_runtime(command,interpreter):
    """True only for another numbered release's private Python next to this one:
    <data>/releases/<x.y.z>/<same relative path as the new interpreter>."""
    try:
        new=Path(interpreter);old=Path(command)
        release=next(p for p in new.parents if p.parent.name=='releases')
        tail=new.relative_to(release).parts
        rest=old.relative_to(release.parent).parts
    except (StopIteration,ValueError):return False
    return (len(rest)==len(tail)+1 and rest[1:]==tail and rest[0]!=release.name
            and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+',rest[0]) is not None)


def server_args(project):
    return [str(project/'project_memory/mcp-server/project_memory_server.py'),'--root',str(project)]


# 6.7.5: a project folder copied from the old computer brings its .mcp.json, whose
# Project Memory entry still names the old folder. After a Move in, that entry is Setup's own for
# this same project, so it is pointed at this folder instead of being refused as a conflict.
MOVE_IN_JOURNAL = ('project_memory', 'runtime', 'move-in.json')


def moved_from(project):
    """(folder, system) the memory in this project was moved in from, or None.

    Read from the engine's own record of a finished Move in (or Use this copy here)."""
    try:
        raw = _read(Path(project).joinpath(*MOVE_IN_JOURNAL))
        record = _strict(raw) if raw is not None else None
    except (OSError, ValueError, UnicodeError, SetupError):
        return None
    if type(record) is not dict or record.get('state') != 'complete' or type(record.get('origin')) is not dict:
        return None
    root, system = record['origin'].get('from_root'), record['origin'].get('from_system')
    if type(root) is not str or not root or len(root) > 4096 or (system is not None and type(system) is not str):
        return None
    return root, system


def moved_args(root, system=None):
    """The arguments Setup wrote when this project lived in `root` (on a Mac, Linux or Windows computer)."""
    windows = system == 'Windows' or re.match(r'^(?:[A-Za-z]:[\\/]|\\\\)', root) is not None
    folder = (PureWindowsPath if windows else PurePosixPath)(root)
    return [str(folder / 'project_memory' / 'mcp-server' / 'project_memory_server.py'), '--root', str(folder)]


def _same_folder(a, b):
    try:return os.path.normcase(os.path.abspath(str(a)))==os.path.normcase(os.path.abspath(str(b)))
    except (TypeError,ValueError):return False


def claude_state(home):
    """Claude Code's own ~/.claude.json, read only: {} when absent, None when it cannot be read."""
    if home is None:return {}
    path=Path(home)/'.claude.json'
    try:
        if not path.exists():return {}
        if path.is_symlink() or not path.is_file() or path.stat().st_size>CLAUDE_STATE_LIMIT:return None
        value=json.loads(path.read_bytes())
    except (OSError,ValueError,UnicodeError,RecursionError):return None
    return value if type(value) is dict else None


def _project_entry(state, project):
    projects=state.get('projects') if type(state) is dict else None
    for key,entry in (projects.items() if type(projects) is dict else ()):
        if type(entry) is dict and _same_folder(key,project):return entry
    return {}


def shadowed(home, project, name):
    """True when a server with this name in ~/.claude.json (user or local scope, which Claude Code
    prefers to a project's .mcp.json) would take the place of the project's own, or when that
    cannot be told."""
    state=claude_state(home)
    if state is None:return True
    servers=[state.get('mcpServers'),_project_entry(state,project).get('mcpServers')]
    return any(type(found) is dict and name in found for found in servers)


def prepare(project,interpreter,*,home=None,moved=None):
    project=plain(project);path=plain(project/'.mcp.json')
    original=_read(path)
    try:
        if original is not None and len(original)>1048576:raise ValueError('Configuration exceeds the supported inspection bound.')
        value=_strict(original) if original is not None else {}
        if type(value) is not dict:raise ValueError('Expected a configuration object.')
        servers=value.setdefault('mcpServers',{})
        if type(servers) is not dict:raise ValueError('Expected an MCP server map.')
    except (ValueError,UnicodeError) as error:
        raise SetupError('MCP_CONFIG_INVALID','The existing Claude configuration needs review before upgrading memory.') from error
    args=server_args(project)

    def checked(previous):
        if (type(previous) is not dict or previous.get('type','stdio')!='stdio' or previous.get('args')!=args
                or type(previous.get('command')) is not str or not Path(previous['command']).is_absolute()
                or type(previous.get('env')) is not dict or previous['env'].get('MEMORY_DIRECT_IO')!='1'):
            raise SetupError('MCP_CONFLICT','The existing Project Memory connection needs review before any memory upgrade. Its server, root and direct-I/O setting must match this project.')
        return previous

    def encoded():
        return (json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode('utf-8')

    def keep(name):
        previous=checked(servers[name])
        # An older private Python may remain selected, and additional server
        # settings are never discarded. 6.6.1: when the selected command is an
        # older Project Memory release's own private Python (LIVE-TEST-10 found
        # 6.4.0 still in use), point it at this release's; nothing else changes.
        if previous['command']!=str(interpreter) and _older_release_runtime(previous['command'],interpreter):
            updated=dict(previous);updated['command']=str(interpreter);servers[name]=updated
            return ConnectionPlan(path,'update_runtime',str(interpreter),original,encoded(),name=name)
        return ConnectionPlan(path,'preserve',previous['command'],original,None,name=name)

    if moved is not None:
        # 6.7.5: Setup's own entry from before the Move in, for the folder the memory came
        # from, is pointed at this folder. Anything else under these names is still a conflict.
        before=moved_args(*moved)
        stale=next((name for name in (NAME,*OLD_NAMES) if type(servers.get(name)) is dict
                    and servers[name].get('args')==before and before!=args), None)
        if stale is not None:
            previous=servers[stale]
            if (previous.get('type','stdio')=='stdio' and type(previous.get('command')) is str and previous['command']
                    and type(previous.get('env')) is dict and previous['env'].get('MEMORY_DIRECT_IO')=='1'):
                updated=dict(previous);updated['command']=str(interpreter);updated['args']=args
                servers[stale]=updated
                return ConnectionPlan(path,'relink_after_move',str(interpreter),original,encoded(),name=stale)
    old=next((name for name in OLD_NAMES if name in servers),None)
    if NAME in servers:
        if type(servers[NAME]) is dict and servers[NAME].get('args')==args:
            return keep(NAME)
        if old is not None:
            # Another "project-memory" beside Setup's own old entry: everything stays as in 6.6.7.
            return keep(old)
        # Setup's own name with another project's server (a copied .mcp.json): review it first.
        checked(servers[NAME])
    if old is not None:
        if shadowed(home,project,NAME):
            return keep(old)
        previous=checked(servers[old]);updated=dict(previous)
        if previous['command']!=str(interpreter) and _older_release_runtime(previous['command'],interpreter):
            updated['command']=str(interpreter)
        # 6.6.8 (F58): the same entry under the plain name, in the same place; nothing else changes.
        value['mcpServers']={(NAME if key==old else key):(updated if key==old else entry) for key,entry in servers.items()}
        action='rename' if updated['command']==previous['command'] else 'rename_update_runtime'
        return ConnectionPlan(path,action,updated['command'],original,encoded(),name=NAME,renamed_from=old)
    if any(type(entry) is dict and entry.get('args')==args for entry in servers.values()):
        raise SetupError('MCP_CONFLICT','This project already has a memory connection under another name. Review it before adding a duplicate.')
    name=OLD_NAMES[0] if shadowed(home,project,NAME) else NAME
    servers[name]={'type':'stdio','command':str(interpreter),'args':args,'env':{'MEMORY_DIRECT_IO':'1'}}
    return ConnectionPlan(path,'create',str(interpreter),original,encoded(),name=name)


def current_entry(project):
    """(name, entry) of this project's Project Memory connection in .mcp.json, or (None, None)."""
    try:
        raw=_read(plain(Path(project))/'.mcp.json')
        servers=_strict(raw).get('mcpServers') if raw is not None else None
    except (OSError,ValueError,UnicodeError,AttributeError,SetupError):
        return None,None
    if type(servers) is not dict:return None,None
    names=[name for name in (NAME,*OLD_NAMES) if name in servers]
    ours=[name for name in names if type(servers[name]) is dict and servers[name].get('args')==server_args(plain(Path(project)))]
    name=(ours or names or [None])[0]
    return (name,servers[name]) if name else (None,None)


# ----- 6.6.8 (F58): the person's approvals follow the rename -----------------------------------------


def renamed_rule(rule, old, new):
    """The rule for `new` that matches what `rule` allows (or asks, or denies) for `old`, else None."""
    if not isinstance(rule,str):return None
    if rule=='mcp__'+old:return 'mcp__'+new
    if rule.startswith('mcp__'+old+'__'):return 'mcp__'+new+rule[len('mcp__'+old):]
    return None


def carried(doc, old, new):
    """(document, added): `doc` with `new` beside every server approval and permission rule for
    `old`; (None, []) when nothing is missing. Nothing is removed or reordered."""
    if type(doc) is not dict:return None,[]
    out=copy.deepcopy(doc);added=[]
    for key in APPROVAL_KEYS:
        names=out.get(key)
        if type(names) is list and old in names and new not in names:
            names.insert(names.index(old)+1,new);added.append(f'{key}: {new}')
    permissions=out.get('permissions')
    if type(permissions) is dict:
        for kind in RULE_KINDS:
            rules=permissions.get(kind)
            if type(rules) is not list:continue
            result=[]
            for rule in rules:
                result.append(rule)
                twin=renamed_rule(rule,old,new)
                if twin and twin not in rules and twin not in result:
                    result.append(twin);added.append(f'{kind}: {twin}')
            permissions[kind]=result
    return (out,added) if added else (None,[])


def repository_root(project, home):
    """The git repository folder holding `project` (Claude Code keeps local settings there), not home."""
    for folder in (project,*project.parents):
        if home is not None and _same_folder(folder,home):return None
        if folder.parent==folder:return None
        try:
            if (folder/'.git').exists():return folder
        except OSError:return None
    return None


def settings_files(project, home):
    """Where Claude Code keeps approvals that can name this project's connection."""
    files=[project/'.claude/settings.local.json',project/'.claude/settings.json']
    root=repository_root(project,home)
    if root is not None and root!=project:files.append(root/'.claude/settings.local.json')
    if home is not None:files.append(Path(home)/'.claude/settings.json')
    return files


def _write_settings(path, raw, doc, backups):
    if backups is not None and raw is not None:
        backup=backups/(str(len(list(backups.glob('*'))) if backups.exists() else '0')+'-'+path.name)
        atomic_write(backup,raw)
    if _read(path)!=raw:
        return 'changed_since_read'
    mode=os.stat(path).st_mode&0o777 if raw is not None else None
    atomic_write(path,(json.dumps(doc,ensure_ascii=False,indent=2)+'\n').encode('utf-8'))
    if mode is not None and os.name!='nt':os.chmod(path,mode)
    return 'carried'


def carry_approvals(project, home, *, data=None, now=None):
    """Give every approval the person made for the old connection name to the new one, so Claude
    Code asks nothing again (the server itself and each tool, wherever Claude saved the choice).
    Entries are only added, beside the old ones, which stay (other projects may still use the old
    name until they are updated). Only after this project's own server has the new name. Never
    raises; returns what changed, per file. A copy of each file is kept under <data>/backups."""
    results=[]
    try:
        project=plain(Path(project))
        name,entry=current_entry(project)
        if name!=NAME or type(entry) is not dict or entry.get('args')!=server_args(project):
            return results
        stamp=time.strftime('%Y%m%d-%H%M%S',time.localtime(now))
        backups=Path(data)/'backups'/'claude-approvals'/stamp if data is not None else None
        local=project/'.claude/settings.local.json'
        state=claude_state(home) or {}
        earlier=_project_entry(state,project)
        for path in settings_files(project,home):
            try:
                raw=_read(path)
                doc=_strict(raw) if raw is not None else None
                if doc is None and path!=local:continue
                doc=doc if doc is not None else {}
                added=[]
                for old in OLD_NAMES:
                    new_doc,more=carried(doc,old,NAME)
                    if new_doc is not None:doc,added=new_doc,added+more
                    if path==local:
                        # Choices an older Claude Code kept in ~/.claude.json move into the project's
                        # local settings, where Claude Code reads them now (that file is never written).
                        for key in APPROVAL_KEYS:
                            names=earlier.get(key)
                            have=doc.get(key) if type(doc.get(key)) is list else []
                            if type(names) is list and old in names and NAME not in have:
                                doc=dict(doc,**{key:have+[NAME]});added.append(f'{key}: {NAME}')
                if not added:continue
                results.append({'path':str(path),'state':_write_settings(path,raw,doc,backups),'added':added})
            except (OSError,ValueError,UnicodeError,RecursionError,SetupError) as error:
                results.append({'path':str(path),'state':'not_changed','error':getattr(error,'code',type(error).__name__)})
    except (OSError,ValueError,SetupError) as error:
        results.append({'state':'not_changed','error':getattr(error,'code',type(error).__name__)})
    return results
