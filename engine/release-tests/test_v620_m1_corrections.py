# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""M1-R2: disposable SQLite, injected I/O faults, no native-host claims.

Run against unmodified M1 plus this file for red controls; original M1 tests
remain independently represented. No implementation or database lives outside
fixture temporary directories.
"""
from test_v620_m1 import M1Fixture, ROOT, SCRIPTS
from test_v610_core import load
from test_v610_adapters import StubServer
from pathlib import Path
from unittest import mock
import copy, hashlib, json, os, sqlite3, subprocess, sys, types, uuid, unittest

PROFILES=('local-direct','offline-copy')

class CorrectionFixture(M1Fixture):
    def interrupt(self,f,stage=1):
        def fault(name,core,details):
            if name=='m1_after_stage' and details['stage']==stage:
                raise SystemExit('injected interruption at journal stage '+str(stage))
        f.core.fault_hook=fault
        with self.assertRaises(SystemExit):f.core.execute('migrate_project',f.m1_request)
        f.core.fault_hook=None
        return json.loads((f.memory/'runtime/migration-v8.json').read_text())

    def paths(self,f,request):
        _,x=self.foundation(f);x.request=request
        return x._notice_paths(request['notice']['event_id'])

    def outage(self,f,request):
        with mock.patch.object(f.core,'connection',side_effect=f.module.PMError('STORAGE_BUSY','injected database unavailable')):
            return f.core.execute('request_notice',request)

    def pending_files(self,f):
        p=f.memory/'runtime/pending'
        return {str(x.relative_to(p)):x.read_bytes() for x in p.rglob('*.json')} if p.exists() else {}

    def committed(self,response):
        self.assertEqual(response['commit_state'],'committed',response)
        self.assertTrue(response['durable_committed'],response)
        self.assertTrue(response['continuity_committed'],response)
        self.assertFalse(response['retry_safe'],response)
        self.assertTrue(response['same_request_retry_safe'],response)
        self.assertIsNotNone(response.get('receipt_id'),response)
        self.assertEqual(response['receipt_id'],response['data']['receipt_id'])

class MigrationCorrectionTests(CorrectionFixture):
    def test_m101_api1_stage_one_task_open_refuses_and_exact_migration_resumes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile,migrate=False);j=self.interrupt(f);before=self.sqlstate(f)
                r=f.core.execute('task_open',f.req(operation_id=str(uuid.uuid4()),task_id='NEW',worktree_id='WT-main',objective='must not be accepted'))
                self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'RECOVERY_REQUIRED');self.assertEqual(self.sqlstate(f),before)
                resumed=f.core.execute('migrate_project',f.m1_request);self.assertTrue(resumed['ok'],resumed)
                self.assertTrue(resumed['data']['historical_preservation_checked'])

    def test_m101_core_cli_mcp_hook_and_maintenance_refuse_incomplete_migration(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile,migrate=False);self.interrupt(f);before=self.sqlstate(f)
                request=f.req(operation_id=str(uuid.uuid4()),task_id='NEW',worktree_id='WT-main',objective='blocked')
                for operation,extra in [('maintenance',{'action':'reindex_fts','confirmed':True}),('restore_project',{}),('migrate_project',{'confirmed':True,'quiesced':True}),('jobs_run',{'max_jobs':1}),('hook_event',{'event_name':'PreCompact','event_id':'new-hook'})]:
                    with self.subTest(route='core-'+operation):
                        r=f.core.execute(operation,f.req(**({} if operation=='jobs_run' else {'operation_id':str(uuid.uuid4())}),**extra))
                        self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'RECOVERY_REQUIRED',r)
                flags=['--direct-io'] if profile=='local-direct' else ['--no-direct-io']
                p=subprocess.run([sys.executable,'-B',str(SCRIPTS/'memory_db.py'),str(f.db),'task_open','--request-json','-',*flags],input=json.dumps(request),text=True,capture_output=True,timeout=20)
                self.assertNotEqual(p.returncode,0);self.assertEqual(json.loads(p.stdout)['error']['code'],'RECOVERY_REQUIRED')
                args=f.legacy.build_parser().parse_args([*(['--direct-io'] if profile=='local-direct' else []),str(f.db),'upsert_task','--id','bad','--status','active','--summary','No bypass']);args.direct_io=profile=='local-direct';args.operation_id=str(uuid.uuid4())
                legacy_result=f.legacy.execute_command(args);self.assertFalse(legacy_result['ok']);self.assertEqual(legacy_result['error']['code'],'RECOVERY_REQUIRED')
                sdk=types.ModuleType('mcp.server');sdk.MCPServer=StubServer
                from support_mcp_702 import stub_types
                with mock.patch.dict(sys.modules,{'memory_db':f.legacy,'mcp':types.ModuleType('mcp'),'mcp.server':sdk,'mcp.types':stub_types()}):
                    facade=load('m1r2_facade',ROOT/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py');server=facade.build_server()
                facade.ALLOWED_ROOTS[:]=[str(f.root)];facade.DIRECT_IO=profile=='local-direct'
                r=server.tools['memory_call']('task_open',request,str(f.root));self.assertEqual(r['error']['code'],'RECOVERY_REQUIRED')
                pending=self.pending_files(f);hook=load('m1r2_hook',SCRIPTS/'memory_v61_hook.py')
                with mock.patch.dict(os.environ,{'MEMORY_DIRECT_IO':'1' if profile=='local-direct' else '0'}):
                    handled,r=hook.handle(str(f.root),str(f.db),str(SCRIPTS/'memory_db.py'),{'hook_event_name':'PreCompact','session_id':'chat-A','agent_id':'root','task_run_id':f.identity['task_run_id']},'test')
                self.assertTrue(handled);self.assertIn('RECOVERY REQUIRED',r['message']);self.assertEqual(self.pending_files(f),pending)
                self.assertEqual(self.sqlstate(f),before)
                self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])

    def test_m101_write_connection_maintenance_and_pending_fallback_refuse(self):
        for profile in PROFILES:
            for plane in ('durable','continuity'):
                with self.subTest(profile=profile,plane=plane):
                    f=self.fixture(profile,migrate=False);self.interrupt(f);before=self.sqlstate(f)
                    with self.assertRaises(f.module.PMError):
                        with f.core.connection(plane=plane,write=True,maintenance=True):pass
                    with self.assertRaises(f.module.PMError):f.core.write_pending_reset(f.req(operation_id=str(uuid.uuid4())))
                    self.assertEqual(self.sqlstate(f),before)

    def test_m101_after_guard_acquisition_rechecks_and_discovery_remains_readonly(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile,migrate=False);original=f.core._guard;trigger=[]
                def guarded(path,*a,**k):
                    if str(path)==str(f.db) and not trigger:
                        trigger.append(True);self.interrupt(f)
                    return original(path,*a,**k)
                with mock.patch.object(f.core,'_guard',side_effect=guarded):
                    with self.assertRaises(f.module.PMError):
                        with f.core.connection(write=True,maintenance=True):pass
                before=self.sqlstate(f);r=self.api(f,'discover');self.assertTrue(r['ok'],r);self.assertEqual(self.sqlstate(f),before)

    def test_m102_completed_replay_uses_exact_persisted_receipt(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);before=self.sqlstate(f)
                a=f.core.execute('migrate_project',f.m1_request);self.assertTrue(a['ok']);self.committed(a)
                b=f.core.execute('migrate_project',{**f.m1_request,'request_id':str(uuid.uuid4())});self.committed(b)
                self.assertTrue(b['replayed']);self.assertEqual(a['receipt_id'],b['receipt_id']);self.assertEqual(self.sqlstate(f),before)
                self.assertEqual(b['data']['persisted_operation_result'],json.loads(self.query(f,"SELECT result_json FROM pm_commits WHERE operation_type='migrate_project_v8'")[0]['result_json']))

    def test_m102_final_journal_failure_and_identical_recovery_keep_known_planes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile,migrate=False)
                def fault(n,c,d):
                    if n=='m1_before_journal' and d['stage']==6:raise OSError('injected stage6 failure')
                f.core.fault_hook=fault;r=f.core.execute('migrate_project',f.m1_request);self.assertFalse(r['ok']);self.committed(r)
                self.assertEqual(r['data']['persisted_stage'],5);self.assertFalse(r['data']['paired_foundation_complete']);before=self.sqlstate(f)
                f.core.fault_hook=None;later=f.core.execute('migrate_project',f.m1_request);self.assertTrue(later['ok']);self.committed(later)
                self.assertEqual(r['receipt_id'],later['receipt_id']);self.assertEqual(self.sqlstate(f),before)

    def test_m102_known_aftercommit_and_unknown_publication_are_not_conflated(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile,migrate=False)
                def fault(n,c,d):
                    if n=='after_commit' and d['plane']=='durable' and c.committed_planes['durable']==2:
                        raise OSError('receipt committed then observer failed')
                f.core.fault_hook=fault;r=f.core.execute('migrate_project',f.m1_request);self.assertFalse(r['ok']);self.committed(r)
                self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE receipt_id=?",(r['receipt_id'],))),1)
                f.core.fault_hook=None;self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])
        f=self.fixture('offline-copy',migrate=False);real=f.legacy._streamed_atomic_copy;once=[]
        def replace(src,dest,*a,**k):
            result=real(src,dest,*a,**k)
            if str(dest)==str(f.db) and not once:once.append(True);raise OSError('ambiguous published copy')
            return result
        from compat_publication import copy_publication
        with copy_publication(f.core,replace):r=f.core.execute('migrate_project',f.m1_request)
        self.assertEqual(r['commit_state'],'unknown');self.assertIsNone(r['durable_committed']);self.assertFalse(r['retry_safe']);self.assertFalse(r['data']['paired_foundation_complete'])
        self.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])

    def test_m103_missing_altered_config_helper_and_db_preimages_stop_without_writes(self):
        for profile in PROFILES:
            for name in ('config.yaml','scripts/helper.py','durable','continuity'):
                for change in ('missing','altered'):
                    with self.subTest(profile=profile,preimage=name,change=change):
                        f=self.fixture(profile,migrate=False);scripts=f.memory/'scripts';scripts.mkdir(exist_ok=True);(scripts/'helper.py').write_text('# immutable helper preimage\n')
                        j=self.interrupt(f)
                        path=f.memory/j['backups'][name]['path'] if name in ('durable','continuity') else f.memory/'runtime/migrations'/j['migration_id']/'files'/name
                        if change=='missing':path.unlink()
                        else:path.write_bytes(path.read_bytes()+b'altered')
                        before=self.sqlstate(f);r=f.core.execute('migrate_project',f.m1_request)
                        self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'RECOVERY_REQUIRED',r);self.assertEqual(self.sqlstate(f),before)
                        self.assertFalse(r['data']['paired_foundation_complete'])
                        if change=='missing':self.assertFalse(path.exists())

    def test_m103_preimage_removed_after_validation_blocks_next_stage_or_completion(self):
        for profile in PROFILES:
            for stage in (2,4,5):
                with self.subTest(profile=profile,stage=stage):
                    f=self.fixture(profile,migrate=False);j=self.interrupt(f,stage)
                    p=f.memory/'runtime/migrations'/j['migration_id']/'files/config.yaml';p.unlink();before=self.sqlstate(f)
                    r=f.core.execute('migrate_project',f.m1_request);self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'RECOVERY_REQUIRED');self.assertEqual(self.sqlstate(f),before)
                    self.assertEqual(json.loads((f.memory/'runtime/migration-v8.json').read_text())['stage'],stage)

    def test_m103_completed_replay_revalidates_preimages(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);j=json.loads((f.memory/'runtime/migration-v8.json').read_text())
                p=f.memory/'runtime/migrations'/j['migration_id']/'files/config.yaml';p.unlink();before=self.sqlstate(f)
                r=f.core.execute('migrate_project',f.m1_request);self.assertFalse(r['ok'],r);self.assertFalse(r['data']['paired_foundation_complete']);self.committed(r);self.assertEqual(self.sqlstate(f),before)

    def test_m102_direct_commit_unknown_preserves_uncertainty_then_exact_replay(self):
        f=self.fixture('local-direct',migrate=False);real=f.legacy.MemoryConnection.commit;once=[]
        def ambiguous(conn):
            result=real(conn)
            if getattr(conn,'direct_store',False) and not once:
                once.append(True);conn.commit_unknown=True
                raise sqlite3.OperationalError('injected observer unable to determine direct commit')
            return result
        with mock.patch.object(f.legacy.MemoryConnection,'commit',ambiguous):r=f.core.execute('migrate_project',f.m1_request)
        self.assertTrue(once);self.assertFalse(r['ok']);self.assertEqual(r['commit_state'],'unknown');self.assertIsNone(r['durable_committed']);self.assertFalse(r['retry_safe'])
        recovered=f.core.execute('migrate_project',f.m1_request);self.assertTrue(recovered['ok'],recovered);self.committed(recovered)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_commits WHERE operation_type='migrate_project_v8'")),1)

    def test_m103_inflight_preimage_loss_stops_at_the_current_stage(self):
        for profile in PROFILES:
            for stage in (2,4,5):
                with self.subTest(profile=profile,stage=stage):
                    f=self.fixture(profile,migrate=False);witness=[]
                    def fault(name,core,details):
                        if name=='m1_after_stage' and details['stage']==stage:
                            j=json.loads((f.memory/'runtime/migration-v8.json').read_text())
                            (f.memory/'runtime/migrations'/j['migration_id']/'files/config.yaml').unlink()
                            witness.append(self.sqlstate(f))
                    f.core.fault_hook=fault;r=f.core.execute('migrate_project',f.m1_request);self.assertTrue(witness)
                    self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'RECOVERY_REQUIRED');self.assertEqual(self.sqlstate(f),witness[0])
                    self.assertEqual(r['data']['persisted_stage'],stage);self.assertFalse(r['data']['paired_foundation_complete'])

class NoticeCorrectionTests(CorrectionFixture):
    def test_m104_other_owner_64_pending_inputs_do_not_consume_own_capacity(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile)
                for _ in range(64):
                    req=self.notice(f);req['host_session_key']='test:owner-B';r=self.outage(f,req);self.assertTrue(r['notice_persisted'],r)
                r=self.api(f,'notice_status');self.assertTrue(r['ok'],r);self.assertEqual(r['data']['pending_capture_count'],0)
                own=f.core.execute('request_notice',self.notice(f));self.assertTrue(own['ok'],own)
                over=self.notice(f);over['host_session_key']='test:owner-B';r=self.outage(f,over)
                self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')

    def test_m104_corrupt_other_owner_is_isolated_but_affected_owner_fails_closed(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);req=self.notice(f);req['host_session_key']='test:owner-B';self.assertTrue(self.outage(f,req)['notice_persisted'])
                pending,_=self.paths(f,req);pending.write_text('{}')
                a=self.api(f,'notice_status');self.assertTrue(a['ok'],a);self.assertEqual(a['data']['pending_capture_count'],0)
                own=f.core.execute('request_notice',self.notice(f));self.assertTrue(own['ok'],own)
                b=self.api(f,'notice_status',host_session_key='test:owner-B');self.assertFalse(b['ok']);self.assertEqual(b['error']['code'],'RECOVERY_REQUIRED')
                self.assertEqual(pending.read_text(),'{}')

    def test_m104_genuinely_unknown_legacy_corruption_and_overflow_stay_blocked(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);folder=f.memory/'runtime/pending/intents';folder.mkdir(parents=True)
                (folder/('EVT-'+str(uuid.uuid4())+'.json')).write_text('{}')
                r=self.api(f,'notice_status');self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'RECOVERY_REQUIRED')
                for _ in range(64):(folder/('EVT-'+str(uuid.uuid4())+'.json')).write_text('{}')
                r=self.api(f,'notice_status');self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')

    def test_m104_owner_directory_symlink_and_identity_routing_tamper_refuse(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);req=self.notice(f);pending,_=self.paths(f,req);pending.parent.parent.mkdir(parents=True,exist_ok=True)
                pending.parent.symlink_to(f.root,target_is_directory=True)
                r=f.core.execute('request_notice',req);self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'SCOPE_MISMATCH')
                pending.parent.unlink();self.assertTrue(self.outage(f,req)['notice_persisted'])
                m,x=self.foundation(f);body=json.loads(pending.read_text());body.pop('integrity_sha256');body['immutable']['ingress_owner_key']='0'*64
                body['immutable_sha256']=f.module.digest(body['immutable']);body['integrity_sha256']=f.module.digest(body);pending.write_text(json.dumps(body))
                r=self.api(f,'notice_status');self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'RECOVERY_REQUIRED')

    def test_m104_legacy_flat_retry_preserves_original_envelope_and_import_deduplication(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);req=self.notice(f);self.assertTrue(self.outage(f,req)['notice_persisted']);pending,_=self.paths(f,req)
                legacy=f.memory/'runtime/pending/intents'/pending.name;raw=pending.read_bytes()
                if pending!=legacy:pending.replace(legacy)
                result=f.core.execute('request_notice',req);self.assertTrue(result['ok'],result)
                _,x=self.foundation(f);x.request=req;path,body=x._lookup_notice(req['notice']['event_id']);self.assertEqual(path.read_bytes(),raw)
                self.assertTrue(f.core.execute('request_notice',req)['ok']);self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),1)

    def test_m105_retry_after_file_publication_sync_failure_resyncs_before_known_persistence(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);req=self.notice(f);pending,_=self.paths(f,req);_,x=self.foundation(f);real=x._sync_dir
                def fail(path):
                    if Path(path)==pending.parent and pending.exists():raise OSError('injected published directory sync failure')
                    return real(path)
                with mock.patch.object(x,'_sync_dir',side_effect=fail):r=x.execute('request_notice',req)
                self.assertIsNone(r['notice_persisted']);self.assertTrue(pending.exists());self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[])
                _,x=self.foundation(f)
                with mock.patch.object(x,'_sync_dir',wraps=x._sync_dir) as sync:
                    with mock.patch.object(f.core,'connection',side_effect=f.module.PMError('STORAGE_BUSY','database unavailable')):later=x.execute('request_notice',req)
                self.assertTrue(later['notice_persisted'],later);self.assertFalse(later['notice_imported']);self.assertGreater(sync.call_count,0)
                self.assertIn(pending.parent,[Path(c.args[0]) for c in sync.call_args_list])

    def test_m105_retry_cannot_upgrade_unknown_while_sync_and_import_still_fail(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);req=self.notice(f);pending,_=self.paths(f,req);self.assertTrue(self.outage(f,req)['notice_persisted'])
                _,x=self.foundation(f)
                with mock.patch.object(x,'_sync_dir',side_effect=OSError('sync still unavailable')):
                    with mock.patch.object(f.core,'connection',side_effect=f.module.PMError('STORAGE_BUSY','database unavailable')):r=x.execute('request_notice',req)
                self.assertIsNone(r['notice_persisted'],r);self.assertEqual(r['data']['notice_file_publication'],'unknown');self.assertFalse(r['retry_safe'])
                self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[])

    def test_m105_created_directory_parent_durability_is_retried(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);req=self.notice(f);pending,_=self.paths(f,req);_,x=self.foundation(f);real=x._sync_dir;failed=[]
                def fail(path):
                    if pending.parent.exists() and Path(path)==pending.parent.parent and not failed:
                        failed.append(True);raise OSError('directory created but parent not synced')
                    return real(path)
                with mock.patch.object(x,'_sync_dir',side_effect=fail):r=x.execute('request_notice',req)
                self.assertFalse(r['ok']);self.assertTrue(failed);self.assertFalse(pending.exists())
                _,x=self.foundation(f)
                with mock.patch.object(x,'_sync_dir',wraps=x._sync_dir) as spy:
                    self.assertTrue(x.execute('request_notice',req)['ok'])
                self.assertIn(pending.parent.parent,[Path(c.args[0]) for c in spy.call_args_list])

    def test_m105_archive_boundaries_preserve_import_and_retry_durability(self):
        for profile in PROFILES:
            for when in ('before_pending_unlink','after_pending_unlink'):
                with self.subTest(profile=profile,when=when):
                    f=self.fixture(profile);req=self.notice(f);pending,processed=self.paths(f,req);_,x=self.foundation(f);real=x._sync_dir;failed=[]
                    def fail(path):
                        ready=processed.exists() and ((when=='before_pending_unlink' and Path(path)==processed.parent) or (when=='after_pending_unlink' and not pending.exists() and Path(path)==pending.parent))
                        if ready and not failed:failed.append(True);raise OSError('injected archive directory sync failure')
                        return real(path)
                    with mock.patch.object(x,'_sync_dir',side_effect=fail):r=x.execute('request_notice',req)
                    self.assertFalse(r['ok'],r);self.assertTrue(failed);self.assertTrue(r['notice_imported']);self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),1)
                    self.assertEqual(r['data'].get('notice_archive_state'),'unknown')
                    _,retry=self.foundation(f)
                    with mock.patch.object(retry,'_sync_dir',wraps=retry._sync_dir) as spy:later=retry.execute('request_notice',req)
                    self.assertTrue(later['ok'],later);self.assertEqual(later['data'].get('notice_archive_state'),'complete')
                    self.assertIn(pending.parent,[Path(c.args[0]) for c in spy.call_args_list]);self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),1)

class NoticePrivacyTests(CorrectionFixture):
    def test_m106_unsafe_identity_and_observation_fields_refuse_before_persistence(self):
        for profile in PROFILES:
            for field in ('host_session_key','agent_id','project_id','host_order_token','turn_id','task_run_id','worktree_id'):
                with self.subTest(profile=profile,field=field):
                    f=self.fixture(profile);req=self.notice(f);secret='password=SYNTHETIC_ONLY_SECRET_123'
                    if field in ('host_session_key','agent_id','project_id'):req[field]=secret
                    elif field=='host_order_token':req['notice'][field]='sk-SYNTHETIC_ONLY_1234567890'
                    else:req['notice']['observation'][field]=secret
                    r=f.core.execute('request_notice',req);self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'UNSAFE_NOTICE_METADATA',r)
                    self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[]);self.assertEqual(self.pending_files(f),{})
                    self.assertNotIn('SYNTHETIC_ONLY',json.dumps(r))

    def test_m106_raw_text_native_ids_and_path_metadata_refuse_without_identity_rewrite(self):
        for profile in PROFILES:
            for field in ('message_id','host','namespace','path','raw_turn'):
                with self.subTest(profile=profile,field=field):
                    f=self.fixture(profile);req=self.notice(f);m,x=self.foundation(f)
                    values={'host':'test','namespace':'test-message-v1','message_id':'message-unique'}
                    if field in values:values[field]='sk-SYNTHETIC_ONLY_1234567890'
                    if field=='raw_turn':req['notice']['observation']['turn_id']='please cancel all meetings tomorrow'
                    if field=='path':x.c.db=str(f.memory/'password=SYNTHETIC_ONLY_SECRET_123.sqlite')
                    ingress=m.IngressEvidence(**values,stable_per_message=True);req['notice'].pop('event_id')
                    r=x.execute('request_notice',req,ingress=ingress);self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'UNSAFE_NOTICE_METADATA',r)
                    self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[]);self.assertEqual(self.pending_files(f),{})

    def test_m106_screening_keeps_real_distinct_ids_and_original_first_observation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);req=self.notice(f,observation={'turn_id':'turn-shared','context_generation':0})
                a=f.core.execute('request_notice',req);self.assertTrue(a['ok'],a)
                changed=copy.deepcopy(req);changed['notice']['observation'].update(context_generation=1,turn_id='new-observation')
                b=f.core.execute('request_notice',changed);self.assertTrue(b['ok'],b);self.assertEqual(a['data']['envelope_sha256'],b['data']['envelope_sha256'])
                new=self.notice(f,observation={'turn_id':'turn-shared'});self.assertTrue(f.core.execute('request_notice',new)['ok']);self.assertEqual(len(self.query(f,'SELECT * FROM pm_input_events')),2)
                tricky='12235962-2132-49ad-8625-19382f327479';r=f.core.execute('request_notice',self.notice(f,observation={'turn_id':tricky}));self.assertTrue(r['ok'],r)
                self.assertIn(tricky,self.query(f,'SELECT metadata_json FROM pm_input_events ORDER BY arrival_seq DESC')[0]['metadata_json'])

    def test_m106_unsafe_historical_envelope_is_retained_but_not_imported(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);req=self.notice(f);self.assertTrue(self.outage(f,req)['notice_persisted']);p,_=self.paths(f,req)
                body=json.loads(p.read_text());body.pop('integrity_sha256');body['first_observation']['turn_id']='password=SYNTHETIC_ONLY_SECRET_123';body['integrity_sha256']=f.module.digest(body)
                raw=json.dumps(body).encode();p.write_bytes(raw)
                r=f.core.execute('request_notice',req);self.assertFalse(r['ok']);self.assertEqual(r['error']['code'],'UNSAFE_NOTICE_METADATA');self.assertEqual(p.read_bytes(),raw);self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[])

if __name__=='__main__':unittest.main(verbosity=2)
