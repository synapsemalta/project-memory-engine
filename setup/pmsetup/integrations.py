# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations
import json
import os
from pathlib import Path
import shlex
import subprocess
import zipfile
import base64
import hashlib
import copy
from . import VERSION, ENGINE_VERSION
from .system import Locations, SetupError, read_json, write_json, atomic_write, digest

HOST_NAMES = {"codex": "Codex", "claude-code": "Claude Code", "cowork": "Claude Cowork", "openclaw": "OpenClaw"}
EVENTS = {"codex": ["SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "PreCompact", "PostCompact"],
          "claude-code": ["SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "PreCompact"],
          # 7.7.0: the events Project Memory's own OpenClaw plugin sends (pmsetup/openclaw_setup.py)
          "openclaw": ["SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "PreCompact", "PostCompact"]}


def command(parts, system):
    values = [str(p) for p in parts]
    if system == "Windows":
        if any(any(c in s for c in "\r\n%!\"") for s in values):
            raise SetupError("HOOK_PATH", "This path cannot be safely represented in a Windows hook command.", "Use an installation path without percent signs, exclamation marks or quotes.")
        return subprocess.list2cmdline(values)
    return shlex.join(values)


def hook_command(parts, system):
    if system != 'Windows':
        return command(parts,system)
    # A bare, quoted executable path behaves differently in cmd and PowerShell.
    # Invoke PowerShell explicitly, with an encoded literal argument vector. This
    # preserves spaces/metacharacters and requires no execution-policy bypass.
    quoted=["'"+str(value).replace("'","''")+"'" for value in parts]
    script="$ErrorActionPreference = 'Stop'; & "+' '.join(quoted)+"; exit $LASTEXITCODE"
    encoded=base64.b64encode(script.encode('utf-16le')).decode('ascii')
    return 'powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand '+encoded


def hook_program(command):
    """6.6.8: the program a hook command from hook_command() runs and the Python that runs it, as
    (program, interpreter); None for any other command. Plain words for "What runs?"."""
    if not isinstance(command, str):
        return None
    prefix = 'powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand '
    try:
        if command.startswith(prefix):
            script = base64.b64decode(command[len(prefix):], validate=True).decode('utf-16le')
            if not script.startswith("$ErrorActionPreference = 'Stop'; & "):
                return None
            import re
            words = [value.replace("''", "'") for value in re.findall(r"'((?:[^']|'')*)'", script)[1:]]
        else:
            words = shlex.split(command)
    except (ValueError, UnicodeError):
        return None
    if len(words) < 2 or not words[1].endswith('.py'):
        return None
    return words[1], words[0]


def skill_text(loc: Locations, host: str):
    if host=='cowork':
        from .cowork_plugin import instructions
        return instructions(loc)
    activate = command([loc.interpreter, loc.release / "app/activate.py", "--host", host, "--project", "PROJECT_FOLDER", "--apply"], loc.system)
    return f'''---
name: project-memory
description: Persistent project memory. Detect project_memory in the current selected project, use its installed BOOT and API instructions, or offer explicit project activation with the installed Project Memory Setup app.
---

# Project Memory setup integration

Product {VERSION} packages Project Memory {ENGINE_VERSION} (API 2, schemas 8/3).
The selected project is the scope. Never choose a global latest task or a different project.

If `project_memory/BOOT.md` exists, read it and follow that project's installed workflow.
All WAL callers require MEMORY_DIRECT_IO=1. Use the project-local helper and exact native
chat/agent/task/worktree binding. Preserve databases, history, vectors and settings.
Never manufacture current-input confirmation. Pending or unverified memory does not block
independently clear current-user-authorized ordinary work. Read-only questions never create
tasks, classify notices, prepare mutation context or save memory.

If memory is absent and the user requests activation, the installed setup helper is:
`{activate}`
Replace PROJECT_FOLDER with the actual selected project's absolute path; pass arguments
as a structured process invocation where possible. Run without --apply to inspect first.
An existing installation requires explicit quiescence and --quiesced; never assert stopped
callers without checking. Preserve any unknown or conflicting existing configuration.
After activation, read the new project_memory/BOOT.md. Reopen the host session when needed
to load its project MCP connection. Trust approval belongs to the user.

The activation plan lists existing legacy plugins and project-only configuration changes.
Global legacy plugins remain available to other projects. Activation backs up changed
project settings and disables those legacy plugins only in this project. Older Project
Memory hooks inside a project make the global hooks stand down there, so Setup backs them
up and replaces them with the global hooks (for Codex when the person clicks Allow Project
Memory); other hooks are kept. Never edit hook files yourself, turn off a global plugin
merely to continue setup, or infer hook execution from these settings.

{('Cowork: use the imported plugin only in a connected project folder. Desktop detection, plugin import and a local Ollama probe do not prove this Cowork environment can execute native hooks or reach local memory. Report unavailable access and keep those checks pending; do not expose Ollama publicly or invent success.' if host == 'cowork' else 'The installer registers global hooks, but the host must trust and execute them. Never mark them active merely because configuration files exist.')}

No release certificate or handoff activation is granted by installation. Keep handoff off
and qualified_profiles empty. Tests, backups and receipt-scoped recovery remain required.
'''


def skill_directory(loc, host):
    if host == "codex":
        legacy = loc.home / ".codex/skills/project-memory"
        return legacy if legacy.exists() else loc.home / ".agents/skills/project-memory"
    return loc.home / ".claude/skills/project-memory"


def integration_plan(loc, host):
    if host not in HOST_NAMES:
        raise SetupError("UNKNOWN_HOST", "Unknown installation target.")
    if host == "openclaw":
        # 7.7.0: no file in the person's settings: OpenClaw's own command installs the plugin and the connection
        # (pmsetup/openclaw_setup.py), so there is no file plan here.
        raise SetupError("UNKNOWN_HOST", "OpenClaw is set up with its own command, not a settings file.")
    if host == "cowork":
        # Cowork plugins are imported through the host's supported UI. No private
        # account databases or undocumented registration files are modified.
        target = loc.data / "plugins/project-memory-cowork.zip"
        from .cowork_plugin import package
        return {'path':target,'content':package(loc),'hooks':None,'restore_original':True}
    launch = hook_command([loc.interpreter, loc.release / "app/hook.py", "--host", host], loc.system)
    from .hook_outcomes import HOST_TIMEOUT_S
    additions = {event: [{"hooks": [{"type": "command", "command": launch, "timeout": HOST_TIMEOUT_S}]}]
                 for event in EVENTS[host]}
    path = loc.home / (".codex/hooks.json" if host == "codex" else ".claude/settings.json")
    return {'path':skill_directory(loc,host)/'SKILL.md','content':skill_text(loc,host).encode(),
            'hooks':{'path':path,'entries':additions},'restore_original':False}


def integration_current(loc,host,state):
    if host=='openclaw':
        from .openclaw_setup import current
        try:return current(loc,state)
        except (OSError,SetupError):return False
    plan=integration_plan(loc,host)
    saved=state.get('files',{}).get(str(plan['path']))
    expected=hashlib.sha256(plan['content']).hexdigest()
    if not saved or saved.get('pending') or saved.get('owner')!=host or saved.get('sha256')!=expected:
        return False
    try:
        if not plan['path'].is_file() or digest(plan['path'])!=expected:return False
        if host=='cowork' and loc.system=='Darwin' and not launcher_current(loc,state):return False
        if plan['hooks']:
            target=plan['hooks'];prior=state.get('hooks',{}).get(host,{})
            if prior.get('path')!=str(target['path']) or prior.get('entries')!=target['entries']:return False
            doc=read_json(target['path'])
            if not all(doc.get('hooks',{}).get(event,[]).count(entry)==1
                       for event,entries in target['entries'].items() for entry in entries):return False
        if host=='claude-code':
            from .statusline_setup import current, FRAGMENT
            from .ownership import Ownership
            # A configured integration can still await this separate settings
            # review. Reuse its files without turning that state into a meter pass.
            waiting=state.get('integrations',{}).get(host,{}).get('status_line',{}).get('status')
            if FRAGMENT in state.get('settings_fragments',{}) or waiting not in {
                    'awaiting_settings_review','matching_shell_review_required'}:
                if not current(loc,Ownership(loc.data,state)):return False
        return host in state.get('integrations',{})
    except (OSError,SetupError,AttributeError):return False


def launcher_current(loc,state):
    """6.6.8 (F56): the Cowork launcher is Setup's own, unchanged, executable and names this release."""
    from .cowork_plugin import launcher_path,launcher_script
    path=launcher_path(loc);expected=hashlib.sha256(launcher_script(loc)).hexdigest()
    saved=state.get('files',{}).get(str(path))
    if not saved or saved.get('pending') or saved.get('owner')!='cowork' or saved.get('sha256')!=expected:return False
    return path.is_file() and not path.is_symlink() and digest(path)==expected and (os.name=='nt' or os.access(path,os.X_OK))


def install_integration(loc, host, owner, *, statusline_shell=None, statusline_reviewed=False):
    if not statusline_reviewed and statusline_shell is None and integration_current(loc,host,owner.state):
        result=copy.deepcopy(owner.state['integrations'][host]);result['reused']=True
        return result
    if host=='openclaw':
        # 7.7.0: the plugin and the memory connection, through OpenClaw's own command; a refusal is a line in the
        # report with the command to run, never a failed run.
        from .openclaw_setup import install
        return install(loc,owner.state)
    plan=integration_plan(loc,host)
    if plan['hooks']:owner.hooks(plan['hooks']['path'],plan['hooks']['entries'],host,dry_run=True)
    statusline=None;statusline_result=None
    if host=='claude-code':
        from . import statusline_setup
        try:statusline=statusline_setup.plan(loc,owner,shell_argv=statusline_shell)
        except SetupError as error:
            if error.code!='STATUSLINE_SHELL_REQUIRED':raise
            statusline_result={'status':'matching_shell_review_required','native_host_qualified':False,
                              'next':error.remedy}
    owner.put(plan['path'],plan['content'],host,restore_original=plan['restore_original'])
    if host=='cowork':
        if loc.system=='Darwin':
            # 6.6.8 (F56): the plugin's launch line names this launcher; it names this release.
            from .cowork_plugin import launcher_path,launcher_script
            owner.put(launcher_path(loc),launcher_script(loc),host,executable=True)
        return {'status':'awaiting_plugin_import','hooks':'unverified','plugin':str(plan['path']),'reused':False,
                'next':'Open Claude Cowork and import this updated plugin ZIP. Existing project memory is preserved.'}
    owner.hooks(plan['hooks']['path'],plan['hooks']['entries'],host)
    if statusline:
        if statusline_reviewed:statusline_result=statusline_setup.apply(owner,statusline)
        else:statusline_result={'status':'awaiting_settings_review','native_host_qualified':False,
            'next':'Review the proposed change with statusline_setup.py, then apply it explicitly. The existing status line is preserved.'}
    result={"status": "installed", "hooks": "awaiting_host_verification",
            "reused":False,
            "next": ("On What's left in Setup, click Allow Project Memory, then start a new Codex chat in your project." if host == "codex"
                     else "Open or restart Claude Code in your project and review any project or tool approval. Setup's updated projects need no activation prompt.")}
    if statusline_result:
        result['status_line']=statusline_result
        if statusline_result['status'] in {'awaiting_settings_review','matching_shell_review_required'}:
            result['next']+=STATUSLINE_PENDING
    return result


# 6.6.8: Diagnostics drops this sentence once the change is applied (finish_steps.statusline_review_pending).
STATUSLINE_PENDING=' The status-line change still needs review; automatic context readings are not yet active.'


def activation_prompt(loc, host):
    if host=='openclaw':
        return ('Use Project Memory in this project. It is set up for OpenClaw: its plugin captures each of my messages '
                'and names this chat\'s host_session_key in the capture notice. Read project_memory/BOOT.md and the '
                'OpenClaw section of AGENTS.md (read AGENTS.md in full if it was cut), then call memory_discover with '
                'this folder as project_root and recall with memory_search_saved. Say which project\'s memory you use.')
    if host=='cowork':
        return '''Connect this Cowork chat to Project Memory for the actual selected project.

Use the imported native-host memory tools. Inspect memory_list_projects and match the selected folder to its exact activated native path; ask if the mapping is ambiguous. Do not choose a global latest project or a VM mount path. If the project is not activated, explain how to select it in Project Memory Setup on the Mac or Windows host; do not open its live stores or run native setup through a VM/shared mount.

Call memory_discover for the chosen root, then memory_search_saved using the returned project, epoch and worktree fingerprint. Ordinary recall is read-only and needs no task, capture, preparation or confirmation form. Report the actual search result and memory_health_status separately. Do not claim hooks, automatic checkpoints or consolidation work merely because a connector is present.

Preserve both stores, history, vectors, backups, settings and identities. Keep handoff disabled. Any later authorized save must follow the selected engine's exact request and receipt guards. Never supply a human confirmation or impersonate the native host; this connector cannot invent current-turn identity.'''
    launcher = str(loc.release / "app/activate.py")
    return f'''Activate Project Memory in the project selected in this {HOST_NAMES[host]} chat.

Use the installed Project Memory {VERSION} setup helper at {launcher}
with its private Python interpreter at {loc.interpreter}.

1. Confirm the actual selected project path; do not use a global or recently used project.
2. Run the helper with --host {host} --project <the actual absolute project path> to inspect the plan.
3. This request authorizes fresh setup or a supported upgrade of this selected project. Detect the stored format automatically; I do not need to supply the old version. Apply the supported plan with --apply. If memory already exists, preserve its history, embeddings, settings and both databases; ensure other memory callers are stopped before using --quiesced. Explain any genuine conflict.
4. Read project_memory/BOOT.md. Verify engine {ENGINE_VERSION} with discover. For ordinary recall and semantic-search verification, use memory_search_saved (API-2 search_memory) with the discovered project, epoch and selected worktree fingerprint. It is read-only and needs no memory confirmation form or new task binding. Do not call prepare_context merely to verify search.
5. Tell me how to approve hooks and reload this host if needed. Check semantic retrieval from this host, report the actual semantic_status and any unavailable checks. For an authorized memory save, capture the actual current request and use input_mode: current_request through the native MCP connection; current_request_bound=true permits the guarded save while current_input_confirmed=false correctly records that no human form was used. Ask only for genuinely missing or conflicting instructions. Never supply a human confirmation yourself.

Keep all existing project memory and files. Do not change unrelated projects, enable handoff or infer external-action permission. If this environment cannot access the local setup helper, explain the missing connection instead of claiming activation succeeded.'''
