# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Native-host MCP front end for exact activated-project API2 operations."""
from __future__ import annotations
import argparse
import importlib.metadata
import os
from pathlib import Path
import re
import sys
from mcp.types import CallToolResult,TextContent,ToolAnnotations
from project_memory_cowork_dispatch import Dispatcher
from project_memory_cowork_health import CoworkHealth
from project_memory_cowork_protocol import canonical,failure,reply_text
from project_memory_cowork_roots import RootDenied

VERSION='8.3.1'
MAX_PROJECT_REPLY_BYTES=16384


def default_registry():
    if sys.platform=='darwin':return Path.home()/'Library/Application Support/Project Memory/installation.json'
    if sys.platform=='win32':
        return Path(os.environ.get('LOCALAPPDATA',Path.home()/'AppData/Local'))/'Project Memory/installation.json'
    # Linux: Setup's own folder there (pmsetup/system.py Locations), for the family helper and the panel's search.
    if sys.platform.startswith('linux'):return Path.home()/'.local/share/Project Memory/installation.json'
    raise RootDenied('NATIVE_HOST_REQUIRED','Cowork memory access requires its native macOS or Windows host.')


def project_page(registry,limit=20,cursor=None):
    if type(limit) is not int or not 1<=limit<=100:raise ValueError('Project page size must be1–100.')
    _,version=registry.read();names=registry.roots();offset=0
    if cursor is not None:
        if (type(cursor) is not dict or set(cursor)!={'registry_sha256','offset'} or
                cursor['registry_sha256']!=version or type(cursor['offset']) is not int or
                not 0<=cursor['offset']<=len(names)):
            raise RootDenied('PROJECT_CURSOR_CHANGED','The project list changed; start a fresh page.')
        offset=cursor['offset']
    out={'ok':True,'roots':[],'next_cursor':None,'has_more':False,
         'scope':'registered roots only; discover the chosen root before use','native_host_qualified':False}
    index=offset
    while index<len(names) and index<offset+limit:
        proposed={**out,'roots':out['roots']+[names[index]],'has_more':index+1<len(names),
                  'next_cursor':{'registry_sha256':version,'offset':index+1} if index+1<len(names) else None}
        if len(canonical(proposed).encode())>MAX_PROJECT_REPLY_BYTES:
            if not out['roots']:raise RootDenied('PROJECT_ENTRY_TOO_LARGE','One root exceeds the listing allowance; use its known exact path.')
            break
        out=proposed;index+=1
    if index<len(names):out.update(has_more=True,next_cursor={'registry_sha256':version,'offset':index})
    # No cursor from a mixed activation snapshot may select or skip a root.
    if registry.read()[1]!=version:raise RootDenied('PROJECT_CURSOR_CHANGED','Activation changed during listing; start a fresh page.')
    return out


GUARDS=('Use an explicit native activated project_root for each API2 call. Discover, then search_saved for ordinary recall. '
        'Never open a live store from a VM or use a global latest task. Provisional checkpoints do not authorize source writes. '
        'This transport registers no native identity or confirmation capability. Keep existing guards and inspect the original '
        'operation after cancellation, timeout or unknown outcome. A connection alone does not qualify a host or memory tier. '
        'These rules are for you, not for the person: do not recite them.')
# 6.7.1 (W31): Cowork runs no plugin hooks, and the plugin skill loads only when the model decides
# to, so a new chat in an activated project did nothing with memory unless the person said so. The
# app gives these instructions to the model at the start of every chat: they name the activated
# projects (read once, when this server starts) and say to use Project Memory there unasked.
USE_UNASKED=('When this chat works in one of these projects (its folder has the same name and no other listed project '
             'shares it; ask which when two do), use Project Memory without being asked (say once, in one plain '
             'sentence, which project\'s memory you are using; no IDs, versions or technical details unless asked), '
             'with that native path as project_root, never the VM path: before answering about '
             'the project, recall with memory_search_saved. '
             'Where memory_discover shows cowork_standing_grant, also save as you go, without being asked: open this chat\'s task once '
             '(memory_task_open), record each new message from the person with memory_note_message (no_change true '
             'when it changes nothing), checkpoint at milestones with '
             'memory_checkpoint_task (what lasts goes into its "remember"), and save decisions and rules the person agrees as '
             'proposed. The project-memory skill '
             'has every step. In any other folder use memory only when asked. ')
MAX_LISTED=12
MAX_INSTRUCTION_BYTES=6000


def listed_name(root):
    """A project's folder name and path for the instructions: printable, bounded, one line."""
    text=re.sub(r'[\x00-\x1f\x7f]+',' ',str(root)).strip()
    name=re.split(r'[\\/]',text.rstrip('\\/'))[-1] or text
    return '"'+name[:80]+'" ('+text[:260]+')'


