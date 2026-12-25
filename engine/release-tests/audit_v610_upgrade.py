#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Preservation audit using actual supplied original archives on disposable projects."""
from __future__ import annotations
import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import tempfile
import uuid
import zipfile

ROOT=Path(__file__).resolve().parents[1]
SCRIPTS=ROOT/'codex-skills-folder/project-memory/scripts'

def load(name,path):
 spec=importlib.util.spec_from_file_location(name,path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module

def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def source_fingerprint(module,db,continuity):
 core=module['core'].Core(module['legacy'],str(db),direct_io=module['direct'])
 result={}
 for plane,path in [('durable',db),('continuity',continuity)]:
  with core.connection(plane=plane,maintenance=True) as conn:result[plane]=core._source_fingerprint(conn,plane)
 return result

def run_case(archive,direct,explicit_index):
 with tempfile.TemporaryDirectory(prefix='pm610-actual-upgrade-') as temporary:
  root=Path(temporary);source=root/'original';source.mkdir()
  with zipfile.ZipFile(archive) as zipped:
   for info in zipped.infolist():
    candidate=(source/info.filename).resolve()
    if source.resolve() not in candidate.parents and candidate!=source.resolve():raise ValueError('Unsafe input archive path')
   zipped.extractall(source)
  matches=list(source.rglob('codex-skills-folder/project-memory/scripts/memory_db.py'))
  if len(matches)!=1:raise ValueError('Original archive must have one canonical helper')
  original=matches[0];old=load('original_helper',original)
  project=root/'project';memory=project/'project_memory';memory.mkdir(parents=True);db=memory/'memory.sqlite';continuity=memory/'runtime/continuity.sqlite'
  config='embeddings:\n  mode: off\n  endpoint: http://127.0.0.1:11434\n  model: preserved-original-model\nuser_custom:\n  untouched: retained value\n'
  if explicit_index:config+='context_budget:\n  index_target_lines: 60\n'
  (memory/'config.yaml').write_text(config)
  env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1',MEMORY_DIRECT_IO='1' if direct else '0',PROJECT_MEMORY_HOST='portable',PROJECT_MEMORY_HOST_SESSION_ID='upgrade-audit')
  command=[sys.executable,'-B',str(original)]+(['--direct-io'] if direct else [])+[str(db),'upgrade']
  process=subprocess.run(command,env=env,capture_output=True,text=True,timeout=30)
  if process.returncode:raise AssertionError('Original initialization failed: '+process.stderr[-1500:])
  with contextlib.closing(sqlite3.connect(db)) as conn:
   conn.execute("INSERT INTO sessions(session_id,start_ts) VALUES('AUDIT-S','2020-01-01T00:00:00Z')")
   conn.execute("INSERT INTO steps(step_id,ts,session_id,type,summary,details,tags) VALUES('AUDIT-STEP','2020','AUDIT-S','test','Old exact source Ω','Preserve details','original,continuity')")
   conn.execute("INSERT INTO tasks(task_id,status,summary,tags) VALUES('AUDIT-TASK','unusual-status','Unknown stays conservative','original')")
   conn.execute("INSERT INTO decisions(decision_id,status,summary,rationale,tags) VALUES('AUDIT-DEC','implemented','Historical policy','Unverified historical implementation','original')")
   conn.execute("INSERT INTO artifacts(artifact_id,path,description,tags) VALUES('AUDIT-ART','src/fixture.txt','Registered artifact','original')")
   conn.execute("INSERT INTO embeddings(kind,ref_id,model,dim,vec,updated_ts) VALUES('decisions','AUDIT-DEC','legacy-vector-model',2,?,'old-time')",(b'\x00\x00\x80\x3f\x00\x00\x00\x40',))
   conn.execute("INSERT INTO meta(key,value) VALUES('audit_custom','preserve all custom metadata')")
   old._fts_upsert(conn,'decisions','AUDIT-DEC','Historical policy','Unverified historical implementation','original','')
   old._store_index_snapshot(conn,['Curated original state Ω'],'2020-01-01T00:00:00Z',source='curated')
   conn.execute("INSERT INTO index_item_policy(kind,ref_id,visibility,group_name,updated_ts) VALUES('decision','AUDIT-DEC','pinned','Original','2020')")
   conn.commit()
  payload={'payload_version':1,'objective':'Preserve original','current_subtask':'Migration fixture','exact_next_action':'Reconcile original data','last_completed':'Original fixture seeded',
           **{k:[] for k in old.CHECKPOINT_REQUIRED_LIST_FIELDS}}
  raw=json.dumps(payload,ensure_ascii=False,indent=2)
  with contextlib.closing(sqlite3.connect(continuity)) as conn:
   conn.execute("INSERT INTO host_sessions(host_session_key,host,host_session_id,created_ts,updated_ts) VALUES('portable:original','portable','original','2020','2020')")
   conn.execute("INSERT INTO checkpoints(checkpoint_id,host_session_key,agent_id,generation,trigger,status,payload_json,payload_sha256,created_ts,updated_ts,idempotency_key) VALUES('AUDIT-CP','portable:original','root',0,'manual','provisional',?,?, '2020','2020','original-global-key')",(raw,old.payload_hash(payload)))
   conn.execute("INSERT INTO agent_state(host_session_key,agent_id,last_checkpoint_id,updated_ts) VALUES('portable:original','root','AUDIT-CP','2020')");conn.commit()
  legacy=load('new_helper',SCRIPTS/'memory_db.py');core_module=load('new_core',SCRIPTS/'memory_v61.py');module={'legacy':legacy,'core':core_module,'direct':direct}
  before=source_fingerprint(module,db,continuity);config_before=(memory/'config.yaml').read_bytes();original_helper_hash=sha(original)
  core=core_module.Core(legacy,str(db),direct_io=direct)
  request={'api_version':1,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),'host_session_key':'audit:new-owner','agent_id':'root','confirmed':True,'quiesced':True,'deadline_ms':30000}
  core.provider=lambda *args: (_ for _ in ()).throw(AssertionError('Migration called a provider'))
  migrated=core.execute('migrate_project',request)
  if not migrated['ok']:raise AssertionError(migrated)
  after=source_fingerprint(module,db,continuity)
  if before!=after:raise AssertionError('Legacy rows or vectors changed')
  if not (memory/'config.yaml').read_bytes().startswith(config_before):raise AssertionError('Existing configuration bytes were rewritten')
  with core.connection() as conn:
   versions=[dict(row) for row in conn.execute('SELECT * FROM pm_versions')]
   if len(versions)!=sum(before['durable'][name]['rows'] for name in ('steps','tasks','decisions','artifacts')) or any(row['version']!=1 for row in versions):raise AssertionError('Expected exactly one initial revision for every original source row')
   if conn.execute('SELECT COUNT(*) FROM pm_vectors').fetchone()[0]!=0:raise AssertionError('Legacy vectors silently rebound')
   if conn.execute("SELECT authority FROM pm_records WHERE record_id='AUDIT-DEC'").fetchone()[0]!='legacy_operative':raise AssertionError('Legacy authority misclassified')
   if conn.execute("SELECT value FROM meta WHERE key='audit_custom'").fetchone()[0]!='preserve all custom metadata':raise AssertionError('Custom metadata changed')
   schema_before=[tuple(row) for row in conn.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name')]
  with core.connection(plane='continuity') as conn:
   if conn.execute("SELECT payload_json FROM checkpoints WHERE checkpoint_id='AUDIT-CP'").fetchone()[0]!=raw:raise AssertionError('Original checkpoint JSON bytes changed')
   if conn.execute("SELECT task_run_id FROM pm_checkpoint_meta WHERE checkpoint_id='AUDIT-CP'").fetchone()[0] is not None:raise AssertionError('Ambiguous historical owner was silently rebound')
  repeat=core.execute('migrate_project',request)
  if not repeat['ok'] or not repeat.get('replayed'):raise AssertionError('Identical migration did not replay its receipt')
  frozen_write=subprocess.run([sys.executable,'-B',str(original)]+(['--direct-io'] if direct else [])+[str(db),'upsert_task','--id','SHOULD-NOT-EXIST','--status','active','--summary','Unsupported old writer'],env=env,capture_output=True,text=True,timeout=30)
  if frozen_write.returncode==0:raise AssertionError('Frozen old writer unexpectedly succeeded')
  if source_fingerprint(module,db,continuity)!=before:raise AssertionError('Frozen writer changed source')
  with core.connection() as conn:
   if [tuple(row) for row in conn.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name')]!=schema_before:raise AssertionError('Frozen writer changed schema')
  if sha(original)!=original_helper_hash:raise AssertionError('Original helper changed')
  return {'passed':True,'archive':str(archive),'archive_sha256':sha(archive),'original_helper_sha256':original_helper_hash,'original_version':old.SKILL_VERSION,
          'profile':'local-direct' if direct else 'offline-copy','explicit_index_60':explicit_index,'preservation':before,'migration_receipt':migrated['receipt_id'],
          'unique_verified_preimages':migrated['data']['backups'],'frozen_writer_exit':frozen_write.returncode,'original_payload_unchanged':True,'network_backfill':False}

def main():
 parser=argparse.ArgumentParser();parser.add_argument('--legacy-archive',action='append',required=True);parser.add_argument('--report',required=True);args=parser.parse_args()
 results=[]
 for archive in args.legacy_archive:
  for direct in (False,True):
   for index in (False,True):
    try:result=run_case(Path(archive).resolve(),direct,index)
    except Exception as error:result={'passed':False,'archive':archive,'direct':direct,'explicit_index_60':index,'error':str(error)}
    results.append(result);print(json.dumps({k:v for k,v in result.items() if k not in {'preservation','unique_verified_preimages'}},sort_keys=True),flush=True)
 report={'report_version':1,'release_version':'6.1.0','core_sha256':sha(SCRIPTS/'memory_v61.py'),'helper_sha256':sha(SCRIPTS/'memory_db.py'),
         'platform':platform.platform(),'python_version':platform.python_version(),'sqlite_version':sqlite3.sqlite_version,'native_windows':sys.platform=='win32',
         'cases':results,'successful':all(case['passed'] for case in results)}
 path=Path(args.report);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(report,indent=2,sort_keys=True)+'\n')
 return 0 if report['successful'] else 1

if __name__=='__main__':raise SystemExit(main())
