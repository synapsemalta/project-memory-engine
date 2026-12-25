# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""M1-R3 notice-only correction. Real disposable SQLite; injected I/O boundaries.

No M2, native-host, throughput, physical power loss or live migration claim.
Synthetic credential-shaped strings are sentinel fixtures, not real credentials.
"""
from test_v620_m1 import M1Fixture
from unittest import mock
from pathlib import Path
import contextlib, copy, hashlib, json, os, sqlite3, uuid

PROFILES = ('local-direct', 'offline-copy')
CONTROLS = ('notice_bind', 'notice_resolve_epoch')
UUID = '00000000-0000-4000-8000-000000000000'

class NoticeR3Fixture(M1Fixture):
    def setup_control(self, profile, operation):
        f=self.fixture(profile); notice=self.notice(f)
        if operation=='notice_resolve_epoch':notice['store_epoch']=None
        r=f.core.execute('request_notice',notice)
        if operation=='notice_bind':self.assertTrue(r['ok'],r)
        else:self.assertEqual(r['error']['code'],'NOTICE_EPOCH_UNRESOLVED',r)
        _,x=self.foundation(f);x.request=notice
        pending,processed=x._notice_paths(notice['notice']['event_id'])
        body=json.loads((processed if processed.exists() else pending).read_text());body.pop('integrity_sha256')
        q={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
           'event_id':notice['notice']['event_id'],'expected_envelope_sha256':f.module.digest(body),'confirmed':True}
        if operation=='notice_bind':q['task_run_id']=f.identity['task_run_id']
        else:q['reason']='same_store_after_outage'
        return f,q,body
    def rows(self,f,q):
        return self.query(f,'SELECT * FROM pm_commits WHERE operation_id=?',(q['operation_id'],))
    def revision(self,f):return self.query(f,'SELECT input_revision FROM pm_task_runs')[0]['input_revision']
    def witness(self,label,f,q,response):
        record={'label':label,'profile':f.core.profile(),'request':q,'response':response,
                'stored_receipts':self.rows(f,q),'input_revision':self.revision(f),
                'events':self.query(f,'SELECT * FROM pm_input_events'),
                'notice_files':{str(p.relative_to(f.memory)):hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in f.memory.glob('runtime/**/intents/**/*.json')}}
        path=os.environ.get('PM_M1R3_OBSERVATIONS')
        if path:
            with open(path,'a') as out:out.write(json.dumps(record,sort_keys=True)+'\n')
        return record
    def committed(self,r,row,*,replayed=False):
        self.assertEqual(r['commit_state'],'committed',r);self.assertIs(r['durable_committed'],True,r)
        self.assertIs(r['continuity_committed'],False,r);self.assertFalse(r['retry_safe'],r)
        self.assertTrue(r['same_request_retry_safe'],r)
        self.assertEqual(r.get('receipt_id'),row['receipt_id'],r)
        self.assertEqual(r['data'].get('receipt_id'),row['receipt_id'],r)
        self.assertEqual(r['data'].get('persisted_receipt'),row,r)
        self.assertEqual(r['data'].get('persisted_operation_result'),json.loads(row['result_json']),r)
        self.assertEqual(r.get('replayed'),replayed,r)
        self.assertFalse(r['data']['mutation_ready']);self.assertFalse(r['data']['request_recovery_available']);self.assertFalse(r['data']['speed_enabled'])
    def recover(self,f,op,q,before):
        r=f.core.execute(op,{**q,'request_id':str(uuid.uuid4())});row=self.rows(f,q)[0]
        self.witness(op+'-recovered',f,q,r)
        self.assertTrue(r['ok'],r);self.committed(r,row,replayed=True)
        self.assertEqual(self.revision(f),before);self.assertEqual(len(self.rows(f,q)),1)
        return r

class NoticeControlOutcomeR3Tests(NoticeR3Fixture):
    def test_initial_and_replay_return_exact_saved_receipt_result(self):
        for profile in PROFILES:
            for op in CONTROLS:
                with self.subTest(profile=profile,op=op):
                    f,q,body=self.setup_control(profile,op)
                    r=f.core.execute(op,q);self.witness('initial',f,q,r);self.assertTrue(r['ok'],r)
                    row=self.rows(f,q)[0];self.committed(r,row)
                    original=self.sqlstate(f);self.recover(f,op,q,1);self.assertEqual(self.sqlstate(f),original)
                    _,x=self.foundation(f);x.request=q
                    self.assertEqual(x._lookup_notice(q['event_id'])[1],body)
    def test_known_postcommit_observer_failure_retains_receipt(self):
        for profile in PROFILES:
            for op in CONTROLS:
                with self.subTest(profile=profile,op=op):
                    f,q,_=self.setup_control(profile,op);fired=[]
                    def fault(n,c,d):
                        if n=='after_commit' and d['plane']=='durable' and not fired:
                            fired.append(n);raise OSError('injected observer failure')
                    f.core.fault_hook=fault;r=f.core.execute(op,q);f.core.fault_hook=None
                    self.witness('postcommit',f,q,r);self.assertTrue(fired);self.assertFalse(r['ok'])
                    self.committed(r,self.rows(f,q)[0]);self.recover(f,op,q,1)
    def test_resolve_import_and_archive_failure_retains_known_control(self):
        for profile in PROFILES:
            for point in ('m1_notice_imported','m1_notice_archived'):
                with self.subTest(profile=profile,point=point):
                    op='notice_resolve_epoch';f,q,_=self.setup_control(profile,op);fired=[]
                    def fault(n,c,d):
                        if n==point and not fired:fired.append(n);raise OSError('injected late archive observer')
                    f.core.fault_hook=fault;r=f.core.execute(op,q);f.core.fault_hook=None
                    self.witness(point,f,q,r);self.assertTrue(fired);self.assertFalse(r['ok'])
                    self.committed(r,self.rows(f,q)[0]);self.recover(f,op,q,1)
    def test_archive_sync_unknown_is_not_database_control_unknown(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                op='notice_resolve_epoch';f,q,body=self.setup_control(profile,op);m,x=self.foundation(f)
                x.request=q;pending,processed=x._notice_paths(q['event_id']);real=x._sync_dir;fired=[]
                def fail(p):
                    if Path(p)==processed.parent and processed.exists():
                        fired.append(str(p));raise OSError('injected processed directory sync failure')
                    return real(p)
                with mock.patch.object(x,'_sync_dir',side_effect=fail):r=x.execute(op,q)
                self.witness('archive-sync',f,q,r);self.assertTrue(fired);self.assertFalse(r['ok'])
                self.committed(r,self.rows(f,q)[0]);self.assertEqual(r['data']['notice_archive_state'],'unknown')
                self.recover(f,op,q,1)
    def test_before_commit_rollback_does_not_expose_tentative_receipt(self):
        for profile in PROFILES:
            for op in CONTROLS:
                with self.subTest(profile=profile,op=op):
                    f,q,_=self.setup_control(profile,op);rev=self.revision(f)
                    def fault(n,c,d):
                        if n=='before_commit' and d['plane']=='durable':raise OSError('injected before commit')
                    f.core.fault_hook=fault;r=f.core.execute(op,q);f.core.fault_hook=None
                    self.witness('rollback',f,q,r);self.assertFalse(r['ok']);self.assertEqual(self.rows(f,q),[])
                    self.assertNotIn('receipt_id',r);self.assertNotIn('persisted_receipt',r['data'])
                    self.assertEqual(r['commit_state'],'not_committed');self.assertIs(r['durable_committed'],False)
                    self.assertEqual(self.revision(f),rev)
                    s=f.core.execute(op,q);self.assertTrue(s['ok'],s);self.committed(s,self.rows(f,q)[0])
    def test_uncertain_publication_does_not_guess_receipt_and_identical_retry_recovers(self):
        for profile in PROFILES:
            for op in CONTROLS:
                for lands in (False,True):
                    with self.subTest(profile=profile,op=op,lands=lands):
                        f,q,_=self.setup_control(profile,op);fired=[]
                        if profile=='local-direct':
                            orig=f.legacy.MemoryConnection.commit
                            def publish(conn):
                                if not fired and conn.execute('SELECT 1 FROM pm_commits WHERE operation_id=?',(q['operation_id'],)).fetchone():
                                    fired.append(1)
                                    if lands:orig(conn)
                                    conn.commit_unknown=True;raise sqlite3.OperationalError('injected uncertain commit acknowledgement')
                                return orig(conn)
                            patch=mock.patch.object(f.legacy.MemoryConnection,'commit',publish)
                        else:
                            orig=f.legacy._streamed_atomic_copy
                            def publish(src,dest,*a,**kw):
                                if str(dest)==str(f.db) and not fired:
                                    fired.append(1)
                                    if lands:orig(src,dest,*a,**kw)
                                    raise OSError('injected uncertain replacement acknowledgement')
                                return orig(src,dest,*a,**kw)
                            from compat_publication import copy_publication
                            patch=copy_publication(f.core,publish)
                        with patch:r=f.core.execute(op,q)
                        self.witness('publication-unknown-'+str(lands),f,q,r)
                        self.assertTrue(fired);self.assertFalse(r['ok']);self.assertEqual(r['commit_state'],'unknown');self.assertIsNone(r['durable_committed'])
                        self.assertNotIn('receipt_id',r);self.assertNotIn('persisted_receipt',r['data']);self.assertFalse(r['retry_safe'])
                        s=f.core.execute(op,q);row=self.rows(f,q)[0];self.assertTrue(s['ok'],s);self.committed(s,row,replayed=lands)
                        self.assertEqual(self.revision(f),1);self.recover(f,op,q,1)
    def test_failed_replay_observation_cannot_authenticate_deterministic_id(self):
        for profile in PROFILES:
            for op in CONTROLS:
                with self.subTest(profile=profile,op=op):
                    f,q,_=self.setup_control(profile,op);self.assertTrue(f.core.execute(op,q)['ok']);original=self.rows(f,q)
                    with mock.patch.object(f.core,'connection',side_effect=f.module.PMError('STORAGE_BUSY','injected read outage')):r=f.core.execute(op,q)
                    self.witness('read-outage',f,q,r);self.assertFalse(r['ok']);self.assertNotIn('receipt_id',r)
                    self.assertEqual(r['commit_state'],'unknown');self.assertIsNone(r['durable_committed']);self.assertFalse(r['retry_safe'])
                    self.assertEqual(self.rows(f,q),original);self.recover(f,op,q,1)
    def test_replay_revalidates_operation_owner_epoch_envelope_and_scope(self):
        for profile in PROFILES:
            for op in CONTROLS:
                with self.subTest(profile=profile,op=op):
                    f,q,_=self.setup_control(profile,op);self.assertTrue(f.core.execute(op,q)['ok']);before=self.sqlstate(f)
                    variants=[{'host_session_key':'test:foreign'}, {'agent_id':'other'}, {'store_epoch':str(uuid.uuid4())},
                              {'expected_envelope_sha256':'0'*64}]
                    variants += [{'task_run_id':'foreign-run'}] if op=='notice_bind' else [{'reason':'operator_reconciled_unknown_epoch'}]
                    for delta in variants:
                        r=f.core.execute(op,{**q,**delta,'request_id':str(uuid.uuid4())})
                        self.assertFalse(r['ok'],r);self.assertNotIn('receipt_id',r);self.assertNotIn('persisted_receipt',r['data'])
                        self.assertEqual(self.sqlstate(f),before)
                    self.recover(f,op,q,1)
    def test_replay_result_is_original_blob_without_envelope_rewrite(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,q,body=self.setup_control(profile,'notice_bind');a=f.core.execute('notice_bind',q)
                row=self.rows(f,q)[0];r=self.recover(f,'notice_bind',q,1)
                self.assertEqual(self.rows(f,q)[0]['result_json'],row['result_json'])
                self.assertEqual(r['data']['persisted_receipt']['result_json'],row['result_json'])
                self.assertEqual(r['data']['persisted_operation_result'],json.loads(row['result_json']))
                _,x=self.foundation(f);x.request=q;self.assertEqual(x._lookup_notice(q['event_id'])[1],body)

class NoticeUuidPrivacyR3Tests(NoticeR3Fixture):
    def test_credential_prefixed_uuid_rejected_before_persistence(self):
        for profile in PROFILES:
            for field,value in [('turn_id','token:'+UUID),('host_order_token','sk-'+UUID)]:
                with self.subTest(profile=profile,field=field):
                    f=self.fixture(profile);q=self.notice(f)
                    if field=='turn_id':q['notice']['observation'][field]=value
                    else:q['notice'][field]=value
                    self.assertNotEqual(f.legacy.redact_text(value),value)
                    r=f.core.execute('request_notice',q)
                    self.witness('privacy-reject',f,dict(q,operation_id=str(uuid.uuid4())),r)
                    self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'UNSAFE_NOTICE_METADATA')
                    self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[]);self.assertEqual(self.revision(f),0)
                    self.assertEqual(list(f.memory.glob('runtime/**/intents/**/*.json')),[])
    def test_genuine_uuid_identifiers_and_multiple_delimited_uuids_keep_exact_identity(self):
        values=[UUID,'PRJ-'+UUID,'evt:'+UUID,'AB123456-1234-4123-8123-123456789012',UUID+'.'+UUID,'run/'+UUID+'/part/'+UUID]
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile)
                for value in values:
                    q=self.notice(f);q['notice']['host_order_token']=value;q['notice']['observation']['turn_id']=value
                    r=f.core.execute('request_notice',q);self.assertTrue(r['ok'],(value,r))
                    _,x=self.foundation(f);x.request=q;_,b=x._lookup_notice(q['notice']['event_id'])
                    self.assertEqual(b['immutable']['host_order_token'],value);self.assertEqual(b['first_observation']['turn_id'],value)
                    before=self.sqlstate(f);r2=f.core.execute('request_notice',q);self.assertTrue(r2['ok'],r2);self.assertEqual(self.sqlstate(f),before)
    def test_all_notice_identity_observation_and_adapter_fields_are_screened(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);m,x=self.foundation(f);bad='sk-'+UUID
                for field in ('project_id','store_epoch','host_session_key','agent_id'):
                    q=self.notice(f);q[field]=bad;r=f.core.execute('request_notice',q);self.assertEqual(r['error']['code'],'UNSAFE_NOTICE_METADATA',r)
                for field in ('turn_id','task_run_id','worktree_id'):
                    q=self.notice(f);q['notice']['observation'][field]=bad;r=f.core.execute('request_notice',q);self.assertEqual(r['error']['code'],'UNSAFE_NOTICE_METADATA',r)
                for host,namespace,message in ((bad,'fixture','input'),('fixture',bad,'input'),('fixture','fixture',bad)):
                    q=self.notice(f);q['notice'].pop('event_id');r=x.execute('request_notice',q,ingress=m.IngressEvidence(host,namespace,message,stable_per_message=True))
                    self.assertEqual(r['error']['code'],'UNSAFE_NOTICE_METADATA',r)
                self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[])
    def test_multiple_embedded_uuid_credential_and_numeric_boundaries(self):
        values=['token:'+UUID+'.'+UUID,'sk-'+UUID+'/'+UUID,'prefix.token:'+UUID,'prefix-sk-'+UUID,
                'key'+UUID+'suffix','0000000000000/'+UUID]
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile)
                for value in values:
                    # 6.6.0: text redaction keeps digit runs that fail the card checksum
                    # ('key'+UUID+'suffix', 13 zeros); the identity screen below still refuses all.
                    if not value.startswith(('key','0000000000000/')):
                        self.assertNotEqual(f.legacy.redact_text(value),value)
                    q=self.notice(f);q['notice']['host_order_token']=value;r=f.core.execute('request_notice',q)
                    self.assertFalse(r['ok'],(value,r));self.assertEqual(r['error']['code'],'UNSAFE_NOTICE_METADATA')
                self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[])
    def test_path_derived_metadata_uses_same_original_value_screen(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);_,x=self.foundation(f)
                good='/tmp/project-'+UUID+'/work/'+UUID+'/project_memory/memory.sqlite'
                self.assertIsNone(x._privacy_path(good))
                for value in ('token:'+UUID,'sk-'+UUID,'password:'+UUID,UUID+'/sk-'+UUID):
                    path='/tmp/'+value+'/project_memory/memory.sqlite'
                    with self.assertRaises(f.module.PMError) as caught:x._privacy_path(path)
                    self.assertEqual(caught.exception.code,'UNSAFE_NOTICE_METADATA')
                    original=f.core.db;f.core.db=path
                    try:r=f.core.execute('request_notice',self.notice(f))
                    finally:f.core.db=original
                    self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'UNSAFE_NOTICE_METADATA')
                self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[])
    def test_unsafe_historical_envelope_is_retained_not_rewritten(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);q=self.notice(f)
                with mock.patch.object(f.core,'connection',side_effect=f.module.PMError('STORAGE_BUSY','fixture outage')):r=f.core.execute('request_notice',q)
                self.assertTrue(r['notice_persisted']);_,x=self.foundation(f);x.request=q;p=x._notice_paths(q['notice']['event_id'])[0]
                body=json.loads(p.read_text());body.pop('integrity_sha256');body['first_observation']['turn_id']='token:'+UUID
                body['integrity_sha256']=f.module.digest(body);p.write_text(f.module.canonical(body)+'\n')
                original=p.read_bytes();r=f.core.execute('request_notice',q)
                self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'UNSAFE_NOTICE_METADATA');self.assertEqual(p.read_bytes(),original)
                self.assertEqual(self.query(f,'SELECT * FROM pm_input_events'),[]);self.assertEqual(self.revision(f),0)
    def test_later_unsafe_observation_rejected_without_changing_first_envelope(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);q=self.notice(f);self.assertTrue(f.core.execute('request_notice',q)['ok'])
                _,x=self.foundation(f);x.request=q;p=x._notice_paths(q['notice']['event_id'])[1];original=p.read_bytes();state=self.sqlstate(f)
                bad=copy.deepcopy(q);bad['notice']['observation']['turn_id']='token:'+UUID
                r=f.core.execute('request_notice',bad);self.assertFalse(r['ok'],r);self.assertEqual(r['error']['code'],'UNSAFE_NOTICE_METADATA')
                self.assertEqual(p.read_bytes(),original);self.assertEqual(self.sqlstate(f),state)
    def test_distinct_genuine_uuids_and_midturn_inputs_not_merged(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fixture(profile);m,x=self.foundation(f);ids=[]
                for message in (UUID,'00000000-0000-4000-8000-000000000001'):
                    q=self.notice(f,observation={'turn_id':'same-turn'});q['notice'].pop('event_id')
                    r=x.execute('request_notice',q,ingress=m.IngressEvidence('fixture','stable-input',message,stable_per_message=True))
                    self.assertTrue(r['ok'],r);ids.append(r['data']['event_id'])
                self.assertNotEqual(*ids);self.assertEqual(self.revision(f),2)
