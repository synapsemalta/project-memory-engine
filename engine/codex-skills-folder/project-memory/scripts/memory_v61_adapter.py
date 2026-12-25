# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""JSON CLI and compatibility adapters for the shared 6.1 core.

Legacy schema-6 commands remain available during an explicit staged upgrade.
Once schema 7 is active, every adapter uses Core or refuses before legacy code.
"""
from __future__ import annotations
import argparse
import contextlib
import copy
import json
import hashlib
import os
from pathlib import Path
import sys
import uuid


_CORE_MODULES = {}

def core_module(legacy):
    import importlib.util
    path=Path(legacy.__file__).with_name('memory_v61.py')
    key=(str(path.resolve()),path.stat().st_mtime_ns)
    if key not in _CORE_MODULES:
        spec=importlib.util.spec_from_file_location('project_memory_v61',path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        _CORE_MODULES.clear();_CORE_MODULES[key]=module
    return _CORE_MODULES[key]


def invoke(legacy,db,operation,request,*,direct_io=None,allowed_roots=None,approval_attestor=None,adapter_capabilities=None):
    module=core_module(legacy)
    # Stdout belongs exclusively to JSON/MCP framing.
    core=module.Core(legacy,db,direct_io,allowed_roots=allowed_roots,approval_attestor=approval_attestor)
    if adapter_capabilities is not None:
        module.expect(type(adapter_capabilities) is dict and not(set(adapter_capabilities)-{
            'recovery_input_attestor','action_evidence_registry','recovery_evidence_attestors','request_acceptance_attestor',
            'native_request_identity','current_request_observer','standing_grant','standing_grant_mode',
            'recovery_internal','recovery_response_finalize','recovery_transport'}),
            message='Invalid trusted adapter capability registration.')
        for name,value in adapter_capabilities.items():
            if name=='recovery_internal':
                module.expect(type(value) is bool,message='Private recovery bypass must be a boolean.')
                core.pm65_recovery_internal=value
            else:
                if name=='recovery_response_finalize':module.expect(callable(value),message='Private response finalizer must be callable.')
                if name=='recovery_transport':module.expect(value in {'canonical','compact_mcp','unqualified_mcp'},message='Unknown trusted response format.')
                if name=='standing_grant':
                    grants=module.load_module('pm651_standing_grant','memory_v651_standing_grant.py')
                    try:value=grants.validate_grant(value)
                    except ValueError:module.expect(False,message='Invalid standing grant registration.')
                if name=='standing_grant_mode':
                    # 6.6.2: which host's grant this is (absent: Cowork, as before).
                    grants=module.load_module('pm651_standing_grant','memory_v651_standing_grant.py')
                    try:value=grants.validate_mode(value)
                    except ValueError:module.expect(False,message='Invalid standing grant registration.')
                setattr(core,name,value)
    return core.execute(operation,request)


def portable_confirmation(module, reference):
    """Interactive portable confirmation; unavailable to model-controlled JSON.

    The main process must attach a real terminal. Two rechecks use one immutable
    confirmation basis in this invocation, never a reusable bearer capability.
    """
    module.identifier(reference,'confirmation reference')
    module.expect(sys.stdin.isatty() and sys.stderr.isatty(),message='Current-input confirmation requires a real interactive terminal.')
    confirmed=None;coverage='portable-cli:'+str(uuid.uuid4())
    def attest(challenge):
        nonlocal confirmed
        basis={k:v for k,v in challenge.items() if k not in {'phase','remaining_ms'}}
        if confirmed is None:
            module.expect(challenge.get('phase')=='initial',message='Initial confirmation required.')
            print('Confirm this is still your current request, including dates and outputs:\n'+module.canonical(challenge['saved_request']),file=sys.stderr)
            expected='CONFIRM '+challenge['selected_request_ref']['id']
            print('Type '+expected+' to confirm; this does not authorize an external action:',file=sys.stderr)
            module.expect(input().strip()==expected,message='Current request was not confirmed.')
            confirmed=basis
        module.expect(basis==confirmed,message='Current request changed during confirmation.')
        return {'challenge_sha256':module.digest(challenge),'current_input_confirmed':True,'coverage_revision':coverage}
    return {'adapter_id':'portable-cli:'+reference,'source_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'coverage':'portable_explicit','attest':attest}


def exit_code(result,request=None):
    code=(result.get('error') or {}).get('code')
    if result.get('commit_state')=='unknown':return 9
    if result.get('ok'):
        if (request or {}).get('wait_for')=='follow_up' and any(w.get('code')=='FOLLOW_UP_FAILED' for w in result.get('warnings',[])):return 8
        return 0
    if code in {'STORAGE_BUSY','UNSAFE_COPY_MODE','STORAGE_PROFILE_MISMATCH','UNSUPPORTED_STORAGE_LOCATION'}:return 2
    if code=='UNSUPPORTED_VERSION':return 5
    return 6


READING_FIRST=('ok','status','error')
DATA_FIRST=('required','required_view','budget_note')


def reading_order(value):
    """7.7.1: a reply in the order the AI reads it, what matters first: ok, status and error, then data with the
    rules that always apply (required) and the notes about them, then everything else in the canonical sorted order.
    A host that cuts a long reply keeps the rules. Only the order of keys changes: the content, and every digest
    (canonical() stays sorted), are the same."""
    def ordered(v):
        if isinstance(v,dict):return {k:ordered(v[k]) for k in sorted(v)}
        if isinstance(v,list):return [ordered(x) for x in v]
        return v
    if not isinstance(value,dict):return ordered(value)
    out={key:ordered(value[key]) for key in READING_FIRST if key in value}
    data=value.get('data')
    if isinstance(data,dict):
        inner={key:ordered(data[key]) for key in DATA_FIRST if key in data}
        inner.update((key,ordered(data[key])) for key in sorted(data) if key not in inner)
        out['data']=inner
    elif 'data' in value:out['data']=ordered(data)
    out.update((key,ordered(value[key])) for key in sorted(value) if key not in out)
    return out


def serialize(module,result):
    try:return json.dumps(reading_order(result),ensure_ascii=False,separators=(',',':'),allow_nan=False)
    except (TypeError,ValueError,UnicodeError):
        # Preserve authenticated effect evidence even when optional transport data
        # cannot be serialized. Never convert a partial transport failure to success.
        def safe_fields(value, keys):
            out={}
            if not isinstance(value,dict):return out
            for key in keys:
                if key in value:
                    try:module.canonical(value[key])
                    except (TypeError,ValueError,UnicodeError):continue
                    out[key]=value[key]
            return out
        essential=safe_fields(result, ('api_version','request_id','project_id','store_epoch','operation_id',
            'commit_state','durable_committed','continuity_committed','retry_safe','same_request_retry_safe',
            'receipt_id','replayed','notice_persisted','notice_imported'))
        saved=safe_fields(result.get('data'), ('persisted_receipt','persisted_operation_result','receipt_id',
            'active_request_ref','task_run_id','context_generation','completion_state','historical_operation_only'))
        saved.update(mutation_ready=False,external_action_authorized=False)
        essential.update(ok=False,status='transport_follow_up_failed',data=saved,
            error={'code':'FOLLOW_UP_FAILED','message':'Optional response serialization failed. Inspect the exact receipt.',
                   'retry_action':'inspect_same_operation','details':{}},warnings=[],metrics={},
            follow_up=safe_fields(result.get('follow_up'), ('job_ids','has_more','worker_state','unresolved_claims')))
        return json.dumps(essential,ensure_ascii=True,sort_keys=True,separators=(',',':'))


def cli(legacy,argv):
    module=core_module(legacy)
    parser=argparse.ArgumentParser(description='Project Memory transactional JSON interface (API 1 and API 2)')
    parser.add_argument('db_path');parser.add_argument('operation',choices=sorted(set(module.OP_FIELDS) | module.API2_OPS))
    parser.add_argument('--request-json');parser.add_argument('--json',action='store_true')
    group=parser.add_mutually_exclusive_group();group.add_argument('--direct-io',dest='direct_io',action='store_true');group.add_argument('--no-direct-io',dest='direct_io',action='store_false');parser.set_defaults(direct_io=None)
    parser.add_argument('--once',action='store_true',default=None);parser.add_argument('--max-jobs',type=int)
    parser.add_argument('--confirm-approval',metavar='REFERENCE',help='Interactive human approval reference; requires a terminal confirmation.')
    parser.add_argument('--confirm-current-input',metavar='REFERENCE',help='Interactive confirmation of the saved request; requires a terminal and a JSON request file.')
    args=parser.parse_args(argv);request={};attestor=None;capabilities={}
    try:
        if args.request_json:
            raw=sys.stdin.buffer.read(module.MAX_REQUEST+1) if args.request_json=='-' else Path(args.request_json).read_bytes()
            request=module.strict_loads(raw)
        else:
            module.expect(args.operation in {'discover','status'},message='This operation requires --request-json with explicit identity and operation ID.')
            request={'api_version':1,'request_id':str(uuid.uuid4())}
        for field,value in [('once',args.once),('max_jobs',args.max_jobs)]:
            if value is not None:
                module.expect(field not in request or request[field]==value,message='CLI option and request JSON disagree.');request[field]=value
        if args.confirm_current_input:
            module.expect(args.operation in {'resume_task','prepare_context','request_complete'},message='Current-input confirmation applies only to recovery, context or completion.')
            capabilities['recovery_input_attestor']=portable_confirmation(module,args.confirm_current_input)
        if args.confirm_approval:
            module.expect(sys.stdin.isatty() and sys.stderr.isatty(),message='Approval requires an interactive human terminal; model-supplied text cannot attest itself.')
            if request.get('api_version') == 1:
                request=module.Core(legacy,args.db_path,args.direct_io).validate_request(args.operation,request)
            else:
                module.expect(type(request.get('api_version')) is int and request['api_version']==2,message='Unsupported API version.')
                module.uuid_field(request.get('operation_id'),'operation_id')
            module.expect(args.operation in {'commit_memory','promote_task_checkpoint'},message='Approval is only used for source commits or promotion.')
            print('Review this exact request before approving:\n'+module.canonical(legacy.redact_value(request)),file=sys.stderr)
            print('Type APPROVE '+request['operation_id']+' to authorize this exact change:',file=sys.stderr)
            answer=input().strip();module.expect(answer=='APPROVE '+request['operation_id'],message='Approval was not confirmed.')
            import getpass
            approval={'approved':True,'actor':getpass.getuser(),'source_ref':args.confirm_approval,'method':'interactive_cli_confirmation'}
            attestor=lambda mutation,actor:copy.deepcopy(approval)
        result=invoke(legacy,args.db_path,args.operation,request,direct_io=args.direct_io,approval_attestor=attestor,adapter_capabilities=capabilities)
    except (module.PMError,OSError,ValueError,TypeError) as error:
        result={'api_version':request.get('api_version',1),'request_id':request.get('request_id'),'ok':False,'status':'validation_error','project_id':request.get('project_id'),'store_epoch':request.get('store_epoch'),
                'data':{},'error':{'code':getattr(error,'code','VALIDATION_ERROR'),'message':legacy.redact_text(str(error))[:300],'retry_action':'correct_request','details':{}},'warnings':[],'metrics':{}}
        if args.operation in module.MUTATIONS:result.update(operation_id=request.get('operation_id'),commit_state='not_committed',durable_committed=False,continuity_committed=False,retry_safe=True,same_request_retry_safe=None,receipt_id=None,replayed=False,follow_up={})
    print(serialize(module,result));return exit_code(result,request)


def terminal_search(module,core,meta,args):
    """Read-only recall from a terminal: the same API-2 search_memory, scoped to the
    discovered worktree containing the current directory. No task, capture, form or write."""
    # Read the worktree list exactly as metadata is read above: schema8 observer only.
    core._supported_durable_schema=8;core._supported_continuity_schema=3;core._writer_protocol=2
    try:
        with core.connection(maintenance=True) as conn:
            rows=[dict(row) for row in conn.execute('SELECT * FROM pm_worktrees WHERE active=1')]
    finally:
        for field in ('_supported_durable_schema','_supported_continuity_schema','_writer_protocol'):core.__dict__.pop(field,None)
    here=Path.cwd().resolve()
    inside=[row for row in rows if here==Path(row['canonical_root']) or Path(row['canonical_root']) in here.parents]
    chosen=max(inside,key=lambda row:len(row['canonical_root'])) if inside else (rows[0] if len(rows)==1 else None)
    if chosen is None:
        return {'api_version':2,'request_id':str(uuid.uuid4()),'ok':False,'status':'validation_error',
            'project_id':meta.get('pm_project_id'),'store_epoch':meta.get('pm_store_epoch'),'data':{},
            'error':{'code':'SCOPE_MISMATCH','message':'Run search from inside the project folder, or call search_memory with an explicit worktree.',
                     'retry_action':'run_inside_project_or_use_typed_api2','details':{}},'warnings':[],'metrics':{}}
    host=os.environ.get('PROJECT_MEMORY_HOST')
    session=os.environ.get('PROJECT_MEMORY_HOST_SESSION_ID') or os.environ.get('CODEX_THREAD_ID')
    request={'api_version':2,'request_id':str(uuid.uuid4()),'project_id':meta.get('pm_project_id'),
        'store_epoch':meta.get('pm_store_epoch'),'host_session_key':host+':'+session if host and session else 'cli:terminal',
        'agent_id':os.environ.get('PROJECT_MEMORY_AGENT_ID') or 'root','worktree_id':chosen['worktree_id'],
        'expected_worktree_sha256':core._worktree_fingerprint(chosen),'query':args.query,
        'max_records':max(0,min(50,int(getattr(args,'limit',None) or 20)))}
    return core.execute('search_memory',request)


def legacy_dispatch(legacy,args):
    if not Path(args.db_path).is_file():return None
    module=core_module(legacy);core=module.Core(legacy,args.db_path,getattr(args,'direct_io',None))
    # Read schema8 metadata through the new adapter; no writer is invoked here.
    core._supported_durable_schema=8;core._supported_continuity_schema=3;core._writer_protocol=2
    try:
        with core.connection(maintenance=True) as conn:meta=module.metadata(conn)
    except module.PMError as error:
        result=core.execute('discover',{'api_version':1,'request_id':str(uuid.uuid4())});args._execution_result=result;return result
    for field in ('_supported_durable_schema','_supported_continuity_schema','_writer_protocol'):core.__dict__.pop(field,None)
    if int(meta.get('schema_version',0))<7 and not meta.get('pm_min_writer_version'):return None
    if int(meta.get('schema_version',0))>=8:
        command=args.command
        reads={'boot','version','stats','healthcheck','continuity_status','check_files','snapshot','files','adapter_status'}
        if command in reads:
            result=core.execute('status',{'api_version':2,'request_id':str(uuid.uuid4())})
            result['data']['legacy_inspection_only']=True
            result['data']['mutation_ready']=False
        elif command=='search':
            result=terminal_search(module,core,meta,args)
        elif command=='checkpoint':
            path=getattr(args,'from_json',None)
            payload=module.strict_loads(Path(path).read_bytes()) if path else {}
            host=getattr(args,'host',None) or os.environ.get('PROJECT_MEMORY_HOST')
            session=getattr(args,'host_session_id',None) or os.environ.get('PROJECT_MEMORY_HOST_SESSION_ID') or os.environ.get('CODEX_THREAD_ID')
            request={'api_version':2,'request_id':str(uuid.uuid4()),'project_id':meta.get('pm_project_id'),
                'store_epoch':meta.get('pm_store_epoch'),'host_session_key':host+':'+session if host and session else None,
                'agent_id':getattr(args,'agent_id',None) or os.environ.get('PROJECT_MEMORY_AGENT_ID') or 'root',
                'task_run_id':os.environ.get('PROJECT_MEMORY_TASK_RUN_ID'),
                'context_generation':int(os.environ.get('PROJECT_MEMORY_CONTEXT_GENERATION','-1')),
                'operation_id':os.environ.get('PROJECT_MEMORY_OPERATION_ID'),'payload':payload,
                'active_request_ref':payload.get('active_request_ref'),'trigger':getattr(args,'trigger',None) or 'manual'}
            if os.environ.get('PROJECT_MEMORY_CHECKPOINT_REQUEST_ID'):
                request['checkpoint_request_id']=os.environ['PROJECT_MEMORY_CHECKPOINT_REQUEST_ID']
            result=core.execute('checkpoint_task',request)
        else:
            result={'api_version':2,'request_id':str(uuid.uuid4()),'ok':False,'status':'legacy_intent_unbound',
                'project_id':meta.get('pm_project_id'),'store_epoch':meta.get('pm_store_epoch'),
                'data':{'mutation_ready':False,'legacy_inspection_only':False},
                'error':{'code':'LEGACY_INTENT_UNBOUND','message':'Use the typed API-2 operation with the current request and exact operation identity.',
                         'retry_action':'use_typed_api2','details':{}},'warnings':[],'metrics':{},
                'commit_state':'not_committed','durable_committed':False,'continuity_committed':False,
                'retry_safe':True,'same_request_retry_safe':False,'receipt_id':None,'follow_up':{}}
        args._execution_result=result;return result
    command=args.command
    request={'api_version':1,'request_id':str(uuid.uuid4()),'project_id':meta.get('pm_project_id'),'store_epoch':meta.get('pm_store_epoch')}
    host=getattr(args,'host',None) or os.environ.get('PROJECT_MEMORY_HOST')
    session=getattr(args,'host_session_id',None) or os.environ.get('PROJECT_MEMORY_HOST_SESSION_ID') or os.environ.get('CODEX_THREAD_ID') or os.environ.get('CODEX_SESSION_ID')
    if host and session:request['host_session_key']=host+':'+session
    elif getattr(args,'host_session_key',None):request['host_session_key']=args.host_session_key
    request['agent_id']=getattr(args,'agent_id',None) or os.environ.get('PROJECT_MEMORY_AGENT_ID') or 'root'
    for field,environment in [('task_run_id','PROJECT_MEMORY_TASK_RUN_ID'),('context_generation','PROJECT_MEMORY_CONTEXT_GENERATION'),('context_id','PROJECT_MEMORY_CONTEXT_ID'),('operation_id','PROJECT_MEMORY_OPERATION_ID'),('task_fence','PROJECT_MEMORY_TASK_FENCE')]:
        value=getattr(args,field,None)
        if value is None:value=os.environ.get(environment)
        if value is not None:request[field]=int(value) if field in {'context_generation','task_fence'} else value
    reads={'boot','version','stats','healthcheck','continuity_status','check_files','snapshot','files','adapter_status'}
    if command in reads:
        result=core.execute('status',{'api_version':1,'request_id':request['request_id']})
        result['data']['legacy_adapter_note']='INDEX/CURRENT are navigation and provisional hints. Bind a task and prepare_context for complete operative knowledge.'
        result['data']['task_identity_required']=not request.get('task_run_id')
        args._execution_result=result;return result
    mapping={'new_session':'task_open','end_session':'task_close','search':'prepare_context','resume':'resume_task',
             'checkpoint':'checkpoint_task','rebind_checkpoint':'rebind_task_checkpoint','promote_checkpoint':'promote_task_checkpoint',
             'upsert_task':'commit_memory','upsert_decision':'commit_memory','upsert_artifact':'commit_memory','add_step':'commit_memory',
             'compaction_event':'context_reset','upgrade':'migrate_project','migrate':'migrate_project','store_vectors':'import_ferry',
             'refresh_index':'maintenance','rebuild_index':'maintenance','reindex_fts':'maintenance','set_index_policy':'maintenance','set_index_snapshot':'maintenance'}
    operation=mapping.get(command,'maintenance')
    if operation=='commit_memory':
        kind={'upsert_task':'task','upsert_decision':'decision','upsert_artifact':'artifact','add_step':'step'}[command]
        content={key:getattr(args,key) for key in ('summary','details','type','rationale','path','description','tags') if getattr(args,key,None) is not None and key in module.CONTENT_FIELDS[kind]}
        if kind=='decision':content['body']=getattr(args,'summary',None)
        if kind=='step' and getattr(args,'files',None):content['files_changed']=[p.strip() for p in args.files.split(',') if p.strip()]
        expected=getattr(args,'expected_version',None)
        mutation={'action':'create' if expected==0 else 'update','kind':kind,'id':getattr(args,'id',None),'expected_version':expected,'content':content}
        if getattr(args,'status',None):mutation['status']=args.status
        request['mutations']=[mutation]
    elif operation=='prepare_context':request.update(query=getattr(args,'query',None) or 'Resume current task',max_records=min(100,getattr(args,'limit',24) or 24))
    elif operation=='task_open':request.update(task_id=getattr(args,'task_id',None),objective=getattr(args,'summary',None) or 'Legacy session adapter',worktree_id=getattr(args,'worktree_id',None) or 'WT-main')
    elif operation in {'checkpoint_task','promote_task_checkpoint'}:
        path=getattr(args,'from_json',None)
        if path:request['payload' if operation=='checkpoint_task' else 'items']=module.strict_loads(Path(path).read_bytes())
        if operation=='promote_task_checkpoint':request['checkpoint_id']=getattr(args,'checkpoint_id',None)
    elif operation=='rebind_task_checkpoint':request.update(checkpoint_id=getattr(args,'checkpoint_id',None),confirmed=bool(getattr(args,'confirm',False)))
    elif operation=='context_reset':request.update(reason='compaction',previous_context_generation=request.get('context_generation'))
    elif operation=='migrate_project':request.update(confirmed=bool(getattr(args,'confirm',False)),quiesced=bool(getattr(args,'confirm',False)))
    elif operation=='import_ferry':request.update(path=getattr(args,'from_json',None),confirmed=bool(getattr(args,'confirm',False)))
    elif operation=='maintenance':request.update(action={'refresh_index':'refresh_index','rebuild_index':'refresh_index','reindex_fts':'reindex_fts','set_index_policy':'index_policy','set_index_snapshot':'index_snapshot'}.get(command,command),confirmed=bool(getattr(args,'confirm',False)))
    # Fields meaningful only to source mutation are never silently injected into other operations.
    allowed=module.COMMON|module.OP_FIELDS[operation];request={k:v for k,v in request.items() if k in allowed}
    result=core.execute(operation,request)
    if not result['ok']:result['warnings'].append({'code':'LEGACY_ADAPTER','message':'Schema 7 requires explicit task/context/version/operation identity. Use the matching 6.1 JSON operation.'})
    args._execution_result=result;return result
