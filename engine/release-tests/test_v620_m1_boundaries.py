# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Additional foundation boundaries; synthetic policy assertions are NOT timing."""
from test_v620_m1 import M1Fixture,ROOT,SCRIPTS
from test_v610_workers import WorkerTests
import contextlib,copy,hashlib,json,os,sqlite3,tempfile,unittest,uuid
from pathlib import Path
from unittest import mock
import v620_m1_policy as P

class BoundaryTests(M1Fixture):
 def test_nonempty_source_vectors_and_checkpoint_bytes_survive(self):
  w=WorkerTests();w.setUp();self.addCleanup(w.doCleanups)
  w.enable_provider();self.assertTrue(w.commit([w.mutation(record_id='kept-task')])['ok']);w.worker();w.prepare()
  checkpoint=w.mutate('checkpoint_task',payload=w.cp());self.assertTrue(checkpoint['ok'],checkpoint)
  tables={'durable':['tasks','pm_records','pm_versions','embeddings','pm_vectors','pm_jobs'], 'continuity':['checkpoints','pm_checkpoint_meta','pm_delivery_inbox']}
  before={}
  for plane,names in tables.items():
   for name in names:before[(plane,name)]=self.query(w,'SELECT * FROM '+name,plane=plane)
  identity={k:w.identity[k] for k in ('project_id','store_epoch','host_session_key','agent_id')}
  req={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**identity,'confirmed':True,'quiesced':True,'deadline_ms':30000}
  r=w.core.execute('migrate_project',req);self.assertTrue(r['ok'],r)
  for (plane,name),rows in before.items():
   cols=list(rows[0]) if rows else None
   after=self.query(w,'SELECT '+(','.join(cols) if cols else '*')+' FROM '+name,plane=plane)
   self.assertEqual(after,rows)
  self.assertTrue(before[('durable','pm_vectors')]);self.assertTrue(before[('continuity','checkpoints')])
 def test_bound_notice_only_increments_affected_run_and_foreign_hint_refuses(self):
  f=self.fixture(migrate=False);first=f.identity['task_run_id'];f.identity.pop('task_run_id');f.identity.pop('context_generation');f.open_task('second');second=f.identity['task_run_id']
  self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])
  req=self.notice(f,observation={'task_run_id':first});self.assertTrue(f.core.execute('request_notice',req)['ok'])
  versions={r['task_run_id']:r['input_revision'] for r in self.query(f,'SELECT task_run_id,input_revision FROM pm_task_runs')}
  self.assertEqual(versions[first],1);self.assertEqual(versions[second],0)
  other=copy.deepcopy(req);other['host_session_key']='test:foreign';other['notice']['event_id']='EVT-'+str(uuid.uuid4())
  r=f.core.execute('request_notice',other);self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'IDENTITY_REQUIRED');self.assertTrue(r['notice_persisted'])
  self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),1)
 def test_control_receipt_conflicts_do_not_rebind_or_increment(self):
  f=self.fixture();req=self.notice(f);r=f.core.execute('request_notice',req);self.assertTrue(r['ok'],r)
  event=r['data']['event_id'];env=r['data']['envelope_sha256'];op=str(uuid.uuid4())
  arguments={'event_id':event,'expected_envelope_sha256':env,'confirmed':True,'task_run_id':f.identity['task_run_id'],'operation_id':op}
  a=self.api(f,'notice_bind',**arguments);self.assertTrue(a['ok'],a);before=self.sqlstate(f)
  b=self.api(f,'notice_bind',**arguments);self.assertTrue(b['ok']);self.assertEqual(self.sqlstate(f),before)
  changed={**arguments,'confirmed':False};c=self.api(f,'notice_bind',**changed);self.assertFalse(c['ok']);self.assertEqual(self.sqlstate(f),before)
  changed={**arguments,'task_run_id':'other-run'};c=self.api(f,'notice_bind',**changed);self.assertEqual(c['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(self.sqlstate(f),before)
 def test_directory_sync_failure_reports_file_uncertainty(self):
  f=self.fixture();req=self.notice(f);m,x=self.foundation(f);original=x._sync_dir
  def fail(path):
   pending=self.notice_path(f,req['notice']['event_id'],'pending')
   if Path(path)==pending.parent and pending.exists():raise OSError('directory sync unavailable')
   return original(path)
  with mock.patch.object(x,'_sync_dir',side_effect=fail):r=x.execute('request_notice',req)
  self.assertFalse(r['ok']);self.assertIsNone(r['notice_persisted']);self.assertFalse(r['retry_safe']);self.assertEqual(r['data']['notice_file_publication'],'unknown')
  self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[])
  self.assertTrue(f.core.execute('request_notice',req)['ok'])
 def test_new_api_cannot_create_missing_or_upgrade_legacy_pair(self):
  f=self.fixture(migrate=False)
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);memory=root/'project_memory';memory.mkdir();(memory/'config.yaml').write_text('embeddings:\n  mode: off\n')
   core=f.module.Core(f.legacy,str(memory/'memory.sqlite'),direct_io=True)
   r=core.execute('migrate_project',f.m1_request);self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'MIGRATION_INPUT_UNSUPPORTED');self.assertFalse((memory/'memory.sqlite').exists())
 def test_failed_export_preconditions_are_machine_checkable(self):
  # The actual exporter additionally reopens archives and reconstructs all files.
  required=['memory_v62.py','memory_v62_schema.py','memory_v61.py','memory_v61_adapter.py','memory_db.py']
  self.assertTrue(all((SCRIPTS/n).is_file() and (SCRIPTS/n).stat().st_size>0 for n in required))
  self.assertTrue((ROOT/'release-tests/test_v620_m1.py').is_file())

class PolicyMappingTests(unittest.TestCase):
 def setUp(self):
  self.policy=json.loads((ROOT/'release-tests/v620_m1_numerical_policy.json').read_text())
  self.rows=[{'gate_id':g,'workload':w,'comparison':c,'statistic_value':rule['threshold']} for (g,w),(c,rule) in P.expected_cases(self.policy).items()]
 def test_u10_uses_same_candidate_ablation_and_common_cases_keep_r7(self):
  self.assertFalse(P.verify_case_rows(self.policy,self.rows)['runtime_or_performance_qualified'])
  for row in self.rows:
   if row['gate_id'] in ('N12','N13'):
    expected='combined_6.2_handoff_on_vs_off' if row['workload']=='U10-sustained' else 'combined_6.2_vs_exact_R7'
    self.assertEqual(row['comparison'],expected)
 def test_wrong_comparator_missing_duplicate_and_independent_thresholds_reject(self):
  for index,row in enumerate(self.rows):
   with self.subTest(gate=row['gate_id'],workload=row['workload']):
    altered=copy.deepcopy(self.rows);altered[index]['comparison']='invented_R7_active_request'
    with self.assertRaises(ValueError):P.verify_case_rows(self.policy,altered)
    with self.assertRaises(ValueError):P.verify_case_rows(self.policy,self.rows[:index]+self.rows[index+1:])
    with self.assertRaises(ValueError):P.verify_case_rows(self.policy,self.rows+[row])
    altered=copy.deepcopy(self.rows);rule=P.expected_cases(self.policy)[(row['gate_id'],row['workload'])][1]
    altered[index]['statistic_value']+=.1 if rule['operator']=='<=' else -.1
    with self.assertRaises(ValueError):P.verify_case_rows(self.policy,altered)

if __name__=='__main__':unittest.main(verbosity=2)
