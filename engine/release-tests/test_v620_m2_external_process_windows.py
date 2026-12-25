# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Real child exits around metadata fsync, copy publication and synthetic effects.

These are local process-loss tests, not power-loss, native GUI or live-provider
qualification. The external fixture is an independent idempotent SQLite ledger.
"""
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v620_m2_source_commit as source_tests
from test_v620_m2_actions import PROFILES
import copy,json,os,sqlite3,subprocess,sys,uuid

class ExternalProcessWindows(M1Fixture):
    for _name,_fn in vars(source_tests.SourceCommitTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def child(self,f,body,*args,code=85):
        prefix="import sys,json,os;sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V;import memory_v62 as F\nc=V.Core(L,sys.argv[2],direct_io=(sys.argv[3]=='local-direct'))\n"
        out=subprocess.run([sys.executable,'-B','-c',prefix+body,str(SCRIPTS),str(f.db),f.core.profile(),*args],capture_output=True,text=True,timeout=30)
        self.assertEqual(out.returncode,code,out.stdout+out.stderr);return out

    def test_I01_notice_file_directory_fsync_and_import_process_exits(self):
        body="""
import stat
r=json.loads(sys.argv[4]);window=sys.argv[5]
original=F.Foundation._write_json;fsync=os.fsync;active=[False]
def sync(fd):
 fsync(fd)
 if active[0] and ((window=='file_fsync' and stat.S_ISREG(os.fstat(fd).st_mode)) or (window=='directory_fsync' and stat.S_ISDIR(os.fstat(fd).st_mode))):os._exit(85)
def write(self,path,*a,**kw):
 active[0]='pending' in str(path)
 try:return original(self,path,*a,**kw)
 finally:active[0]=False
os.fsync=sync;F.Foundation._write_json=write
# Core dynamic loading gets this same injected class only through load_module.
loader=V.load_module
def load(name,file):
 return F if file=='memory_v62.py' else loader(name,file)
V.load_module=load
def fault(name,core,d):
 if window=='persisted' and name=='m1_notice_persisted':os._exit(85)
 if window=='import_commit' and name=='m1_notice_imported':os._exit(85)
c.fault_hook=fault
print(json.dumps(c.execute('request_notice',r)),flush=True)
"""
        for profile in PROFILES:
            for window in ('file_fsync','directory_fsync','persisted','import_commit'):
                with self.subTest(profile=profile,window=window):
                    f=self.ready(profile);request=self.notice(f,observation={'task_run_id':f.identity['task_run_id']})
                    self.child(f,body,json.dumps(request),window)
                    again=self.invoke_child(f,'request_notice',dict(request,request_id=str(uuid.uuid4())))
                    self.assertTrue(again['notice_persisted'],again);self.assertTrue(again['notice_imported'],again)
                    event=request['notice']['event_id'];rows=self.query(f,'SELECT * FROM pm_input_events WHERE event_id=?',(event,))
                    self.assertEqual(len(rows),1)
                    before=self.sqlstate(f);third=self.invoke_child(f,'request_notice',dict(request,request_id=str(uuid.uuid4())))
                    self.assertTrue(third['notice_persisted'],third);self.assertEqual(before,self.sqlstate(f))
                    denied=f.core.execute('commit_memory',self.source_request(f));self.assertFalse(denied['ok'],denied)
                    self.assertEqual(denied['error']['code'],'REQUEST_CAPTURE_PENDING')

    def test_I06_unknown_offline_publication_before_or_after_replacement_survives_process_loss(self):
        body="""
r=json.loads(sys.argv[4]);landed=sys.argv[5]=='landed';original=L._streamed_atomic_copy;once=[]
def publication(src,dst,*a,**kw):
 if str(dst)==str(c.db) and not once:
  once.append(True)
  if landed:original(src,dst,*a,**kw)
  raise V.PMError('COMMIT_UNKNOWN','injected lost publication observation',commit_state='unknown')
 return original(src,dst,*a,**kw)
