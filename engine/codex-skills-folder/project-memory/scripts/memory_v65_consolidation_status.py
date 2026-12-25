# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Exact-task pass recovery pointers, without creating or changing a pass."""
import copy
from memory_v65_consolidation_batches import read_pass,read_batch
from memory_v65_lifecycle import locked

FIELDS={'task_run_id','context_generation','pass_id','retired_cursor','budget'}


def control_class(request_module,recovery_module):
    Base=recovery_module.control_class(request_module)
    class Status(Base):
        def __init__(self,foundation):super().__init__(foundation);self.output=None

        def invoke(self,response):
            self.validate();c,v,r=self.c,self.v,self.r
            if r.get('pass_id') is not None:v.identifier(r['pass_id'],'pass_id')
            cursor=r.get('retired_cursor')
            if cursor is not None:
                self.need(type(cursor) is dict and set(cursor)=={'retired_ms','pass_id'},'VALIDATION_ERROR','Invalid retired-pass cursor.')
                self._int(cursor['retired_ms'],'retired_ms');v.identifier(cursor['pass_id'],'pass_id')
            with locked(self):
                with c.connection(maintenance=True) as conn:
                    task=self._task(conn)
                    self.need(task['context_generation']==r['context_generation'],'REBASE_REQUIRED','Task generation changed.')
                    lease=None;now=c.now()
                    if task['status']=='active' and task['request_mode']=='enforced':
                        self._read_task(conn);now=c._clock_validate(conn)
                        observed=conn.execute('SELECT * FROM pm_leases WHERE task_id=?',(task['task_id'],)).fetchone()
                        lease=dict(observed) if observed else None
                data={'read_only':True,'mutation_ready':False,'external_action_authorized':False,
                      'pass':None,'batches':[],'native_host_qualified':False,
                      'blocking_pass':None,'retired_passes':[],'next_retired_cursor':None}
                with c.connection(plane='continuity',maintenance=True) as conn:
                    c._assert_continuity(conn)
                    self.need(cursor is None or (v.table_exists(conn,'pm65_consolidation_retirements') and
                        v.table_exists(conn,'pm65_consolidation_passes')),
                        'REQUEST_RECOVERY_INCOMPLETE','Retirement cursor has no matching store ledger.')
                    from memory_v65_consolidation_retire import blocking,certificate
                    data['blocking_pass']=blocking(self,conn,task,lease,now)
                    if v.table_exists(conn,'pm65_consolidation_passes'):
                        pid=r.get('pass_id')
                        if pid is None:
                            rows=conn.execute("SELECT pass_id FROM pm65_consolidation_passes WHERE project_id=? AND store_epoch=? AND task_run_id=? AND host_session_key=? AND agent_id=? AND state='open' LIMIT 2",
                                tuple(r[k] for k in ('project_id','store_epoch','task_run_id','host_session_key','agent_id'))).fetchall()
                            self.need(len(rows)<=1,'REQUEST_RECOVERY_INCOMPLETE','Several open passes claim this exact task.')
                            pid=rows[0][0] if rows else None
                        if pid:
                            passed,origins=read_pass(self,conn,pid)
                            data['pass']={k:passed[k] for k in ('pass_id','state','context_generation','task_fence','next_batch_no','origins_sha256')}
                            data['pass'].update(origin_count=len(origins),initial_request_ref=v.strict_loads(passed['initial_request_json']))
                            from memory_v65_consolidation_config import pinned
                            data['pass']['limits']=pinned(self,conn,passed)
                            rows=conn.execute('SELECT batch_id FROM pm65_consolidation_batches WHERE pass_id=? ORDER BY batch_no LIMIT 4',(pid,)).fetchall()
                            self.need(len(rows)<=3,'REQUEST_RECOVERY_INCOMPLETE','Pass exceeded its bounded batch count.')
                            for row in rows:
                                batch,_,descriptor,_=read_batch(self,conn,row[0])
                                data['batches'].append({k:batch[k] for k in ('batch_id','operation_id','batch_no','state','anchor_id','payload_sha256','receipt_id','read_back_ms')}|{
                                    'origin_count':len(descriptor['origins']),'record_count':len(descriptor['targets']),
                                    'source_outcome_reinspection_required':True})
                        if v.table_exists(conn,'pm65_consolidation_retirements'):
                            if cursor:
                                old,_=read_pass(self,conn,cursor['pass_id']);mark=certificate(self,conn,old)
                                self.need(mark is not None and mark['retired_ms']==cursor['retired_ms'],
                                    'REQUEST_RECOVERY_INCOMPLETE','Retired cursor differs from this owner\'s receipt.')
                            sql='''SELECT p.pass_id,t.retired_ms FROM pm65_consolidation_passes p
                                JOIN pm65_consolidation_retirements t ON t.pass_id=p.pass_id
                                WHERE p.project_id=? AND p.store_epoch=? AND p.task_run_id=? AND p.host_session_key=? AND p.agent_id=?'''
                            args=[r[k] for k in ('project_id','store_epoch','task_run_id','host_session_key','agent_id')]
                            if cursor:
                                sql+=' AND (t.retired_ms<? OR (t.retired_ms=? AND p.pass_id<?))'
                                args.extend([cursor['retired_ms'],cursor['retired_ms'],cursor['pass_id']])
                            sql+=' ORDER BY t.retired_ms DESC,p.pass_id DESC LIMIT 4'
                            retired=conn.execute(sql,args).fetchall()
                            for row in retired[:3]:
                                old,_=read_pass(self,conn,row['pass_id']);mark=certificate(self,conn,old)
                                data['retired_passes'].append({'pass_id':old['pass_id'],'state':old['state'],
                                    'retirement':mark,'owner_transferred':False,'source_outcome_reinspection_required':True})
                            if len(retired)>3:data['next_retired_cursor']={'retired_ms':retired[2]['retired_ms'],'pass_id':retired[2]['pass_id']}
                        else:self.need(cursor is None,'REQUEST_RECOVERY_INCOMPLETE','Retirement cursor has no matching store ledger.')
            candidate=copy.deepcopy(response);candidate['data'].update(data)
            self.need(len(v.canonical(candidate).encode())+512<=self.limit,'CONTEXT_INCOMPLETE','Complete pass status exceeds the budget.')
            self.output=data;return response

        def decorate(self,response,error=None):
            if error is None and self.output is not None:
                response['data'].update(copy.deepcopy(self.output));response['status']='consolidation_status'
            return response
    return Status
