# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Record and remove only exact setup-managed project connection settings."""
import os
from pathlib import Path
from .system import plain, read_json, write_json, atomic_write, SetupError, digest
from . import ENGINE_VERSION

BEGIN = '# BEGIN PROJECT MEMORY '+ENGINE_VERSION
END = '# END PROJECT MEMORY '+ENGINE_VERSION


def block(text, start, end):
    if text.count(start) != 1 or text.count(end) != 1:
        return None
    a=text.index(start);b=text.index(end,a)+len(end)
    return text[a:b]


# 6.6.1: Claude Code reads CLAUDE.md, not AGENTS.md, so the managed block imports
# the same rules. Projects set up earlier carry the 6.3 pointer block.
CLAUDE_START = '<!-- Project Memory Setup 6.6 -->'
CLAUDE_END = '<!-- /Project Memory Setup -->'
LEGACY_CLAUDE_START = '<!-- Project Memory Setup 6.3 -->'


def same_folder(a, b):
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def registry_key(state, path):
    """The exact spelling Setup's registry uses for this project folder, or None. The hook records
    are filed under it (hook_outcomes.project_key), so another spelling would miss them."""
    projects = state.get('projects') if isinstance(state, dict) else None
    for key, entry in (projects.items() if isinstance(projects, dict) else ()):
        if isinstance(entry, dict) and isinstance(key, str) and same_folder(key, path):
            return key
    return None


def project_name(state, key):
    """6.7.4: the one name Setup gives a project everywhere: the name it had in Setup's list when it was
    set up, as the setup log gives it (e.g. "Project Memory"), not only its folder's name ("Projects").

    Kept in the project's registry entry (remember_names); before a run has kept it, the last run's
    results may still have it; else the folder's name."""
    projects = state.get('projects') if isinstance(state, dict) else None
    entry = projects.get(key) if isinstance(projects, dict) else None
    name = entry.get('name') if isinstance(entry, dict) else None
    if isinstance(name, str) and name.strip():
        return name
    for result in (state.get('project_results') if isinstance(state, dict) else None) or []:
        if (isinstance(result, dict) and isinstance(result.get('name'), str) and result['name'].strip()
                and isinstance(result.get('project'), str) and same_folder(result['project'], key)):
            return result['name']
    return Path(str(key)).name or str(key)


def remember_names(state, results):
    """6.7.4: keep the name each project had in Setup's list when this run set it up (the setup log
    names it so) in its registry entry, so Diagnostics uses that name too, after later runs as well.
    Only Setup's own record changes; nothing in the project."""
    for result in results or []:
        if not isinstance(result, dict) or result.get('state') != 'installed':
            continue
        name = result.get('name')
        key = registry_key(state, result.get('project') or '')
        if key is not None and isinstance(name, str) and name.strip():
            state['projects'][key]['name'] = name[:160]


def remember_project(state, project, host):
    project=plain(project)
    entry=state.setdefault('projects',{}).setdefault(str(project),{'hosts':[], 'blocks':{}})
    if host not in entry['hosts']:entry['hosts'].append(host)
    # 7.6.0 (W15): when Setup first set this project up for this app ("never heard from" counts from here).
    import time
    entry.setdefault('set_up_ms',{}).setdefault(host,int(time.time()*1000))
    scripts=project/'project_memory/scripts'
    entry['engine_scripts']={p.name:digest(p) for p in scripts.glob('*.py') if p.is_file()}
    # These are helper policy assets, never a memory database or its projection.
    entry['engine_assets']={name:digest(scripts/name) for name in
        ('handoff_qualification.json','handoff_numerical_policy.json') if (scripts/name).is_file()}
    candidates=[('AGENTS.md',BEGIN,END,'shared')]
    if host=='codex':candidates.append(('.codex/config.toml',BEGIN,END,'codex'))
    else:
        claude=plain(project/'CLAUDE.md')
        text=claude.read_text(encoding='utf-8') if claude.is_file() else ''
        start=CLAUDE_START if CLAUDE_START in text else LEGACY_CLAUDE_START
        candidates.append(('CLAUDE.md',start,CLAUDE_END,'claude'))
        # 6.6.8 (F58): the connection is "project-memory" now ("project-memory-621" before); record
        # which name holds it, so removing an integration finds it again.
        from .claude_connection import current_entry
        name,entry['claude_mcp']=current_entry(project)
        if name:entry['claude_mcp_name']=name
        else:entry.pop('claude_mcp_name',None)
    for name,start,end,scope in candidates:
        path=plain(project/name)
        value=block(path.read_text(encoding='utf-8'),start,end) if path.is_file() else None
        if value:entry['blocks'][name]={'text':value,'scope':scope}


