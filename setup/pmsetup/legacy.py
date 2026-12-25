# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Keep legacy global plugins; switch only an explicitly activated project.

No memory databases, global plugin settings or unrelated projects are changed.
Project config edits have a write-ahead journal and exact pre/postimage checks.
"""
from __future__ import annotations
import copy
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import tomllib
import uuid

from .system import SetupError, atomic_write, digest, plain, read_json, write_json


def memory_plugin(name):
    return isinstance(name,str) and name.split('@',1)[0].lower() == 'project-memory'


def plugins_root(loc,host):
    """Where Claude keeps installed plugins (the Claude app's uploads included)."""
    return loc.home/'.claude/plugins' if host=='claude-code' else None


def setup_cowork_plugin(root,name):
    """6.6.6 (W20): Setup's own Cowork plugin is not a legacy plugin.

    The Claude app enables an uploaded plugin in the settings Claude Code reads too. Up
    to 6.6.5 Setup's Cowork plugin was named "project-memory", like the older Project
    Memory plugins whose hooks would run a second memory call, so the hook dispatcher
    stood Claude Code's hooks down in every project once it was imported. That plugin has
    the Cowork connector (mcp-host/project_memory_cowork_server.py) and no hooks, so it
    can never run a hook; it is recognised by its installed files. From 6.6.6 it is named
    "project-memory-cowork", which memory_plugin never matches.
    """
    if root is None or not isinstance(name,str):return False
    plugin,_,market=name.partition('@')
    if plugin.lower()!='project-memory' or not market or market in ('.','..') or any(c in market for c in '/\\:'):
        return False
    root=Path(root);folders=[root/'marketplaces'/market/plugin]
    try:
        cache=root/'cache'/market/plugin
        if cache.is_dir():folders+=sorted(p for p in cache.iterdir() if p.is_dir())
        return any((folder/'mcp-host/project_memory_cowork_server.py').is_file() and not (folder/'hooks').exists()
                   for folder in folders)
    except OSError:
        return False


def config_plugins(path, host, plugins=None):
    path=plain(path)
    try:
        doc=tomllib.loads(path.read_text(encoding='utf-8')) if host=='codex' and path.exists() else read_json(path)
        values=doc.get('plugins' if host=='codex' else 'enabledPlugins',{})
        if not isinstance(values,dict):raise ValueError('Plugin settings are not a mapping.')
        result={}
        for name,value in values.items():
            if not memory_plugin(name) or setup_cowork_plugin(plugins,name):continue
            if host=='codex':
                if not isinstance(value,dict):raise ValueError('Plugin entry is not a table.')
                value=value.get('enabled',True)
            if not isinstance(value,bool):raise ValueError('Plugin enablement is not a boolean.')
            result[name]=value
        return result
    except (ValueError,TypeError,AttributeError) as error:
        raise SetupError('LEGACY_CONFIG_FORMAT',f'Project Memory plugin settings need review in {path.name}.',
                         'The configuration is preserved. Correct its format and review the plan again.') from error


def global_config(loc,host):
    return loc.home/('.codex/config.toml' if host=='codex' else '.claude/settings.json')


def inspect_legacy(loc,selected):
    result=[]
    for host in selected:
        if host not in {'codex','claude-code'}:continue
        for name,enabled in config_plugins(global_config(loc,host),host,plugins_root(loc,host)).items():
            result.append({'host':host,'plugin':name,'enabled':enabled,'scope':'user',
                           'action':'keep_global_migrate_selected_project' if enabled else 'keep_disabled'})
    return result


def project_config_paths(project,host):
    if host=='codex':return [project/'.codex/config.toml']
    if host=='claude-code':return [project/'.claude/settings.json',project/'.claude/settings.local.json']
    return []


def disabled_content(path,host,names):
    original=path.read_bytes() if path.exists() else b''
    text=original.decode('utf-8')
    if host!='codex':
        doc=json.loads(text) if text else {}
        for name in names:doc.setdefault('enabledPlugins',{})[name]=False
        return (json.dumps(doc,indent=2,ensure_ascii=False)+'\n').encode('utf-8')
    before=tomllib.loads(text);expected=copy.deepcopy(before)
    for name in names:
        expected.setdefault('plugins',{}).setdefault(name,{})['enabled']=False
        lines=text.splitlines(keepends=True);start=None;end=len(lines)
        for i,line in enumerate(lines):
            if line.lstrip().startswith('['):
                if start is not None:end=i;break
                try:probe=tomllib.loads(line+'\n__pm_probe__ = true\n')
                except tomllib.TOMLDecodeError:continue
                if probe.get('plugins',{}).get(name,{}).get('__pm_probe__') is True:start=i
        if start is None:
            text=text.rstrip()+('\n\n' if text.strip() else '')+'[plugins.'+json.dumps(name,ensure_ascii=False)+']\nenabled = false\n'
        else:
            changed=False
            for i in range(start+1,end):
                match=re.fullmatch(r'''(\s*(?:enabled|"enabled"|'enabled')\s*=\s*)(true|false)([^\r\n]*)(\r?\n)?''',lines[i])
                if match:
                    lines[i]=match[1]+'false'+match[3]+(match[4] or '')
                    changed=True;break
            if not changed:lines.insert(end,'\nenabled = false\n')
            text=''.join(lines)
    try:actual=tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise SetupError('LEGACY_CONFIG_FORMAT','This Codex configuration needs a manual format review.',
                         'No plugin settings were changed. Inline or unusual plugin tables must be reviewed before project activation.') from error
    if actual!=expected:
        raise SetupError('LEGACY_CONFIG_FORMAT','The planned edit would change unrelated Codex settings.')
    return text.encode('utf-8')


def project_plan(loc,project,host):
    project=plain(project)
    paths=project_config_paths(project,host)
    if not paths:return {'host':host,'scope':'selected_project','changes':[],'global_settings_changed':False}
    global_values=config_plugins(global_config(loc,host),host,plugins_root(loc,host))
    local_values=[config_plugins(p,host,plugins_root(loc,host)) for p in paths]
    names={name for name,value in global_values.items() if value}
    for values in local_values:names.update(name for name,value in values.items() if value)
    changes=[]
    # A project-local Claude setting can override shared project settings. Write
    # its false value only when that file explicitly enables the same plugin.
    for i,path in enumerate(paths):
        selected=sorted(name for name in names if (i==0 and local_values[0].get(name) is not False)
                        or (i>0 and local_values[i].get(name) is True))
        if not selected:continue
        after=disabled_content(path,host,selected)  # Validate before engine writes.
        changes.append({'path':str(path),'plugins':selected,'before_sha256':digest(path) if path.exists() else None,
                        'after_sha256':hashlib.sha256(after).hexdigest()})
    return {'host':host,'scope':'selected_project','changes':changes,'global_settings_changed':False,
            'global_plugins':global_values,'reload_required':bool(changes),
            'uninstall':'Keep legacy project disablement to avoid restarting an old helper against upgraded memory.'}


def journal_path(loc,project,host):
    identity=hashlib.sha256(str(project).encode()).hexdigest()
    return loc.data/'project-migrations'/(identity+'-'+host+'.json')


def apply_project_plan(loc,project,host,plan):
    project=plain(project);journal=journal_path(loc,project,host);saved=read_json(journal)
    allowed={str(p) for p in project_config_paths(project,host)}
    if saved and saved.get('state')!='complete':
        if saved.get('project')!=str(project) or saved.get('host')!=host:
            raise SetupError('MIGRATION_IDENTITY','The configuration journal belongs to a different project.')
    elif plan['changes']:
        operation=str(uuid.uuid4());entries=[]
        for change in plan['changes']:
            path=plain(Path(change['path']));actual=digest(path) if path.exists() else None
            if actual!=change['before_sha256']:
                raise SetupError('CONFIG_CHANGED','Project settings changed after inspection. Review the project plan again.')
            backup=loc.data/'backups'/'project-migrations'/operation/(str(len(entries))+path.suffix)
            if path.exists():atomic_write(backup,path.read_bytes())
            entries.append({**change,'backup':str(backup) if actual else None})
        saved={'operation_id':operation,'project':str(project),'host':host,'state':'pending','changes':entries}
        write_json(journal,saved)
    else:return {'state':'unchanged','changes':0,'global_settings_changed':False}
    # Validate every entry before any configuration effect, including retries.
    for item in saved['changes']:
        if item['path'] not in allowed or not all(memory_plugin(n) for n in item['plugins']):
            raise SetupError('MIGRATION_IDENTITY','The journal contains an unexpected configuration target.')
        path=plain(Path(item['path']));actual=digest(path) if path.exists() else None
        if actual not in {item['before_sha256'],item['after_sha256']}:
            raise SetupError('CONFIG_CHANGED','Project settings changed during migration. The edit and backup were preserved.')
        if item['backup']:
            backup=plain(Path(item['backup']))
            if loc.data/'backups'/'project-migrations' not in backup.parents or not backup.is_file() or digest(backup)!=item['before_sha256']:
                raise SetupError('BACKUP_CHANGED','The original project configuration backup needs review.')
    for item in saved['changes']:
        path=plain(Path(item['path']));actual=digest(path) if path.exists() else None
        if actual==item['after_sha256']:continue
        content=disabled_content(path,host,item['plugins'])
        if hashlib.sha256(content).hexdigest()!=item['after_sha256']:
            raise SetupError('CONFIG_CHANGED','The project migration no longer matches its saved plan.')
        atomic_write(path,content)
    saved['state']='complete';write_json(journal,saved)
    return {'state':'project_override_saved','changes':len(saved['changes']),'journal':str(journal),
            'global_settings_changed':False,'reload_required':True}


def _payloads(command):
    text=str(command);found=[text]
    encoded=re.search(r'(?i)-(?:encodedcommand|enc)\s+["\']?([A-Za-z0-9+/=]+)',text)
    if encoded:
        try:found.append(base64.b64decode(encoded[1],validate=True).decode('utf-16le'))
        except (ValueError,UnicodeError):pass
    return found


def _arguments(payload):
    # PowerShell literal arguments ('...' with '' escapes), as written by hook_command.
    if re.search(r"&\s*'",payload):
        return [m.replace("''","'") for m in re.findall(r"'((?:[^']|'')*)'",payload)]
    try:return shlex.split(payload,posix=not re.search(r'(?i)(^|[\s"])[a-z]:\\',payload))
    except ValueError:return payload.split()


def missing_paths(command):
    """Absolute interpreter or script paths a hook command names that no longer exist.

    Relative names, environment assignments and unparsable text are never judged:
    only a named absolute path that is missing marks a hook as unable to run.
    """
    missing=[]
    for payload in _payloads(command):
        for argument in _arguments(payload):
            value=argument.strip().strip('"').strip("'")
            if value and os.path.isabs(value) and not os.path.exists(value) and value not in missing:
                missing.append(value)
    return missing


# Words that mark a hook command as Project Memory's own (decoded, lower case, forward slashes).
MEMORY_HOOK_TOKENS=('project_memory/','project-memory/','continuity_hook','project memory')


def memory_command(raw):
    """True when a hook command runs Project Memory (any version, either platform)."""
    command=' '.join(_payloads(str(raw))).lower().replace('\\','/')
    return any(token in command for token in MEMORY_HOOK_TOKENS)


def memory_handler(hook):
    return isinstance(hook,dict) and memory_command(hook.get('command',''))


def memory_hook_present(doc,event,owned=(),*,runnable_only=True):
    """A memory hook for this event that could actually run.

    An entry naming a deleted interpreter or script (for example a removed development
    folder) can never run, so it must not make the global dispatcher stand down.
    """
    for entry in doc.get('hooks',{}).get(event,[]):
        if entry in owned:continue
        for hook in entry.get('hooks',[]):
            raw=str(hook.get('command',''))
            if memory_command(raw):
                if runnable_only and missing_paths(raw):continue
                return True
    return False


def broken_memory_hooks(doc):
    """(event, missing paths) for memory hook entries that can no longer run."""
    found=[]
    for event,entries in (doc.get('hooks') or {}).items():
        for entry in entries if isinstance(entries,list) else []:
            for hook in entry.get('hooks',[]) if isinstance(entry,dict) else []:
                raw=str(hook.get('command',''))
                if memory_command(raw):
                    missing=missing_paths(raw)
                    if missing:found.append((event,missing))
    return found


def local_hook_paths(project,host):
    return [project/'.codex/hooks.json'] if host=='codex' else [project/'.claude/settings.json',project/'.claude/settings.local.json']


def prune_broken_memory_hooks(loc,project,host):
    """Remove a project's Project Memory hook entries that can never run.

    Only handlers naming a deleted interpreter or script are removed (for example a
    removed development runtime); every other hook and setting is kept byte-for-
    byte in meaning. The original file is backed up first. A host may ask to
    re-approve the hooks that remain, because their file changed.
    """
    removed=[]
    for path in local_hook_paths(plain(project),host):
        path=plain(path)
        if not path.is_file():continue
        doc=read_json(path)
        hooks=doc.get('hooks') if isinstance(doc,dict) else None
        if not isinstance(hooks,dict) or not broken_memory_hooks(doc):continue
        updated=copy.deepcopy(doc);count=0
        for event,entries in hooks.items():
            if not isinstance(entries,list):continue
            kept=[]
            for entry in entries:
                if not isinstance(entry,dict) or not isinstance(entry.get('hooks'),list):
                    kept.append(entry);continue
                handlers=[h for h in entry['hooks'] if not _broken_memory_handler(h)]
                count+=len(entry['hooks'])-len(handlers)
                if handlers:kept.append({**entry,'hooks':handlers})
            updated['hooks'][event]=kept
        # Drop an event only when this cleanup emptied it.
        updated['hooks']={event:entries for event,entries in updated['hooks'].items() if entries or not hooks.get(event)}
        identity=hashlib.sha256(str(path).encode()).hexdigest()
        backup=loc.data/'backups'/'project-hooks'/(identity+'-'+digest(path)[:16]+path.suffix)
        if not backup.exists():atomic_write(backup,path.read_bytes())
        write_json(path,updated)
        removed.append({'path':str(path),'handlers_removed':count,'backup':str(backup)})
    return removed


def _broken_memory_handler(hook):
    return memory_handler(hook) and bool(missing_paths(str(hook.get('command',''))))


def _hook_handlers(doc):
    """(event, handler) for every handler in a hooks document, skipping malformed parts."""
    hooks=doc.get('hooks') if isinstance(doc,dict) else None
    for event,entries in (hooks.items() if isinstance(hooks,dict) else ()):
        for entry in entries if isinstance(entries,list) else []:
            for hook in entry.get('hooks') if isinstance(entry,dict) and isinstance(entry.get('hooks'),list) else []:
                yield event,hook


def old_project_hooks(project,host):
    """Project Memory hook handlers a project defines for itself (6.6.7, F40). Read only.

    Since 6.5 Project Memory's hooks are installed once per user and dispatch to each
    project. Handlers inside a project come from older versions (6.0 to 6.2 wrote six of
    them into .codex/hooks.json) or were copied by hand. While one of them can run, the
    global dispatcher stands down in that project, so its own hooks never act there.
    """
    found=[]
    for path in local_hook_paths(plain(project),host):
        linked=_linked(path)
        if not path.is_file():continue
        try:doc=json.loads(path.read_text(encoding='utf-8')) if linked else read_json(path)
        except (OSError,ValueError,SetupError):
            found.append({'path':str(path),'handlers':None,'events':[],'state':'unreadable'});continue
        events={}
        for event,hook in _hook_handlers(doc):
            if memory_handler(hook):events[event]=events.get(event,0)+1
        if events:
            found.append({'path':str(path),'handlers':sum(events.values()),'events':sorted(events),
                          'state':'linked' if linked else 'found'})
    return found


def _linked(path):
    """A hook file reached through a symbolic link or junction (Setup never rewrites those)."""
    try:plain(path);return False
    except SetupError:return True


def migrate_project_memory_hooks(loc,project,host):
    """Back up, then remove every Project Memory handler a project defines itself (6.6.7, F40).

    Setup removes the old project hooks and relies on the new
    global ones. Every other hook, matcher and setting is kept; an event is dropped only
    when this removal emptied it. A description an older Project Memory wrote is dropped
    only when no hook at all is left. A symbolic link or unreadable file is left exactly
    as it is and reported. Returns what changed; running it again changes nothing.
    """
    changed=[]
    for item in old_project_hooks(project,host):
        if item['state']!='found':
            changed.append({'path':item['path'],'handlers_removed':0,
                            'state':'linked_left_unchanged' if item['state']=='linked' else 'unreadable'})
    for path in local_hook_paths(plain(project),host):
        if _linked(path) or not path.is_file():continue
        path=plain(path)
        try:doc=read_json(path)
        except SetupError:continue
        hooks=doc.get('hooks') if isinstance(doc,dict) else None
        if not isinstance(hooks,dict) or not any(memory_handler(h) for _,h in _hook_handlers(doc)):continue
        updated=copy.deepcopy(doc);count=0;events=[]
        for event,entries in hooks.items():
            if not isinstance(entries,list):continue
            kept=[]
            for entry in entries:
                if not isinstance(entry,dict) or not isinstance(entry.get('hooks'),list):
                    kept.append(entry);continue
                handlers=[h for h in entry['hooks'] if not memory_handler(h)]
                removed=len(entry['hooks'])-len(handlers)
                if removed:
                    count+=removed
                    if event not in events:events.append(event)
                if handlers:kept.append({**entry,'hooks':handlers})
                elif not removed:kept.append(entry)
            updated['hooks'][event]=kept
        # Drop an event only when this removal emptied it.
        updated['hooks']={event:entries for event,entries in updated['hooks'].items() if entries or not hooks.get(event)}
        description=updated.get('description')
        if (not any(updated['hooks'].values()) and isinstance(description,str)
                and 'project memory' in description.lower()):
            updated.pop('description')
        identity=hashlib.sha256(str(path).encode()).hexdigest()
        backup=loc.data/'backups'/'project-hooks'/(identity+'-'+digest(path)[:16]+path.suffix)
        if not backup.exists():atomic_write(backup,path.read_bytes())
        try:mode=path.stat().st_mode & 0o777
        except OSError:mode=None
        write_json(path,updated)
        if mode is not None:
            try:os.chmod(path,mode)
            except OSError:pass
        changed.append({'path':str(path),'state':'replaced','handlers_removed':count,'events':events,'backup':str(backup)})
    return changed


def global_hooks_in_place(loc,host,state=None):
    """Setup's own global hooks for this host are installed and still in the host's file."""
    state=read_json(loc.state_file) if state is None else state
    saved=((state.get('hooks') or {}).get(host) or {}) if isinstance(state,dict) else {}
    status=(((state.get('integrations') or {}).get(host) or {}).get('status')) if isinstance(state,dict) else None
    if saved.get('pending') or not saved.get('entries') or not saved.get('path') or status!='installed':return False
    try:doc=read_json(plain(Path(saved['path'])))
    except SetupError:return False
    present=doc.get('hooks') if isinstance(doc,dict) else None
    if not isinstance(present,dict):return False
    return all(entry in (present.get(event) or []) for event,items in saved['entries'].items() for entry in items)


def replace_old_claude_hooks(loc,project,hosts,*,state=None):
    """Claude Code: once Setup's global hooks are in place, a project's older Project Memory
    hooks are backed up and removed (6.6.7, F40). Codex waits for Allow Project Memory, so
    the older hooks keep working until Codex trusts the new ones (HookReview.allow)."""
    if 'claude-code' not in hosts or not global_hooks_in_place(loc,'claude-code',state):return []
    return [{**item,'host':'claude-code'} for item in migrate_project_memory_hooks(loc,project,'claude-code')]


def local_hook_present(project,host,event):
    """Conservatively defer the global dispatcher when a project supplies memory hooks.

    This is configuration detection, never proof that a hook ran. Unknown memory
    hook commands are preserved and surfaced for review, not executed twice.
    """
    for path in local_hook_paths(project,host):
        doc=read_json(plain(path))
        if memory_hook_present(doc,event):return True
    return False


def existing_global_hook_present(loc,host,event,state):
    path=loc.home/('.codex/hooks.json' if host=='codex' else '.claude/settings.json')
    owned=state.get('hooks',{}).get(host,{}).get('entries',{}).get(event,[])
    return memory_hook_present(read_json(plain(path)),event,owned)


def active_project_plugins(loc,project,host):
    if host not in {'codex','claude-code'}:return []
    effective=config_plugins(global_config(loc,host),host,plugins_root(loc,host))
    for path in project_config_paths(project,host):effective.update(config_plugins(path,host,plugins_root(loc,host)))
    return sorted(name for name,value in effective.items() if value)
