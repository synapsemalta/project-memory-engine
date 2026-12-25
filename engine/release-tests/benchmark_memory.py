#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Paired, disposable, spawned-client local-memory benchmark. Never measures model billing."""
from __future__ import annotations
import argparse,contextlib,hashlib,importlib.util,io,json,multiprocessing,os,platform,random,shutil,sqlite3,statistics,subprocess,sys,tempfile,time,traceback,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]

def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def encoded(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
def load(name,path):
 spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

def corpus(size,seed):
 rng=random.Random(seed);factor=10 if size=='large' else 1
 records={'steps':[],'tasks':[],'decisions':[],'artifacts':[]}
 for i in range(1000*factor):
  details=('Queue recovery preserves source while semantic enrichment is pending. '+('Unicode Ω 日本語 '+('long evidence '*60) if size=='large' and i%53==0 else ''))
  records['steps'].append([f'STEP-{i:05}',f'2020-01-{1+i%28:02}T12:00:00Z','SEED','test',f'Lane {i%6} retry failure E-{i%17} {rng.randrange(100000)}',details,'benchmark,queue'])
 for i in range(120*factor):
  records['tasks'].append([f'TASK-{i:05}','active',f'Lane {i%6} pending work item {i}','benchmark'])
  status='accepted' if i<20 else ('superseded' if size=='large' and i%29==0 else 'proposed')
  summary=f'POLICY-{i:02} retain source before enrichment' if i<20 else f'Design option {i} lane {i%6}'
  records['decisions'].append([f'DEC-{i:05}',status,summary,'Required policy text: do not discard committed records.' if i<20 else 'Draft rationale; not authoritative.','benchmark,policy' if i<20 else 'benchmark,draft'])
 for i in range(80*factor):records['artifacts'].append([f'ART-{i:05}',f'src/lane-{i%6}/file-{i}.py',f'Filename fixture E-{i%17}','benchmark'])
 return records

def manifest(seed):
 return {size:{'sha256':hashlib.sha256(encoded(corpus(size,seed))).hexdigest(),'counts':{k:len(v) for k,v in corpus(size,seed).items()},'required_ids':[f'DEC-{i:05}' for i in range(20)],'branches':6,'historical_checkpoints':25} for size in ['small','large']}

def write_policy(path,seed):
 policy={'policy_version':1,'release_version':'6.1.0','required_clients':[1,3,5],'required_conditions':['process-cold','warm'],'required_profiles':['local-direct','offline-copy'],'required_platforms':['macOS-arm64','Linux-declared-runtime','Windows-11-x64-NTFS'],
  'mandatory_safety_cases':'X01-X06,T01-T56','allow_missing_native_for_certified_release':False,'required_constraint_retention':1.0,'allowed_stale_commits':0,'allowed_duplicate_source_effects':0,'allowed_cross_owner_checkpoint_links':0,
  'performance_targets_are_proposed':True,'primary_median_returned_token_ratio_max':0.90,'primary_median_completed_task_time_ratio_max':0.95,'other_p95_time_ratio_max':1.10,'seed':seed,'corpora':manifest(seed),'required_repetitions':30,
  'candidate_only_capability_gaps':['native_windows','native_linux','live_gui_hosts','verified_sqlite_runtime','actual_host_tokens','exact_tokenizer'],'benchmark_scope':'Local scripted completed workflows; no actual model usage or answer-quality certification.'}
 Path(path).write_text(json.dumps(policy,indent=2,sort_keys=True)+'\n');return policy

# Pinned fixture settings. The same unchanged configuration bytes drive fixture
# creation and the verifier's independent expectation, not report-supplied IDs.
FIXTURE_MODEL = 'deterministic-benchmark'
FIXTURE_ENDPOINT = 'http://127.0.0.1:9'

def fixture_configuration():
 return f'embeddings:\n  mode: off\n  model: {FIXTURE_MODEL}\n  endpoint: {FIXTURE_ENDPOINT}\n'

def fixture_provider_identity():
 return {'model_id':FIXTURE_MODEL,'model_revision':None,'endpoint':FIXTURE_ENDPOINT,
         'dimension':None,'encoding':'f32le',
         'config_generation':hashlib.sha256(encoded({'model':FIXTURE_MODEL,'endpoint':FIXTURE_ENDPOINT,'policy':{}})).hexdigest()}

def prepare_templates(base,candidate,project,size,seed,profile):
 helper=base/'codex-skills-folder/project-memory/scripts/memory_db.py';legacy=load('baseline_seed',helper)
 memory=project/'project_memory';memory.mkdir(parents=True);db=memory/'memory.sqlite';config=fixture_configuration()
 (memory/'config.yaml').write_text(config);env=dict(os.environ,MEMORY_DIRECT_IO='1' if profile=='local-direct' else '0',PYTHONDONTWRITEBYTECODE='1')
 result=subprocess.run([sys.executable,'-B',str(helper),str(db),'upgrade'],env=env,capture_output=True,text=True,timeout=60)
 if result.returncode:raise RuntimeError(result.stderr[-1000:])
 data=corpus(size,seed)
 with contextlib.closing(sqlite3.connect(db)) as c:
  c.row_factory=sqlite3.Row
  c.execute("INSERT INTO sessions(session_id,start_ts) VALUES('SEED','2020')")
  for kind,cols in [('steps','step_id,ts,session_id,type,summary,details,tags'),('tasks','task_id,status,summary,tags'),('decisions','decision_id,status,summary,rationale,tags'),('artifacts','artifact_id,path,description,tags')]:
   c.executemany('INSERT INTO '+kind+'('+cols+') VALUES('+','.join('?' for _ in cols.split(','))+')',data[kind])
  c.execute('DELETE FROM mem_fts')
  # Disposable fixture table is empty. Preserve the legacy normalised fields
  # without quadratic scans for rows that cannot already exist.
  fts_rows=[]
  for kind in legacy.FTS_KINDS:
   for row in legacy._fts_rows_for(c,kind):
    extra=row.get('extra','') if isinstance(row,dict) else ''
    fts_rows.append((kind,row['rid'],row['summary'] or '',row['details'] or '',row['tags'] or '',extra or ''))
  c.executemany('INSERT INTO mem_fts(kind,ref_id,summary,details,tags,extra) VALUES(?,?,?,?,?,?)',fts_rows)
  c.commit()
 with contextlib.closing(sqlite3.connect(memory/'runtime/continuity.sqlite')) as c:
  for i in range(25):
   owner=f'benchmark:historical-{i}';payload={'payload_version':1,'objective':'Historical fixture','current_subtask':'Historical task','last_completed':'Fixture saved','exact_next_action':'Reconcile',**{k:[] for k in legacy.CHECKPOINT_REQUIRED_LIST_FIELDS}}
   c.execute('INSERT INTO host_sessions(host_session_key,host,host_session_id,created_ts,updated_ts) VALUES(?,?,?,?,?)',(owner,'benchmark',f'historical-{i}','2020','2020'))
   c.execute('INSERT INTO checkpoints(checkpoint_id,host_session_key,agent_id,generation,trigger,status,payload_json,payload_sha256,created_ts,updated_ts,idempotency_key) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(f'CP-SEED-{i}',owner,'root',0,'manual','provisional',json.dumps(payload),legacy.payload_hash(payload),'2020','2020',f'historical-{i}'))
  c.commit()
 def snapshot(label):
  folder=project.parent/label;folder.mkdir();shutil.copy2(memory/'config.yaml',folder/'config.yaml')
  legacy._sqlite_snapshot(str(db),str(folder/'memory.sqlite'));legacy._sqlite_snapshot(str(memory/'runtime/continuity.sqlite'),str(folder/'continuity.sqlite'));return folder
 baseline=snapshot('baseline-'+size)
 newhelper=load('candidate_seed',candidate/'codex-skills-folder/project-memory/scripts/memory_db.py');module=load('candidate_core_seed',candidate/'codex-skills-folder/project-memory/scripts/memory_v61.py')
 core=module.Core(newhelper,str(db),direct_io=profile=='local-direct')
 migrated=core.execute('migrate_project',{'api_version':1,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),'host_session_key':'benchmark:seed','agent_id':'root','confirmed':True,'quiesced':True,'deadline_ms':30000})
 if not migrated['ok']:raise RuntimeError(migrated)
 return baseline,snapshot('candidate-'+size)

def restore_fixture(project,template):
 if project.exists():shutil.rmtree(project)
 memory=project/'project_memory';(memory/'runtime').mkdir(parents=True)
 for name in ['memory.sqlite','config.yaml']:shutil.copy2(template/name,memory/name)
 shutil.copy2(template/'continuity.sqlite',memory/'runtime/continuity.sqlite')

def client(pipe,barrier,root,project,version,profile,client_id):
 try:
  os.environ['MEMORY_DIRECT_IO']='1' if profile=='local-direct' else '0';os.environ['PYTHONDONTWRITEBYTECODE']='1'
  helper=load('bench_helper',Path(root)/'codex-skills-folder/project-memory/scripts/memory_db.py');db=str(Path(project)/'project_memory/memory.sqlite');module=None
  provider_calls=[]
  def provider(texts,*args,**kwargs):provider_calls.append({'items':len(texts),'input_bytes':sum(len(t.encode()) for t in texts)});return [[1.0,0.5,0.25] for _ in texts]
  helper.embed_texts=provider
  if version=='candidate':module=load('bench_core',Path(root)/'codex-skills-folder/project-memory/scripts/memory_v61.py')
  pipe.send({'ready':True})
  while True:
   command=pipe.recv()
   if command is None:break
   repetition=command['repetition'];traces=[];provider_calls.clear();failures=[];required=[];identity={};core=module.Core(helper,db,direct_io=profile=='local-direct',provider=provider) if module else None
   def measured(label,func):
    start=time.perf_counter();value=func();wire=encoded(value);traces.append({'workload':label,'elapsed_ms':(time.perf_counter()-start)*1000,'response_bytes':len(wire),'metrics':value.get('metrics',{}) if isinstance(value,dict) else {},'ok':not isinstance(value,dict) or value.get('ok',True)})
    if isinstance(value,dict) and value.get('ok') is False:failures.append({'workload':label,'error':value.get('error',value)})
    return value
   def request(**kw):return {'api_version':1,'request_id':str(uuid.uuid4()),**identity,'deadline_ms':30000,**kw}
   def op(label,name,**kw):return measured(label,lambda:core.execute(name,request(**kw)))
   def old(label,args):
    def execute():
     stdout=io.StringIO();stderr=io.StringIO()
     ns=helper.build_parser().parse_args([db,*args]);ns.direct_io=profile=='local-direct'
     result=None
     retry_deadline=time.monotonic()+30
     for attempt in range(10000):
      try:
       with contextlib.redirect_stdout(stdout),contextlib.redirect_stderr(stderr):result=helper.execute_command(ns)
       break
      except SystemExit as error:
       if args[0]=='resume' and error.code==1:result={'ok':True,'durable_committed':False};break
       if error.code!=2:raise RuntimeError(f'Baseline {args[0]} failed: {stdout.getvalue()} {stderr.getvalue()}') from error
       # Retry only a proven lock refusal before mutation, with the same explicit source ID.
       remaining=retry_deadline-time.monotonic()
       if remaining<=0:break
       time.sleep(min(.002*(attempt+1),.05,remaining))
     if result is None:raise RuntimeError('Baseline lock retry deadline exceeded')
     return {'ok':result.get('ok',True),'output':stdout.getvalue(),'warnings':stderr.getvalue(),'durable_committed':result.get('durable_committed')}
    return measured(label,execute)
   barrier.wait(60);started=time.perf_counter()
   if core:
    discovered=op('boot','discover');identity.update(project_id=discovered['project_id'],store_epoch=discovered['store_epoch'],host_session_key=f'benchmark:chat-{client_id}',agent_id='root')
    opened=op('boot','task_open',operation_id=str(uuid.uuid4()),task_id=f'BENCH-{client_id}',objective='Retain all POLICY rules while editing task source',worktree_id='WT-main')
    if not opened['ok']:raise RuntimeError(opened)
    identity.update(task_run_id=opened['data']['task_run_id'],context_generation=opened['data']['context_generation'])
    op('resume','resume_task')
    prepared=None
    for label,query,intent,refs in [('exact','STEP-00001','exact',[{'kind':'step','id':'STEP-00001'}]),('filename','file-1.py E-1','auto',[]),('conceptual','why keep committed knowledge during vector service failure','conceptual',[]),('working_set','Lane 1 retry','auto',[]),('working_set','Lane 1 retry','auto',[])]:
     prepared=op(label,'prepare_context',query=query,intent=intent,exact_refs=refs,budget={'max_bytes':262144})
     required.append(sorted(x['id'] for x in prepared.get('data',{}).get('required',[])))
     relevant=prepared.get('data',{}).get('relevant',[])[:2]
     if relevant and prepared['ok']:
      expanded=op('expansion','expand_records',context_id=prepared['data']['context_id'],refs=[{'kind':x['kind'],'id':x['id'],'version':x['version']} for x in relevant],budget={'max_bytes':262144})
      if expanded['ok']:prepared=expanded
    for i in range(10):
     if not prepared or not prepared['ok']:break
     saved=op('source_save','commit_memory',operation_id=str(uuid.uuid4()),context_id=prepared['data']['context_id'],mutations=[{'action':'create','kind':'task','id':f'WRITE-{client_id}-{repetition}-{i}','expected_version':0,'content':{'summary':f'Benchmark source {i}'}}])
     # Count projection and delivery completion, including blocked embeddings when disabled.
     if saved['ok']:op('follow_up','jobs_run',max_jobs=100)
    reset=op('compaction','context_reset',operation_id=str(uuid.uuid4()),reason='compaction',previous_context_generation=identity['context_generation'])
    if reset['ok']:identity['context_generation']=reset['data']['context_generation']
    op('resume','resume_task');op('recovery','prepare_context',query='POLICY',budget={'max_bytes':262144});op('follow_up','jobs_run',max_jobs=100)
   else:
    old('boot',['boot','--no-repair-index','--host','benchmark','--host-session-id',f'chat-{client_id}','--agent-id','root'])
    # Full required decision text is an additional baseline tool call, included in task cost.
    rules=old('required_context',['search','POLICY','--in','decisions','--limit','20','--tier','fts']);required.append([f'DEC-{i:05}' for i in range(20) if f'DEC-{i:05}' in rules['output']])
    for label,query in [('exact','STEP-00001'),('filename','file-1.py E-1'),('conceptual','why keep committed knowledge during vector service failure'),('working_set','Lane 1 retry'),('working_set','Lane 1 retry')]:old(label,['search',query,'--limit','10'])
    for i in range(10):old('source_and_follow_up',['upsert_task','--id',f'WRITE-{client_id}-{repetition}-{i}','--status','active','--summary',f'Benchmark source {i}','--host','benchmark','--host-session-id',f'chat-{client_id}','--agent-id','root'])
    old('resume',['resume','--host','benchmark','--host-session-id',f'chat-{client_id}','--agent-id','root'])
   elapsed=(time.perf_counter()-started)*1000;gold={f'DEC-{i:05}' for i in range(20)};retention=all(gold.issubset(set(ids)) for ids in required) if required else False
   pipe.send({'client':client_id,'repetition':repetition,'version':version,'elapsed_ms':elapsed,'calls':len(traces),'returned_bytes':sum(t['response_bytes'] for t in traces),'traces':traces,'provider_calls':provider_calls,'failures':failures,'required_retained':retention,'completed':not failures and retention})
 except BaseException as error:pipe.send({'error':str(error),'traceback':traceback.format_exc()})
 finally:pipe.close()

def quantile(values,q):
 values=sorted(values);return values[min(len(values)-1,int((len(values)-1)*q))] if values else None

def main():
 p=argparse.ArgumentParser();p.add_argument('--baseline-root');p.add_argument('--candidate-root',default=str(ROOT));p.add_argument('--profile',choices=['local-direct','offline-copy'],default='local-direct');p.add_argument('--clients',default='1,3,5');p.add_argument('--conditions',default='process-cold,warm');p.add_argument('--provider-fixture',choices=['deterministic'],default='deterministic');p.add_argument('--seed',type=int,default=610);p.add_argument('--repetitions',type=int,default=30);p.add_argument('--corpora',default='small,large');p.add_argument('--report');p.add_argument('--write-policy');a=p.parse_args()
 if a.write_policy:write_policy(a.write_policy,a.seed);return 0
 if not a.baseline_root or not a.report:p.error('--baseline-root and --report are required')
 policy=ROOT/'release-tests/v610-gates.json';declared=json.loads(policy.read_text())
 if declared['corpora']!=manifest(a.seed):raise SystemExit('Corpus differs from predeclared policy')
 ctx=multiprocessing.get_context('spawn');raw=[];base=Path(a.baseline_root).resolve();candidate=Path(a.candidate_root).resolve();started=time.perf_counter()
 core_at_start=sha(candidate/'codex-skills-folder/project-memory/scripts/memory_v61.py');harness_at_start=sha(Path(__file__));progress=Path(a.report+'.jsonl')
 progress.write_text(json.dumps({'partial_trace':True,'release_version':'6.1.0','core_sha256':core_at_start,'harness_sha256':harness_at_start,'policy_sha256':sha(policy),'seed':a.seed,'complete_report':a.report})+'\n')
 with tempfile.TemporaryDirectory(prefix='pm610-benchmark-') as tmp:
  tmp=Path(tmp);project=tmp/'project'
  for size in a.corpora.split(','):
   if project.exists():shutil.rmtree(project)
   templates=dict(zip(['baseline','candidate'],prepare_templates(base,candidate,project,size,a.seed,a.profile)))
   for clients in map(int,a.clients.split(',')):
    for condition in a.conditions.split(','):
     pool={};barriers={}
     def start_pool(version):
      barrier=ctx.Barrier(clients);items=[]
      for i in range(clients):
       parent,child=ctx.Pipe();proc=ctx.Process(target=client,args=(child,barrier,str(base if version=='baseline' else candidate),str(project),version,a.profile,i));proc.start();child.close();items.append((proc,parent))
      for proc,pipe in items:
       if not pipe.poll(60) or not pipe.recv().get('ready'):raise RuntimeError('Client failed to initialize')
      return items
     def stop(items):
      for proc,pipe in items:
       if proc.is_alive():
        try:pipe.send(None)
        except (BrokenPipeError,EOFError):pass
       proc.join(3)
       if proc.is_alive():proc.terminate();proc.join(3)
       pipe.close()
     try:
      if condition=='warm':pool={v:start_pool(v) for v in ['baseline','candidate']}
      for repetition in range(a.repetitions):
       for version in (['baseline','candidate'] if repetition%2==0 else ['candidate','baseline']):
        restore_fixture(project,templates[version]);wall=time.perf_counter();items=pool.get(version) or start_pool(version)
        if condition=='warm':pool[version]=items
        for proc,pipe in items:pipe.send({'repetition':repetition})
        results=[]
        for proc,pipe in items:
         if not pipe.poll(180):raise RuntimeError('Bounded client deadline exceeded')
         results.append(pipe.recv())
        raw.append({'corpus':size,'clients':clients,'condition':condition,'repetition':repetition,'version':version,'wall_ms':(time.perf_counter()-wall)*1000,'results':results})
        if sha(candidate/'codex-skills-folder/project-memory/scripts/memory_v61.py')!=core_at_start or sha(Path(__file__))!=harness_at_start:raise RuntimeError('Benchmarked source changed; preserve partial traces and restart with frozen source')
        with progress.open('a') as trace:trace.write(json.dumps(raw[-1],separators=(',',':'))+'\n')
        if condition!='warm':stop(items)
        elif any('error' in result for result in results):
         # Preserve this failed trial; a replacement warm client starts within the next timed trial.
         stop(items);pool.pop(version,None)
       print(f'{size} {clients} {condition} paired repetition {repetition+1}/{a.repetitions}',flush=True)
     finally:
      for items in pool.values():stop(items)
 summary=[]
 for size in a.corpora.split(','):
  for clients in map(int,a.clients.split(',')):
   for condition in a.conditions.split(','):
    subset=[r for r in raw if (r['corpus'],r['clients'],r['condition'])==(size,clients,condition)];b=[r for r in subset if r['version']=='baseline'];c=[r for r in subset if r['version']=='candidate']
    ratios=[y['wall_ms']/x['wall_ms'] for x,y in zip(b,c)];rng=random.Random(a.seed);boot=sorted(statistics.median(rng.choices(ratios,k=len(ratios))) for _ in range(1000))
    summary.append({'corpus':size,'clients':clients,'condition':condition,'paired_repetitions':len(ratios),'median_wall_ratio':statistics.median(ratios),'median_ratio_bootstrap_95ci':[quantile(boot,.025),quantile(boot,.975)],'baseline_p50_ms':quantile([x['wall_ms'] for x in b],.5),'candidate_p50_ms':quantile([x['wall_ms'] for x in c],.5),'baseline_p95_ms':quantile([x['wall_ms'] for x in b],.95),'candidate_p95_ms':quantile([x['wall_ms'] for x in c],.95),'candidate_p99_ms':quantile([x['wall_ms'] for x in c],.99)})
 successful=all(x.get('completed',False) for r in raw for x in r['results'])
 report={'report_version':1,'release_version':'6.1.0','successful':successful,'target_platform':'portable-python','execution_platform':platform.platform(),'python':sys.version,'executable':sys.executable,'sqlite':sqlite3.sqlite_version,'profile':a.profile,'seed':a.seed,'policy_sha256':sha(policy),'corpora':manifest(a.seed),'repetitions':a.repetitions,'clients':list(map(int,a.clients.split(','))),'conditions':a.conditions.split(','),'baseline_helper_sha256':sha(base/'codex-skills-folder/project-memory/scripts/memory_db.py'),'core_sha256':core_at_start,'harness_sha256':harness_at_start,'actual_host_tokens':None,'exact_returned_tokens':None,'token_count_kind':'unavailable','certified':False,'performance_claim':'unproven','elapsed_seconds':time.perf_counter()-started,'summary':summary,'raw':raw,
 'limitations':['No model generation, billing or prompt-cache observations.','Local filesystem cache is not dropped.','Corpus reset outside timed interval; cold client startup is timed.','Workflows are disjoint task scripts; controlled conflicts and paused providers are separate acceptance tests.','Embedding-enabled latency and authoritative scoped/tombstoned history corpus variants require additional benchmark runs; disabled-provider source completion is included.','Background host load is uncontrolled; ratios include failures and are not a performance approval.']}
 Path(a.report).write_text(json.dumps(report,indent=2,sort_keys=True)+'\n');print(json.dumps({'successful':successful,'elapsed_seconds':report['elapsed_seconds'],'summary':summary},indent=2));return 0 if successful else 1
if __name__=='__main__':raise SystemExit(main())
