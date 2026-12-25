# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""M2 administrative routes on disposable actual API-2 stores; no live changes."""
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v620_m2_source_commit as source_tests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions import PROFILES
import contextlib
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid
import os
import subprocess
import sys
import threading
from unittest import mock
import test_v620_m2_transfer as transfer_tests

class M2AdminTests(M1Fixture):
    for _name,_fn in vars(source_tests.SourceCommitTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def backups(self,f):
        d=f.memory/'selected-durable.bak';c=f.memory/'selected-continuity.bak'
        f.core.L._sqlite_snapshot(str(f.db),str(d));f.core.L._sqlite_snapshot(f.core.cdb,str(c))
        return str(d),str(c)

    def restore_request(self,f):
        d,c=self.backups(f)
        return self.request(f,context_id=f.source_context,confirmed=True,quiesced=True,accept_data_loss=True,
            durable_backup=d,continuity_backup=c,reason='Explicit disposable restore fixture',deadline_ms=30000)

    def test_schema8_pair_restore_revokes_authority_and_preserves_original_history(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.restore_request(f);before=self.current(f)['request'];old=f.identity2['store_epoch']
                out=f.core.execute('restore_project',req);self.assertTrue(out['ok'],out)
                self.assertTrue(out['data']['paired_restore_complete']);self.assertNotEqual(old,out['store_epoch'])
                self.assertTrue(out['durable_committed']);self.assertTrue(out['continuity_committed'])
                state=self.query(f,'SELECT * FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]
                self.assertEqual(state['request_mode'],'restored_unbound');self.assertTrue(state['baseline_required'])
                self.assertEqual(state['context_generation'],req['context_generation']+1)
                self.assertEqual(self.query(f,'SELECT * FROM pm_request_bindings'),[])
                history=out['data']['persisted_operation_result']['binding_history']
                archived=json.loads(self.query(f,'SELECT value FROM meta WHERE key=?',(history['metadata_key'],))[0]['value'])
                self.assertEqual(f.module.digest(archived),history['sha256']);self.assertEqual(archived['bindings'][0]['selected'],1)
                versions=self.query(f,'SELECT payload_json FROM pm_versions WHERE record_id=? ORDER BY version DESC',(f.active_request_id,))
                self.assertEqual(json.loads(versions[0]['payload_json'])['content']['request'],before)
                raw_before=self.sqlstate(f);again=f.core.execute('restore_project',dict(req,request_id=str(uuid.uuid4())))
                self.assertTrue(again['ok'],again);self.assertTrue(again['replayed']);self.assertEqual(out['receipt_id'],again['receipt_id']);self.assertEqual(raw_before,self.sqlstate(f))
                denied=f.core.execute('commit_memory',self.source_request_after_restore(f,req));self.assertFalse(denied['ok'],denied)

    def source_request_after_restore(self,f,restore):
        a=f.source_plan['action']
        return {'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,'task_run_id':f.identity['task_run_id'],
            'context_generation':restore['context_generation'],'active_request_ref':restore['active_request_ref'],
            'context_id':f.source_context,'operation_id':a['original_operation_id'],'action_id':a['action_id'],'expected_observation_revision':0,
            'mutations':[{'action':'create','kind':'task','id':'X','expected_version':0,'content':{'summary':'Weekly batch 21–27 September 2026'}}],
            'output_records':{'batch-manifest':[{'kind':'task','id':'X'}]}}

    def recapture_after_restore(self,f,out):
        f.identity['store_epoch']=out['store_epoch'];f.identity2['store_epoch']=out['store_epoch']
        task=self.query(f,'SELECT * FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]
        f.identity['context_generation']=task['context_generation']
        cap=CaptureTests();status=cap.status(f)
        if not status['ok']:self.assertEqual(status['error']['code'],'REQUEST_CAPTURE_PENDING',status)
        self.assertEqual(status['data']['requests'],[])
        prior=list(status['data'].get('pending_event_ids',[]));notice,_=cap.observe(f);q=cap.capture_request(f)
        if prior:q['capture_provenance'].update(mode='portable_user_confirmation',confirmed=True,ordered_event_ids=prior+[notice['notice']['event_id']])
        captured=f.core.execute('request_capture',q);self.assertTrue(captured['ok'],captured)
        f.active_request_id=q['structured_request']['active_request_id']
        self.assertTrue(captured['ok'],captured)
        self.adapter(f);context=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(context['ok'],context)
        self.assertTrue(context['data']['mutation_ready']);f.source_context=context['data']['context_id']
        return context

    def test_restore_with_committed_action_allows_new_semantic_capture_without_old_authority(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);source_req,saved=self.saved(f);old_id=f.active_request_id
                immutable={t:self.query(f,'SELECT * FROM '+t) for t in ('pm_records','pm_versions','pm_request_actions','pm_input_events')}
                receipt=self.query(f,'SELECT * FROM pm_commits WHERE receipt_id=?',(saved['receipt_id'],))[0]
                out=f.core.execute('restore_project',self.restore_request(f));self.assertTrue(out['ok'],out)
                for t,rows in immutable.items():self.assertEqual(rows,self.query(f,'SELECT * FROM '+t),t)
                self.assertEqual(receipt,self.query(f,'SELECT * FROM pm_commits WHERE receipt_id=?',(saved['receipt_id'],))[0])
                self.recapture_after_restore(f,out);self.assertNotEqual(old_id,f.active_request_id)
                denied=f.core.execute('commit_memory',source_req);self.assertFalse(denied['ok'],denied)
                old_claim=self.request(f,receipt_id=saved['receipt_id'],max_jobs=1,deadline_ms=10000)
                jobs=f.core.execute('jobs_run',old_claim);self.assertFalse(jobs['ok'],jobs)
                self.assertEqual(receipt,self.query(f,'SELECT * FROM pm_commits WHERE receipt_id=?',(saved['receipt_id'],))[0])

    def test_restore_with_transferred_action_allows_new_request_without_accepting_old_chain(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                helper=transfer_tests.TransferTests();s=self.ready(profile);t=helper.target_run(s)
                _,accepted=helper.accepted(s,t);t.source_context=helper.ready(t)['data']['context_id']
                old_id=t.active_request_id;old_ref=copy.deepcopy(self.current(t)['ref']);source_req=self.source_request(t)
                immutable={name:self.query(t,'SELECT * FROM '+name) for name in ('pm_records','pm_versions','pm_request_actions','pm_input_events')}
                transfer_receipt=self.query(t,'SELECT * FROM pm_commits WHERE receipt_id=?',(accepted['receipt_id'],))[0]
                out=t.core.execute('restore_project',self.restore_request(t));self.assertTrue(out['ok'],out)
                history=out['data']['persisted_operation_result']['binding_history'];self.assertEqual(history['count'],2)
                for name,rows in immutable.items():self.assertEqual(rows,self.query(t,'SELECT * FROM '+name),name)
                self.recapture_after_restore(t,out);self.assertNotEqual(old_id,t.active_request_id)
                stale=t.core.execute('prepare_context',dict(self.prepare_request(t),active_request_ref=old_ref));self.assertFalse(stale['ok'],stale)
                source=t.core.execute('commit_memory',source_req);self.assertFalse(source['ok'],source)
                self.assertEqual(transfer_receipt,self.query(t,'SELECT * FROM pm_commits WHERE receipt_id=?',(accepted['receipt_id'],))[0])

    def test_restore_stage_interruptions_resume_without_second_generation_change(self):
        for profile in PROFILES:
            for stage in (1,2,3,4,5,6):
                with self.subTest(profile=profile,stage=stage):
                    f=self.ready(profile);req=self.restore_request(f)
                    def crash(name,core,details):
                        if name=='m2_restore_stage_'+str(stage):raise RuntimeError('simulated restore stage failure')
                    f.core.fault_hook=crash;first=f.core.execute('restore_project',req);f.core.fault_hook=None
                    self.assertFalse(first['ok'],first);self.assertFalse(first['data']['paired_restore_complete'])
                    if stage>=3:self.assertTrue(first['durable_committed'],first)
                    if stage>=4:self.assertTrue(first['continuity_committed'],first)
                    again=f.core.execute('restore_project',dict(req,request_id=str(uuid.uuid4())))
                    self.assertTrue(again['ok'],again);self.assertTrue(again['data']['paired_restore_complete'])
                    task=self.query(f,'SELECT context_generation FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]
                    self.assertEqual(task['context_generation'],req['context_generation']+1)
                    state=self.sqlstate(f);third=f.core.execute('restore_project',dict(req,request_id=str(uuid.uuid4())))
                    self.assertTrue(third['ok'],third);self.assertEqual(state,self.sqlstate(f));self.assertEqual(again['receipt_id'],third['receipt_id'])

    def test_restore_incomplete_blocks_work_but_preserves_arriving_notice_file(self):
        f=self.ready();req=self.restore_request(f)
        def crash(name,core,details):
            if name=='m2_restore_stage_1':raise RuntimeError('stop after preservation')
        f.core.fault_hook=crash;out=f.core.execute('restore_project',req);f.core.fault_hook=None
        self.assertFalse(out['ok'],out)
        blocked=CaptureTests().status(f);self.assertFalse(blocked['ok']);self.assertEqual(blocked['error']['code'],'RECOVERY_REQUIRED')
        notice=f.core.execute('request_notice',self.notice(f,observation={'task_run_id':f.identity['task_run_id']}))
        self.assertTrue(notice['notice_persisted'],notice);self.assertFalse(notice['notice_imported'],notice)
        event=notice['data']['event_id'];path=self.notice_path(f,event,'pending');raw=path.read_bytes()
        done=f.core.execute('restore_project',dict(req,request_id=str(uuid.uuid4())))
        self.assertTrue(done['ok'],done);self.assertEqual(raw,path.read_bytes())

    def test_old_epoch_arrival_cannot_be_silently_imported_after_restore(self):
        f=self.ready();req=self.restore_request(f)
        def crash(name,core,details):
            if name=='m2_restore_stage_1':raise RuntimeError('stop after preservation')
        f.core.fault_hook=crash;f.core.execute('restore_project',req);f.core.fault_hook=None
        notice_req=self.notice(f,observation={'task_run_id':f.identity['task_run_id']})
        noticed=f.core.execute('request_notice',notice_req);self.assertTrue(noticed['notice_persisted'],noticed)
        path=self.notice_path(f,noticed['data']['event_id'],'pending');raw=path.read_bytes()
        out=f.core.execute('restore_project',dict(req,request_id=str(uuid.uuid4())));self.assertTrue(out['ok'],out)
        f.identity['store_epoch']=out['store_epoch'];f.identity2['store_epoch']=out['store_epoch']
        f.identity['context_generation']=self.query(f,'SELECT context_generation FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]['context_generation']
        status=CaptureTests().status(f);self.assertFalse(status['ok'],status)
        self.assertEqual(status['error']['code'],'REQUEST_CAPTURE_PENDING');self.assertEqual(raw,path.read_bytes())
        replay=f.core.execute('request_notice',dict(notice_req,store_epoch=out['store_epoch']))
        self.assertFalse(replay['ok'],replay);self.assertEqual(replay['error']['code'],'EPOCH_CHANGED');self.assertEqual(raw,path.read_bytes())

    def restored_notice(self,profile='local-direct'):
        f=self.ready(profile);req=self.restore_request(f)
        def crash(name,core,details):
            if name=='m2_restore_stage_1':raise RuntimeError('stop after preservation')
        f.core.fault_hook=crash;f.core.execute('restore_project',req);f.core.fault_hook=None
        nq=self.notice(f,observation={'task_run_id':f.identity['task_run_id']})
        notice=f.core.execute('request_notice',nq);self.assertTrue(notice['notice_persisted'],notice)
        event=nq['notice']['event_id'];raw=self.notice_path(f,event,'pending').read_bytes()
        body=json.loads(raw);body.pop('integrity_sha256')
        out=f.core.execute('restore_project',dict(req,request_id=str(uuid.uuid4())));self.assertTrue(out['ok'],out)
        f.identity['store_epoch']=out['store_epoch'];f.identity2['store_epoch']=out['store_epoch']
        f.identity['context_generation']=self.query(f,'SELECT context_generation FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]['context_generation']
        resolve={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
            'event_id':event,'expected_envelope_sha256':f.module.digest(body),'task_run_id':f.identity['task_run_id'],
            'reason':'operator_reconciled_restored_epoch','restore_receipt_id':out['receipt_id'],'confirmed':True}
        return f,resolve,raw

    def test_explicit_restored_notice_resolution_preserves_epoch_and_requires_semantic_capture(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,q,raw=self.restored_notice(profile);out=f.core.execute('notice_resolve_epoch',q);self.assertTrue(out['ok'],out)
                self.assertTrue(out['durable_committed']);self.assertFalse(out['data']['original_notice_adopted'])
                self.assertEqual(raw,self.notice_path(f,q['event_id'],'processed').read_bytes())
                result=out['data']['persisted_operation_result'];new=result['recapture_event_id']
                self.assertNotEqual(q['event_id'],new)
                row=self.query(f,'SELECT * FROM pm_input_events WHERE event_id=?',(new,))[0]
                self.assertEqual(row['store_epoch'],q['store_epoch']);self.assertEqual(row['state'],'pending');self.assertEqual(row['content_available'],0)
                status=CaptureTests().status(f);self.assertFalse(status['ok'],status)
                self.assertEqual(status['error']['code'],'REQUEST_CAPTURE_PENDING');self.assertEqual(status['data']['pending_event_ids'],[new])
                nochange=CaptureTests().capture_request(f,mode='no_request_change')
                denied=f.core.execute('request_capture',nochange);self.assertFalse(denied['ok'],denied)
                self.recapture_after_restore(f,{'store_epoch':q['store_epoch']})
                before=self.sqlstate(f);again=f.core.execute('notice_resolve_epoch',dict(q,request_id=str(uuid.uuid4())))
                self.assertTrue(again['ok'],again);self.assertTrue(again['replayed']);self.assertEqual(again['receipt_id'],out['receipt_id'])
                self.assertEqual(before,self.sqlstate(f));self.assertEqual(raw,self.notice_path(f,q['event_id'],'processed').read_bytes())

    def test_restored_notice_refuses_false_restore_envelope_owner_or_confirmation(self):
        for variant in ('receipt','envelope','owner','confirmation'):
            with self.subTest(variant=variant):
                f,q,raw=self.restored_notice()
                if variant=='receipt':q['restore_receipt_id']='RCPT-'+str(uuid.uuid4())
                if variant=='envelope':q['expected_envelope_sha256']='0'*64
                if variant=='owner':q['task_run_id']=str(uuid.uuid4())
                if variant=='confirmation':q['confirmed']=False
                before=self.sqlstate(f);out=f.core.execute('notice_resolve_epoch',q);self.assertFalse(out['ok'],out)
                self.assertEqual(before,self.sqlstate(f));self.assertEqual(raw,self.notice_path(f,q['event_id'],'pending').read_bytes())

    def test_restored_notice_committed_failure_replays_barrier_once_and_repairs_sidecar(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,q,raw=self.restored_notice(profile)
                def fault(name,core,details):
                    if name=='m2_restore_notice_committed':raise RuntimeError('stop before sidecar finalization')
                f.core.fault_hook=fault;out=f.core.execute('notice_resolve_epoch',q);f.core.fault_hook=None
                self.assertFalse(out['ok'],out);self.assertTrue(out['durable_committed'],out)
                result=out['data']['persisted_operation_result'];event=result['recapture_event_id']
                self.assertFalse(self.notice_path(f,event,'processed').exists());before=self.sqlstate(f)
                again=f.core.execute('notice_resolve_epoch',dict(q,request_id=str(uuid.uuid4())))
                self.assertTrue(again['ok'],again);self.assertTrue(again['replayed']);self.assertEqual(before,self.sqlstate(f))
                self.assertTrue(self.notice_path(f,event,'processed').exists());self.assertEqual(raw,self.notice_path(f,q['event_id'],'processed').read_bytes())

    def test_restored_snapshot_pending_row_keeps_original_identity_and_new_barrier(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);cap=CaptureTests();nq,notice=cap.observe(f);event=nq['notice']['event_id']
                original=self.query(f,'SELECT * FROM pm_input_events WHERE event_id=?',(event,))[0]
                durable,continuity=self.backups(f)
                classified=f.core.execute('request_capture',cap.capture_request(f,mode='no_request_change'));self.assertTrue(classified['ok'],classified)
                self.adapter(f);f.source_context=f.core.execute('prepare_context',self.prepare_request(f))['data']['context_id']
                req=self.request(f,context_id=f.source_context,confirmed=True,quiesced=True,accept_data_loss=True,
                    durable_backup=durable,continuity_backup=continuity,reason='Restore exact older pending-input snapshot',deadline_ms=30000)
                out=f.core.execute('restore_project',req);self.assertTrue(out['ok'],out)
                f.identity['store_epoch']=out['store_epoch'];f.identity2['store_epoch']=out['store_epoch']
                f.identity['context_generation']=self.query(f,'SELECT context_generation FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]['context_generation']
                q={'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
                    'event_id':event,'expected_envelope_sha256':original['envelope_sha256'],'task_run_id':f.identity['task_run_id'],
                    'reason':'operator_reconciled_restored_epoch','restore_receipt_id':out['receipt_id'],'confirmed':True}
                result=f.core.execute('notice_resolve_epoch',q);self.assertTrue(result['ok'],result)
                old=self.query(f,'SELECT * FROM pm_input_events WHERE event_id=?',(event,))[0]
                for key,value in original.items():
                    if key not in {'state','resolution_operation','resolution_receipt','resolved_request_refs_json'}:self.assertEqual(old[key],value,key)
                self.assertEqual(old['state'],'classified');self.assertNotEqual(old['store_epoch'],q['store_epoch'])
                self.recapture_after_restore(f,out)

    def test_captured_restore_barrier_recovers_from_sql_without_processed_sidecars(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,q,raw=self.restored_notice(profile);resolved=f.core.execute('notice_resolve_epoch',q);self.assertTrue(resolved['ok'],resolved)
                self.recapture_after_restore(f,{'store_epoch':q['store_epoch']})
                for event in (q['event_id'],resolved['data']['persisted_operation_result']['recapture_event_id']):
                    self.notice_path(f,event,'processed').unlink() # Disposable sidecar-loss injection.
                again=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(again['ok'],again)
                self.assertTrue(again['data']['mutation_ready'])
                before=self.sqlstate(f);replay=f.core.execute('notice_resolve_epoch',dict(q,request_id=str(uuid.uuid4())))
                self.assertTrue(replay['ok'],replay);self.assertTrue(replay['durable_committed']);self.assertTrue(replay['replayed'])
                self.assertEqual(replay['receipt_id'],resolved['receipt_id']);self.assertEqual(before,self.sqlstate(f))
                self.assertEqual(raw,self.notice_path(f,q['event_id'],'processed').read_bytes())

    def test_authenticated_restore_resolution_retains_commit_when_current_barrier_corrupt(self):
        for variant in ('missing','changed'):
            with self.subTest(variant=variant):
                f,q,raw=self.restored_notice();resolved=f.core.execute('notice_resolve_epoch',q);self.assertTrue(resolved['ok'],resolved)
                saved=resolved['data']['persisted_receipt'];result=resolved['data']['persisted_operation_result'];event=result['recapture_event_id']
                if variant=='missing':CaptureTests().mutate_db(f,'DELETE FROM pm_input_events WHERE event_id=?',(event,))
                else:CaptureTests().mutate_db(f,'UPDATE pm_input_events SET envelope_sha256=? WHERE event_id=?',('0'*64,event))
                before=self.sqlstate(f);out=f.core.execute('notice_resolve_epoch',dict(q,request_id=str(uuid.uuid4())))
                self.assertFalse(out['ok'],out);self.assertTrue(out['durable_committed'],out);self.assertEqual(out['commit_state'],'committed')
                self.assertEqual(out['data']['persisted_receipt'],saved);self.assertEqual(out['data']['persisted_operation_result'],result)
                self.assertEqual(before,self.sqlstate(f));self.assertFalse(out['data']['mutation_ready'])

    def test_corrupt_restore_barrier_provenance_cannot_grant_recovery_authority(self):
        for variant in ('original-epoch','control-hash','original-body','namespace'):
            with self.subTest(variant=variant):
                f,q,raw=self.restored_notice();resolved=f.core.execute('notice_resolve_epoch',q);self.assertTrue(resolved['ok'],resolved)
                self.recapture_after_restore(f,{'store_epoch':q['store_epoch']});event=resolved['data']['persisted_operation_result']['recapture_event_id']
                row=self.query(f,'SELECT * FROM pm_input_events WHERE event_id=?',(event,))[0]
                if variant=='control-hash':CaptureTests().mutate_db(f,'UPDATE pm_commits SET request_sha256=? WHERE receipt_id=?',('0'*64,resolved['receipt_id']))
                elif variant=='namespace':CaptureTests().mutate_db(f,'UPDATE pm_input_events SET identity_namespace=? WHERE event_id=?',('portable-explicit-v1',event))
                else:
                    resolution=json.loads(row['epoch_resolution_json'])
                    if variant=='original-epoch':resolution['original_epoch']=q['store_epoch']
                    else:resolution['original_envelope']['immutable']['event_kind']='user_cancellation'
                    CaptureTests().mutate_db(f,'UPDATE pm_input_events SET epoch_resolution_json=? WHERE event_id=?',(json.dumps(resolution),event))
                before=self.sqlstate(f);out=f.core.execute('prepare_context',self.prepare_request(f));self.assertFalse(out['ok'],out)
                self.assertFalse(out['data']['mutation_ready']);self.assertIsNone(out['data']['mutation_context_id']);self.assertEqual(before,self.sqlstate(f))

    def test_restore_rejects_missing_or_changed_recorded_inputs_without_replacement(self):
        for tamper in ('input','preserved'):
            with self.subTest(tamper=tamper):
                f=self.ready();req=self.restore_request(f)
                def crash(name,core,details):
                    if name=='m2_restore_stage_1':raise RuntimeError('stop after preservation')
                f.core.fault_hook=crash;f.core.execute('restore_project',req);f.core.fault_hook=None
                path=Path(req['durable_backup']) if tamper=='input' else Path(str(f.db)+'.before-restore-v8-'+req['operation_id']+'.bak')
                path.unlink();before=self.sqlstate(f);out=f.core.execute('restore_project',req)
                self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'RECOVERY_REQUIRED');self.assertFalse(path.exists());self.assertEqual(before,self.sqlstate(f))

    def test_restore_requires_current_context_exact_input_and_explicit_approval_flags(self):
        for field in ('confirmed','quiesced','accept_data_loss','context_id'):
            with self.subTest(field=field):
                f=self.ready();req=self.restore_request(f);req.pop(field);before=self.sqlstate(f)
                out=f.core.execute('restore_project',req);self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))
                self.assertFalse((f.memory/'runtime/restore-v8.json').exists())

    def legacy_ferry(self,f):
        p=f.core.project_root/'ferry.json';p.write_text(json.dumps({'model':'legacy-fixture','dim':3,'items':[{'kind':'tasks','ref_id':'WEEK-SOURCE','vector':[1,0,.5]}]}))
        return p,self.request(f,context_id=f.source_context,confirmed=True,legacy_policy='hints',path=str(p))

    def test_legacy_ferry_import_is_scoped_hints_and_replays_after_file_move(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);self.saved(f);p,req=self.legacy_ferry(f)
                out=f.core.execute('import_ferry',req);self.assertTrue(out['ok'],out);self.assertTrue(out['durable_committed']);self.assertFalse(p.exists())
                result=out['data']['persisted_operation_result'];self.assertEqual(result['authority'],'legacy_hints');self.assertFalse(result['validated_current_vectors'])
                self.assertEqual(self.query(f,'SELECT * FROM pm_vectors'),[])
                before=self.sqlstate(f);again=f.core.execute('import_ferry',dict(req,request_id=str(uuid.uuid4())))
                self.assertTrue(again['ok'],again);self.assertTrue(again['replayed']);self.assertEqual(out['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_ferry_pending_input_and_invalid_numeric_values_refuse_before_publication(self):
        for variant in ('pending','nan','huge','boolean','missing-policy'):
            with self.subTest(variant=variant):
                f=self.ready();self.saved(f);p,req=self.legacy_ferry(f)
                if variant=='pending':CaptureTests().observe(f)
                elif variant=='missing-policy':req.pop('legacy_policy')
                else:
                    value={'nan':float('nan'),'huge':1e200,'boolean':True}[variant]
                    obj=json.loads(p.read_text());obj['items'][0]['vector'][0]=value;p.write_text(json.dumps(obj))
                before=self.sqlstate(f);out=f.core.execute('import_ferry',req);self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f));self.assertTrue(p.exists())

    def test_actual_process_exit_restores_each_unjournaled_window(self):
        windows=[('m2_restore_preimage_recorded','durable'),('m2_restore_plane_replaced','durable'),
                 ('m2_restore_plane_replaced','continuity'),('m2_restore_durable_committed',None),
                 ('m2_restore_continuity_committed',None),('m2_restore_stage_5',None)]
        code="""import sys,json,os
sys.path.insert(0,sys.argv[1]);import memory_db as L;import memory_v61 as V
c=V.Core(L,sys.argv[2],direct_io=(sys.argv[3]=='local-direct'))
def fault(name,core,details):
 if name==sys.argv[5] and (sys.argv[6]=='None' or details.get('plane')==sys.argv[6]):os._exit(85)
c.fault_hook=fault
out=c.execute('restore_project',json.loads(sys.argv[4]));print(json.dumps(out),flush=True)
"""
        for profile in PROFILES:
            for point,plane in windows:
                with self.subTest(profile=profile,point=point,plane=plane):
                    f=self.ready(profile);req=self.restore_request(f)
                    child=subprocess.run([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),profile,json.dumps(req),point,str(plane)],capture_output=True,text=True,timeout=30)
                    self.assertEqual(child.returncode,85,child.stdout+child.stderr)
                    done=self.invoke_child(f,'restore_project',dict(req,request_id=str(uuid.uuid4())))
                    self.assertTrue(done['ok'],done);self.assertTrue(done['data']['paired_restore_complete'])
                    self.assertEqual(self.query(f,'SELECT context_generation FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]['context_generation'],req['context_generation']+1)
                    before=self.sqlstate(f);again=self.invoke_child(f,'restore_project',dict(req,request_id=str(uuid.uuid4())))
                    self.assertTrue(again['ok'],again);self.assertEqual(done['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_final_journal_publication_failure_never_reports_completed_pair(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile);req=self.restore_request(f)
                def fault(name,core,details):
                    if name=='m2_restore_before_stage' and details['stage']==6:raise OSError('final stage publication unavailable')
                f.core.fault_hook=fault;out=f.core.execute('restore_project',req);f.core.fault_hook=None
                self.assertFalse(out['ok'],out);self.assertTrue(out['durable_committed']);self.assertTrue(out['continuity_committed'])
                self.assertFalse(out['data']['paired_restore_complete']);self.assertEqual(out['data']['restore_stage'],5)
                m,x=self.foundation(f);self.assertEqual(x._read_json(f.memory/'runtime/restore-v8.json')['stage'],5)
                before=self.sqlstate(f);done=f.core.execute('restore_project',req)
                self.assertTrue(done['ok'],done);self.assertTrue(done['data']['paired_restore_complete']);self.assertEqual(before,self.sqlstate(f))

    def claimed_ferry(self,f):
        _,saved=self.saved(f)
        job=self.query(f,"SELECT * FROM pm_jobs WHERE receipt_id=? AND kind='embedding'",(saved['receipt_id'],))[0]
        entered=threading.Event();release=threading.Event();outcomes=[]
        worker=f.module.Core(f.legacy,str(f.db),direct_io=f.core.profile()=='local-direct')
        def provider(texts,identity,timeout):
            entered.set()
            if not release.wait(min(10,timeout)):raise RuntimeError('test did not release its provider')
            return [[1.0,0.0,.5] for _ in texts]
        worker.provider=provider
        req=self.request(f,receipt_id=saved['receipt_id'],job_ids=[job['job_id']],max_jobs=1,deadline_ms=30000)
        req.pop('active_request_ref',None)
        thread=threading.Thread(target=lambda:outcomes.append(worker.execute('jobs_run',req)),daemon=True)
        thread.start();self.addCleanup(lambda:(release.set(),thread.join(5)))
        self.assertTrue(entered.wait(5),outcomes)
        job=self.query(f,'SELECT * FROM pm_jobs WHERE job_id=?',(job['job_id'],))[0];target=json.loads(job['target_json'])
        identity=worker._provider_identity();dimension=3
        data={'format_version':2,**{k:f.identity2[k] for k in ('project_id','store_epoch')},
              'job_id':job['job_id'],'claim_token':job['claim_token'],'claim_generation':job['claim_generation'],
              'kind':target['kind'],'id':target['id'],'record_version':target['version'],'input_sha256':target['input_sha256'],
              'provider_fingerprint':f.module.digest(dict(identity,dimension=dimension)),
              'model_id':identity['model_id'],'model_revision':identity['model_revision'],'dimension':dimension,'encoding':'f32le','vector':[1.,0.,.5]}
        path=f.core.project_root/'current-ferry.json';path.write_text(json.dumps(data))
        return path,data,self.request(f,context_id=f.source_context,confirmed=True,path=str(path)),release,thread,outcomes

    def test_v2_ferry_uses_genuine_supported_worker_claim_and_current_source(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.ready(profile,provider=True);path,data,req,release,thread,outcomes=self.claimed_ferry(f)
                result=f.core.execute('import_ferry',req)
                release.set();thread.join(10);self.assertFalse(thread.is_alive())
                self.assertTrue(result['ok'],result);self.assertTrue(result['durable_committed'])
                vector=self.query(f,'SELECT * FROM pm_vectors WHERE job_id=?',(data['job_id'],));self.assertEqual(len(vector),1)
                self.assertEqual(vector[0]['provider_fingerprint'],data['provider_fingerprint'])
                self.assertEqual(self.query(f,'SELECT state FROM pm_jobs WHERE job_id=?',(data['job_id'],))[0]['state'],'succeeded')
                self.assertEqual(self.current(f)['request']['lifecycle'],'active')
                before=self.sqlstate(f);replay=f.core.execute('import_ferry',dict(req,request_id=str(uuid.uuid4())))
                self.assertTrue(replay['ok'],replay);self.assertTrue(replay['replayed']);self.assertEqual(before,self.sqlstate(f))

    def test_v2_ferry_rejects_forged_source_provider_claim_and_boolean_version(self):
        for field,value in [('model_id','different-model'),('provider_fingerprint','0'*64),('claim_token','foreign'),
                            ('claim_generation',999),('record_version',True),('input_sha256','0'*64),('id','different-source')]:
            with self.subTest(field=field):
                f=self.ready(provider=True);path,data,req,release,thread,outcomes=self.claimed_ferry(f)
                data[field]=value;path.write_text(json.dumps(data));before=self.sqlstate(f)
                result=f.core.execute('import_ferry',req)
                self.assertFalse(result['ok'],result);self.assertEqual(before,self.sqlstate(f));self.assertTrue(path.exists())
                release.set();thread.join(10);self.assertFalse(thread.is_alive())
