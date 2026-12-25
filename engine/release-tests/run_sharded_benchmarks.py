#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Run independent benchmark stores concurrently; merge every outcome with explicit load disclosure."""
from pathlib import Path
import argparse
import concurrent.futures
import hashlib
import json
import os
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
 p=argparse.ArgumentParser();p.add_argument('--baseline-root',type=Path,required=True);p.add_argument('--report-directory',type=Path,required=True);p.add_argument('--workers',type=int,default=6);a=p.parse_args()
 if not 1<=a.workers<=6:p.error('--workers must be between 1 and 6')
 destination=a.report_directory.resolve();destination.mkdir(parents=True,exist_ok=True);shards=destination/'shards';shards.mkdir(exist_ok=True)
 started=time.monotonic();hardware={'logical_cpus':os.cpu_count(),'load_average_at_start':list(os.getloadavg()) if hasattr(os,'getloadavg') else None}
 def run(case):
  enabled,clients=case;label=('enabled' if enabled else 'disabled')+f'-{clients}-clients';script='benchmark_embedding_memory.py' if enabled else 'benchmark_memory.py';path=shards/(label+'.json');log=shards/(label+'.log')
  args=[sys.executable,'-B',str(ROOT/'release-tests'/script),'--baseline-root',str(a.baseline_root.resolve()),'--clients',str(clients),'--conditions','process-cold,warm','--repetitions','30','--report',str(path)]
  with log.open('w') as out:result=subprocess.run(args,cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
  if not path.exists():raise RuntimeError(f'{label} did not produce a complete report; inspect {log}')
  report=json.loads(path.read_text())
  if result.returncode not in (0,1) or len(report['raw'])!=240:raise RuntimeError(f'{label} did not finish all attempted groups')
  print(label,'finished; all attempted outcomes retained; successful='+str(report['successful']),flush=True)
  return enabled,clients,path,report,args,result.returncode
 with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as pool:results=list(pool.map(run,[(enabled,clients) for enabled in (False,True) for clients in (1,3,5)]))
 for enabled in (False,True):
  selected=sorted([x for x in results if x[0]==enabled],key=lambda x:x[1]);first=selected[0][3]
  for _,_,_,report,_,_ in selected:
   for key in ['core_sha256','harness_sha256','baseline_helper_sha256','policy_sha256','seed','profile','repetitions','conditions','corpora','execution_platform','executable']:
    assert report[key]==first[key],(key,'shard binding mismatch')
  raw=[row for _,_,_,report,_,_ in selected for row in report['raw']]
  expected={(corpus,clients,condition,repetition,version) for corpus in ('small','large') for clients in (1,3,5) for condition in ('process-cold','warm') for repetition in range(30) for version in ('baseline','candidate')}
  actual=[tuple(row[k] for k in ['corpus','clients','condition','repetition','version']) for row in raw]
  assert len(actual)==720 and len(set(actual))==720 and set(actual)==expected
  assert all(len(row['results'])==row['clients'] for row in raw)
  report=dict(first,clients=[1,3,5],raw=raw,summary=[row for _,_,_,r,_,_ in selected for row in r['summary']],successful=all(r['successful'] for _,_,_,r,_,_ in selected),elapsed_seconds=time.monotonic()-started,
   matrix_attempts_complete=True,shard_concurrency=a.workers,shard_orchestrator_sha256=sha(Path(__file__)),hardware=dict(hardware,load_average_at_end=list(os.getloadavg()) if hasattr(os,'getloadavg') else None),
   shards=[{'clients':clients,'report':str(path.relative_to(destination)),'sha256':sha(path),'command':args,'exit_code':exit_code} for _,clients,path,_,args,exit_code in selected])
  if enabled:report['embedding_enabled_matrix_complete']=all(r.get('embedding_enabled_matrix_complete') is True for _,_,_,r,_,_ in selected)
  report['limitations']=list(report['limitations'])+[f'Independent case stores were measured concurrently in up to {a.workers} benchmark processes on the same host. These are shared-host diagnostic measurements, not isolated-host performance qualification. Failed trials were retained, and failed warm clients were replaced inside the next timed trial.']
  output=destination/('EMBEDDING-PERFORMANCE.json' if enabled else 'PERFORMANCE.json');output.write_text(json.dumps(report,indent=2,sort_keys=True)+'\n');print('Merged '+str(output),flush=True)
 return 0

if __name__=='__main__':raise SystemExit(main())
