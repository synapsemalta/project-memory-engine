# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Retire a lease-lost pass without adopting its owner, intent or effects.

The current holder may free this exact task's single open-pass slot only after a
strictly newer live lease fence. Original origins and batches are left untouched,
including unresolved outcomes. Existing owner-only readers/repair remain strict.
The arbitration reader below inspects routing/hashes, never returns foreign intent.
"""
import copy
import json
from memory_v65_lifecycle import locked
from memory_v65_schema import ensure
from memory_v65_consolidation_store import enabled

FIELDS={'task_run_id','context_generation','task_id','task_fence','pass_id','expected_pass_fence','budget'}


def header(control,conn,task_id,pass_id):
    v,r=control.v,control.r
    row=conn.execute('SELECT * FROM pm65_consolidation_passes WHERE pass_id=?',(pass_id,)).fetchone()
    control.need(row is not None and row['project_id']==r['project_id'] and row['store_epoch']==r['store_epoch'] and row['task_id']==task_id,
        'CONSOLIDATION_PASS_MISSING','No matching pass in this exact project/epoch/task.')
    control.need(len(row['origins_json'].encode())<=65536,'REQUEST_RECOVERY_INCOMPLETE','Pass metadata exceeds its bound.')
    origins=json.loads(row['origins_json'])
    control.need(type(origins) is list and 1<=len(origins)<=128 and v.digest(origins)==row['origins_sha256'],
        'REQUEST_RECOVERY_INCOMPLETE','Frozen origin metadata differs from its hash.')
    owner=v.digest({k:row[k] for k in ('host_session_key','agent_id')})
    receipt=conn.execute('SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=?',
        (owner,row['begin_operation_id'])).fetchone()
    control.need(receipt is not None and receipt['operation_type']=='consolidation_begin' and
        receipt['task_run_id']==row['task_run_id'] and receipt['store_epoch']==row['store_epoch'],
        'REQUEST_RECOVERY_INCOMPLETE','Original pass receipt is missing or belongs to another scope.')
    data=v.strict_loads(receipt['result_json']).get('data',{})
    control.need(data.get('pass_id')==pass_id and data.get('origins_sha256')==row['origins_sha256'] and data.get('task_fence')==row['task_fence'],
        'REQUEST_RECOVERY_INCOMPLETE','Pass routing differs from its immutable receipt.')
    return dict(row)


def inventory(control,conn,pass_id):
    rows=[dict(x) for x in conn.execute('''SELECT batch_id,operation_id,anchor_id,payload_sha256,
        descriptor_sha256,plan_operation_id FROM pm65_consolidation_batches WHERE pass_id=? ORDER BY batch_no LIMIT 4''',(pass_id,))]
    control.need(len(rows)<=3,'REQUEST_RECOVERY_INCOMPLETE','Pass exceeds its bounded batch inventory.')
    for row in rows:
        for key in ('batch_id','anchor_id'):control.v.identifier(row[key],key)
        for key in ('operation_id','plan_operation_id'):control.v.uuid_field(row[key],key)
        for key in ('payload_sha256','descriptor_sha256'):
            control.need(type(row[key]) is str and len(row[key])==64 and all(x in '0123456789abcdef' for x in row[key]),
                'REQUEST_RECOVERY_INCOMPLETE','Invalid batch metadata hash.')
    return rows


def certificate(control,conn,passed):
    v=control.v
    if not v.table_exists(conn,'pm65_consolidation_retirements'):return None
    row=conn.execute('SELECT * FROM pm65_consolidation_retirements WHERE pass_id=?',(passed['pass_id'],)).fetchone()
    if row is None:return None
    d=v.strict_loads(row['descriptor_json'])
    control.need(type(d.get('format')) is int and d['format']==1 and v.digest(d)==row['descriptor_sha256'] and passed['state']=='deferred' and
        d.get('pass_id')==passed['pass_id'] and d.get('project_id')==passed['project_id'] and
        d.get('store_epoch')==passed['store_epoch'] and d.get('task_id')==passed['task_id'] and
        d.get('original_owner')=={k:passed[k] for k in ('task_run_id','host_session_key','agent_id')} and
        d.get('original_fence')==passed['task_fence'] and d.get('origins_sha256')==passed['origins_sha256'] and
        d.get('original_generation')==passed['context_generation'] and
        d.get('initial_request_sha256')==v.digest(v.strict_loads(passed['initial_request_json'])) and
        d.get('begin_operation_id')==passed['begin_operation_id'] and d.get('batches')==inventory(control,conn,passed['pass_id']) and
        d.get('retiring_owner')=={'task_run_id':row['retiring_task_run_id'],'host_session_key':row['retiring_host_session_key'],'agent_id':row['retiring_agent_id']} and
        d.get('operation_id')==row['operation_id'] and d.get('retired_ms')==row['retired_ms'] and
        type(d.get('lease_fence')) is int and d['lease_fence']>passed['task_fence'],
        'REQUEST_RECOVERY_INCOMPLETE','Lease retirement certificate differs from preserved pass metadata.')
    key=v.digest({k:d['retiring_owner'][k] for k in ('host_session_key','agent_id')})
    receipt=conn.execute('SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=?',(key,row['operation_id'])).fetchone()
    control.need(receipt is not None and receipt['operation_type']=='consolidation_retire' and
        receipt['task_run_id']==row['retiring_task_run_id'] and receipt['store_epoch']==passed['store_epoch'],
        'REQUEST_RECOVERY_INCOMPLETE','Retirement receipt is missing or belongs to another scope.')
    data=v.strict_loads(receipt['result_json']).get('data',{})
    control.need(data.get('pass_id')==passed['pass_id'] and data.get('descriptor_sha256')==row['descriptor_sha256'] and
        data.get('original_fence')==passed['task_fence'] and data.get('lease_fence')==d['lease_fence'] and
        data.get('state')=='deferred' and data.get('effects_reconciled') is False,
        'REQUEST_RECOVERY_INCOMPLETE','Retirement differs from its immutable receipt.')
    return {'retired_ms':row['retired_ms'],'retirement_receipt_id':receipt['receipt_id'],
        'original_fence':passed['task_fence'],'lease_fence':d['lease_fence'],
        'basis':'lease_fence_advanced','effects_reconciled':False,'owner_transferred':False}


def blocking(control,conn,task,lease,now):
    if not control.v.table_exists(conn,'pm65_consolidation_passes'):return None
    # Only the current holder sees cross-run arbitration metadata. No foreign
    # checkpoint, request reference, batch content or semantic decision is read.
    if not lease or lease['owner_task_run_id']!=task['task_run_id'] or lease['expires_at_ms'] is None:return None
    rows=conn.execute("SELECT pass_id FROM pm65_consolidation_passes WHERE project_id=? AND store_epoch=? AND task_id=? AND state='open' LIMIT 2",
        (control.r['project_id'],control.r['store_epoch'],task['task_id'])).fetchall()
    control.need(len(rows)<=1,'REQUEST_RECOVERY_INCOMPLETE','Several open passes occupy the task slot.')
    if not rows:return None
    passed=header(control,conn,task['task_id'],rows[0][0])
    return {'pass_id':passed['pass_id'],'task_fence':passed['task_fence'],
        'same_owner':passed['task_run_id']==task['task_run_id'],'lease_fence':lease['fence'],
        'retirement_available':lease['fence']>passed['task_fence'],'effects_reconciled':False}


def control_class(request_module,recovery_module):
    from memory_v65_lease import control_class as lease_class
    Lease=lease_class(request_module,recovery_module);Recovery=recovery_module.control_class(request_module)
    class Retire(Lease):
        def validate(self):
            Recovery.validate(self);v,r=self.v,self.r
            v.uuid_field(r.get('operation_id'),'operation_id')
            for key in ('task_id','pass_id'):v.identifier(r.get(key),key)
            for key in ('task_fence','expected_pass_fence'):self._int(r.get(key),key,1)

        def _holder(self):
            with self.c.connection(maintenance=True) as conn:
                task,_=self._task_scope(conn);lease=self.c._lease_check(conn,task)
                self.need(lease is not None and lease['fence']>0,'TASK_LEASE_REQUIRED','A live lease must protect retirement.')
                self.f._assert_operation_unreserved(conn)
                self.need(conn.execute('SELECT 1 FROM pm_commits WHERE owner_key=? AND operation_id=?',
                    (self.f._owner(),self.r['operation_id'])).fetchone() is None,
                    'IDEMPOTENCY_KEY_REUSE','Retirement UUID belongs to a durable operation.')
                return task,lease,self.c._clock_validate(conn)

        def invoke(self,response):
            self.validate();c,v,r=self.c,self.v,self.r
            with c.connection(plane='continuity',maintenance=True) as conn:
                c._assert_continuity(conn);replay=c._receipt(conn,'consolidation_retire',plane='continuity')
                if not replay:
                    from memory_v65_consolidation_batches import reject_source_uuid
                    reject_source_uuid(self,conn)
            if replay:self.output=replay;self.committed=True;return response
            self.need(enabled(self),'CONSOLIDATION_DISABLED','Consolidation retirement is disabled.')
            with locked(self):
                task,lease,accepted=self._holder()
                with c.connection(plane='continuity',maintenance=True) as conn:
                    c._assert_continuity(conn);passed=header(self,conn,task['task_id'],r['pass_id'])
                    batches=inventory(self,conn,passed['pass_id'])
                with c.connection(maintenance=True) as conn:
                    original=conn.execute('SELECT task_id,host_session_key,agent_id,context_generation FROM pm_task_runs WHERE task_run_id=?',(passed['task_run_id'],)).fetchone()
                    self.need(original is not None and all(original[k]==passed[k] for k in ('task_id','host_session_key','agent_id')),
                        'REQUEST_RECOVERY_INCOMPLETE','Original pass routing does not match its stored task.')
                    self.need(type(passed['context_generation']) is int and 0<=passed['context_generation']<=original['context_generation'],
                        'REQUEST_RECOVERY_INCOMPLETE','Original pass generation is invalid.')
                self.need(passed['state']=='open','CONSOLIDATION_PASS_CLOSED','Only an open lease-lost pass can be retired.')
                self.need(passed['task_fence']==r['expected_pass_fence'] and lease['fence']>passed['task_fence'],
                    'CONSOLIDATION_PASS_CURRENT','Pass fence changed or still owns the current lease.')
                c.fault('pm65_retirement_before_write',pass_id=passed['pass_id'])
                self.need(enabled(self),'CONSOLIDATION_DISABLED','Consolidation retirement was disabled.')
                task,lease,accepted=self._holder()
                descriptor={'format':1,'pass_id':passed['pass_id'],'project_id':r['project_id'],'store_epoch':r['store_epoch'],
                    'task_id':task['task_id'],'original_owner':{k:passed[k] for k in ('task_run_id','host_session_key','agent_id')},
                    'original_fence':passed['task_fence'],'origins_sha256':passed['origins_sha256'],
                    'original_generation':passed['context_generation'],'initial_request_sha256':v.digest(v.strict_loads(passed['initial_request_json'])),
                    'begin_operation_id':passed['begin_operation_id'],'batches':batches,
                    'retiring_owner':{k:r[k] for k in ('task_run_id','host_session_key','agent_id')},
                    'lease_fence':lease['fence'],'operation_id':r['operation_id'],'retired_ms':c.now()}
                try:
                    with c.connection(write=True,semantic=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                        c._assert_continuity(conn);replay=c._receipt(conn,'consolidation_retire',plane='continuity')
                        if replay:self.output=replay;self.committed=True;return response
                        self.need(header(self,conn,task['task_id'],passed['pass_id'])==passed and inventory(self,conn,passed['pass_id'])==batches,
                            'STALE_DISPOSITION','Pass changed before retirement.')
                        self.need(lease['expires_at_ms']>c.now(),'FENCE_EXPIRED','Retirement lease expired before acceptance.')
                        conn.pm_authorized=True;c._clock_validate(conn,'continuity',max(accepted,descriptor['retired_ms']));ensure(conn)
                        sha=v.digest(descriptor)
                        c._insert(conn,'pm65_consolidation_retirements',{'pass_id':passed['pass_id'],'operation_id':r['operation_id'],
                            'retiring_task_run_id':r['task_run_id'],'retiring_host_session_key':r['host_session_key'],'retiring_agent_id':r['agent_id'],
                            'descriptor_json':v.canonical(descriptor),'descriptor_sha256':sha,'retired_ms':descriptor['retired_ms']})
                        conn.execute("UPDATE pm65_consolidation_passes SET state='deferred',updated_ms=? WHERE pass_id=?",(c.now(),passed['pass_id']))
                        out=copy.deepcopy(response);out['status']='consolidation_pass_retired'
                        out['data'].update(pass_id=passed['pass_id'],state='deferred',original_fence=passed['task_fence'],lease_fence=lease['fence'],
                            descriptor_sha256=sha,preserved_batches=len(batches),effects_reconciled=False,source_effect_repeated=False,
                            owner_transferred=False,foreign_intent_returned=False,mutation_ready=False,source_write_authorized=False)
                        c._save_receipt(conn,'consolidation_retire',out,plane='continuity');c._finish_receipt(conn,out,plane='continuity')
                        self.need(len(v.canonical(out).encode())+512<=self.limit,'CONTEXT_INCOMPLETE','Complete retirement receipt exceeds its budget.')
                        self.output=out;c.fault('pm65_retirement_written',pass_id=passed['pass_id']);c.remaining()
                except Exception as error:
                    if getattr(error,'commit_state',None)=='committed':self.committed=True
                    else:self.output=None
                    raise
                else:self.committed=True
            c.fault('pm65_retirement_committed',pass_id=passed['pass_id']);return response

        def decorate(self,response,error=None):
            response=super().decorate(response,error)
            if self.committed and error is not None:response['status']='consolidation_retirement_observation_failed'
            return response
    return Retire
