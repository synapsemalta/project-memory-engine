# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded subprocess dispatch; SDK identity is neither invented nor forwarded."""
from __future__ import annotations
import asyncio
import hashlib
import re
import json
import os
from pathlib import Path
import signal
import sys
import time
import anyio
import uuid
from project_memory_cowork_protocol import (MAX_REQUEST_BYTES,MAX_RESPONSE_BYTES,SEARCH_CHAT_REASON,SEARCH_IDENTITY,
    SEARCH_SCOPE_REASON,BACKGROUND_OPERATION,EVENT_ID,NOTE_REASON,background_request,canonical,failure,identifier,
    note_ids,search_identity,store_identity,validate_call,with_transport_id,HOST_KEY_REASON,foreign_chat,
    OPENCLAW_KEY_REASON,OPENCLAW_TURN_ON,not_openclaw_chat)
from project_memory_cowork_roots import HOSTS,RootRegistry,RootDenied,parse,private_cache,standing_grant

# 7.2.1: the read log. One line per call through a connection that reaches many projects
# (the Cowork connector; search for other apps): who (cowork or the app's name), a digest of the chat's key, the
# operation, whether it answered, and when. Never a query, text or content. One file per project in Setup's data
# folder (read-log/<sha256 of the folder>.json, private), the last 200 calls within 90 days; Setup and the control
# panel read it (pmsetup/project_access.py). Best effort: a log that cannot be written never stops a call.
READ_LOG='read-log';READ_LOG_KEEP=200;READ_LOG_DAYS=90


def read_log_path(data,root):
    key=hashlib.sha256(os.path.normcase(os.path.abspath(str(root))).encode('utf-8')).hexdigest()
    return Path(data)/READ_LOG/(key+'.json')


READ_LOG_FENCES=('ROOT_PRIVATE','NOT_ALLOWED_FOR_APP','ASK_FIRST')


def record_read(data,root,by,chat,operation,ok,*,now=None,source=None,code=None):
    # 7.3.0: the family search names the project whose chat read (source: its folder), for Setup and the panel's map
    # 7.5.0 (W23): a refused read keeps its reason, a closed code (before, only yes or no)
    now_ms=int((time.time() if now is None else now)*1000);path=read_log_path(data,root)
    private_cache(path.parent)
    try:
        raw=json.loads(path.read_text(encoding='utf-8'));entries=raw.get('reads') if type(raw) is dict else None
    except (OSError,ValueError):
        entries=None
    cutoff=now_ms-READ_LOG_DAYS*86400000
    kept=[e for e in (entries if type(entries) is list else []) if type(e) is dict and type(e.get('at_ms')) is int and e['at_ms']>=cutoff]
    kept=kept[-(READ_LOG_KEEP-1):]+[{'at_ms':now_ms,'by':by,'op':operation,'ok':bool(ok),
        'chat':hashlib.sha256(chat.encode('utf-8')).hexdigest()[:16] if isinstance(chat,str) else None,
        **({'from':str(source)} if source else {}),
        **({'code':code} if not ok and isinstance(code,str) and re.fullmatch('[A-Z][A-Z0-9_]{0,63}',code) else {})}]
    temporary=path.with_name('.'+path.name+'.'+uuid.uuid4().hex)
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w',encoding='utf-8') as stream:stream.write(json.dumps({'format':1,'reads':kept},separators=(',',':')))
    os.replace(temporary,path)

BOOTSTRAP='import sys;sys.path.insert(0,sys.argv[1]);from project_memory_cowork_worker import main;raise SystemExit(main())'

# 6.7.1 (F65): Cowork has no hooks, so nothing started a project's background chores (waiting
# INDEX updates, other chats' continuity updates, search vectors that missed their first try):
# in a project used only from Cowork they never ran. After a call that saved something, when
# they are due, they now run in a worker of their own like any call: from a fresh approved
# snapshot, contained, started by the engine's own kick (its due time, settings and lock). Never
# from the project folder (it may be writable from the VM) and never delaying a reply. They wait
# for a few quiet seconds first, so a chat's own save does not compete with them.
# 6.7.2 (M5): a chat that only reads started nothing, so a Cowork-only project waited until its
# next save (seen in a first Cowork chat: one job about 7 days old). A successful read now
# starts them too when they are due, but only where the person lets Cowork save without asking:
# with that switch off, a Cowork chat changes nothing in the project, chores included.
BACKGROUND='memory_v65_background.py'
# 7.2.1: refusals that say a project is not this connection's to read (passed on as they are, never as incomplete)
ACCESS_REFUSALS=frozenset({'ROOT_PRIVATE','NOT_ALLOWED_FOR_APP'})
BACKGROUND_QUIET_SECONDS=5.0
BACKGROUND_MAX_WAIT_SECONDS=120.0
MAX_BACKGROUND_PROJECTS=64


