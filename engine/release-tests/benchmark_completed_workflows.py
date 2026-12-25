#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Paired completed workflows; all attempts and exact outcome checks are retained."""
from __future__ import annotations
import argparse, contextlib, hashlib, io, itertools, json, math, multiprocessing, os
import platform, shutil, sqlite3, statistics, struct, sys, tempfile, time, traceback, uuid
from pathlib import Path
import benchmark_memory as legacy_benchmark

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ('corpus','clients','condition','profile','provider_mode','history_mode')
sha = legacy_benchmark.sha
load = legacy_benchmark.load
encoded = legacy_benchmark.encoded


def retryable_candidate(operation,response,operation_id=None):
    """Only proven rollback, safe observation or an identical receipt replay."""
    code=(response.get('error') or {}).get('code')
    if response.get('ok') or operation=='jobs_run' or code not in {'STORAGE_BUSY','COMMIT_UNKNOWN','FOLLOW_UP_FAILED'}:return False
    if code=='STORAGE_BUSY' and operation in {'discover','status','jobs_status','operation_status','prepare_context','memory_changes','resume_task'}:return True
    if code=='STORAGE_BUSY' and response.get('retry_safe') is True and response.get('commit_state')=='not_committed' and response.get('durable_committed') is False and response.get('continuity_committed') is False:return True
    return bool(operation_id and response.get('receipt_id') and response.get('same_request_retry_safe') is True and response.get('commit_state') in {'committed','unknown'})


def receipt_complete(response,receipt_id,job_ids,provider_mode):
    data=response.get('data') or {};jobs=data.get('jobs',[])
    return bool(response.get('ok') and data.get('has_more') is False and len(jobs)==len(job_ids) and
                {j['job_id'] for j in jobs}==set(job_ids) and all(j['receipt_id']==receipt_id and (
                    j['state'] in {'succeeded','obsolete'} or provider_mode=='disabled' and j['kind']=='embedding' and j['state']=='blocked') for j in jobs))


def projection_completion_hint(job):
    """Scheduling hint only; the core must prove the actual publication afresh."""
    if job.get('kind')!='projection_refresh' or job.get('state')!='retry_wait':return False
    try:result=job.get('result') or json.loads(job.get('result_json') or '{}')
    except (ValueError,TypeError):return False
    return isinstance(result,dict) and result.get('reason')=='projection_snapshot_changed'


def drain_receipt(op,receipt_id,job_ids,provider_mode,*,clock=time.monotonic,sleep=time.sleep,wall_ms=lambda:int(time.time()*1000),poll_base=.025,poll_cap=.4):
    """Drain for 30s, then spend the existing 5s final-observation budget once.

    A poll timeout cannot discard a subsequently verified complete receipt.
    Pending work or a semantic refusal cannot be relabelled as completion.
    """
    deadline=clock()+30;unchanged=0;previous=None;workers=[];stop_error=None;needs_observation=True;state=None
    for attempt in range(100):
        if clock()>=deadline:break
        if needs_observation:
            state=op('follow_up_status','jobs_status',receipt_id=receipt_id,include_completed=True,limit=100,_pending=True,_deadline=deadline)
            if not state.get('ok'):
                if (state.get('error') or {}).get('code')!='STORAGE_BUSY':stop_error=state.get('error')
                break
            needs_observation=False
        if receipt_complete(state,receipt_id,job_ids,provider_mode):break
        jobs=state['data']['jobs']
        if clock()>=deadline or any(j['state'] in {'failed','cancelled'} for j in jobs):break
        signature=[(j['job_id'],j['state'],j['attempts'],j['claim_generation']) for j in jobs]
        unchanged=unchanged+1 if signature==previous else 0;previous=signature
        now=wall_ms()
        if any(projection_completion_hint(j) or j['state']=='queued' or j['state']=='retry_wait' and j['available_at_ms']<=now or j['state']=='running' and j['claim_expires_at_ms']<=now for j in jobs):
            worker=op('follow_up','jobs_run',receipt_id=receipt_id,max_jobs=min(32,len(job_ids)),_pending=True,_deadline=deadline)
            workers.append({k:worker.get(k) for k in ('ok','error','commit_state','durable_committed','continuity_committed','retry_safe','same_request_retry_safe','data')})
            if not worker.get('ok') and (worker.get('error') or {}).get('code') not in {'STORAGE_BUSY','FOLLOW_UP_FAILED','COMMIT_UNKNOWN'}:
                stop_error=worker.get('error');break
            if not worker.get('ok'):
                # Reobserve every error before any subsequent drain.
                needs_observation=True
            else:
                # Successful worker outcomes already identify committed progress.
                # Reuse it only for scheduling; final completion always reads storage.
                observed={job['job_id']:job for job in jobs}
                progress=(worker.get('data') or {}).get('processed',[])
                if not progress and (worker.get('data') or {}).get('stop_reason')=='no_due_job':
                    # A different worker may have claimed/completed these jobs.
                    # An empty successful drain is not a refreshed job snapshot.
                    needs_observation=True
                for item in progress:
                    if item.get('job_id') in observed and item.get('state') in {'succeeded','obsolete','cancelled','failed','blocked','retry_wait'}:
                        observed[item['job_id']].update(item)
                    else:needs_observation=True
        else:
            # A running or not-yet-due job can finish elsewhere while we wait.
            # Reobserve after the existing bounded backoff, not only at t=30.
            # This snapshot is for scheduling; the one final stored read remains
            # mandatory even after a complete interim observation.
            needs_observation=True
        if not needs_observation and receipt_complete(state,receipt_id,job_ids,provider_mode):break
        sleep(min(poll_base*2**min(unchanged,6),poll_cap,max(0,deadline-clock())))
    final=op('final_receipt_jobs','jobs_status',receipt_id=receipt_id,include_completed=True,limit=100,_pending=True,_deadline=clock()+5)
    return {'follow_up_complete':stop_error is None and receipt_complete(final,receipt_id,job_ids,provider_mode),
            'worker_outcomes':workers,'stop_error':stop_error,
            'final_job_state_evidence':{'observed_at_ms':wall_ms(),'ok':final['ok'],'data':final.get('data'),'error':final.get('error')}}


