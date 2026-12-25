#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Run retained regressions and 6.1 contracts; report pending native gates explicitly."""
from __future__ import annotations
import argparse,hashlib,json,os,platform,sqlite3,subprocess,sys,time,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];TESTS=ROOT/'release-tests'
# Patterns identify executable evidence. The report preserves exact test names, not just a count.
PATTERNS={
'T01':['all_source_kinds'], 'T02':['three_and_five_processes_compare','whole_batch_rejected'], 'T03':['changed_dependency'], 'T04':['new_required_constraint'],
'T05':['indexed_required_selector','explicit_conflict_and_atomic_supersession','acceptance_and_tombstone'], 'T06':['unrelated_branch_change'], 'T07':['indexed_required_selector','scope_prefixes','worktree_registration','narrow_optional_evidence_filter'],
'T08':['concurrent_identical_retries','receipt_replays_after','committed_receipt_replays_even_if_path'], 'T09':['process_death_before_and_after'], 'T10':['process_death_before_and_after','postcommit_fault'], 'T11':['ftseventjob_failures'],
'T12':['uncertain_copy_publication','partial_restore_reports_unknown'], 'T13':['claim_release_reclaim','lease_expiry'], 'T14':['receipt_replay_precedes','claim_release_reclaim'],
'T15':['separate_runs_bind','checkpoint_receipt_and_cross_task','three_and_five_processes'], 'T16':['worktree_registration','unrelated_branch_change','checkpoint_observes_registered_worktree'], 'T17':['acceptance_and_downgrade'],
'T18':['explicit_conflict_and_atomic_supersession','expand_retains_requested'], 'T19':['conceptual_retrieval','expand_retains_requested'], 'T20':['missing_provider_blocked','invalid_provider_result'],
'T21':['required_byte_budget'], 'T22':['final_unicode_budget','phase1_exact_token_claim'], 'T23':['exact_token'], 'T24':['expand_retains_requested'],
'T25':['prepare_race_retries'], 'T26':['change_cursor_integrity'], 'T27':['cleanup_keeps_history','restore_rotates_epoch'], 'T28':['receipt_replays_after_context_reset','pending_emergency_blocks'],
'T29':['native_hook_prepost','duplicate_host_event','hook_crash_after_dedupe'], 'T30':['old_delivery_does_not_clear','pending_emergency_blocks'], 'T31':['pending_emergency','hook_crash_after_dedupe'],
'T32':['checkpoint_receipt_and_cross_task','091_checkpoint_keys'], 'T33':['source_delivery_materializes','follow_up_failure_never'], 'T34':['delivery_crash_after_inbox'],
'T35':['old_delivery_does_not_clear'], 'T36':['expired_worker_claim','retry_limit_is_bounded'], 'T37':['expired_worker_claim','provider_late_source'],
'T38':['097_changed_provider','provider_late_source'], 'T39':['retry_limit_is_bounded','missing_provider_blocked'], 'T40':['projection_source_race','follow_up_failure_never'],
'T41':['broken_projections_never_replace','test_055','test_056'], 'T42':['ferry_v2_consumption','096_failed_vector'], 'T43':['phase1_false_profile','test_073','test_074','test_075','test_078'],
'T44':['prewrite_backup_failure','mandatory_preimage_failure','uncertain_copy_publication'], 'T45':['each_migration_stage','migration_preserves_legacy'],
'T46':['migration_preserves_legacy'], 'T47':['raw_writer_rejected','phase1_observer','unsupported_legacy_write'], 'T48':['restore_rotates_epoch','restore_crash_after','partial_restore'],
'T49':['secret_key_redaction','hook_adapter_routes','uuid_that_looks_like'], 'T50':['checkpoint_cleanup_preserves','cleanup_keeps_history'], 'T51':['lease_expiry_and_clock'],
'T52':['cli_single_json','registered_mutation','transport_serialization','hook_adapter_routes','source_delivery_materializes'], 'T53':['test_040','test_064'],
'T55':['absent_fts_fallback'], 'T56':['indexed_required_selector'],
'X01':['088_registered_upgrade','089_postflight'], 'X02':['090_observer'], 'X03':['091_checkpoint_keys'], 'X04':['092_slow_provider','093_late_embedding','094_provider_failure','095_file_hashing','097_changed_provider'], 'X05':['test_040','test_064'], 'X06':['checkpoint_postcommit','transport_serialization','registered_mutation_postflight']}

def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def flatten(suite):
 for t in suite:
  if isinstance(t,unittest.TestSuite):yield from flatten(t)
  else:yield t