def background_due(memory,now=None):
    """One stat, as a hook checks: True when the project's background chores are due (a stamp
    more than an hour ahead is a clock that jumped back: due)."""
    try:ahead=os.stat(Path(memory)/'runtime/background/next-due').st_mtime-(time.time() if now is None else now)
    except OSError:return True
    return not 0<ahead<=3660


def wrote(result):
    return type(result) is dict and (result.get('durable_committed') is True or result.get('continuity_committed') is True)


def note_stopped(done,step,result):
    """6.7.1 (F63): a step of memory_note_message was refused or its outcome is unknown: what was
    done, the step, and that step's own error, as the engine gave it. The same call sent again
    replays the finished steps."""
    result=result if type(result) is dict else {}
    error=result.get('error') if type(result.get('error')) is dict else {}
    return {**done,'ok':False,'status':'message_note_stopped','stopped_at':step,
            'commit_state':result.get('commit_state'),
            'error':{k:error[k] for k in ('code','message','retry_action','details') if k in error}}


async def stop(child):
    # On POSIX the group can outlive its leader, including after asyncio has
    # reaped that leader. Its descendants may still hold the response pipe.
    # Windows' worker-owned kill-on-close job already ends with the worker.
    if os.name=='nt' and child.returncode is not None:return
    try:
        if os.name=='nt':child.terminate()
        else:
            # A cooperative group leader can exit after SIGTERM while a child
            # ignores it and closes its inherited pipes. Killing the owned group
            # in one step prevents that descendant from escaping cleanup.
            os.killpg(child.pid,signal.SIGKILL)
        try:await asyncio.wait_for(child.wait(),1)
        except asyncio.TimeoutError:
            if os.name=='nt':child.kill()
            else:os.killpg(child.pid,signal.SIGKILL)
            await child.wait()
    except ProcessLookupError:await child.wait()


async def read_bounded(stream):
    parts=[];size=0
    while True:
        chunk=await stream.read(min(65536,MAX_RESPONSE_BYTES+1-size))
        if not chunk:return b''.join(parts)
        parts.append(chunk);size+=len(chunk)
        if size>MAX_RESPONSE_BYTES:raise ValueError('Worker response exceeds its allowance.')


async def finish_worker(child):
    # MCP cancels an AnyIO scope: every unshielded await in finally would be
    # cancelled again. Retain ownership until termination and reaping finish.
    # A second raw asyncio cancellation must not abandon that cleanup either.
    cancelled=False
    with anyio.CancelScope(shield=True):
        cleanup=asyncio.create_task(stop(child))
        while not cleanup.done():
            try:await asyncio.shield(cleanup)
            except asyncio.CancelledError:cancelled=True
        cleanup.result()
    if cancelled:raise asyncio.CancelledError()