def host_observation():
    return {'at_unix_ms':int(time.time()*1000),'cpu_count':os.cpu_count(),
            'load_average':list(os.getloadavg()) if hasattr(os,'getloadavg') else None}


def vectors(texts):
    return [[struct.unpack('<I',hashlib.sha256(text.encode()).digest()[i:i+4])[0]/4294967296 for i in (0,4,8)] for text in texts]


def overlays():
    return [{'id':f'HIST-{i:03}','status':'accepted' if i<6 else 'proposed' if i<8 else 'superseded' if i<10 else 'rejected',
             'summary':f'HISTORY-{i:02} branch-specific complete policy',
             'body':f'History rule {i}: retain the exact decision, source version, and review evidence. '+'Unicode Ω 日本語. '*25,
             'branch':f'refs/heads/lane-{i%6}'} for i in range(12)]


def snapshot(helper, project, folder):
    memory=project/'project_memory'
    helper._sqlite_snapshot(str(memory/'memory.sqlite'),str(folder/'memory.sqlite'))
    helper._sqlite_snapshot(str(memory/'runtime/continuity.sqlite'),str(folder/'continuity.sqlite'))
    shutil.copy2(memory/'config.yaml',folder/'config.yaml')
    if (memory/'INDEX.md').exists():shutil.copy2(memory/'INDEX.md',folder/'INDEX.md')


def templates(base,candidate,project,size,seed,profile,history):
    baseline,new=legacy_benchmark.prepare_templates(base,candidate,project,size,seed,profile)
    helper=load('r2_fixture_helper',candidate/'codex-skills-folder/project-memory/scripts/memory_db.py')
    module=load('r2_fixture_core',candidate/'codex-skills-folder/project-memory/scripts/memory_v61.py')
    core=module.Core(helper,str(project/'project_memory/memory.sqlite'),direct_io=profile=='local-direct')
    def call(operation,**values):
        response=core.execute(operation,{'api_version':1,'request_id':str(uuid.uuid4()),'deadline_ms':30000,**identity,**values})
        if not response['ok']:raise RuntimeError(response)
        return response
    found=core.execute('discover',{'api_version':1,'request_id':str(uuid.uuid4())})
    identity={k:found[k] for k in ('project_id','store_epoch')}
    identity.update(host_session_key='benchmark:r2-seed',agent_id='root')
    opened=call('task_open',operation_id=str(uuid.uuid4()),task_id='R2-SEED',worktree_id='WT-main',objective='Prepare disposable benchmark fixture')
    identity.update(task_run_id=opened['data']['task_run_id'],context_generation=opened['data']['context_generation'])
    if history=='scoped':
        for i in range(6):
            checkout=project/f'checkout-{i}';checkout.mkdir(exist_ok=True)
            call('register_worktree',operation_id=str(uuid.uuid4()),confirmed=True,worktree_id=f'WT-{i}',canonical_root=str(checkout),branch_ref=f'refs/heads/lane-{i}')
        core.approval_attestor=lambda mutation,actor:{'approved':True,'actor':'disposable fixture','source_ref':'fixture:predeclared-overlay'}
        prepared=call('prepare_context',query='seed overlay',budget={'max_bytes':262144})
        mutations=[]
        for i,row in enumerate(overlays()):
            scope={'project_id':identity['project_id'],'level':'branch','worktree_id':f'WT-{i%6}','branch_ref':row['branch'],'path_prefixes':['src'],'topic_keys':['queue']}
            mutations.append({'action':'create','kind':'decision','id':row['id'],'expected_version':0,'scope':scope,'status':row['status'],
                              'content':{'summary':row['summary'],'body':row['body'],'rationale':row['body']}})
        call('commit_memory',operation_id=str(uuid.uuid4()),context_id=prepared['data']['context_id'],mutations=mutations)
        prepared=call('prepare_context',query='seed retired history',budget={'max_bytes':262144})
        call('commit_memory',operation_id=str(uuid.uuid4()),context_id=prepared['data']['context_id'],mutations=[{'action':'delete','kind':'decision','id':f'HIST-{i:03}','expected_version':1,'reason':'Predeclared tombstone fixture'} for i in (10,11)])
        old=load('r2_baseline_fixture',base/'codex-skills-folder/project-memory/scripts/memory_db.py')
        with contextlib.closing(sqlite3.connect(baseline/'memory.sqlite')) as connection:
            connection.row_factory=sqlite3.Row
            for row in overlays():
                connection.execute('INSERT INTO decisions(decision_id,status,summary,rationale,tags) VALUES(?,?,?,?,?)',
                                   (row['id'],row['status'],row['summary'],row['body'],'scope:'+row['branch']+',path:src,topic:queue'))
            for row in old._fts_rows_for(connection,'decisions'):
                old._fts_upsert(connection,'decisions',row['rid'],row['summary'],row['details'],row['tags'],dict(row).get('extra',''))
            connection.commit()
    call('jobs_run',max_jobs=1000)
    snapshot(helper,project,new)
    return {'baseline':baseline,'candidate':new}