def remove_project_links(state, selected):
    messages=[]
    for root,entry in list(state.get('projects',{}).items()):
        affected=set(entry['hosts']) & set(selected)
        if not affected:continue
        try:project=plain(Path(root))
        except SetupError:
            messages.append('Kept connection settings for a project whose path now contains a link; review its location.')
            continue
        remaining=set(entry['hosts'])-set(selected)
        # No database or project_memory file is even opened by this function.
        for name,saved in list(entry.get('blocks',{}).items()):
            scope=saved['scope']
            remove=(scope=='shared' and not remaining) or (scope=='codex' and 'codex' in affected) or (scope=='claude' and not remaining & {'claude-code','cowork'})
            if not remove:continue
            path=plain(project/name)
            if path.exists():
                text=path.read_text(encoding='utf-8')
                if text.count(saved['text']) != 1:
                    if saved['text'].splitlines()[0] in text:
                        messages.append(f'Kept changed project connection: {project.name}/{name}')
                        continue
                else:
                    atomic_write(path,text.replace(saved['text'],'',1).encode())
            del entry['blocks'][name]
        if affected & {'claude-code','cowork'} and not remaining & {'claude-code','cowork'} and entry.get('claude_mcp'):
            path=plain(project/'.mcp.json')
            # Entries recorded before 6.6.8 carry no name: theirs was "project-memory-621".
            name=entry.get('claude_mcp_name') or 'project-memory-621'
            if path.exists():
                doc=read_json(path);current=doc.get('mcpServers',{}).get(name)
                if current==entry['claude_mcp']:
                    del doc['mcpServers'][name];write_json(path,doc)
                    entry.pop('claude_mcp',None);entry.pop('claude_mcp_name',None)
                elif current is not None:
                    messages.append(f'Kept changed project connection: {project.name}/.mcp.json')
                else:
                    entry.pop('claude_mcp',None)
        if 'cowork' in affected:
            # Removing Cowork ends its standing grant; nothing saved is deleted.
            entry.pop('cowork_grant',None)
        if 'claude-code' in affected:
            # 6.6.2: removing Claude Code ends its own grant the same way.
            entry.pop('claude_code_grant',None)
        entry['hosts']=sorted(remaining)
        if not remaining and not entry.get('blocks') and not entry.get('claude_mcp'):
            del state['projects'][root]
    return messages


def forget_missing(loc, paths):
    """7.6.0: forget projects whose folders are gone, from Setup's own project list only.

    After a folder move Setup kept the old rows and had no way to drop them, so a
    Codex chat once deleted them from installation.json with a script. This does it through Setup: only a folder that is
    really gone, under Setup's lock; no memory is opened (it is not at that place any more). The control panel's
    settings for that place stay in its own file (the engine writes it, under its own lock), so a project that comes
    back to the same folder keeps them. Returns the paths forgotten."""
    import os
    from .system import read_json, write_json, setup_lock
    wanted = {os.path.normcase(os.path.abspath(str(path))) for path in paths}
    forgotten = []
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        for key in list((state.get('projects') or {})):
            if os.path.normcase(os.path.abspath(key)) in wanted and not Path(key).exists():
                del state['projects'][key]
                forgotten.append(key)
        if forgotten:
            # 7.8.0: a forgotten project's links made by hand go with it, as child and as parent. The family rules
            # (standard library only) say how; the activation helper, which loads this module, lists them too
            # (activate.RUNTIME_MODULES).
            from .families import drop_links
            drop_links(state, forgotten)
            write_json(loc.state_file, state)
    return forgotten