class Results(unittest.TextTestResult):
 def __init__(self,*a,**kw):super().__init__(*a,**kw);self.passed=[];self.subtests=[]
 def addSuccess(self,t):self.passed.append(t.id());super().addSuccess(t)
 def addSubTest(self,test,subtest,error):
  params={str(k):v if isinstance(v,(str,int,float,bool,type(None))) else repr(v) for k,v in subtest.params.items()}
  self.subtests.append({'test':test.id(),'parameters':params,'key':test.id()+'::'+json.dumps(params,sort_keys=True,separators=(',',':')),'passed':error is None})
  super().addSubTest(test,subtest,error)

def main():
 p=argparse.ArgumentParser();p.add_argument('--legacy-archive',type=Path,action='append',default=[]);p.add_argument('--baseline-mac-zip',type=Path);p.add_argument('--baseline-windows-zip',type=Path);p.add_argument('--reviewed-604-mac-root',type=Path);p.add_argument('--reviewed-604-windows-root',type=Path);p.add_argument('--profile',choices=['local-direct','offline-copy'],default='local-direct');p.add_argument('--clients',default='1,3,5');p.add_argument('--case',default='all');p.add_argument('--seed',type=int,default=610);p.add_argument('--target-platform',choices=['mac-linux','windows'],default='mac-linux');p.add_argument('--report',required=True);a=p.parse_args()
 os.environ.setdefault('PYTHONDONTWRITEBYTECODE','1');sys.dont_write_bytecode=True;sys.path.insert(0,str(TESTS));os.environ['PROJECT_MEMORY_RELEASE_ROOT']=str(ROOT)
 # 6.6.8 (F61): no detached background chores from test hooks or servers (their stores are deleted).
 os.environ.setdefault('PROJECT_MEMORY_BACKGROUND','0')
 inherited_direct_io=os.environ.get('MEMORY_DIRECT_IO')
 # Each disposable fixture selects its own profile through config/arguments.
 # Remove the live workspace override; do not force a different global mode.
 os.environ.pop('MEMORY_DIRECT_IO',None)
 for key,name in [('PROJECT_MEMORY_MAC_LINUX_RELEASE_ROOT','MAC-Linux_Project_Memory_6.1.0'),('PROJECT_MEMORY_WINDOWS_RELEASE_ROOT','WINDOWS_Project_Memory_6.1.0')]:
  if (ROOT.parent/name).is_dir():os.environ.setdefault(key,str(ROOT.parent/name))
 if set(map(int,a.clients.split(',')))!={1,3,5}:p.error('The complete acceptance route requires clients 1,3,5; targeted cases are selected with --case.')
 suite=unittest.defaultTestLoader.discover(str(TESTS),pattern='test_*.py');tests=list(flatten(suite))
 if a.case!='all':
  if a.case not in PATTERNS:p.error('Unknown case ID')
  tests=[t for t in tests if any(x in t.id() for x in PATTERNS[a.case])]
 started=time.perf_counter();result=unittest.TextTestRunner(verbosity=2,resultclass=Results).run(unittest.TestSuite(tests));passed=set(result.passed);all_ids={t.id() for t in tests}
 contract_path=TESTS/'r2-scenarios.json';contract=json.loads(contract_path.read_text())
 missing_retained=sorted(set(contract['retained_r1_tests'])-all_ids)
 missing_r2=sorted(set(contract['retained_r2_tests'])-all_ids)
 missing_r3=sorted(set(contract['retained_r3_tests'])-all_ids)
 missing_r4=sorted(set(contract['retained_r4_tests'])-all_ids)
 missing_r5=sorted(set(contract['retained_r5_tests'])-all_ids)
 missing_r6=sorted(set(contract['retained_r6_tests'])-all_ids)
 passed_variants={x['key'] for x in result.subtests if x['passed']}
 coverage={}
 for name,entry in contract['scenarios'].items():
  variants=entry['variants'];covered=[x for x in variants if x in passed_variants]
  status='passed' if all(x in passed for x in entry['tests']) and covered==variants else 'failed' if set(entry['tests'])&all_ids else 'pending'
  coverage[name]={'status':status,'tests':entry['tests'],'required_variants':variants,'passed_variants':covered,'requirements':entry['requirements']}
 matrix={}
 for case,boundary in contract['requirements'].items():
  patterns=PATTERNS.get(case,[])
  names={t for t in all_ids if any(pattern in t for pattern in patterns)}
  for entry in contract['scenarios'].values():
   if case in entry['requirements']:names.update(entry['tests'])
  status='bounded_pass' if names and names.issubset(passed) else 'failed' if names else 'pending'
  if status=='bounded_pass' and boundary['coverage']=='complete_portable_contract':status='passed'
  if case=='T54':status='pending'
  matrix[case]={'status':status,'tests':sorted(names),**boundary}
 audits=[]
 archives=[x for x in [a.baseline_mac_zip,a.baseline_windows_zip] if x]+a.legacy_archive
 for root in [a.reviewed_604_mac_root,a.reviewed_604_windows_root]:
  if root:
   helper=root/'codex-skills-folder/project-memory/scripts/memory_db.py'
   if sha(helper)!='ada5105d4e014bc1c7f30b31705c80b8d8587c56ae7998bb688fb1435b820531':raise SystemExit('Reviewed R2 helper hash mismatch')
   label='MAC-LINUX' if 'MAC-Linux' in root.name else 'WINDOWS';archive=root.parent/f'SEND-THIS-TO-{label}-v6.0.4-REVIEW-R2.zip'
   if archive.exists():archives.append(archive)
 if archives:
  destination=Path(a.report).resolve().parent/'UPGRADE-PRESERVATION.json';cmd=[sys.executable,'-B',str(TESTS/'audit_v610_upgrade.py'),'--report',str(destination)]
  for path in archives:cmd.extend(['--legacy-archive',str(path.resolve())])
  run=subprocess.run(cmd,capture_output=True,text=True,timeout=240);audits.append({'kind':'actual_archives','passed':run.returncode==0,'report_sha256':sha(destination) if destination.exists() else None,'archive_sha256':{x.name:sha(x) for x in archives},'output_tail':run.stdout[-1500:] if run.returncode else ''})
 native={'windows':False,'linux':False,'macos_gui':False,'loaded_sqlite_certified':False,'actual_execution':platform.system(),'reason':'No external native qualification report supplied.'}
 report={'report_version':2,'release_version':'6.1.0','candidate_revision':7,'target_platform':a.target_platform,'execution_platform':platform.platform(),'python_version':platform.python_version(),'python_executable':sys.executable,'sqlite_version':sqlite3.sqlite_version,'sqlite_source_id':sqlite3.connect(':memory:').execute('SELECT sqlite_source_id()').fetchone()[0],
  'fixture_environment':{'inherited_MEMORY_DIRECT_IO':inherited_direct_io,'legacy_default':'fixture-selected; no inherited override','v61_profiles':'explicit per fixture'},'profile':a.profile,'profile_semantics':'Full inventory runs; individual direct/offline fixtures and exact variants are reported. This flag does not turn direct-only tests into offline tests.','clients':[1,3,5],'seed':a.seed,'command':sys.argv,'tests_run':result.testsRun,'passed':len(result.passed),'passed_tests':sorted(result.passed),'discovered_tests':sorted(all_ids),'retained_r1_tests_missing':missing_retained,'retained_r2_tests_missing':missing_r2,'retained_r3_tests_missing':missing_r3,'retained_r4_tests_missing':missing_r4,'retained_r5_tests_missing':missing_r5,'retained_r6_tests_missing':missing_r6,'required_scenarios':sorted(contract['scenarios']),'scenario_contract_sha256':sha(contract_path),'scenario_coverage':coverage,'subtests':result.subtests,'failures':[{'test':t.id(),'trace':v} for t,v in result.failures],'errors':[{'test':t.id(),'trace':v} for t,v in result.errors],'skipped':[{'test':t.id(),'reason':v} for t,v in result.skipped],
  'successful':result.wasSuccessful() and not result.skipped and not missing_retained and not missing_r2 and not missing_r3 and not missing_r4 and not missing_r5 and not missing_r6 and all(x['passed'] for x in audits),'matrix':matrix,'native':native,'audits':audits,'core_sha256':sha(ROOT/'codex-skills-folder/project-memory/scripts/memory_v61.py'),'helper_sha256':sha(ROOT/'codex-skills-folder/project-memory/scripts/memory_db.py'),'facade_sha256':sha(ROOT/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'),'hook_sha256':sha(ROOT/'codex-skills-folder/project-memory/scripts/continuity_hook.py'),'test_sources_sha256':{x.relative_to(ROOT).as_posix():sha(x) for x in sorted(TESTS.rglob('*.py'))},'certified':False,'elapsed_seconds':time.perf_counter()-started}
 path=Path(a.report);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(report,indent=2,sort_keys=True)+'\n');print(f'Executed {result.testsRun}, passed {len(result.passed)}. Native qualification remains pending.');return 0 if report['successful'] else 1
if __name__=='__main__':raise SystemExit(main())