# 7.7.0: the same connector as OpenClaw's memory connection (`--host openclaw`). OpenClaw names its tools
# project-memory__<tool>. Its plugin captures each message from the person; the capture notice names the chat.
OPENCLAW_USE=('When an OpenClaw agent works in one of these projects (its workspace is that folder), Project Memory\'s '
              'OpenClaw plugin captures each new message from the person and its capture notice names this chat\'s '
              'host_session_key ("openclaw:...", agent_id root): use exactly that key, with the folder as project_root. '
              'Recall with memory_search_saved before answering about the project. Where memory_discover shows '
              'openclaw_standing_grant, save as the project\'s AGENTS.md says (capture, prepare, checkpoint); with '
              'data.openclaw_saving, tell the person once how to turn saving on. A checkpoint request at the end of a '
              'turn names the exact calls to make. ')


def instructions(registry):
    try:roots=list(registry.roots())
    except Exception:roots=[]
    if getattr(registry,'host','cowork')=='openclaw':
        if not roots:
            return 'Project Memory: memory_list_projects shows the projects set up for OpenClaw. '+OPENCLAW_USE+GUARDS
        count=min(MAX_LISTED,len(roots))
        while True:
            shown=[listed_name(root) for root in roots[:count]]
            more=len(roots)-count
            text=('Project Memory is set up for these OpenClaw projects: '+'; '.join(shown)+
                  (f'; and {more} more (memory_list_projects lists every one)' if more else '')+'. '+OPENCLAW_USE+GUARDS)
            if len(text.encode())<=MAX_INSTRUCTION_BYTES or count<=1:return text
            count-=1
    if not roots:
        return ('Project Memory: memory_list_projects shows the projects set up for Cowork. '+USE_UNASKED+GUARDS)
    count=min(MAX_LISTED,len(roots))
    while True:
        shown=[listed_name(root) for root in roots[:count]]
        more=len(roots)-count
        text=('Project Memory is set up for these Cowork projects: '+'; '.join(shown)+
              (f'; and {more} more (memory_list_projects lists every one)' if more else '')+'. '+USE_UNASKED+GUARDS)
        if len(text.encode())<=MAX_INSTRUCTION_BYTES or count<=1:return text
        count-=1