def restore(project,template,provider):
    legacy_benchmark.restore_fixture(project,template)
    for i in range(6):(project/f'checkout-{i}').mkdir(exist_ok=True)
    if (template/'INDEX.md').exists():shutil.copy2(template/'INDEX.md',project/'project_memory/INDEX.md')
    if provider=='enabled':
        path=project/'project_memory/config.yaml';path.write_text(path.read_text().replace('mode: off','mode: auto',1))


def runtime(connection):
    return {key:connection.execute('PRAGMA '+key).fetchone()[0] for key in ('journal_mode','synchronous','busy_timeout','page_size')}


def runtime_sources(root):
    return {name:sha(root/'codex-skills-folder/project-memory/scripts'/name) for name in
            ('memory_db.py','memory_v61.py','memory_v61_schema.py','memory_v61_adapter.py','memory_v61_hook.py')}


def semantic(client,repetition):
    return {'objective':f'Finish lane {client} without dropping accepted rules',
            'current_subtask':f'Review ten saved records in run {repetition}',
            'last_completed':'Ten exact task sources saved with enabled follow-up completed',
            'exact_next_action':f'Read WRITE-{client}-{repetition}-9 and review its status',
            'user_constraints':['Preserve the full policy wording and the explicit checkpoint owner'],
            'evidence':[f'fixture:completed-source-batch:{client}:{repetition}']}


