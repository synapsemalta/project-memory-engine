# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded read-only review of exact-task checkpoint origins.

This S6 route reads the disposition ledger without a promotion side effect. Every
checkpoint is freshly read back through the existing guarded reader. All facts
remain provisional, including old-revision/generation origins requiring anchors.
"""

from memory_v65_features import feature_enabled
import copy
import re
from memory_v65_consolidation_items import catalog
from memory_v65_lifecycle import locked

FIELDS={'task_run_id','context_generation','active_request_ref','cursor','limit','budget','source','skip','waiting_only'}
MAX_CHECKPOINTS=3
MAX_CHECKPOINTS_WAITING=24         # 8.1.0: sorted notes are passed over, so a page may look through more checkpoints


def control_class(request_module,recovery_module):
    Base=recovery_module.control_class(request_module)
    class QueueControl(Base):
        def __init__(self,foundation):
            super().__init__(foundation);self.output=None

        def validate(self):
            super().validate()
            self.checkpoints=self.v.load_module('pm650_consolidation_checkpoint','memory_v62_checkpoint.py')
            self.checkpoints._ref(self,self.r.get('active_request_ref'))
            self.count=self.r.get('limit',10);self.v.integer(self.count,1,20 if self.r.get('source')=='history' else 10,'limit')
            # 8.0.1: "history" serves the project's earlier notes that never became lasting memory (grouped,
            # most-said first), for a chat to restate and save; the default is this task's own notes, as before.
            self.need(self.r.get('source','task') in ('task','history') and not(self.r.get('source')=='history' and 'cursor' in self.r),
                      'VALIDATION_ERROR','source is "task" (this chat\'s own notes, the default) or "history" (earlier notes of '
                      'the project that wait; no cursor).')
            self.need('skip' not in self.r or self.r.get('source')=='history','VALIDATION_ERROR',
                      '"skip" (how many groups to pass over from the top) belongs to source "history".')
            self.v.integer(self.r.get('skip',0),0,100000,'skip')
            # 8.1.0: only the notes that still wait. In a long chat the sorted ones filled every page.
            self.need(type(self.r.get('waiting_only',False)) is bool and not('waiting_only' in self.r and self.r.get('source')=='history'),
                      'VALIDATION_ERROR','waiting_only is true or false, and belongs to this chat\'s own notes (source "task").')
            self.rows_read=MAX_CHECKPOINTS_WAITING if self.r.get('waiting_only') else MAX_CHECKPOINTS
            cursor=self.r.get('cursor')
            if cursor is not None:
                self.need(type(cursor) is dict and set(cursor)=={'checkpoint_id','payload_sha256','item_offset'},
                          'VALIDATION_ERROR','Invalid consolidation cursor.')
                self.v.identifier(cursor['checkpoint_id'],'checkpoint_id')
                self.need(type(cursor['payload_sha256']) is str and re.fullmatch('[0-9a-f]{64}',cursor['payload_sha256']),
                          'VALIDATION_ERROR','Cursor requires the exact checkpoint hash.')
                self.v.integer(cursor['item_offset'],0,65536,'item_offset')
            raw=self.c.L.read_config_block(str(self.c.directory),'continuity')
            self.need(feature_enabled(self.c, 'v65_consolidation_enabled', raw),
                      'CONSOLIDATION_DISABLED','Consolidation is not enabled for this project.')

        def _current(self):
            with self.c.connection(maintenance=True) as conn:
                task,_,scope=self._read_task(conn)
                self.need(not self._inspect_notices(conn),'REQUEST_CAPTURE_PENDING','Classify pending input before reviewing consolidation.')
                binding,payload=self._target(conn,self._bindings(conn),task)
                self.need(binding['selected']==1 and binding['binding_state']=='active' and
                          payload['content']['request']['lifecycle']=='active',
                          'STALE_REQUEST','Review needs this task\'s exact active request.')
                return task,scope

        def _rows(self,cursor):
            c,v,r=self.c,self.v,self.r;after=None
            if cursor:
                item=self.checkpoints.read_exact(self,cursor['checkpoint_id'])
                self.need(item['checkpoint']['payload_sha256']==cursor['payload_sha256'],
                          'REQUEST_RECOVERY_INCOMPLETE','Cursor checkpoint hash changed.')
                after=item['checkpoint']
            with c.connection(plane='continuity',maintenance=True) as conn:
                c._assert_continuity(conn)
                sql='''SELECT p.checkpoint_id,p.payload_sha256,p.created_ts FROM checkpoints p
                    JOIN pm_checkpoint_meta m ON m.checkpoint_id=p.checkpoint_id
                    WHERE m.task_run_id=? AND p.host_session_key=? AND p.agent_id=? AND m.payload_version=3'''
                args=[r['task_run_id'],r['host_session_key'],r['agent_id']]
                # 8.0.1: an anchor that only carries earlier notes forward holds copies, never notes to sort.
                if v.table_exists(conn,'pm65_consolidation_anchor_policy'):
                    sql+=" AND p.checkpoint_id NOT IN (SELECT anchor_id FROM pm65_consolidation_anchor_policy WHERE content_mode='derived_only')"
                if after:
                    sql+=' AND (p.created_ts<? OR (p.created_ts=? AND p.checkpoint_id<=?))'
                    args.extend([after['created_ts'],after['created_ts'],after['checkpoint_id']])
                sql+=' ORDER BY p.created_ts DESC,p.checkpoint_id DESC LIMIT ?';args.append(self.rows_read+1)
                return [dict(row) for row in conn.execute(sql,args)]

        def _item(self,item,origin,scope):
            result=copy.deepcopy(item)
            result.update(disposition='undecided',disposition_persisted=False,decision_revision=0,
                provisional=True,semantically_verified=False,can_promote=False,
                origin_request_ref=origin['active_request_ref'],origin_generation=origin['context_generation'],
                requires_current_anchor=(origin['active_request_ref']!=self.r['active_request_ref'] or
                    origin['context_generation']!=self.r['context_generation'] or
                    origin['scope_sha256']!=self.v.digest(scope)))
            from memory_v65_consolidation_store import inspect_item
            with self.c.connection(plane='continuity',maintenance=True) as conn:
                self.c._assert_continuity(conn);saved=inspect_item(self,conn,item)
            if saved:
                from memory_v65_consolidation_promotion import validate_queue_item
                result.update(validate_queue_item(self,saved))
            return result

        def _cursor(self,row,offset):
            return {'checkpoint_id':row['checkpoint_id'],'payload_sha256':row['payload_sha256'],'item_offset':offset}

        def _fits(self,response,data):
            candidate=copy.deepcopy(response);candidate['status']='consolidation_queue'
            candidate['data'].update(data)
            # Reserve outer outcome metadata; final decoration verifies actual bytes.
            return len(self.v.canonical(candidate).encode())+512<=self.limit

        def invoke(self,response):
            self.validate();c,v,r=self.c,self.v,self.r
            data={'read_only':True,'mutation_ready':False,'recovery_complete':False,'external_action_authorized':False,
                  'task_run_id':r['task_run_id'],'context_generation':r['context_generation'],
                  'active_request_ref':copy.deepcopy(r['active_request_ref']),
                  'verification':'fresh_checkpoint_integrity_readback_only','semantic_review_required':True,
                  'ledger_available':False,'promotion_available':False,'items':[],
                  'checkpoints_inspected':0,'has_more':False,'next_cursor':None}
            if r.get('source')=='history':
                with locked(self):self._current()
                import memory_v801_catch_up as catch_up
                import memory_v801_tidy_up as tidy
                with c.connection(maintenance=True) as conn:waiting=tidy.proposals_waiting(conn)
                limit=tidy.proposals_max(self)
                # While the person's Review takes no more proposals, what was said as constraints waits and the
                # list serves facts and open questions, so a catch-up never stalls on notes it cannot propose.
                full=waiting>=limit
                found=catch_up.feed(str(c.directory),self.count,fields=catch_up.FIELDS[1:] if full else catch_up.FIELDS,
                    skip=r.get('skip',0),core=c)
                data={k:data[k] for k in ('read_only','mutation_ready','recovery_complete','external_action_authorized',
                    'task_run_id','context_generation','active_request_ref')}
                data.update(source='history',authority='history',about=found['about'],ready=found['ready'],
                    items=found['items'],notes_waiting=found.get('notes_waiting'),waiting_by_field=found.get('waiting_by_field'),
                    review={'proposals_waiting':waiting,'proposals_max':limit,'room':max(0,limit-waiting)},has_more=False,next_cursor=None)
                # 8.3.0: what the project has already, beside each note, and the time: a chat has no clock of its own.
                sorter=v.load_module('pm830_sort_history','memory_v830_sort_history.py');data['time']=sorter.now_text();data['decide_with']=sorter.HOW
                try:near=catch_up.near_records(c,str(c.directory),[x['group'] for x in data['items']])
                except Exception:near={}                       # a help for the eye: the list serves without it
                for item in data['items']:
                    if near.get(item['group']):item['saved_already']=near[item['group']]
                if full:data['review']['note']=('Review is full: what the person said as constraints waits until they have '
                    'reviewed some, and this list serves facts and open questions meanwhile.')
                if not found['ready']:data['not_ready']=('The list of earlier notes is still being prepared by the background '
                    'chores, which run while chats save in this project.')
                while data['items'] and not self._fits(response,data):data['items'].pop()
                self.output=data
                return response
            with locked(self):
                task,scope=self._current();cursor=r.get('cursor');rows=self._rows(cursor)
                with c.connection(plane='continuity',maintenance=True) as conn:
                    c._assert_continuity(conn)
                    data['ledger_available']=v.table_exists(conn,'pm65_consolidation_items')
                if cursor:self.need(bool(rows) and rows[0]['checkpoint_id']==cursor['checkpoint_id'],
                                    'REQUEST_RECOVERY_INCOMPLETE','Cursor no longer identifies this task queue.')
                stopped=False
                if r.get('waiting_only'):
                    from memory_v65_consolidation_config import park_cutoff,parked
                    cutoff=park_cutoff(self);data.update(waiting_only=True,sorted_passed_over=0)
                for ri,row in enumerate(rows[:self.rows_read]):
                    saved=self.checkpoints.read_exact(self,row['checkpoint_id'])
                    payload=saved['payload']
                    self.need(payload.get('context_generation',-1)<=r['context_generation'],
                              'REQUEST_RECOVERY_INCOMPLETE','A future-generation checkpoint cannot supply review items.')
                    try:origin=catalog(row['checkpoint_id'],row['payload_sha256'],payload,
                                       project_id=r['project_id'],task_run_id=r['task_run_id'])
                    except (ValueError,TypeError,UnicodeError):
                        self.need(False,'REQUEST_RECOVERY_INCOMPLETE','Checkpoint origin catalog failed integrity validation.')
                    data['checkpoints_inspected']+=1
                    offset=cursor['item_offset'] if ri==0 and cursor else 0
                    self.need(offset<len(origin['items']),'VALIDATION_ERROR','Cursor offset is outside the immutable item list.')
                    for index in range(offset,len(origin['items'])):
                        next_cursor=(self._cursor(row,index+1) if index+1<len(origin['items']) else
                                     self._cursor(rows[ri+1],0) if ri+1<len(rows) else None)
                        found=self._item(origin['items'][index],origin,scope)
                        if r.get('waiting_only'):
                            waits=found.get('consolidation_state',found['disposition'])=='undecided'
                            if waits:
                                with c.connection(plane='continuity',maintenance=True) as conn:
                                    c._assert_continuity(conn);waits=not parked(conn,origin['items'][index],cutoff)
                            if not waits:
                                data.update(sorted_passed_over=data['sorted_passed_over']+1,next_cursor=next_cursor,has_more=next_cursor is not None)
                                continue
                        trial=copy.deepcopy(data);trial['items'].append(found)
                        trial.update(next_cursor=next_cursor,has_more=next_cursor is not None)
                        if not self._fits(response,trial):
                            self.need(bool(data['items']),'CONTEXT_INCOMPLETE','One complete origin does not fit; increase the explicit response budget.')
                            data.update(next_cursor=self._cursor(row,index),has_more=True);stopped=True;break
                        data=trial
                        if len(data['items'])>=self.count:stopped=True;break
                    if stopped:break
            # Recheck after releasing the read lock so any newly persisted host
            # notice or request revision wins before returning provisional items.
            c.fault('pm65_consolidation_queue_read',task_run_id=r['task_run_id'])
            with locked(self):
                self._current()
            self.need(self._fits(response,data),'CONTEXT_INCOMPLETE','The complete queue metadata exceeds the response budget.')
            self.output=data
            return response

        def decorate(self,response,error=None):
            if error is None and self.output is not None:
                response['status']='consolidation_queue';response['data'].update(copy.deepcopy(self.output))
                self.need(len(self.v.canonical(response).encode())<=self.limit,
                          'CONTEXT_INCOMPLETE','Final queue response exceeds the requested budget.')
            return response
    return QueueControl
