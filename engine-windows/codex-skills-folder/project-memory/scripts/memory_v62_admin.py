# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Request-aware ferry import and restartable paired schema-8/3 restoration.

Restore is an explicitly quiesced administrative boundary. Its immutable input
and current preimages are retained. Restored task runs require semantic recapture;
old intent, operation receipts and notices are never silently rebased to new epoch.
"""
from __future__ import annotations
import contextlib
import copy
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
import struct
import uuid
from urllib.parse import quote

OPERATIONS={'import_ferry','restore_project'}
BASE={'task_run_id','context_generation','task_fence','active_request_ref','context_id','budget'}
FIELDS={'import_ferry':BASE|{'path','confirmed','legacy_policy'},
        'restore_project':BASE|{'confirmed','quiesced','accept_data_loss','durable_backup','continuity_backup','reason'}}


def control_class(request_module):
    spec=importlib.util.spec_from_file_location('pm62_admin_actions',Path(__file__).with_name('memory_v62_actions.py'))
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    Action=mod.control_class(request_module)

    class AdminControl(Action):
        def __init__(self,foundation):
            super().__init__(foundation)
            self.restore=None;self.restore_complete=False;self.plane_known={'durable':False,'continuity':False}

        def validate(self):
            for key in ('project_id','store_epoch','host_session_key','agent_id','task_run_id'):
                self.f._privacy_identifier(self.r.get(key),key)
            self.v.uuid_field(self.r.get('operation_id'),'operation_id');self._int(self.r.get('context_generation'),'context_generation')
            if 'task_fence' in self.r:self._int(self.r['task_fence'],'task_fence',1)
            self.need(self.r.get('confirmed') is True,'CONFIRMATION_REQUIRED','Explicit administrative confirmation required.')
            budget=self.r.get('budget',{})
            self.need(isinstance(budget,dict) and not(set(budget)-{'max_bytes'}),'VALIDATION_ERROR','Unsupported budget.')
            self.limit=budget.get('max_bytes',65536);self.v.integer(self.limit,2048,65536,'budget.max_bytes')
            self.need(len(self.v.canonical(self.r).encode())<=65536,'VALIDATION_ERROR','Bounded administrative request exceeded.')
            if self.f.operation=='restore_project':
                self.need(self.r.get('quiesced') is True and self.r.get('accept_data_loss') is True,
                          'CONFIRMATION_REQUIRED','Restore requires quiescence and explicit possible-data-loss acceptance.')
                self._text(self.r.get('reason'),'restore reason',2000)
            else:self.f._privacy_path(self.r.get('path'))

        def _gate(self,conn):
            task,binding,payload=self._current(conn)
            self.v.load_module('pm62_admin_context','memory_v62_context.py').validate_mutation_context(
                self,conn,task,binding,payload,self.r.get('context_id'))
            self.c._lease_check(conn,task)
            return task,binding,payload

        def _replay(self,conn):
            return request_module.RequestControl._replay(self,conn)

        def _identity(self):
            return {'project_id':self.r['project_id'],'owner':self.f._owner(),
                    'active_request_ref':copy.deepcopy(self.r['active_request_ref']),
                    'context_generation':self.r['context_generation'],'task_fence':self.r.get('task_fence')}

        def _external_path(self,value):
            path=Path(value)
            if os.name=='nt':
                self.c.L._windows_fs().validate_prefix(path)
            self.need(path.is_absolute() and path==path.resolve() and '..' not in path.parts
                      and any(path==p or p in path.parents for p in self.c.allowed_roots),
                      'SCOPE_MISMATCH','Input is outside adapter roots or uses symbolic traversal.')
            for node in [path,*path.parents]:self.need(not node.is_symlink(),'SCOPE_MISMATCH','Symbolic input path refused.')
            return path

        def _finite(self,value):
            try:return type(value) in (int,float) and math.isfinite(float(value)) and abs(float(value))<=3.4028234663852886e38
            except (ValueError,OverflowError):return False

        def _file_stat(self,path):
            # Keep pathname and held-read signatures in one representation on
            # Windows. Native archive verification exposed stat/fstat metadata
            # disagreement on the same file. Reopen through the checked backend
            # and compare every existing signature field; do not drop timestamps
            # or content-hash/receipt checks. Deny writers during this observation.
            if os.name!='nt':return path.stat()
            descriptor=self.c.L._windows_fs().open_existing_fd(
                path,private=False,share_write=False)
            try:return os.fstat(descriptor)
            finally:os.close(descriptor)

        def _file(self,value,maximum=16*1024*1024):
            self.need(isinstance(value,str),'VALIDATION_ERROR','Explicit file path required.')
            path=self._external_path(value)
            self.need(path.is_absolute() and path==path.resolve() and path.is_file()
                      and any(path==p or p in path.parents for p in self.c.allowed_roots),'SCOPE_MISMATCH','Input is outside adapter roots or is not a regular file.')
            self.f._privacy_path(str(path));before=self._file_stat(path)
            self.need(before.st_size<=maximum,'CONTEXT_INCOMPLETE','Input exceeds bounded file size.')
            if os.name=='nt':
                raw,held_signature=self.c.L._windows_fs().read_bytes(path,maximum)
                after=self._file_stat(path)
                self.need(held_signature==self._sig(after),'STALE_EVIDENCE','Input identity changed after its held read.')
            else:
                raw=path.read_bytes();after=self._file_stat(path)
            self.need(self._sig(before)==self._sig(after) and len(raw)==after.st_size,'STALE_EVIDENCE','Input changed during preparation.')
            return {'path':str(path),'sha256':hashlib.sha256(raw).hexdigest(),'signature':self._sig(after)},raw

        def _sig(self,st):return [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns]

        def _stable(self,item):
            path=self._external_path(item['path']);self.c.remaining()
            self.need(path.is_file() and self._sig(self._file_stat(path))==item['signature'],'STALE_EVIDENCE','Prepared input changed before acceptance.')

        def _ferry_prepare(self):
            item,raw=self._file(self.r.get('path'));data=self.v.strict_loads(raw)
            self.need(isinstance(data,dict),'VALIDATION_ERROR','Ferry must be an object.')
            legacy=data.get('format_version')!=2
            if legacy:
                self.need(self.r.get('legacy_policy')=='hints','UNSUPPORTED_VERSION','Legacy ferry requires explicit hints policy.')
                self.need(set(data)=={'model','dim','items'},'VALIDATION_ERROR','Legacy hint ferry requires model, dimension and items.')
                self.f._privacy_identifier(data['model'],'legacy model');self.v.integer(data['dim'],1,65536,'legacy dimension')
                self.need(isinstance(data['items'],list) and 1<=len(data['items'])<=1000,'VALIDATION_ERROR','Bounded nonempty hint items required.')
                seen=set()
                for row in data['items']:
                    self.need(isinstance(row,dict) and set(row)=={'kind','ref_id','vector'},'VALIDATION_ERROR','Unknown legacy hint fields.')
                    kind=self.c._kind(row['kind']);self.f._privacy_identifier(row['ref_id'],'legacy source identity')
                    key=(kind,row['ref_id']);self.need(key not in seen,'VALIDATION_ERROR','Duplicate legacy source hint.');seen.add(key)
                    self.need(isinstance(row['vector'],list) and len(row['vector'])==data['dim'] and all(self._finite(x) for x in row['vector']),
                              'VALIDATION_ERROR','Legacy vectors must be exact finite float32 numbers.')
                self._stable(item)
            else:
                self.need(set(data)=={'format_version','project_id','store_epoch','job_id','claim_token','claim_generation','kind','id',
                    'record_version','input_sha256','provider_fingerprint','model_id','model_revision','dimension','encoding','vector'},
                    'VALIDATION_ERROR','Exact ferry-v2 fields required.')
                self.need(type(data['format_version']) is int and data['format_version']==2,'VALIDATION_ERROR','Invalid ferry version.')
                self.need(data['project_id']==self.r['project_id'] and data['store_epoch']==self.r['store_epoch'],'EPOCH_CHANGED','Ferry belongs to another project or epoch.')
                self.v.uuid_field(data['job_id'],'job_id');self._int(data['claim_generation'],'claim_generation',1)
                self._int(data['record_version'],'record_version',1);self.v.integer(data['dimension'],1,65536,'dimension')
                vector=data['vector']
                self.need(isinstance(vector,list) and len(vector)==data['dimension'] and all(type(x) in (int,float) and self._finite(x) for x in vector),
                          'VALIDATION_ERROR','Invalid finite vector.')
                self.need(data['encoding']=='f32le','VALIDATION_ERROR','Only float32 encoding is supported.')
                data['packed']=struct.pack('<%df'%len(vector),*vector)
            self.c.interface=self.v.read_interface(self.c.directory/'config.yaml');self.c.embedding_config=self.c.L.embed_config(str(self.c.directory))
            self.c.policy_hash=self.v.digest({k:v for k,v in self.c.interface.items() if k not in {'logging','context','jobs','runtime_attestation'}})
            self.provider=self.c._provider_identity();self.config_sha=self.f._file_sha(self.c.directory/'config.yaml')
            return item,data,legacy

        def _ferry(self,response):
            with self.f._owner_guard():
                with self.c.connection(maintenance=True) as conn:
                    self._task(conn)
                    replay=bool(self._replay(conn))
                if replay:
                    return self._windows_ferry_archive(response) if os.name=='nt' else response
                self._inspect_notices()
                with self.c.connection(maintenance=True) as conn:task,_,_=self._gate(conn)
            item,data,legacy=self._ferry_prepare()  # No database ownership during file parsing.
            with self.f._owner_guard():
                self._inspect_notices()
                with self.c._coordinate(task_id=task['task_id'],worktree_id=task['worktree_id']):
                    try:
                        with self.c.connection(write=True,semantic=legacy,maintenance=True,publish_unchanged=False) as conn:
                            self._task(conn)
                            if self._replay(conn):
                                if os.name=='nt':
                                    response['warnings'].append({'code':'FOLLOW_UP_PENDING',
                                        'message':'Ferry import is committed; replay this same operation to reconcile archival.'})
                                return response
                            task,binding,payload=self._gate(conn);self._stable(item)
                            self.need(self.config_sha==self.f._file_sha(self.c.directory/'config.yaml'),'STALE_EVIDENCE','Ferry provider configuration changed.')
                            conn.pm_authorized=True;self.c._clock_check(conn)
                            if legacy:
                                for row in data['items']:
                                    self.c.remaining();kind=self.c._kind(row['kind']);head,source=self.c._head(conn,kind,row['ref_id'])
                                    self.need(head is not None and source.get('authority')!='user_intent' and self.c._scope_matches(source['scope'],json.loads(task['scope_json'])),
                                              'SCOPE_MISMATCH','Legacy hint source must be in the current task scope.')
                                    legacy_kind={'task':'tasks','decision':'decisions','artifact':'artifacts','step':'steps'}.get(kind,kind)
                                    conn.execute('INSERT INTO embeddings(kind,ref_id,model,dim,vec,updated_ts) VALUES(?,?,?,?,?,?) ON CONFLICT(kind,ref_id,model) DO UPDATE SET dim=excluded.dim,vec=excluded.vec,updated_ts=excluded.updated_ts',
                                        (legacy_kind,row['ref_id'],data['model'],data['dim'],struct.pack('<%df'%data['dim'],*row['vector']),self.c._timestamp()))
                                result={'stored':len(data['items']),'authority':'legacy_hints','validated_current_vectors':False}
                            else:
                                row=conn.execute('SELECT j.*,c.owner_key AS receipt_owner,c.task_run_id AS receipt_run,c.validation_manifest_json FROM pm_jobs j JOIN pm_commits c ON c.receipt_id=j.receipt_id WHERE job_id=?',(data['job_id'],)).fetchone()
                                self.need(row is not None,'VALIDATION_ERROR','Unknown ferry job.');job=dict(row)
                                vm=self.v.strict_loads(job['validation_manifest_json']);ref=vm.get('active_request_ref',{})
                                self.need(job['receipt_owner']==self.f._owner() and job['receipt_run']==task['task_run_id']
                                    and vm.get('source_integration') is True and all(self._json_equal(ref.get(k),self.r['active_request_ref'][k]) for k in ('id','intent_revision','input_revision','binding_revision')),
                                    'STALE_REQUEST','Ferry work does not belong to this exact current request.')
                                self.need(job['claim_token']==data['claim_token'] and job['claim_generation']==data['claim_generation'] and self.c._job_claim_current(conn,job),
                                          'FENCE_EXPIRED','Ferry claim expired or was replaced.')
                                target=json.loads(job['target_json'])
                                self.need(job['kind']=='embedding' and self.c._embedding_current(conn,job,self.provider),'STALE_RECORD','Ferry source/provider is obsolete.')
                                self.need((self.c._kind(data['kind']),data['id'],data['record_version'],data['input_sha256'])==(target['kind'],target['id'],target['version'],target['input_sha256']),
                                          'STALE_RECORD','Ferry source version differs.')
                                fingerprint=self.v.digest(dict(self.provider,dimension=data['dimension']))
                                self.need(data['provider_fingerprint']==fingerprint and data['model_id']==self.provider['model_id'] and data['model_revision']==self.provider['model_revision'],
                                          'VALIDATION_ERROR','Ferry provider identity differs.')
                                if self.provider.get('dimension') is not None:self.need(data['dimension']==self.provider['dimension'],'VALIDATION_ERROR','Ferry vector dimension differs.')
                                self.c._publish_vector(conn,{'kind':target['kind'],'record_id':target['id'],'record_version':target['version'],
                                    'provider_fingerprint':fingerprint,'model_id':self.provider['model_id'],'model_revision':self.provider['model_revision'],
                                    'input_sha256':target['input_sha256'],'dimension':data['dimension'],'encoding':'f32le','vector':data['packed'],'job_id':job['job_id'],'created_at_ms':self.c.now()})
                                result={'stored':1,'job_result':self.c._finish_job(conn,job,'succeeded',{'imported_ferry':True}),'validated_current_vectors':True}
                            result.update(changed_requests=[],active_request_ref=copy.deepcopy(self.r['active_request_ref']),completion_state='unverified')
                            validation=self._identity();validation.update(input_sha256=item['sha256'],legacy_hints=legacy,provider_identity=self.provider)
                            if os.name=='nt':
                                validation.update(input_path=item['path'],input_signature=item['signature'])
                            receipt=self._store_receipt(conn,result,validation);self.c._event(conn,receipt,0,'ferry_imported',extra={'legacy_hints':legacy,'active_request_ref':self.r['active_request_ref']})
                            self.result=result;self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt,)).fetchone())
                            self._check_response_budget(self.tentative_receipt,None);self._stable(item);self.c._lease_check(conn,task);self.c.remaining()
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed' and self.tentative_receipt:self.receipt=self.tentative_receipt
                        raise
                    else:self.receipt=self.tentative_receipt
            self.c.fault('ferry_published')
            if os.name=='nt':
                return self._windows_ferry_archive(response)
            try:
                self._stable(item);path=Path(item['path']);processed=self._external_path(path.parent/'processed');processed.mkdir(mode=0o700,exist_ok=True)
                os.replace(path,processed/(self.r['operation_id']+'-'+path.name));self.f._sync_dir(processed);self.f._sync_dir(path.parent)
            except OSError:response['warnings'].append({'code':'FOLLOW_UP_FAILED','message':'Ferry committed; retain its original operation UUID for observation.'})
            return response

        def _windows_ferry_archive(self,response):
            """Repair only this receipt's immutable input, never rerun its import."""
            response['data']['ferry_archive_state']='incomplete'
            try:
                validation=self.v.strict_loads(self.receipt['validation_manifest_json'])
                path=self._external_path(self.r['path'])
                self.need(validation.get('input_path')==str(path)
                    and isinstance(validation.get('input_signature'),list)
                    and len(validation['input_signature'])==5,
                    'RECOVERY_REQUIRED','This historical receipt lacks exact archive-input identity.')
                processed=self._external_path(path.parent/'processed')
                target=self._external_path(processed/(self.r['operation_id']+'-'+path.name))
                fs=self.c.L._windows_fs()
                guard=self.c._guard(self.c.db)
                try:
                    with self.c.connection(maintenance=True) as conn:
                        self._task(conn)
                        previous_replayed=self.replayed
                        try:self.need(self._replay(conn) is not None,'RECOVERY_REQUIRED','Ferry receipt disappeared.')
                        finally:self.replayed=previous_replayed
                    fs.private_directory(processed)
                    if path.exists():
                        item,_=self._file(str(path))
                        self.need(item['signature']==validation['input_signature']
                            and item['sha256']==validation['input_sha256'],
                            'STALE_EVIDENCE','The original ferry input was replaced; do not archive a newer file.')
                        try:fs.copy_file(path,target,exclusive=True)
                        except FileExistsError:pass
                    self.need(target.is_file(),'RECOVERY_REQUIRED','The committed ferry has no retained archive.')
                    archived,_=self._file(str(target))
                    self.need(archived['sha256']==validation['input_sha256'],
                              'INPUT_IDENTITY_CONFLICT','Ferry archive conflicts with the committed input.')
                    root=max((p for p in self.c.allowed_roots if path==p or p in path.parents),
                             key=lambda p:len(p.parts))
                    fs.ensure_durable(target,root.parent)
                    if path.exists():
                        self._stable(item)
                        fs.unlink_and_sync(path)
                        fs.sync_chain(path.parent,root.parent)
                    response['data']['ferry_archive_state']='complete'
                finally:self.c.L._release_io_guard(guard)
            except Exception:
                # Preserve the known database receipt and its original operation
                # ID. A follow-up refusal is not a rolled-back source import.
                response['warnings'].append({'code':'FOLLOW_UP_FAILED',
                    'message':'Ferry is committed; archival remains incomplete. Retain the same operation UUID.'})
            return response

        def _backup_input(self,value,plane,migration_id):
            path=self._external_path(value);before=self._file_stat(path)
            self.need(path.is_file() and before.st_size<=1024*1024*1024,'CONTEXT_INCOMPLETE','Restore input exceeds bounded size.')
            item={'path':str(path),'sha256':self.f._file_sha(path),'signature':self._sig(before)}
            with contextlib.closing(sqlite3.connect('file:'+quote(item['path'],safe='/')+'?mode=ro',uri=True)) as conn:
                self.need(conn.execute('PRAGMA integrity_check').fetchone()[0]=='ok','RECOVERY_REQUIRED','Restore input is corrupt.')
                meta=self.v.metadata(conn,plane)
                self.need(meta.get('schema_version')==('8' if plane=='durable' else '3'),'UNSUPPORTED_VERSION','API-2 paired restore requires exact schema8/3 snapshots.')
                self.need(meta.get('pm_project_id')==self.r['project_id'] and meta.get('pm_migration_v8_id')==migration_id
                    and meta.get('pm_migration_state')=='foundation_only','SCOPE_MISMATCH','Restore input is not this prepared project foundation.')
                self.need(meta.get('pm_storage_profile')==self.c.profile(),'STORAGE_PROFILE_MISMATCH','Restore profile differs from active configuration.')
                item['store_epoch']=meta.get('pm_store_epoch')
            self._stable(item);return item

        def _logical_hash(self,conn):
            digest=hashlib.sha256()
            for statement in conn.iterdump():
                self.c.remaining();digest.update(statement.encode('utf-8'));digest.update(b'\n')
            return digest.hexdigest()

        def _verify_files(self,journal):
            for item in [*journal['backups'].values(),*journal['preserved_current'].values()]:
                path=self._external_path(item['path'])
                self.need(path.is_file() and self.f._file_sha(path)==item['sha256'],'RECOVERY_REQUIRED','Immutable restore input or preserved preimage changed or disappeared.')

        def _restore_receipt(self,conn,journal):
            row=conn.execute('SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?',(self.f._owner(),self.r['operation_id'])).fetchone()
            if row is None:return None
            self.need(row['operation_type']=='restore_project' and row['request_sha256']==self._receipt_hash()
                      and row['store_epoch']==journal['new_epoch'],'IDEMPOTENCY_KEY_REUSE','Restored operation receipt identity differs.')
            self.receipt=dict(row);self.result=self.v.strict_loads(row['result_json']);self.lookup_complete=True
            self.plane_known['durable']=True;return row

        def _restore(self,response):
            path=self.c.directory/'runtime/restore-v8.json'
            # First acceptance uses the normal request context. Identical journal
            # recovery cannot depend on the old task/database surviving replacement.
            with self.f._guard(Path(self.c.db+'.maintenance')):
                journal=self.f._read_json(path) if path.exists() else None
                if journal and journal['operation_id']==self.r['operation_id']:
                    self.need(journal['request_sha256']==self._receipt_hash() and journal['owner']==self.f._owner()
                              and journal['task_run_id']==self.r['task_run_id'],'IDEMPOTENCY_KEY_REUSE','Resume the exact original restore operation.')
                    self.replayed=True
                else:
                    self.need(journal is None or journal['stage']==6,'RECOVERY_REQUIRED','Finish the active paired restore first.')
                    with self.f._owner_guard():
                        self._inspect_notices()
                        with self.c.connection(maintenance=True) as conn:
                            task,binding,payload=self._gate(conn);self.f._assert_operation_unreserved(conn)
                        migration=self.f._read_json(self.c.directory/'runtime/migration-v8.json')
                        inputs={plane:self._backup_input(self.r[key],plane,migration['migration_id'])
                                for plane,key in [('durable','durable_backup'),('continuity','continuity_backup')]}
                        self.need(inputs['durable']['store_epoch']==inputs['continuity']['store_epoch'],'EPOCH_CHANGED','Restore snapshots are not a matching epoch pair.')
                        with self.c.connection(maintenance=True) as conn:
                            self._gate(conn)
                            self.need(conn.execute('SELECT 1 FROM pm_commits WHERE owner_key=? AND operation_id=?',(self.f._owner(),self.r['operation_id'])).fetchone() is None,'IDEMPOTENCY_KEY_REUSE','Restore UUID already belongs to a committed operation.')
                        before={}
                        for plane in ('durable','continuity'):
                            with self.c.connection(plane=plane,maintenance=True) as conn:before[plane]=self._logical_hash(conn)
                        journal={'format_version':1,'operation_id':self.r['operation_id'],'request_sha256':self._receipt_hash(),
                            'owner':self.f._owner(),'task_run_id':self.r['task_run_id'],'project_id':self.r['project_id'],
                            'previous_epoch':self.r['store_epoch'],'new_epoch':str(uuid.uuid4()),'stage':0,'backups':inputs,
                            'preserved_current':{},'before_logical_sha256':before,'migration_id':migration['migration_id'],'reason':self.r['reason'],
                            'acceptance':self._identity(),'store_path':self.c.db}
                        if path.exists():self.f._write_json(path.with_name('restore-v8-'+self.r['operation_id']+'-previous.json'),self.f._read_json(path),exclusive=True)
                        self.f._write_json(path,journal)
                self.restore=journal
                def stage(number):
                    updated=dict(journal,stage=number);self.c.fault('m2_restore_before_stage',stage=number)
                    self.f._write_json(path,updated);journal.update(updated)
                    self.c.fault('m2_restore_stage_'+str(number))
                self._verify_files(journal)
                if journal['stage']<1:
                    for plane,current in [('durable',self.c.db),('continuity',self.c.cdb)]:
                        destination=Path(current+'.before-restore-v8-'+journal['operation_id']+'.bak')
                        if not destination.exists():
                            try:self.c.L._sqlite_snapshot(current,str(destination),exclusive=os.name=='nt')
                            except FileExistsError:
                                if os.name!='nt':raise
                        with contextlib.closing(sqlite3.connect('file:'+quote(str(destination),safe='/')+'?mode=ro',uri=True)) as preserved:
                            self.need(preserved.execute('PRAGMA integrity_check').fetchone()[0]=='ok' and self._logical_hash(preserved)==journal['before_logical_sha256'][plane],
                                      'RECOVERY_REQUIRED','An existing preimage differs from the original restore acceptance snapshot.')
                        if os.name=='nt':self.c.L._windows_fs().ensure_durable(destination,self.c.directory.parent)
                        journal['preserved_current'][plane]={'path':str(destination),'sha256':self.f._file_sha(destination)}
                        self.f._write_json(path,journal)
                        self.c.fault('m2_restore_preimage_recorded',plane=plane)
                    original=self.c.directory/'runtime/migration-v8.json'
                    destination=original.with_name('migration-v8-before-restore-'+journal['operation_id']+'.json')
                    if not destination.exists():
                        # Protected journal writer establishes file and directory durability.
                        self.f._write_json(destination,self.f._read_json(original),exclusive=True)
                    if os.name=='nt':
                        self.need(self.f._read_json(destination)==self.f._read_json(original),
                                  'RECOVERY_REQUIRED','The preserved migration journal conflicts with its original.')
                        self.c.L._windows_fs().ensure_durable(destination,self.c.directory.parent)
                    journal['preserved_current']['migration']={'path':str(destination),'sha256':self.f._file_sha(destination)}
                    stage(1)
                self._verify_files(journal)
                if journal['stage']<2:
                    for plane,current in [('durable',self.c.db),('continuity',self.c.cdb)]:
                        self._verify_files(journal);self.c._replace_from_backup(current,journal['backups'][plane]['path'])
                        self.c.fault('m2_restore_plane_replaced',plane=plane)
                    stage(2)
                if journal['stage']<3:
                    try:
                        with self.c.connection(write=True,maintenance=True,publish_unchanged=False) as conn:
                            conn.pm_authorized=True
                            if not self._restore_receipt(conn,journal):
                                self.c._clock_check(conn)
                                conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE revoked_at_ms IS NULL',(self.c.now(),))
                                conn.execute("UPDATE pm_task_runs SET context_generation=context_generation+1,input_revision=input_revision+1,baseline_required=1,request_mode='restored_unbound',request_recovered_generation=NULL,request_recovery_hash=NULL")
                                archived_bindings=[dict(row) for row in conn.execute('SELECT * FROM pm_request_bindings ORDER BY task_run_id,active_request_id')]
                                history={'format_version':1,'project_id':self.r['project_id'],'source_epoch':journal['backups']['durable']['store_epoch'],
                                    'restored_epoch':journal['new_epoch'],'restore_operation_id':self.r['operation_id'],'bindings':archived_bindings}
                                history_key='pm62_restored_bindings_'+self.r['operation_id']
                                self.v.set_meta(conn,history_key,self.v.canonical(history))
                                history_ref={'metadata_key':history_key,'sha256':self.v.digest(history),'count':len(archived_bindings)}
                                # Preserve exact old bindings as non-authorizing history. A
                                # restored epoch needs new captured IDs, not old transfer chains.
                                conn.execute('DELETE FROM pm_request_bindings')
                                conn.execute('UPDATE pm_leases SET owner_task_run_id=NULL,fence=fence+1,expires_at_ms=NULL,updated_at_ms=?',(self.c.now(),))
                                conn.execute("UPDATE pm_jobs SET state='cancelled',claim_token=NULL,claim_owner=NULL,claim_expires_at_ms=NULL,updated_at_ms=? WHERE store_epoch!=?",(self.c.now(),journal['new_epoch']))
                                for key,value in {'pm_store_epoch':journal['new_epoch'],'pm_store_path':self.c.db,'pm_cursor_secret':secrets.token_hex(32),
                                                  'pm_restore_applied_operation':self.r['operation_id'],'pm_restore_request_recapture_required':'true'}.items():self.v.set_meta(conn,key,value)
                                result={'previous_epoch':journal['previous_epoch'],'new_epoch':journal['new_epoch'],'possible_data_loss':True,
                                    'reconciliation_required':True,'preserved_current':copy.deepcopy(journal['preserved_current']),
                                    'request_recapture_required':True,'paired_restore_complete':False,'changed_requests':[],'binding_history':history_ref}
                                validation=copy.deepcopy(journal['acceptance']);validation['binding_history']=copy.deepcopy(history_ref);receipt='RCPT-'+str(uuid.uuid4())
                                self.c._insert(conn,'pm_commits',{'receipt_id':receipt,'owner_key':self.f._owner(),'operation_id':self.r['operation_id'],
                                    'operation_type':'restore_project','task_run_id':self.r['task_run_id'],'store_epoch':journal['new_epoch'],
                                    'request_sha256':self._receipt_hash(),'context_id':None,'validation_manifest_json':self.v.canonical(validation),
                                    'result_json':self.v.canonical(result),'committed_at_ms':self.c.now()})
                                self.c._event(conn,receipt,0,'paired_restore',extra={'previous_epoch':journal['previous_epoch'],'request_recapture_required':True})
                                self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt,)).fetchone());self.result=result
                            self.c.remaining()
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed' and self.tentative_receipt:
                            self.receipt=self.tentative_receipt;self.plane_known['durable']=True
                        raise
                    else:
                        if self.tentative_receipt:self.receipt=self.tentative_receipt
                        self.plane_known['durable']=True
                    self.c.fault('m2_restore_durable_committed');stage(3)
                else:
                    with self.c.connection(maintenance=True) as conn:
                        self.need(self._restore_receipt(conn,journal) is not None,'RECOVERY_REQUIRED','Known durable restore receipt is missing.')
                if journal['stage']<4:
                    try:
                        with self.c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                            conn.pm_authorized=True
                            if self.v.metadata(conn,'continuity').get('pm_restore_applied_operation')!=self.r['operation_id']:
                                conn.execute('UPDATE pm_task_state SET store_epoch=?,context_generation=context_generation+1,compaction_generation=compaction_generation+1,resume_required=1,resume_read_generation=NULL,recovered_generation=NULL,updated_at_ms=?',(journal['new_epoch'],self.c.now()))
                                self.v.set_meta(conn,'pm_store_epoch',journal['new_epoch'],'continuity')
                                self.v.set_meta(conn,'pm_restore_applied_operation',self.r['operation_id'],'continuity')
                            self.c.remaining()
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed':self.plane_known['continuity']=True
                        raise
                    else:self.plane_known['continuity']=True
                    self.c.fault('m2_restore_continuity_committed');stage(4)
                else:self.plane_known['continuity']=True
                if journal['stage']<5:
                    migration=self.f._read_json(Path(journal['preserved_current']['migration']['path']))
                    migration['store_epoch']=journal['new_epoch'];migration['restore_origin']={'operation_id':journal['operation_id'],'previous_epoch':journal['previous_epoch']}
                    self.f._write_json(self.c.directory/'runtime/migration-v8.json',migration);stage(5)
                self._verify_files(journal)
                if journal['stage']<6:stage(6)
                else:self.f._sync_chain(path.parent)
                self.restore_complete=True
                return response

        def invoke(self,response):
            self.validate()
            return self._restore(response) if self.f.operation=='restore_project' else self._ferry(response)

        def decorate(self,response,error=None):
            response=request_module.RequestControl.decorate(self,response,error)
            response['data'].update(mutation_ready=False,external_action_authorized=False,effect_executed=False,completion_state='unverified',speed_enabled=False)
            if self.f.operation=='restore_project':
                if self.restore:
                    response['data'].update(restore_stage=self.restore['stage'],paired_restore_complete=self.restore_complete,
                        previous_epoch=self.restore['previous_epoch'],new_epoch=self.restore['new_epoch'],request_recapture_required=True)
                    response['store_epoch']=self.restore['new_epoch'] if self.plane_known['durable'] else self.r['store_epoch']
                for plane,known in self.plane_known.items():
                    if known:response[plane+'_committed']=True
                if any(self.plane_known.values()):response['commit_state']='committed' if self.plane_known['durable'] else response['commit_state']
                response['status']='restored_reconciliation_required' if self.restore_complete and error is None else 'restore_incomplete'
                if error and response.get('error'):response['error']['retry_action']='resume_identical_restore_operation; do not write or recapture until paired restore finishes'
            elif self.receipt:response['status']='ferry_imported' if error is None else 'ferry_committed_observation_failed'
            return self._bound(response)
    return AdminControl