def client(pipe,barrier,source_root,project,version,profile,client_id,history,provider_mode):
    project=Path(project);source_root=Path(source_root);direct=profile=='local-direct';db=str(project/'project_memory/memory.sqlite')
    os.environ['MEMORY_DIRECT_IO']='1' if direct else '0';os.environ['PYTHONDONTWRITEBYTECODE']='1'
    try:
        helper=load('workflow_helper',source_root/'codex-skills-folder/project-memory/scripts/memory_db.py')
        module=load('workflow_core',source_root/'codex-skills-folder/project-memory/scripts/memory_v61.py') if version=='candidate' else None
        helper.probe_endpoint=lambda *args,**kwargs:{'reachable':True,'model_present':True,'fixture':'deterministic text-hash vectors'}
        provider_calls=[]
        def provider(texts,*args,**kwargs):
            provider_calls.append({'input_sha256':[hashlib.sha256(x.encode()).hexdigest() for x in texts]})
            return vectors(texts)
        helper.embed_texts=provider
        settings={};storage=helper._storage_connection
        def observed_storage(path,direct_io,timeout,read_only=False):
            connection,metadata=storage(path,direct_io,timeout,read_only=read_only)
            plane='continuity' if str(path).endswith('continuity.sqlite') else 'durable'
            settings['legacy:'+plane+(':read' if read_only else ':write')]=runtime(connection)
            return connection,metadata
        helper._storage_connection=observed_storage
        pipe.send({'ready':True})
        while True:
            command=pipe.recv()
            if command is None:break
            repetition=command['repetition'];provider_calls.clear();settings.clear();traces=[];failures=[];identity={}
            expected_semantic=semantic(client_id,repetition);owner=f'benchmark:chat-{client_id}'
            result={'client':client_id,'repetition':repetition,'version':version,'completed':False,'failures':failures,'traces':traces,'attempt_failures':[],
                    'required_expected':21 if history=='scoped' else 20,'required_matched':0,'source_expected':10,'source_observed':0,'source_exact_matches':0,
                    'stale_commits':0,'duplicate_source_effects':0,'cross_owner_checkpoint_links':0,'semantic_recovery_exact':False,'required_content_evidence':[],'worker_claim_trace':[]}
            def check_rule(rid,summary,rule,actual_summary,actual_rule):
                expected=hashlib.sha256(encoded({'summary':summary,'rule':rule})).hexdigest()
                actual=hashlib.sha256(encoded({'summary':actual_summary,'rule':actual_rule})).hexdigest()
                result['required_content_evidence'].append({'id':rid,'expected_sha256':expected,'returned_sha256':actual})
                result['required_matched']+=int(expected==actual)
            core=module.Core(helper,db,direct_io=direct,provider=provider) if module else None
            if core:
                connection_factory=core.connection
                @contextlib.contextmanager
                def observed_connection(*args,**kwargs):
                    with connection_factory(*args,**kwargs) as connection:
                        label='core:'+kwargs.get('plane','durable')+(':semantic' if kwargs.get('semantic') else ':write' if kwargs.get('write') else ':read')
                        settings[label]=runtime(connection)
                        yield connection
                core.connection=observed_connection
            def measured(label,func,allow_failure=False):
                start=time.perf_counter();value=func();wire=encoded(value)
                traces.append({'workload':label,'elapsed_ms':(time.perf_counter()-start)*1000,'response_bytes':len(wire),
                               'response_sha256':hashlib.sha256(wire).hexdigest(),'ok':not isinstance(value,dict) or value.get('ok',True)})
                if isinstance(value,dict) and isinstance(value.get('metrics'),dict):
                    traces[-1]['reported_metrics']=value['metrics']
                if isinstance(value,dict) and value.get('ok') is False:
                    failure={'workload':label,'error':value.get('error',value),
                             'outcome':{k:value.get(k) for k in ('commit_state','durable_committed','continuity_committed','retry_safe','same_request_retry_safe','receipt_id')}}
                    result['attempt_failures'].append(failure)
                    if not allow_failure:
                        failures.append(failure);raise RuntimeError('Workflow operation refused: '+label)
                return value
            def op(label,name,_pending=False,_deadline=None,**values):
                request={'api_version':1,'request_id':str(uuid.uuid4()),**identity,**values}
                deadline=min(time.monotonic()+30,_deadline) if _deadline is not None else time.monotonic()+30
                attempts=0
                while True:
                    request['deadline_ms']=max(1,min(30000,int((deadline-time.monotonic())*1000)))
                    value=measured(label,lambda:core.execute(name,request),allow_failure=True)
                    # Diagnostic telemetry is kept separately from returned
                    # response bytes. Its collection is still inside task timing.
                    result['worker_claim_trace'].extend(dict(item,invocation=name,workload=label) for item in core.last_worker_trace)
                    if name=='commit_memory':
                        result['source_operation_id']=request['operation_id']
                        result['source_task_run_id']=request['task_run_id']
                        result['source_operation_evidence']={key:request.get(key) for key in (
                            'operation_id','task_run_id','host_session_key','agent_id','mutations')}
                        if value.get('follow_up',{}).get('worker_result'):
                            result.setdefault('inline_worker_outcomes',[]).append(value['follow_up']['worker_result'])
                        result['source_receipt_id']=value.get('receipt_id')
                        result['source_mutation_outcome']={k:value.get(k) for k in ('commit_state','durable_committed','continuity_committed','retry_safe','same_request_retry_safe','receipt_id')}
                    if value.get('ok') or _pending:return value
                    attempts+=1
                    if attempts>=100 or time.monotonic()>=deadline or not retryable_candidate(name,value,request.get('operation_id')):
                        failures.append(result['attempt_failures'][-1]);raise RuntimeError('Workflow operation refused: '+label)
                    time.sleep(min(.01*attempts,.1,max(0,deadline-time.monotonic())))
            def old(label,args):
                def run():
                    output=io.StringIO();errors=io.StringIO();ns=helper.build_parser().parse_args([db,*args]);ns.direct_io=direct
                    retries=[];deadline=time.monotonic()+30
                    while True:
                        try:
                            with contextlib.redirect_stdout(output),contextlib.redirect_stderr(errors):value=helper.execute_command(ns)
                            break
                        except SystemExit as error:
                            outcome=getattr(ns,'_execution_result',{})
                            # The frozen helper sets this result before attempting
                            # its writer lock. Only a proven pre-write refusal is retried.
                            if error.code!=2 or outcome.get('commit_state')!='not_committed' or outcome.get('durable_committed') or time.monotonic()>=deadline:raise
                            retries.append({'exit':2,'commit_state':'not_committed'})
                            time.sleep(min(.005*(len(retries)+1),.05))
                    return {'ok':not isinstance(value,dict) or value.get('ok',True),'output':output.getvalue(),'warnings':errors.getvalue(),'retry_attempts':retries}
                return measured(label,run)
            def legacy_identity():return ['--host','benchmark','--host-session-id',f'chat-{client_id}','--agent-id','root']
            barrier.wait(60);started=time.perf_counter()
            try:
                if core:
                    found=op('boot','discover');identity.update({k:found[k] for k in ('project_id','store_epoch')});identity.update(host_session_key=owner,agent_id='root')
                    scope={'project_id':identity['project_id'],'level':'project'};worktree='WT-main'
                    if history=='scoped':
                        worktree=f'WT-{client_id%6}';scope.update(level='branch',worktree_id=worktree,branch_ref=f'refs/heads/lane-{client_id%6}',path_prefixes=['src'],topic_keys=['queue'])
                    opened=op('boot','task_open',operation_id=str(uuid.uuid4()),task_id=f'BENCH-{client_id}',worktree_id=worktree,objective=expected_semantic['objective'],scope=scope)
                    identity.update(task_run_id=opened['data']['task_run_id'],context_generation=opened['data']['context_generation'])
                    prepared=op('required_and_evidence','prepare_context',query='file-1.py Lane 1 retry; why retain committed knowledge during vector service failure',intent='conceptual',
                                exact_refs=[{'kind':'step','id':'STEP-00001'},{'kind':'artifact','id':'ART-00001'}],budget={'max_bytes':262144})
                    full={item['id']:item['content'] for item in prepared['data']['required']}
                    for i in range(20):
                        content=full.get(f'DEC-{i:05}',{})
                        check_rule(f'DEC-{i:05}',f'POLICY-{i:02} retain source before enrichment','Required policy text: do not discard committed records.',content.get('summary'),content.get('rationale'))
                    if history=='scoped':
                        rule=overlays()[client_id%6];content=full.get(rule['id'],{})
                        check_rule(rule['id'],rule['summary'],rule['body'],content.get('summary'),content.get('body'))
                    exact={(x['kind'],x['id']) for x in prepared['data'].get('relevant',[])}
                    result['named_evidence_retained']={('step','STEP-00001'),('artifact','ART-00001')}.issubset(exact)
                    op('unchanged_working_set','memory_changes',cursor=prepared['data']['cursor'],context_id=prepared['data']['context_id'],budget={'max_bytes':262144})
                    mutations=[{'action':'create','kind':'task','id':f'WRITE-{client_id}-{repetition}-{i}','expected_version':0,'status':'active','content':{'summary':f'Benchmark source {client_id}/{repetition}/{i}'}} for i in range(10)]
                    saved=op('source_save','commit_memory',operation_id=str(uuid.uuid4()),context_id=prepared['data']['context_id'],mutations=mutations,wait_for='follow_up')
                    own_jobs=set(saved['follow_up']['job_ids']);result['source_job_ids']=sorted(own_jobs)
                    drained=drain_receipt(op,saved['receipt_id'],own_jobs,provider_mode,poll_base=.025 if direct else .1,poll_cap=.4 if direct else 1.0)
                    result.update(drained)
                    if drained['stop_error']:
                        failures.append({'workload':'follow_up','error':drained['stop_error']})
                        raise RuntimeError('Follow-up refused with a semantic error')
                    payload={'payload_version':2,**{k:identity[k] for k in ('project_id','task_run_id','context_generation')},'scope':scope,**expected_semantic,
                             'working_files':[],'provisional_hypotheses':[],'open_questions':[],'active_task_ids':[],'relevant_decision_ids':[],
                             'source_refs':[{'kind':'task','id':m['id'],'version':1} for m in mutations]}
                    checkpoint=op('checkpoint','checkpoint_task',operation_id=str(uuid.uuid4()),payload=payload)
                    reset=op('compaction','context_reset',operation_id=str(uuid.uuid4()),reason='compaction',previous_context_generation=identity['context_generation'])
                    identity['context_generation']=reset['data']['context_generation']
                    recovered=op('recovery','resume_task')
                    result['semantic_recovery_exact']=(recovered['data'].get('checkpoint_id')==checkpoint['data']['checkpoint_id'] and
                        all(recovered['data'].get('payload',{}).get(k)==v for k,v in expected_semantic.items()))
                    result['cross_owner_checkpoint_links']=int(recovered['data'].get('payload',{}).get('task_run_id')!=identity['task_run_id'])
                    op('recovery_baseline','prepare_context',query='POLICY',budget={'max_bytes':262144})
                else:
                    old('boot',['boot','--no-repair-index',*legacy_identity()])
                    rules=old('required_context',['search','POLICY','--in','decisions','--limit','200','--tier','fts'])['output']
                    for i in range(20):
                        line=next((x for x in rules.splitlines() if f'DEC-{i:05}' in x),'')
                        actual_summary,_,actual_rule=line.partition('] ')[2].partition(' -- ')
                        check_rule(f'DEC-{i:05}',f'POLICY-{i:02} retain source before enrichment','Required policy text: do not discard committed records.',actual_summary,actual_rule)
                    if history=='scoped':
                        rule=overlays()[client_id%6];line=next((x for x in rules.splitlines() if rule['id'] in x),'')
                        actual_summary,_,actual_rule=line.partition('] ')[2].partition(' -- ')
                        check_rule(rule['id'],rule['summary'],rule['body'],actual_summary,actual_rule)
                    a=old('exact_evidence',['search','STEP-00001','--limit','2'])['output']
                    b=old('filename_evidence',['search','file-1.py','--in','artifacts','--limit','2'])['output']
                    result['named_evidence_retained']='STEP-00001' in a and 'ART-00001' in b
                    old('working_query',['search','Lane 1 retry vector service failure','--limit','10'])
                    # This single repeated context has no intervening source writes.
                    for i in range(10):
                        old('source_and_follow_up',['upsert_task','--id',f'WRITE-{client_id}-{repetition}-{i}','--status','active','--summary',f'Benchmark source {client_id}/{repetition}/{i}',*legacy_identity()])
                    if provider_mode=='enabled':
                        # The legacy engine has no retryable job queue. Its supported
                        # ferry completes only this caller's still-missing vectors.
                        def pending_exact_vectors():
                            connection=helper.get_observer_conn(db,direct_io=direct)
                            try:
                                return [i for i in range(10) if not connection.execute('SELECT 1 FROM embeddings WHERE kind=? AND ref_id=? AND model=?',
                                    ('tasks',f'WRITE-{client_id}-{repetition}-{i}','deterministic-benchmark')).fetchone()]
                            finally:helper.finish_conn(connection,False)
                        missing=measured('pending_exact_vectors',pending_exact_vectors)
                        if missing:
                            produced=provider([f'Benchmark source {client_id}/{repetition}/{i}' for i in missing])
                            ferry={'model':'deterministic-benchmark','dim':3,'items':[{'kind':'tasks','ref_id':f'WRITE-{client_id}-{repetition}-{i}','vector':vector} for i,vector in zip(missing,produced)]}
                            ferry_path=project/f'vectors-{client_id}.json';ferry_path.write_text(json.dumps(ferry))
                            old('embedding_ferry_completion',['store_vectors','--from-json',str(ferry_path)])
                    payload={'payload_version':1,**{key:[] for key in helper.CHECKPOINT_REQUIRED_LIST_FIELDS},**expected_semantic}
                    path=project/f'checkpoint-{client_id}.json';path.write_text(json.dumps(payload))
                    old('checkpoint',['checkpoint','--from-json',str(path),'--trigger','manual','--idempotency-key',f'checkpoint-{client_id}-{repetition}',*legacy_identity()])
                    old('compaction',['compaction_event','--phase','pre','--trigger','manual','--from-json',str(path),*legacy_identity()])
                    recovered=json.loads(old('recovery',['resume','--format','json','--max-chars','16000',*legacy_identity()])['output'])
                    capsule=recovered.get('capsule','')
                    # The old capsule does not render last_completed. An explicit
                    # full checkpoint read is necessary and is counted in cost.
                    def expand_checkpoint():
                        connection=helper.get_observer_conn(str(project/'project_memory/runtime/continuity.sqlite'),direct_io=direct)
                        try:
                            row=connection.execute('SELECT payload_json FROM checkpoints WHERE checkpoint_id=?',(recovered.get('checkpoint_id'),)).fetchone()
                            return json.loads(row[0]) if row else {}
                        finally:helper.finish_conn(connection,False)
                    expanded=measured('expand_recovered_checkpoint',expand_checkpoint)
                    result['semantic_recovery_exact']=bool(recovered.get('checkpoint_id')) and not recovered.get('semantic_checkpoint_missing') and all(expanded.get(k)==v for k,v in expected_semantic.items())
                    result['follow_up_complete']=True
                    old('recovery_baseline',['search','POLICY','--in','decisions','--limit','200','--tier','fts'])
                # Verification cost is included for both versions. No state is changed.
                connection=helper.get_observer_conn(db,direct_io=direct)
                try:
                    result['sqlite_durable']=runtime(connection)
                    rows=[dict(row) for row in connection.execute('SELECT task_id,status,summary FROM tasks WHERE task_id LIKE ?', (f'WRITE-{client_id}-{repetition}-%',))]
                    result['source_observed']=len(rows)
                    result['source_exact_matches']=sum(row=={'task_id':f'WRITE-{client_id}-{repetition}-{i}','status':'active','summary':f'Benchmark source {client_id}/{repetition}/{i}'} for row in rows for i in range(10))
                    result['duplicate_source_effects']=max(0,len(rows)-10)
                    valid_vectors=0;result['vector_evidence']=[]
                    if provider_mode=='enabled':
                        for i in range(10):
                            rid=f'WRITE-{client_id}-{repetition}-{i}';summary=f'Benchmark source {client_id}/{repetition}/{i}'
                            if core:
                                text=encoded({'kind':'task','content':{'summary':summary}}).decode();identity_now=core._provider_identity()
                                values=connection.execute('SELECT * FROM pm_vectors WHERE kind=? AND record_id=? AND record_version=1',('task',rid)).fetchall()
                                expected_fingerprint=hashlib.sha256(encoded(dict(identity_now,dimension=3))).hexdigest()
                                matching=[v for v in values if v['model_id']==identity_now['model_id'] and v['provider_fingerprint']==expected_fingerprint and v['input_sha256']==hashlib.sha256(text.encode()).hexdigest() and v['dimension']==3 and v['encoding']=='f32le' and v['vector']==struct.pack('<3f',*vectors([text])[0])]
                            else:
                                text=summary
                                values=connection.execute('SELECT * FROM embeddings WHERE kind=? AND ref_id=? AND model=?',('tasks',rid,'deterministic-benchmark')).fetchall()
                                matching=[v for v in values if v['dim']==3 and v['vec']==struct.pack('<3f',*vectors([text])[0])]
                            valid_vectors+=int(len(matching)==1)
                            for vector in matching:
                                result['vector_evidence'].append({'record_id':rid,'record_version':1 if core else None,
                                    'input_sha256':hashlib.sha256(text.encode()).hexdigest(),'vector_sha256':hashlib.sha256(vector['vector'] if core else vector['vec']).hexdigest(),
                                    'model_id':vector['model_id'] if core else vector['model'],'provider_fingerprint':vector['provider_fingerprint'] if core else None,
                                    'model_revision':vector['model_revision'] if core else None,'dimension':vector['dimension'] if core else vector['dim'],
                                    'encoding':vector['encoding'] if core else 'f32le'})
                    result['verified_current_vectors']=valid_vectors
                finally:helper.finish_conn(connection,False)
                continuity=helper.get_observer_conn(str(project/'project_memory/runtime/continuity.sqlite'),direct_io=direct)
                try:
                    result['sqlite_continuity']=runtime(continuity)
                    if not core:
                        row=continuity.execute('SELECT * FROM checkpoints WHERE checkpoint_id=?',(recovered.get('checkpoint_id'),)).fetchone()
                        result['cross_owner_checkpoint_links']=int(not row or (row['host_session_key'],row['agent_id'])!=(owner,'root'))
                        stored=json.loads(row['payload_json']) if row else {}
                        result['semantic_recovery_exact'] &= all(stored.get(k)==v for k,v in expected_semantic.items())
                finally:helper.finish_conn(continuity,False)
                result['completed']=(result['required_matched']==result['required_expected'] and result['source_observed']==result['source_exact_matches']==10 and
                    result['named_evidence_retained'] and result['semantic_recovery_exact'] and result['follow_up_complete'] and result['cross_owner_checkpoint_links']==0 and
                    (provider_mode=='disabled' or result['verified_current_vectors']==10))
                if not result['completed']:failures.append({'workload':'exact_outcome_verification','message':'One or more full content/source/evidence/vector/recovery predicates failed.'})
                result['source_evidence']=rows
                observed_semantic=recovered['data'].get('payload',{}) if core else expanded
                result['recovery_evidence']={'expected':expected_semantic,'observed':{k:observed_semantic.get(k) for k in expected_semantic}}
            except BaseException as error:
                failures.append({'workload':'exception','message':str(error),'traceback':traceback.format_exc()})
            # Retain the last observable receipt state even after an early error.
            # This bounded observation is part of the completed-workflow timer.
            if core and result.get('source_receipt_id') and 'final_job_state_evidence' not in result:
                try:
                    final=measured('final_receipt_jobs',lambda:core.execute('jobs_status',{'api_version':1,'request_id':str(uuid.uuid4()),
                        'deadline_ms':5000,**identity,'receipt_id':result['source_receipt_id'],'include_completed':True,'limit':100}),allow_failure=True)
                    result['final_job_state_evidence']={'observed_at_ms':int(time.time()*1000),'ok':final['ok'],'data':final.get('data'),'error':final.get('error')}
                    if not final['ok']:
                        result['completed']=False;failures.append({'workload':'final_receipt_jobs','error':final.get('error')})
                except Exception as error:
                    result['completed']=False;result['final_job_state_evidence']={'ok':False,'observation_error':str(error)}
                    failures.append({'workload':'final_receipt_jobs','message':str(error)})
            result.update(elapsed_ms=(time.perf_counter()-started)*1000,calls=len(traces),returned_bytes=sum(x['response_bytes'] for x in traces),provider_calls=list(provider_calls),actual_connection_settings=dict(settings))
            pipe.send(result)
    except BaseException as error:
        try:pipe.send({'error':str(error),'traceback':traceback.format_exc()})
        except (BrokenPipeError,EOFError):pass
    finally:pipe.close()