# 7.0.2: offline-copy saves publish through the owned working stage; the probe runs where it replaces the store
def hook(name,engine,details):
 if name=='offline_before_replace':publication(details['stage_path'],details['original_path'])
c.fault_hook=hook
print(json.dumps(c.execute('commit_memory',r)),flush=True);os._exit(85)
"""
        for landed in (False,True):
            with self.subTest(landed=landed):
                f=self.ready('offline-copy');request=self.source_request(f)
                child=self.child(f,body,json.dumps(request),'landed' if landed else 'not-landed')
                unknown=json.loads(child.stdout);self.assertFalse(unknown['ok'],unknown)
                self.assertEqual(unknown['commit_state'],'unknown');self.assertIsNone(unknown['durable_committed'])
                self.assertEqual(len(self.query(f,'SELECT * FROM pm_commits WHERE operation_id=?',(request['operation_id'],))),int(landed))
                recovered=self.invoke_child(f,'commit_memory',dict(request,request_id=str(uuid.uuid4())))
                self.assertTrue(recovered['ok'],recovered);self.assertTrue(recovered['durable_committed']);self.assertEqual(recovered['replayed'],landed)
                self.assertEqual(len(self.query(f,'SELECT * FROM pm_versions WHERE operation_id=?',(request['operation_id'],))),2)
                before=self.sqlstate(f);again=self.invoke_child(f,'commit_memory',dict(request,request_id=str(uuid.uuid4())))
                self.assertTrue(again['replayed']);self.assertEqual(recovered['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_I09_effect_ack_loss_repeated_fresh_recovery_never_reexecutes(self):
        effect="""
import sqlite3
with sqlite3.connect(sys.argv[4]) as db:
 db.execute('CREATE TABLE IF NOT EXISTS effects(effect_key TEXT PRIMARY KEY, executions INTEGER NOT NULL)')
 db.execute('INSERT INTO effects VALUES(?,1) ON CONFLICT(effect_key) DO NOTHING',(sys.argv[5],))
os._exit(85)
"""
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);plan,_=self.reserve(f,typ='external_operation');aid=plan['action']['action_id'];key=plan['action']['external_key']
                ledger=f.core.project_root/'synthetic-provider.sqlite'
                self.child(f,effect,str(ledger),key)
                unknown=f.core.execute('request_progress',self.observe_req(f,aid));self.assertTrue(unknown['ok'],unknown)
                before=self.sqlstate(f)
                for _ in range(3):
                    recovered=self.invoke_child(f,'resume_task',self.resume_request(f))
                    self.assertFalse(recovered['data']['mutation_ready']);self.assertFalse(recovered['data']['effect_executed'])
                    actions=recovered['data']['selected_request']['actions'];self.assertEqual(actions[0]['state'],'unknown')
                self.assertEqual(before,self.sqlstate(f))
                # The application performs a read-only reconciliation lookup of
                # the existing original key, then registers its independent witness.
                with sqlite3.connect(ledger) as db:self.assertEqual(db.execute('SELECT executions FROM effects WHERE effect_key=?',(key,)).fetchone()[0],1)
                evidence=self.external(f,plan);witness=copy.deepcopy(f.core.action_evidence_registry['test.synthetic']['witnesses'][evidence['witness_id']])
                out=f.core.execute('request_progress',self.observe_req(f,aid,state='verified',evidence=[evidence]));self.assertTrue(out['ok'],out)
                self.adapter(f);self.external_adapter(f,witness)
                before=self.sqlstate(f)
                for _ in range(3):
                    read=f.core.execute('resume_task',self.resume_request(f));self.assertFalse(read['data']['effect_executed']);self.assertFalse(read['data']['mutation_ready'])
                    observations=read['data']['evidence_reconciliation'];self.assertTrue(any(x['status']=='verified' and x['external_key']==key for x in observations),observations)
                self.assertEqual(before,self.sqlstate(f))
                with sqlite3.connect(ledger) as db:self.assertEqual(db.execute('SELECT SUM(executions),COUNT(*) FROM effects').fetchone(),(1,1))
