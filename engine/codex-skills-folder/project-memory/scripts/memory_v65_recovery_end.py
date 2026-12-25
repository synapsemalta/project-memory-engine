# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Explicitly end recovery accounting; never attest or recover a baseline.

The small control receipt is returned after accounting has ended. No checkpoint,
request body or permanent memory is delivered. Historical charges and unknown
delivery reservations stay intact. A subsequent real baseline still has to pass
the existing input/context guards before recovery finishes and an anchor queues.
"""

from memory_v65_features import feature_enabled
import copy
from memory_v65_lifecycle import locked
from memory_v65_recovery_store import close,open_recovery
from memory_v65_recovery_package import observed_allowance
from memory_v65_recovery_finish import check_episode
from memory_v65_watch import watch_key
from memory_v65_schema import ensure

FIELDS={'task_run_id','context_generation','episode_id','active_request_ref','reason','budget'}
MAX_CONTROL_REPLY=2048
# 7.8.0: an end refused for naming another request, or an older revision of it, gives the selected request's exact
# reference (error.details.current_active_request_ref; null when no request is selected) and this next step. Before,
# STALE_REQUEST named no way forward and a save after compaction waited for the person's next message.
RETRY_WITH_CURRENT='recovery_end_again_with_current_active_request_ref'
RETRY_AFTER_CAPTURE='capture_pending_input_then_recovery_end'
# 7.8.0: the end also closes the accounting of an episode whose selected request is not active (complete, or
# paused), or of a task with no selected request (active_request_ref null). Ending only stops the byte accounting:
# it grants nothing, and every later read and save keeps its own checks. The reply says what comes next.
NEXT_STEPS={
    'completion_pending':('This request is complete, so nothing is saved under it now. New work: capture the '
                          "person's next message as a new request (mode additional, select_new true), then "
                          'prepare_context. To save under this request now, reopen it with memory_request_select '
                          '(selected true), then prepare_context.'),
    None:("No request is selected in this task. New work: capture the person's next message as a new request (mode "
          'additional, select_new true), then prepare_context.'),
}


def next_step(lifecycle):
    """What comes after an end with no active request, in one plain paragraph."""
    if lifecycle in NEXT_STEPS:
        return NEXT_STEPS[lifecycle]
    state=str(lifecycle).replace('_',' ')[:40]
    return ('This request is '+state+", so nothing is saved under it now. Capture the person's next message (a new "
            'request or a change), then prepare_context.')


def control_class(request_module,recovery_module):
    Base=recovery_module.control_class(request_module)
    class EndControl(Base):
        def __init__(self,foundation):
            super().__init__(foundation);self.output=None;self.committed=False;self.request_lifecycle=None

        def validate(self):
            super().validate();self.v.uuid_field(self.r.get('operation_id'),'operation_id')
            self._text(self.r.get('episode_id'),'episode_id',100)
            self._text(self.r.get('reason'),'reason',300)
            if self.r.get('active_request_ref') is not None:
                checkpoint=self.v.load_module('pm650_end_checkpoint','memory_v62_checkpoint.py')
                checkpoint._ref(self,self.r.get('active_request_ref'))
            raw=self.c.L.read_config_block(str(self.c.directory),'continuity')
            self.need(feature_enabled(self.c, 'v65_recovery_enabled', raw),
                      'RECOVERY_DISABLED','Recovery control is not enabled for this project.')

        def _selected(self,conn,bindings,task):
            """The task's selected request as (binding, payload, exact current reference), or None."""
            binding=next((b for b in bindings if b['selected']==1),None)
            if binding is None:return None
            _,payload=self.c._head(conn,'task',binding['active_request_id'])
            self.need(payload is not None and isinstance(payload.get('content',{}).get('request'),dict),
                      'RECOVERY_REQUIRED','Request head missing.')
            return binding,payload,self._ref(binding,payload,task['input_revision'])

        def _current(self,conn):
            task,_,_=self._read_task(conn)
            self.need(not self._pending_rows(conn),'REQUEST_CAPTURE_PENDING','Classify newer input before ending recovery.')
            bindings=self._bindings(conn)
            selected=self._selected(conn,bindings,task)
            given=self.r.get('active_request_ref')
            if selected is None:
                if given is not None:
                    self.f.fail('STALE_REQUEST','No request is selected in this task, so the end attaches to none: call '
                                'recovery_end again with active_request_ref null (same episode_id, new operation_id). '
                                'Nothing was ended.',current_active_request_ref=None,next_operation='recovery_end')
                self.request_lifecycle=None
            else:
                binding,payload,current=selected
                lifecycle=payload['content']['request']['lifecycle']
                if not self._json_equal(given,current):
                    self.f.fail('STALE_REQUEST','This end names another request or an older revision of it. Call '
                                'recovery_end again with error.details.current_active_request_ref (same episode_id, '
                                'new operation_id). Nothing was ended.',
                                current_active_request_ref=current,request_lifecycle=lifecycle,
                                next_operation='recovery_end')
                # The exact binding, owner and revision checks, as before; an active request is ended as before.
                self._target(conn,bindings,task)
                self.need(binding['binding_state'] in ('active','paused'),'STALE_REQUEST',
                          'The selected request is closed; read memory_request_status. Nothing was ended.')
                self.request_lifecycle=lifecycle
            self.f._assert_operation_unreserved(conn)
            self.need(conn.execute('SELECT 1 FROM pm_commits WHERE owner_key=? AND operation_id=?',
                (self.f._owner(),self.r['operation_id'])).fetchone() is None,
                'IDEMPOTENCY_KEY_REUSE','This operation already belongs to a durable effect.')
            return task

        def invoke(self,response):
            self.validate();c,v,r=self.c,self.v,self.r;key=watch_key(self)
            with c.connection(plane='continuity',maintenance=True) as conn:
                c._assert_continuity(conn);replay=c._receipt(conn,self.f.operation,plane='continuity')
            if replay:self.output=replay;self.committed=True;return response
            with self.f._guard(c.directory/'runtime/coordination'/('recovery-delivery-'+key)):
                with locked(self):
                    with c.connection(maintenance=True) as conn:task=self._current(conn)
                    try:
                        with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                            c._assert_continuity(conn);conn.pm_authorized=True
                            replay=c._receipt(conn,self.f.operation,plane='continuity')
                            if replay:self.output=replay;self.committed=True;return response
                            self.need(v.table_exists(conn,'pm65_watch'),'RECOVERY_REQUIRED','No exact recovery watch exists.')
                            row=conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()
                            self.need(row is not None,'RECOVERY_REQUIRED','No exact recovery watch exists.')
                            state=v.strict_loads(row[0]);ensure(conn)
                            budget=open_recovery(conn,key,r['episode_id'],r['context_generation'],
                                observed_allowance(state,r['episode_id'],c.now(),core=c),now_ms=c.now())
                            rid=budget['recovery_id']
                            self.need(budget['state'] in {'open','prepared'},'RECOVERY_CLOSED','Recovery accounting is already closed; inspect the original operation receipt.')
                            prepared_ref=None
                            if budget['state']=='prepared':
                                from memory_v65_recovery_tag import admission
                                prepared_ref=admission(conn,self,key,r['episode_id'],r['context_generation'])
                            else:check_episode(conn,key,rid,r['context_generation'])
                            evidence={'operation_id':r['operation_id'],'active_request_ref':r.get('active_request_ref'),
                                'reason':r['reason'],'explicit_accounting_end':True,'baseline_recovered':prepared_ref is not None}
                            if self.request_lifecycle!='active':
                                evidence['request_lifecycle']=self.request_lifecycle   # 7.8.0: ended with no active request
                            if prepared_ref is not None:
                                evidence['prepared_context']=v.strict_loads(conn.execute('SELECT close_evidence_json FROM pm65_recovery_ledger WHERE recovery_id=?',(rid,)).fetchone()[0])
                            closed=close(conn,key,rid,r['context_generation'],reason='ended',evidence=evidence,
                                         preserve_uncertain=True,now_ms=c.now(),prepared_ref=prepared_ref)
                            state['recovery_accounting_end']={'recovery_id':rid,'episode_id':r['episode_id'],
                                'context_generation':r['context_generation'],'operation_id':r['operation_id'],'state':'ended'}
                            state['recovery_card']={'card_status':'accounting_ended','episode_id':r['episode_id'],
                                'context_generation':r['context_generation'],'host_delivery_confirmed':False}
                            out=self.f._outcomes(copy.deepcopy(response))
                            out.update(status='recovery_accounting_ended',same_request_retry_safe=True)
                            out['data'].update(recovery_id=rid,episode_id=r['episode_id'],
                                context_generation=r['context_generation'],active_request_ref=r.get('active_request_ref'),
                                accounting_ended=True,recovery_complete=False,mutation_ready=False,
                                baseline_required=bool(task['baseline_required']),current_input_confirmed=False,
                                charged_bytes_preserved=closed['charged_bytes'],
                                uncertain_reserved_bytes_preserved=closed['reserved_bytes'],
                                control_reply_after_accounting_end=True,control_reply_max_bytes=MAX_CONTROL_REPLY)
                            if self.request_lifecycle!='active':
                                out['data'].update(request_lifecycle=self.request_lifecycle,
                                                   next_step=next_step(self.request_lifecycle))
                            c._save_receipt(conn,self.f.operation,out,plane='continuity')
                            c._finish_receipt(conn,out,plane='continuity')
                            state['recovery_accounting_end']['receipt_id']=out['receipt_id']
                            conn.execute('UPDATE pm65_watch SET state_json=?,updated_ms=? WHERE watch_key=?',
                                         (v.canonical(state),c.now(),key))
                            self.need(len(v.canonical(out).encode())<=min(self.limit,MAX_CONTROL_REPLY),
                                      'CONTEXT_INCOMPLETE','The complete control receipt exceeds its limit.')
                            self.output=out;c.fault('pm65_recovery_end_written',recovery_id=rid)
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed':self.committed=True
                        else:self.output=None
                        raise
                    else:self.committed=True
            c.fault('pm65_recovery_end_committed',recovery_id=rid)
            return response

        def decorate(self,response,error=None):
            if self.committed and self.output:
                stored=copy.deepcopy(self.output)
                if error is not None:stored.update(ok=False,status='recovery_end_observation_failed',error=response.get('error'))
                response.update(stored)
            elif error is not None and isinstance(response.get('error'),dict):
                # 7.8.0: a refusal names the exact next call.
                details=response['error'].get('details') if isinstance(response['error'].get('details'),dict) else {}
                code=response['error'].get('code')
                if code=='STALE_REQUEST' and 'current_active_request_ref' in details:
                    response['error'].update(retry_action=RETRY_WITH_CURRENT)
                elif code=='REQUEST_CAPTURE_PENDING':
                    response['error'].update(retry_action=RETRY_AFTER_CAPTURE)
            response['data'].update(mutation_ready=False,recovery_complete=False,external_action_authorized=False)
            return response
    return EndControl