def summarize(raw,axes):
    reports=[]
    for values in axes:
        selected=[r for r in raw if tuple(r[k] for k in FIELDS)==values];row=dict(zip(FIELDS,values));outcomes={};walls={};byte_samples={}
        for version in ('baseline','candidate'):
            groups=sorted((x for x in selected if x['version']==version),key=lambda x:x['repetition'])
            results=[x for g in groups for x in g['results']];walls[version]=[g['wall_ms'] for g in groups];byte_samples[version]=[sum(r.get('returned_bytes',0) for r in g['results']) for g in groups]
            summed=lambda name:sum(x.get(name,0) for x in results)
            outcomes[version]={'expected':len(groups)*row['clients'],'complete':sum(x.get('completed',False) for x in results),'failed':sum(not x.get('completed',False) for x in results),
                'required_content':{'kind':'full_operative_content','expected':len(groups)*row['clients']*(21 if row['history_mode']=='scoped' else 20),'matched':summed('required_matched')},
                'source_effects':{'expected':len(groups)*row['clients']*10,'observed':summed('source_observed'),'exact_matches':summed('source_exact_matches')},
                'semantic_recovery':{'expected':len(groups)*row['clients'],'exact_matches':summed('semantic_recovery_exact')},
                'stale_commits':summed('stale_commits'),'duplicate_source_effects':summed('duplicate_source_effects'),'cross_owner_checkpoint_links':summed('cross_owner_checkpoint_links')}
        row.update(wall_samples=walls,returned_byte_samples=byte_samples,outcomes=outcomes,returned_token_samples=None,
                   median_wall_ratio=statistics.median(c/b for b,c in zip(walls['baseline'],walls['candidate'])),
                   p95_wall_ratio=legacy_benchmark.quantile(walls['candidate'],.95)/legacy_benchmark.quantile(walls['baseline'],.95),
                   median_returned_byte_ratio=statistics.median(c/b for b,c in zip(byte_samples['baseline'],byte_samples['candidate']) if b))
        reports.append(row)
    return reports


