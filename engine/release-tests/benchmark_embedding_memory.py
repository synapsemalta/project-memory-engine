#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The paired benchmark with a deterministic, local in-process embedding provider enabled."""
from __future__ import annotations
import json,os,sqlite3,sys
from pathlib import Path
import benchmark_memory as benchmark
ORIGINAL_CLIENT=benchmark.client
ORIGINAL_LOAD=benchmark.load
ORIGINAL_RESTORE=benchmark.restore_fixture

class ObservedPipe:
 def __init__(self,pipe,project,version,client_id):self.pipe=pipe;self.project=project;self.version=version;self.client_id=client_id
 def recv(self):return self.pipe.recv()
 def close(self):return self.pipe.close()
 def send(self,value):
  if isinstance(value,dict) and 'completed' in value:
   path=Path(self.project)/'project_memory/memory.sqlite';conn=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
   try:
    prefix=f"WRITE-{self.client_id}-{value['repetition']}-%"
    table,column=('pm_vectors','record_id') if self.version=='candidate' else ('embeddings','ref_id')
    count=conn.execute('SELECT COUNT(*) FROM '+table+' WHERE '+column+' LIKE ?',(prefix,)).fetchone()[0]
    sources=conn.execute('SELECT COUNT(*) FROM tasks WHERE task_id LIKE ?',(prefix,)).fetchone()[0]
    value.update(verified_current_vectors=count,verified_source_effects=sources,provider_enabled=True)
    if count!=10 or sources!=10:
     value['completed']=False;value['failures'].append({'workload':'embedding_completion','vectors':count,'sources':sources,'expected':10})
   finally:conn.close()
  self.pipe.send(value)

def fake_load(name,path):
 module=ORIGINAL_LOAD(name,path)
 if Path(path).name=='memory_db.py':module.probe_endpoint=lambda *args,**kwargs:{'reachable':True,'model_present':True,'fixture':'deterministic in-process provider'}
 return module

def enabled_client(pipe,barrier,root,project,version,profile,client_id):
 benchmark.load=fake_load
 return ORIGINAL_CLIENT(ObservedPipe(pipe,project,version,client_id),barrier,root,project,version,profile,client_id)

def enabled_restore(project,template):
 ORIGINAL_RESTORE(project,template);config=project/'project_memory/config.yaml';text=config.read_text();config.write_text(text.replace('mode: off','mode: auto',1))

def main():
 benchmark.client=enabled_client;benchmark.restore_fixture=enabled_restore
 result=benchmark.main()
 if '--report' in sys.argv:
  path=Path(sys.argv[sys.argv.index('--report')+1]);report=json.loads(path.read_text())
  report['embedding_enabled_matrix_complete']=report['successful'] and all(x.get('verified_current_vectors')==10 and x.get('verified_source_effects')==10 for row in report['raw'] for x in row['results'])
  report['provider_fixture']='deterministic in-process vectors with a fake availability probe; no network or model execution'
  report['embedding_harness_sha256']=benchmark.sha(Path(__file__));report['hardware']={'logical_cpus':os.cpu_count(),'load_average_at_end':list(os.getloadavg()) if hasattr(os,'getloadavg') else None}
  report['limitations']=[x for x in report['limitations'] if not x.startswith('Embedding-enabled latency')]
  report['limitations'].append('Authoritative scoped/tombstoned history corpus variants and actual model completion need additional measurements; provider latency here is a deterministic fixture, not a model speed claim.')
  path.write_text(json.dumps(report,indent=2,sort_keys=True)+'\n')
 return result
if __name__=='__main__':raise SystemExit(main())