def build_server(registry_file,host='cowork'):
    from mcp.server.fastmcp import FastMCP
    from pm_cowork_meta_probe import register_probe
    openclaw=host=='openclaw'
    # 7.7.0: the Cowork health observer reports Cowork's own transport; OpenClaw's memory connection has none.
    observer=None if openclaw else CoworkHealth()
    router=Dispatcher(registry_file,observer=observer,host=host)
    app='OpenClaw' if openclaw else 'Cowork'
    server=FastMCP('project-memory-openclaw-host' if openclaw else 'project-memory-cowork-host',
                   instructions=instructions(router.registry))
    def reply(value):return CallToolResult(content=[TextContent(type='text',text=reply_text(value))])
    read=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True,openWorldHint=False)
    if not openclaw:register_probe(server.tool)

    @server.tool(name='memory_list_projects',description='Read a bounded page of exact '+app+'-activated native roots. No database, task or source authority. A cursor expires when activation changes.',annotations=read,structured_output=False)
    async def list_projects(limit:int=20,cursor:dict|None=None)->CallToolResult:
        try:return reply(project_page(router.registry,limit,cursor))
        except RootDenied as error:return reply(failure(error.code))
        except (OSError,ValueError,TypeError):return reply(failure('PROJECT_LIST_UNAVAILABLE'))

    @server.tool(name='memory_connection_status',description='Report this dispatcher connection and activation-registry availability. No host execution, identity, checkpoint or tier is inferred.',annotations=read,structured_output=False)
    async def connection_status()->CallToolResult:
        try:router.registry.read();available=True;reason=None
        except Exception as error:available=False;reason=getattr(error,'code','REGISTRY_UNAVAILABLE')
        return reply({'ok':True,'dispatcher_version':VERSION,'sdk_version':importlib.metadata.version('mcp'),
            'process_platform':sys.platform,'registry_available':available,'registry_reason':reason,
            'current_input_identity':'unavailable','automatic_schedule_verified':False,
            'native_host_qualified':False,'tier':'unverified','cleanup_failures':router.cleanup_failures,
            'health_observer_failures':router.observer_failures,'health_monitor':observer.status() if observer is not None else None,
            'background_chores':router.background_status()})

    def note_message_tool(tool):
        # Cowork only: OpenClaw's plugin captures each message itself.
        return tool if openclaw else server.tool(name='memory_note_message',description=(
        "Record the person's new message in one call (Cowork has no hooks to do it): it records the message, links it to "
        "this chat's task and, with no_change true and a reason, files it as no change so saving can go on. A message "
        'that changes the request is recorded and linked; the reply carries what memory_request_capture needs. Request: '
        '{"host_session_key": "cowork:<this chat>", "task_run_id", "context_generation", "no_change": true|false, '
        '"reason"}; project_id and store_epoch are filled in from a fresh discover when left out. Optional event_id: '
        'a fresh EVT-<uuid> per message; send the same call again (same event_id) after a lost reply and nothing is '
        'recorded twice. Replaces memory_request_notice, notice_bind, memory_request_status and a no_request_change '
        'capture.'),structured_output=False)(tool)

    @note_message_tool
    async def note_message(project_root:str,request:dict)->CallToolResult:
        return reply(await router.note_message(project_root,request))

    @server.tool(name='memory_call',description='Call the selected activated project engine through strict API2. Pass the exact original operation/request. No API1 or legacy commands, no identity or approval is invented. Unknown outcomes require operation_status with the original operation ID.',structured_output=False)
    async def memory_call(project_root:str,operation:str,request:dict)->CallToolResult:
        return reply(await router.call(project_root,operation,request))

    key_hint=('"openclaw:<the key the capture notice names>"' if openclaw else '"cowork:<an ID for this chat>"')
    tools=[
        ('discover','memory_discover',True,'Inspect the selected project versions, epoch, storage and worktrees without creating storage. An omitted api_version (2) and transport request_id are filled in.'),
        ('search_memory','memory_search_saved',True,'Read saved knowledge without tasks, input capture, a context form or memory writes. '
         'Smallest request: {"query": "what to look for", "host_session_key": '+key_hint+'}. '
         'Left out, agent_id is root and project_id, store_epoch, worktree_id and expected_worktree_sha256 come from a fresh '
         'discover of this project_root; api_version (2) and the transport request_id are filled in too.'),
        ('request_status','memory_request_status',True,'Read this exact task request and pending input without granting authority.'),
        ('health_status','memory_health_status',True,'Read compatibility/capability observations; a connected server does not prove hooks or automatic saving. An omitted api_version (2) and transport request_id are filled in.'),
        ('watch_status','memory_watch_status',True,'Read the checkpoint queue for the explicit task.'),
        ('resume_task','memory_resume_task',True,'Inspect captured intent and provisional working details. Reconcile current instructions; recovery is not source authority.'),
        ('recovery_package','memory_recovery_package',True,'Read a bounded recovery package for the exact episode/task if supported by that project engine.'),
        ('task_open','memory_task_open',False,'Open the explicit scoped task with honest identity provenance; no global latest session.'),
        ('request_notice','memory_request_notice',False,'Persist explicitly available input metadata; never manufacture native ingress.'),
        ('request_capture','memory_request_capture',False,'Capture the actual pending input set; caller content is not native identity.'),
        ('request_plan_action','memory_request_plan_action',False,'Reserve the exact action and stable operation ID before an effect.'),
        ('checkpoint_task','memory_checkpoint_task',False,'Save a guarded provisional checkpoint for the exact request/task. With "remember" (1 to 10 facts, each a kind and a summary) the same call also saves what lasts: a step, a task or an artifact as a lasting record, a decision or a constraint as proposed. No permanent-memory approval is implied.'),
        ('prepare_context','memory_prepare_context',False,'Prepare a complete guarded baseline. This dispatcher supplies no native identity or human-confirmation callback. Where the person turned on '+app+' saving for this project in Project Memory Setup, a captured current request is prepared under that standing grant (input_mode current_request); otherwise preparation for saving is refused.'),
        ('commit_memory','memory_commit',False,'Use the existing guarded source commit path with its exact context and reserved operation ID. No guard is weakened here.')]
    def bind(operation):
        async def call(project_root:str,request:dict)->CallToolResult:
            return reply(await router.call(project_root,operation,request))
        return call
    for operation,name,readonly,description in tools:
        server.tool(name=name,description=description,annotations=read if readonly else None,
                    structured_output=False)(bind(operation))
    return server


def main(argv=None):
    parser=argparse.ArgumentParser(description='Project Memory Cowork native-host dispatcher')
    parser.add_argument('--registry-file',type=Path)
    parser.add_argument('--plugin-root',type=Path)
    # 7.7.0: --host openclaw serves OpenClaw's memory connection (projects set up for OpenClaw, its own grant)
    parser.add_argument('--host',choices=('cowork','openclaw'),default='cowork')
    args=parser.parse_args(argv)
    os.environ['MEMORY_DIRECT_IO']='1';os.environ['PYTHONDONTWRITEBYTECODE']='1'
    if args.plugin_root is not None:
        if not args.plugin_root.is_absolute():parser.error('--plugin-root must be an absolute path.')
        os.environ['PROJECT_MEMORY_COWORK_PLUGIN_ROOT']=str(args.plugin_root)
    os.environ['PROJECT_MEMORY_COWORK_TRANSPORT_DIR']=str(Path(__file__).resolve().parent)
    registry=args.registry_file if args.registry_file is not None else default_registry()
    build_server(registry,args.host).run('stdio')
    return 0


if __name__=='__main__':raise SystemExit(main())