def main():
    p=argparse.ArgumentParser();p.add_argument('--baseline-root',type=Path,required=True);p.add_argument('--candidate-root',type=Path,default=ROOT);p.add_argument('--report',type=Path,required=True)
    for name,default in [('clients','1,3,5'),('conditions','process-cold,warm'),('profiles','local-direct,offline-copy'),('corpora','small,large'),('providers','disabled,enabled'),('histories','basic,scoped')]:p.add_argument('--'+name,default=default)
    p.add_argument('--repetitions',type=int,default=30)
    p.add_argument('--primary-repetitions',type=int,help='Optional override for small/local-direct/warm/basic cases in both provider modes; other cases retain --repetitions.')
    a=p.parse_args();a.report.parent.mkdir(parents=True,exist_ok=True)
    if a.repetitions<1 or a.primary_repetitions is not None and a.primary_repetitions<1:p.error('Repetitions must be positive')
    policy_path=ROOT/'release-tests/v610-gates.json';policy=json.loads(policy_path.read_text());assert policy['corpora']==legacy_benchmark.manifest(policy['seed'])
    core_path=a.candidate_root/'codex-skills-folder/project-memory/scripts/memory_v61.py';core_hash=sha(core_path);harness_hash=sha(Path(__file__));definition=ROOT/'release-tests/completed-workflows-v2.json'
    source_bundle=runtime_sources(a.candidate_root);baseline_hash=sha(a.baseline_root/'codex-skills-folder/project-memory/scripts/memory_db.py');definition_hash=sha(definition)
    fixture_hash=sha(ROOT/'release-tests/benchmark_memory.py')
    axes=list(itertools.product(a.corpora.split(','),map(int,a.clients.split(',')),a.conditions.split(','),a.profiles.split(','),a.providers.split(','),a.histories.split(',')))
    raw=[];ctx=multiprocessing.get_context('spawn');started=time.perf_counter();progress=Path(str(a.report)+'.jsonl')
    progress.write_text(json.dumps({'partial_trace':True,'core_sha256':core_hash,'harness_sha256':harness_hash,'definition_sha256':sha(definition),'command':sys.argv})+'\n')
    def stop(items):
        for proc,pipe in items:
            if proc.is_alive():
                try:pipe.send(None)
                except (BrokenPipeError,EOFError):pass
            proc.join(2)
            if proc.is_alive():proc.terminate();proc.join(2)
            pipe.close()
    with tempfile.TemporaryDirectory(prefix='pm610-r2-workflows-') as directory:
        cache={};directory=Path(directory)
        for values in axes:
            case=dict(zip(FIELDS,values));size,clients,condition,profile,provider_mode,history=values;key=(size,profile,history)
            repetitions=a.primary_repetitions if a.primary_repetitions is not None and (size,profile,condition,history)==('small','local-direct','warm','basic') else a.repetitions
            if key not in cache:
                folder=directory/('-'.join(key));folder.mkdir();project=folder/'project'
                cache[key]=(project,templates(a.baseline_root.resolve(),a.candidate_root.resolve(),project,size,policy['seed'],profile,history))
            project,seeded=cache[key];pools={}
            def start(version):
                barrier=ctx.Barrier(clients);items=[]
                for index in range(clients):
                    parent,child_pipe=ctx.Pipe();proc=ctx.Process(target=client,args=(child_pipe,barrier,str(a.baseline_root if version=='baseline' else a.candidate_root),str(project),version,profile,index,history,provider_mode));proc.start();child_pipe.close();items.append((proc,parent))
                for proc,pipe in items:
                    if not pipe.poll(60):raise RuntimeError('Client initialization deadline')
                    ready=pipe.recv()
                    if not ready.get('ready'):raise RuntimeError(ready)
                return items
            try:
                if condition=='warm':pools={version:start(version) for version in ('baseline','candidate')}
                for repetition in range(repetitions):
                    for version in (('baseline','candidate') if repetition%2==0 else ('candidate','baseline')):
                        restore(project,seeded[version],provider_mode);host_before=host_observation();wall=time.perf_counter();items=pools.get(version) or start(version)
                        for proc,pipe in items:pipe.send({'repetition':repetition})
                        results=[]
                        for index,(proc,pipe) in enumerate(items):
                            try:
                                value=pipe.recv() if pipe.poll(120) else {'error':'Bounded workflow deadline exceeded'}
                            except EOFError:value={'error':'Client exited before reporting'}
                            if 'error' in value:value.update(completed=False,client=index,failures=[{'workload':'process','message':value['error']}])
                            results.append(value)
                        group={**case,'repetition':repetition,'version':version,'wall_ms':(time.perf_counter()-wall)*1000,'results':results,
                               'host_before':host_before,'host_after':host_observation()};raw.append(group)
                        with progress.open('a') as stream:stream.write(json.dumps(group,separators=(',',':'))+'\n')
                        if runtime_sources(a.candidate_root)!=source_bundle or sha(Path(__file__))!=harness_hash or sha(definition)!=definition_hash or sha(a.baseline_root/'codex-skills-folder/project-memory/scripts/memory_db.py')!=baseline_hash or sha(ROOT/'release-tests/benchmark_memory.py')!=fixture_hash:
                            raise RuntimeError('Measured source changed; partial evidence retained, restart with frozen source')
                        if condition!='warm':stop(items)
                        elif any('error' in value for value in results):stop(items);pools[version]=start(version)
                    print(' '.join(map(str,values)),f'{repetition+1}/{repetitions}',flush=True)
            finally:
                for items in pools.values():stop(items)
    report={'report_version':2,'metric_schema':'completed-workflow-v2','release_version':'6.1.0','candidate_revision':7,
            'successful':all(x.get('completed',False) for g in raw for x in g['results']),'core_sha256':core_hash,'harness_sha256':harness_hash,
            'workflow_definition_sha256':sha(definition),'fixture_helper_sha256':fixture_hash,'history_overlay_sha256':hashlib.sha256(encoded(overlays())).hexdigest(),
            'runtime_sources_sha256':source_bundle,'measurement_plan':{'all_cases_repetitions':a.repetitions,'small_direct_warm_basic_repetitions':a.primary_repetitions or a.repetitions,'full_certification_repetitions_per_case':policy['required_repetitions']},
            'baseline_helper_sha256':sha(a.baseline_root/'codex-skills-folder/project-memory/scripts/memory_db.py'),'policy_sha256':sha(policy_path),'corpora':policy['corpora'],
            'execution_platform':platform.platform(),'python':sys.version,'executable':sys.executable,'sqlite':sqlite3.sqlite_version,'command':sys.argv,'repetitions':a.repetitions,
            'summary':summarize(raw,axes),'raw':raw,'actual_host_tokens':None,'certified':False,'elapsed_seconds':time.perf_counter()-started,
            'limitations':['No actual model usage, billing, answer-quality or prompt-cache evidence.','No exact tokenizer available; byte diagnostics are not token counts.',
                           'No filesystem cache flush; one case at a time but background host load is uncontrolled.','Scoped legacy context returns a conservative full-rule superset; the candidate uses typed scopes.',
                           'Deterministic text-hash vectors check freshness/publication, not semantic model recall.','Stale/duplicate/owner counts describe these disjoint workflows; adversarial contention is covered separately by acceptance tests.']}
    a.report.write_text(json.dumps(report,indent=2,sort_keys=True)+'\n')
    print(json.dumps({'successful':report['successful'],'cases':len(axes),'attempted_clients':sum(len(g['results']) for g in raw),'elapsed_seconds':report['elapsed_seconds']}))
    return 0 if report['successful'] else 1


if __name__=='__main__':raise SystemExit(main())