class Dispatcher:
    cowork_chats_only=True      # 7.6.0: the Cowork connection; Setup's read-only search connections set False
    reader='cowork'     # who the read log names (the search connector names its app)
    # 7.7.0: the app this connection serves: 'cowork', or 'openclaw' for OpenClaw's memory connection (projects set up
    # for OpenClaw, OpenClaw's own grant, openclaw: chats only).
    host='cowork'

    def note_read(self,root,operation,request,result):
        """7.2.1 (G): this call in the project's read log; discover (versions and identity only) is left out."""
        if operation=='discover':return
        try:
            chat=request.get('host_session_key') if type(request) is dict else None
            ok=type(result) is dict and result.get('ok') is True
            code=((result.get('error') or {}).get('code') if type(result) is dict and type(result.get('error')) is dict else None)
            record_read(self.registry.path.parent,root,self.reader,chat,operation,ok,code=None if ok else code)
        except Exception:  # noqa: BLE001 - a log never stops a call
            pass

    def __init__(self,registry,*,interpreter=None,concurrency=4,observer=None,background_quiet=BACKGROUND_QUIET_SECONDS,
                 host=None):
        if host is not None:
            if host not in HOSTS:raise ValueError('Unknown connector app.')
            self.host=host;self.reader=host
            if host!='cowork':self.cowork_chats_only=False
        self.registry=RootRegistry(registry,host=self.host)
        self.interpreter=str(interpreter or sys.executable)
        if type(concurrency) is not int or not 1<=concurrency<=4:raise ValueError('Worker concurrency must be1–4.')
        self.gate=asyncio.Semaphore(concurrency)
        self.cleanup_failures=0
        self.observer=observer
        self.observer_failures=0
        # 6.7.1 (F65): one background run at a time, outside the gate (a call never waits for
        # one); at most one waiting per project. activity: project -> [calls running, last end].
        self.background_gate=asyncio.Semaphore(1)
        self.background={};self.activity={}
        self.background_quiet=float(background_quiet)
        self.background_runs=0;self.background_failures=0;self.background_last=None

    def schedule_background(self,snapshot,operation,*,read=False):
        """6.7.1 (F65): after a call that saved, the project's background chores when they are due
        (one stat when they are not). They run later in a worker of their own. Never raises.
        6.7.2 (M5): after a successful read too (read=True), where Cowork may save (one registry
        read, only when they are due)."""
        try:
            root=str(snapshot.root);memory=Path(root)/'project_memory'
            if (os.environ.get('PROJECT_MEMORY_BACKGROUND','').strip().lower() in ('0','false','off','no')
                    or root in self.background or len(self.background)>=MAX_BACKGROUND_PROJECTS
                    or not (Path(snapshot.scripts)/BACKGROUND).is_file()
                    or not (memory/'memory.sqlite').is_file() or not background_due(memory)
                    or read and not self.saving_allowed(root)):
                return False
            task=asyncio.get_running_loop().create_task(self._background(root,background_request(operation)))
            self.background[root]=task
            task.add_done_callback(lambda done,root=root:self._background_done(root,done))
            return True
        except Exception:
            self.background_failures=min(1000,self.background_failures+1)
            return False

    def saving_allowed(self,root):
        """6.7.2 (M5): the person's saving switch of this connection's app for this exact project (fail closed)."""
        try:
            state,_=self.registry.read();named=os.path.normcase(os.path.abspath(root))
            entries=[entry for name,entry in state['projects'].items() if os.path.normcase(name)==named]
            return (len(entries)==1 and type(entries[0]) is dict and
                    standing_grant(entries[0],HOSTS[self.host][0]) is not None)
        except Exception:
            return False

    def with_saving_state(self,root,operation,result):
        """7.7.0: OpenClaw's memory connection says why a chat cannot save and how the person turns saving on, in
        discover and in a refusal for want of it (as Claude Code's own memory server does with claude_code_saving)."""
        try:
            if type(result) is not dict or type(result.get('data',{})) is not dict:return result
            refused=(result.get('ok') is False and type(result.get('error')) is dict and
                     result['error'].get('code')=='CURRENT_REQUEST_CAPTURE_REQUIRED')
            if not ((operation=='discover' and result.get('ok') is True) or refused) or self.saving_allowed(root):
                return result
            result.setdefault('data',{})['openclaw_saving']={'active':False,'reason':'switch_off',
                                                            'how_to_turn_on':OPENCLAW_TURN_ON}
        except Exception:  # noqa: BLE001 - a diagnostic never changes the reply's outcome
            pass
        return result

    def _background_done(self,root,task):
        if self.background.get(root) is task:del self.background[root]
        if not task.cancelled() and task.exception() is not None:
            self.background_failures=min(1000,self.background_failures+1)

    async def _quiet(self,root):
        """Until no call to this project has run for a few seconds (at most two minutes)."""
        started=time.monotonic()
        while time.monotonic()-started<BACKGROUND_MAX_WAIT_SECONDS:
            running,ended=self.activity.get(root,(0,0.0))
            left=self.background_quiet-(time.monotonic()-ended)
            if not running and left<=0:return
            await asyncio.sleep(min(1.0,max(0.05,left)))

    async def _background(self,root,request):
        await self._quiet(root)
        async with self.background_gate:
            if not background_due(Path(root)/'project_memory'):return None
            with self.registry.snapshot(root) as snapshot:
                snapshot.revalidate()
                envelope={'format':1,'registry':str(self.registry.path),'project_root':str(snapshot.root),
                    'snapshot':str(snapshot.scripts),'version':snapshot.version,
                    'registry_sha256':snapshot.registry_sha256,'files_sha256':snapshot.files_sha256,
                    'operation':BACKGROUND_OPERATION,'request':request,'background':True}
                if self.host!='cowork':envelope['host']=self.host
                result=await self._invoke(canonical(envelope).encode(),request)
            self.background_runs=min(10**6,self.background_runs+1)
            outcome=(result.get('data') or {}).get('background') if type(result) is dict and type(result.get('data')) is dict else None
            self.background_last=outcome if type(outcome) is str and len(outcome)<=64 else None
            if type(result) is not dict or result.get('ok') is not True:
                self.background_failures=min(1000,self.background_failures+1)
            return result

    def background_status(self):
        """Counts and the last outcome code only: no project, chat or memory content."""
        return {'runs':self.background_runs,'failures':self.background_failures,
                'waiting':len(self.background),'last':self.background_last}

    async def settle(self):
        """Wait for the background runs already scheduled (tests; an orderly stop)."""
        while self.background:
            await asyncio.gather(*list(self.background.values()),return_exceptions=True)
            await asyncio.sleep(0)

    def _begin(self,root):
        entry=self.activity.setdefault(root,[0,0.0]);entry[0]+=1

    def _end(self,root):
        entry=self.activity.setdefault(root,[1,0.0]);entry[0]=max(0,entry[0]-1);entry[1]=time.monotonic()

    async def note_message(self,project_root,request):
        """6.7.1 (F63): record one new message from the person in one call (a chat without hooks).

        The same guarded calls a chat makes, in order: request_notice (this event), notice_bind to
        the chat's task once the notice has returned its envelope hash, request_status, and for a
        message the chat says changes nothing (no_change, with its reason) a no_request_change
        capture of just this message. A message that changes the request is recorded and linked;
        the reply carries what its capture needs. Nothing is decided here and no guard changes.
        Every step's IDs come from the event ID, so the same call sent again replays its steps
        instead of recording the message twice."""
        r=request if type(request) is dict else None
        if r is None:return failure('REQUEST_INVALID',None,reason=NOTE_REASON)
        key=r.get('host_session_key');run=r.get('task_run_id');generation=r.get('context_generation')
        no_change=r.get('no_change');reason=r.get('reason');agent=r.get('agent_id','root');fence=r.get('task_fence')
        event=r.get('event_id') if 'event_id' in r else 'EVT-'+str(uuid.uuid4())
        if not (isinstance(key,str) and key.startswith('cowork:') and 7<len(key)<=256 and type(no_change) is bool
                and isinstance(event,str) and EVENT_ID.fullmatch(event) is not None
                and (run is None or (identifier(run) and type(generation) is int and generation>=0))
                and isinstance(agent,str) and 0<len(agent)<=64 and (fence is None or (type(fence) is int and fence>=1))
                and (not no_change or (run is not None and isinstance(reason,str) and 0<len(reason.strip())<=500))):
            return failure('REQUEST_INVALID',r,reason=NOTE_REASON)
        store=(r.get('project_id'),r.get('store_epoch'))
        if not all(isinstance(value,str) and value for value in store):
            store=store_identity(await self.call(project_root,'discover',{}))
            if store is None:return failure('REQUEST_INVALID',r,reason=SEARCH_SCOPE_REASON)
        base={'api_version':2,'project_id':store[0],'store_epoch':store[1],'host_session_key':key,'agent_id':agent}
        def step(name):
            request_id,operation_id=note_ids(event,name)
            return {'request_id':request_id,'operation_id':operation_id}
        done={'api_version':2,'ok':False,'status':'message_note_stopped','event_id':event,
              'recorded':False,'bound':False,'classified':False}
        # 6.7.2 (F63 follow-up): name the chat's task run, so the engine links this message to the
        # chat's previous one. Without it every message arrived unlinked and two or more captured
        # together were saved in arrival order and flagged (seen with four linked messages).
        observation={'task_run_id':run,'context_generation':generation} if run is not None else {}
        notice=await self.call(project_root,'request_notice',
                               {**base,**step('notice'),'notice':{'event_id':event,'observation':observation}})
        if notice.get('ok') is not True:return note_stopped(done,'request_notice',notice)
        envelope=(notice.get('data') or {}).get('envelope_sha256')
        done.update(recorded=True,expected_envelope_sha256=envelope)
        if run is None:
            return {**done,'ok':True,'status':'message_recorded',
                    'next':"Open this chat's task (memory_task_open), then send this same call again with task_run_id and "
                           'context_generation: it links this message without recording it twice.'}
        bind=await self.call(project_root,'notice_bind',{**base,**step('bind'),'event_id':event,
                             'expected_envelope_sha256':envelope,'task_run_id':run,'confirmed':True})
        if bind.get('ok') is not True:return note_stopped(done,'notice_bind',bind)
        done['bound']=True
        status=await self.call(project_root,'request_status',{**base,'request_id':str(uuid.uuid4()),
                               'task_run_id':run,'context_generation':generation})
        data=status.get('data') if type(status.get('data')) is dict else {}
        pending={k:data.get(k) for k in ('pending_event_ids','pending_set_sha256','input_revision','binding_revision',
                                         'more_pending')}
        if (not isinstance(pending['pending_event_ids'],list) or not isinstance(pending['pending_set_sha256'],str) or
                type(pending['input_revision']) is not int or type(pending['binding_revision']) is not int):
            if status.get('ok') is True:
                # Nothing is waiting: this message was captured or classified already (a resent call).
                return {**done,'ok':True,'status':'message_noted','already_captured':True}
            return note_stopped(done,'request_status',status)
        if event not in pending['pending_event_ids']:
            note=('This message is not among the oldest 64 waiting; capture those first.' if pending.get('more_pending')
                  else 'This message is no longer waiting: it was captured or classified already.')
            return {**done,'ok':True,'status':'message_noted','pending':pending,'next':note}
        if not no_change:
            return {**done,'ok':True,'status':'message_linked','pending':pending,
                    'next':'Capture it now with memory_request_capture (mode revise or new; pending_event_ids, '
                           'pending_set_sha256 and the expected revisions are above).'}
        capture={**base,**step('capture'),'task_run_id':run,'context_generation':generation,'mode':'no_request_change',
                 'classify_subset':True,'reason':reason.strip(),'expected_input_revision':pending['input_revision'],
                 'expected_binding_revision':pending['binding_revision'],'pending_event_ids':[event],
                 'pending_set_sha256':pending['pending_set_sha256'],
                 'capture_provenance':{'mode':'agent_interpretation','source_ref':'cowork:current-turn'}}
        if fence is not None:capture['task_fence']=fence
        classified=await self.call(project_root,'request_capture',capture)
        if classified.get('ok') is not True:return note_stopped({**done,'pending':pending},'request_capture',classified)
        result=(classified.get('data') or {}).get('persisted_operation_result') or {}
        return {**done,'ok':True,'status':'message_noted','classified':True,'receipt_id':classified.get('receipt_id'),
                'input_revision':result.get('input_revision'),'binding_revision':result.get('binding_revision'),
                'changed_requests':result.get('changed_requests') or []}

    async def complete_search(self,project_root,request):
        """6.6.7 (F38): the first recall works first time: (request, None) or (None, refusal).

        Only values a fresh discover of this exact root returns are filled in; the chat's own
        name is never invented, and values the caller gave are kept as given."""
        if not isinstance(request.get('host_session_key'),str) or not isinstance(request.get('query'),str):
            return None,failure('REQUEST_INVALID',with_transport_id('search_memory',request),reason=SEARCH_CHAT_REASON)
        missing=[key for key in SEARCH_IDENTITY if key not in request]
        if missing:
            found=await self.call(project_root,'discover',{})
            values=search_identity(found,project_root)
            if values is None:
                # 7.2.1: a project this connection may not open says so (private, or not ticked for
                # this app) instead of calling the search request incomplete.
                code=(found.get('error') or {}).get('code') if type(found) is dict and type(found.get('error')) is dict else None
                if code in ACCESS_REFUSALS:
                    return None,failure(code,with_transport_id('search_memory',request),unknown=False)
                return None,failure('REQUEST_INVALID',with_transport_id('search_memory',request),reason=SEARCH_SCOPE_REASON)
            request={**{key:values[key] for key in missing},**request}
        if 'agent_id' not in request:request={**request,'agent_id':'root'}
        return request,None

    async def call(self,project_root,operation,request):
        if self.cowork_chats_only and foreign_chat(request):
            return failure('HOST_MISMATCH',request,reason=HOST_KEY_REASON)
        if self.host=='openclaw' and not_openclaw_chat(request):
            # 7.7.0: OpenClaw's memory connection serves OpenClaw chats only (the capture notice names the key).
            return failure('HOST_MISMATCH',request,reason=OPENCLAW_KEY_REASON)
        if operation=='search_memory' and type(request) is dict:
            request,refusal=await self.complete_search(project_root,request)
            if refusal is not None:return refusal
        request=with_transport_id(operation,request)
        try:validate_call(operation,request)
        except (ValueError,TypeError,UnicodeError,RecursionError) as error:
            return failure('REQUEST_INVALID',request,reason=str(error))
        async with self.gate:
            result=None;delegated=False;ticket=None
            try:
                with self.registry.snapshot(project_root) as snapshot:
                    snapshot.revalidate()
                    envelope={'format':1,'registry':str(self.registry.path),'project_root':str(snapshot.root),
                        'snapshot':str(snapshot.scripts),'version':snapshot.version,
                        'registry_sha256':snapshot.registry_sha256,'files_sha256':snapshot.files_sha256,
                        'operation':operation,'request':request}
                    if self.host!='cowork':envelope['host']=self.host
                    if self.observer is not None:
                        async def inspect(name,probe):
                            snapshot.revalidate()
                            diagnostic={**envelope,'operation':name,'request':probe,'diagnostic':True}
                            return await self._invoke(canonical(diagnostic).encode(),probe)
                        try:
                            ticket=await self.observer.begin(inspect,snapshot,request)
                            if ticket.get('supports_finalize',ticket['fingerprint_sha256'] is not None):
                                envelope['health_report']={k:ticket[k] for k in ('report','fingerprint_sha256')}
                        except Exception:
                            self.observer_failures=min(1000,self.observer_failures+1)
                    snapshot.revalidate()
                    raw=canonical(envelope).encode()
                    if len(raw)>MAX_REQUEST_BYTES:return failure('REQUEST_TOO_LARGE',request)
                    delegated=True;root=str(snapshot.root);self._begin(root)
                    try:result=await self._invoke(raw,request)
                    finally:self._end(root)
                    if self.host=='openclaw':result=self.with_saving_state(root,operation,result)
                    self.note_read(root,operation,request,result)
                    if wrote(result):self.schedule_background(snapshot,operation)
                    elif type(result) is dict and result.get('ok') is True:self.schedule_background(snapshot,operation,read=True)
                    return result
            except (RootDenied,OSError,ValueError,TypeError,UnicodeError,RecursionError) as error:
                if result is not None:
                    # Scratch cleanup cannot turn a delivered committed receipt
                    # into a false non-commit or append unbudgeted response data.
                    self.cleanup_failures=min(1000,self.cleanup_failures+1)
                    return result
                if isinstance(error,RootDenied) and error.code in READ_LOG_FENCES:
                    # 7.5.0 (W23): a read the project's own rules refused is logged with its reason
                    self.note_read(project_root,operation,request,{'ok':False,'error':{'code':error.code}})
                return failure(error.code if isinstance(error,RootDenied) else 'ROUTE_UNAVAILABLE',request,unknown=delegated)
            finally:
                if ticket is not None:
                    try:self.observer.complete(ticket)
                    except Exception:self.observer_failures=min(1000,self.observer_failures+1)

    async def _invoke(self,raw,request):
        child=None
        try:
            child=await asyncio.create_subprocess_exec(self.interpreter,'-I','-B','-c',BOOTSTRAP,str(Path(__file__).resolve().parent),
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,
                env=dict(os.environ,MEMORY_DIRECT_IO='1',PYTHONDONTWRITEBYTECODE='1'),start_new_session=os.name!='nt')
            async def exchange():
                child.stdin.write(raw);await child.stdin.drain();child.stdin.close()
                reply=await read_bounded(child.stdout);await child.wait()
                return reply
            deadline=request.get('deadline_ms',30000)
            seconds=min(330,max(10,deadline/1000+5)) if type(deadline) is int else 35
            reply=await asyncio.wait_for(exchange(),seconds)
            if child.returncode!=0:return failure('WORKER_EXITED',request,unknown=True)
            try:result=parse(reply)
            except Exception:return failure('WORKER_REPLY_INVALID',request,unknown=True)
            if type(result.get('ok')) is not bool:return failure('WORKER_REPLY_INVALID',request,unknown=True)
            return result
        except asyncio.CancelledError:
            raise  # The caller must inspect the original operation after cancellation.
        except asyncio.TimeoutError:return failure('WORKER_TIMEOUT',request,unknown=child is not None)
        except (OSError,ValueError,ConnectionError):return failure('WORKER_IO_FAILED',request,unknown=child is not None)
        finally:
            if child is not None:await finish_worker(child)
