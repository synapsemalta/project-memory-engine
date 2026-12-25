# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Receipt-backed dispositions of checkpoint notes.

A note is kept, dropped or left for later (the provisional choices). From 8.0.1 it can also be saved in the same
call: "promote" makes it a lasting record, "propose" a proposed decision or rule that waits for the person
(memory_v801_tidy_up makes the calls of the guarded save route; this module never writes a record itself).
"""
import copy
import re
import time
from memory_v65_lifecycle import locked
from memory_v65_consolidation_store import enabled,prepare,ingest,decide,inspect_item,CHOICES
import memory_v801_tidy_up as tidy

FIELDS={'task_run_id','context_generation','active_request_ref','items','task_fence','budget','source','groups','limit'}
ITEM={'checkpoint_id','payload_sha256','origin_key','expected_revision','disposition','reason'}
SAVE_SECONDS=30          # a call that saves makes several calls of its own: it gets the longest time a call may take


def control_class(request_module,recovery_module):
    Base=recovery_module.control_class(request_module)
    class DispositionControl(Base):
        def __init__(self,foundation):
            super().__init__(foundation);self.output=None;self.committed=False;self.advanced=None;self.outcome=None

        def validate(self):
            super().validate();self.v.uuid_field(self.r.get('operation_id'),'operation_id')
            reader=self.v.load_module('pm650_disposition_checkpoint','memory_v62_checkpoint.py')
            reader._ref(self,self.r.get('active_request_ref'))
            if 'task_fence' in self.r:self._int(self.r['task_fence'],'task_fence',1)
            # 8.3.0: "history" sorts groups of the project's list of earlier notes in this one call (memory_v830_sort_history).
            self.history=self.r.get('source')=='history'
            if self.history:
                self.v.load_module('pm830_sort_history','memory_v830_sort_history.py').check(self);return
            self.need(self.r.get('source','task')=='task' and not({'groups','limit'}&set(self.r)),'VALIDATION_ERROR',
                      '"groups" and "limit" belong to "source": "history", the notes of earlier chats. Nothing was saved.')
            items=self.r.get('items')
            self.need(type(items) is list and 1<=len(items)<=10,'VALIDATION_ERROR','Review one to ten origins per call.')
            seen=set()
            for item in items:
                self.need(type(item) is dict and ITEM<=set(item) and not(set(item)-ITEM-tidy.ITEM_EXTRA),
                    'VALIDATION_ERROR','Invalid disposition item.')
                self.v.identifier(item['checkpoint_id'],'checkpoint_id')
                for key in ('payload_sha256','origin_key'):
                    self.need(type(item[key]) is str and re.fullmatch('[0-9a-f]{64}',item[key]),
                              'VALIDATION_ERROR','An exact origin/hash reference is required.')
                self.need(item['origin_key'] not in seen,'VALIDATION_ERROR','Each origin may be reviewed only once per call.')
                seen.add(item['origin_key']);self._int(item['expected_revision'],'expected_revision')
                saving=type(item['disposition']) is str and item['disposition'] in tidy.SAVING
                self.need(saving or (type(item['disposition']) is str and item['disposition'] in CHOICES),
                          'VALIDATION_ERROR','A note\'s disposition is promote, propose, kept_provisional, rejected, '
                          'superseded, conflict or undecided. Nothing was saved.')
                self._text(item['reason'],'reason',1000)
                self.need(len(item['reason'].encode())<=1000,'VALIDATION_ERROR','Disposition reason exceeds1000 UTF-8 bytes.')
                if saving:tidy.check_item(self,item)
                else:self.need(not(set(item)&tidy.ITEM_EXTRA),'VALIDATION_ERROR','"promote", "propose" and "origins" '
                    'belong to an item whose disposition is promote or propose. Nothing was saved.')

        def _target(self,conn,bindings,task):
            # After this call's own save the request record has moved on one version. The rest of the call is
            # checked against that version; the request as it was sent stays untouched (its hash makes a retry safe).
            if self.advanced is None:return super()._target(conn,bindings,task)
            sent=self.r['active_request_ref'];self.r['active_request_ref']=copy.deepcopy(self.advanced)
            try:return super()._target(conn,bindings,task)
            finally:self.r['active_request_ref']=sent

        def _current(self):
            with self.c.connection(maintenance=True) as conn:
                task,_,_=self._read_task(conn);pending,_=self._pending(conn,task)
                self.need(not pending,'REQUEST_CAPTURE_PENDING','Classify pending input before changing dispositions.')
                binding,payload=self._target(conn,self._bindings(conn),task)
                self.need(binding['selected']==1 and binding['binding_state']=='active' and
                    payload['content']['request']['lifecycle']=='active','STALE_REQUEST','An exact selected active request is required.')
                self.need(not task['baseline_required'],'CONTEXT_REQUIRED','Prepare the current baseline before consolidation decisions.')
                self.c._lease_check(conn,task);accepted=self.c._clock_validate(conn)
                self.f._assert_operation_unreserved(conn)
                self.need(conn.execute('SELECT 1 FROM pm_commits WHERE owner_key=? AND operation_id=?',
                    (self.f._owner(),self.r['operation_id'])).fetchone() is None,
                    'IDEMPOTENCY_KEY_REUSE','This operation already belongs to a durable effect.')
                return task,accepted

        def _origin(self,prepared,item):
            cp=item['checkpoint_id']
            if cp not in prepared:prepared[cp]=prepare(self,cp,item['payload_sha256'])
            value=prepared[cp]
            self.need(value['payload_sha256']==item['payload_sha256'],'CHECKPOINT_READBACK_FAILED','Inconsistent checkpoint hash in this review.')
            origin=next((x for x in value['origin']['items'] if x['origin_key']==item['origin_key']),None)
            self.need(origin is not None,'OWNER_MISMATCH','A missing or transient origin cannot be reviewed as a permanent-memory candidate.')
            return origin

        def _precheck(self,plain):
            """Before a save: the other notes of this call can still be decided, so that nothing is saved first and
            refused afterwards. Read-only; the write below checks again."""
            prepared={}
            for item in plain:
                origin=self._origin(prepared,item)
                with self.c.connection(plane='continuity',maintenance=True) as conn:
                    self.c._assert_continuity(conn);current=inspect_item(self,conn,origin)
                if current is None:
                    self.need(item['expected_revision']==0,'STALE_DISPOSITION','The origin disposition changed; read the current queue.')
                    continue
                self.need(not current.get('derived_anchor') and current['disposition'] in CHOICES and current['batch_operation_id'] is None,
                    'CONSOLIDATION_ITEM_LOCKED','A batched, promoted or transient item cannot be reclassified here.')
                self.need(current['decision_revision']==item['expected_revision'],
                    'STALE_DISPOSITION','The origin disposition changed; read the current queue.')

        def invoke(self,response):
            self.validate();c,v,r=self.c,self.v,self.r
            if self.history:
                self.need(enabled(self),'CONSOLIDATION_DISABLED','Consolidation is not enabled.')
                return v.load_module('pm830_sort_history','memory_v830_sort_history.py').run(self,response)
            with c.connection(plane='continuity',maintenance=True) as conn:
                c._assert_continuity(conn);replay=c._receipt(conn,self.f.operation,plane='continuity')
            if replay:self.output=replay;self.committed=True;return response
            self.need(enabled(self),'CONSOLIDATION_DISABLED','Consolidation is not enabled.')
            saving=[x for x in r['items'] if x['disposition'] in tidy.SAVING]
            plain=[x for x in r['items'] if x['disposition'] not in tidy.SAVING]
            if saving:
                if 'deadline_ms' not in r:c.deadline=max(c.deadline,time.monotonic()+SAVE_SECONDS)
                # The same call again, after its own save went through: the request record has moved on already.
                self.advanced=tidy.earlier_save(self)
                with locked(self):
                    self._current();self._precheck(plain)
                self.outcome=tidy.run(self,saving)
                self.advanced=self.outcome['active_request_ref'] or self.advanced
            with locked(self):
                self._current();prepared={};choices=[]
                for item in plain:choices.append((self._origin(prepared,item),item))
                task,accepted=self._current()
                try:
                    with c.connection(write=True,semantic=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                        c._assert_continuity(conn);replay=c._receipt(conn,self.f.operation,plane='continuity')
                        if replay:self.output=replay;self.committed=True;return response
                        conn.pm_authorized=True;c._clock_validate(conn,'continuity',accepted)
                        for value in prepared.values():ingest(self,conn,value)
                        ref=copy.deepcopy(self.advanced or r['active_request_ref'])
                        results=[decide(self,conn,origin,item,ref=ref) for origin,item in choices]
                        out=self.f._outcomes(copy.deepcopy(response));out.update(status='consolidation_dispositions_saved',same_request_retry_safe=True)
                        out['data'].update(items=results,task_run_id=r['task_run_id'],context_generation=r['context_generation'],
                            active_request_ref=ref,provisional=True,mutation_ready=False,
                            durable_promotion=False,request_version_changed=False,current_input_confirmed=False)
                        if self.outcome is not None:self._saved(out['data'],results)
                        c._save_receipt(conn,self.f.operation,out,plane='continuity');c._finish_receipt(conn,out,plane='continuity')
                        self.need(len(v.canonical(out).encode())<=self.limit,'CONTEXT_INCOMPLETE','The complete disposition receipt exceeds the budget.')
                        self.output=out;c.fault('pm65_dispositions_written',operation_id=r['operation_id'])
                except Exception as error:
                    if getattr(error,'commit_state',None)=='committed':self.committed=True
                    else:self.output=None
                    raise
                else:self.committed=True
            c.fault('pm65_dispositions_committed',operation_id=r['operation_id'])
            return response

        def _saved(self,data,results):
            """What this call saved, in the call's own receipt: the records, how many notes went into them, whether
            they were read back, and which proposals have to wait."""
            outcome=self.outcome;made=outcome['results']
            results.extend(copy.deepcopy(made));results.extend(tidy.waiting_results(outcome))
            if outcome['records']:
                promoted=sum(1 for x in made if x['disposition']=='promoted');proposed=len(made)-promoted
                saved={'records':copy.deepcopy(outcome['records']),'notes_promoted':promoted,'notes_proposed':proposed,
                    'batch_id':outcome['batch_id'],'read_back_verified':bool(outcome['read_back_verified'])}
                if proposed:saved['proposed_note']=('A proposed decision or rule does not apply yet: it waits in the person\'s '
                    'Review and applies only after they accept it.')
                if not saved['read_back_verified']:saved['read_back_note']=('The records are saved. Their read-back still waits '
                    'for follow-up work (search entries, the index); memory_consolidation_end tries it again.')
                data.update(saved=saved,durable_promotion=True,provisional=False,
                    request_version_changed=self.advanced is not None)
            if outcome['waiting']:
                count=sum(1+len(x.get('origins',[])) for x in outcome['waiting'])
                data['waiting']={'notes':count,'reason':'review_full','proposals_max':outcome['proposals_max'],
                    'message':str(len(outcome['waiting']))+' proposal(s) were not saved: '+str(outcome['proposals_max'])+
                    ' proposed decisions and rules already wait for the person in this project. Their notes are still '
                    'undecided: keep them as notes for now (kept_provisional) so the pass can end, and propose them in a '
                    'later pass, once the person has reviewed some.'}

        def decorate(self,response,error=None):
            if self.committed and self.output:
                saved=copy.deepcopy(self.output)
                if error is not None:saved.update(ok=False,status='consolidation_observation_failed',error=response.get('error'))
                response.update(saved)
            elif error is not None and self.outcome is not None and self.outcome['records']:
                # The save went through and the rest of this call did not: say so, never lose the records' names.
                response['data'].update(records_saved=copy.deepcopy(self.outcome['records']),
                    active_request_ref=copy.deepcopy(self.advanced),
                    records_saved_note='These records are saved. Send the identical call again, with the same operation_id, '
                        'to finish it; the records are not made twice.')
            response['data'].update(mutation_ready=False,external_action_authorized=False)
            response['data'].setdefault('durable_promotion',False)
            return response
    return DispositionControl
