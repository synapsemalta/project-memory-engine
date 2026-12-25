# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Working ledger/anchor tests in disposable projects, not native qualification."""
import copy
import json
import subprocess
import sys
import time
import unittest
import uuid
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v650_consolidation_queue as queue_cases
import test_v650_watch_state as scheduler_cases
import test_v620_m2_capture as capture_cases


class ConsolidationLedgerTests(M1Fixture):
    def fresh(self):
        h=queue_cases.ConsolidationQueueTests();self.addCleanup(h.doCleanups)
        f=h.fresh();f.queue=h;return f

    def save(self,f,**values):return f.queue.save(f,**values)
    def queue(self,f,**values):return f.queue.queue(f,**values)
    def items(self,f):
        out=self.queue(f);self.assertTrue(out['ok'],out);return out['data']['items']

    def decision(self,item,disposition='kept_provisional',**changes):
        return {k:item[k] for k in ('checkpoint_id','payload_sha256','origin_key')}|{
            'expected_revision':item.get('decision_revision',0),'disposition':disposition,
            'reason':'Explicit synthetic review: preserve as provisional until more evidence.',**changes}

    def request(self,f,items,**changes):
        return f.queue.request(f,operation_id=str(uuid.uuid4()),items=items,**changes)

    def decide(self,f,request):return f.core.execute('consolidation_disposition',request)

    def anchor_request(self,f,items,**changes):
        refs={}
        for item in items:
            cp=item['checkpoint_id'];refs.setdefault(cp,{'checkpoint_id':cp,'payload_sha256':item['payload_sha256'],'origin_keys':[]})
            refs[cp]['origin_keys'].append(item['origin_key'])
        request=f.m1_helper.checkpoint_request(f)
        request.update(trigger='consolidation_anchor',consolidates=list(refs.values()),**changes)
        request['payload']['last_completed']='Reconciled selected observations against the current request'
        return request

    def rows(self,f,table):return self.query(f,'SELECT * FROM '+table,plane='continuity')

    def test_five_dispositions_have_one_receipt_no_request_advance_and_full_origin_history(self):
        f=self.fresh();self.save(f,evidence=['Observation'],user_constraints=['Preserve stores'],
            provisional_hypotheses=['Needs verification'],open_questions=['Check native host'])
        items=self.items(f);before=self.sqlstate(f)['durable']
        choices=['kept_provisional','rejected','conflict','superseded','undecided']
        request=self.request(f,[self.decision(item,choice) for item,choice in zip(items,choices)])
        out=self.decide(f,request);self.assertTrue(out['ok'],out)
        self.assertTrue(out['continuity_committed']);self.assertFalse(out['durable_committed'])
        self.assertFalse(out['data']['request_version_changed']);self.assertEqual(before,self.sqlstate(f)['durable'])
        ledger=[r for r in self.rows(f,'pm65_consolidation_items') if r['category']=='candidate']
        self.assertEqual(len(ledger),5);self.assertEqual({r['disposition'] for r in ledger},set(choices))
        self.assertEqual(len(self.rows(f,'pm65_consolidation_decisions')),5)
        self.assertTrue(all(json.loads(r['decision_json'])['active_request_ref']==request['active_request_ref'] for r in ledger))
        before=self.sqlstate(f);queue=self.queue(f);self.assertTrue(queue['ok'],queue)
        self.assertTrue(queue['data']['ledger_available']);self.assertFalse(queue['data']['promotion_available'])
        self.assertTrue(all(item['disposition_persisted'] and item['decision_revision']==1 for item in queue['data']['items']))
        self.assertEqual(before,self.sqlstate(f))

    def test_exact_receipt_retry_and_changed_payload_never_duplicate_decisions(self):
        f=self.fresh();self.save(f);request=self.request(f,[self.decision(self.items(f)[0])])
        one=self.decide(f,request);self.assertTrue(one['ok'],one);before=self.sqlstate(f)
        again=self.decide(f,{**request,'request_id':str(uuid.uuid4())});self.assertTrue(again['ok'],again)
        self.assertTrue(again['replayed']);self.assertEqual(one['receipt_id'],again['receipt_id']);self.assertEqual(before,self.sqlstate(f))
        changed=copy.deepcopy(request);changed['items'][0]['reason']='Different semantic decision'
        out=self.decide(f,changed);self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE')
        self.assertEqual(before,self.sqlstate(f))

    def test_optimistic_revision_preserves_history_and_refuses_an_outdated_reviewer(self):
        f=self.fresh();self.save(f);item=self.items(f)[0]
        self.assertTrue(self.decide(f,self.request(f,[self.decision(item)]))['ok'])
        before=self.sqlstate(f);stale=self.decide(f,self.request(f,[self.decision(item,'rejected')]))
        self.assertFalse(stale['ok']);self.assertEqual(stale['error']['code'],'STALE_DISPOSITION');self.assertEqual(before,self.sqlstate(f))
        latest=self.items(f)[0];out=self.decide(f,self.request(f,[self.decision(latest,'undecided',reason='Reopen explicitly for further review.')]))
        self.assertTrue(out['ok'],out);self.assertEqual(out['data']['items'][0]['decision_revision'],2)
        self.assertEqual(len(self.rows(f,'pm65_consolidation_decisions')),2)

    def test_failed_second_item_rolls_back_registration_first_decision_and_receipt(self):
        f=self.fresh();self.save(f,evidence=['One']);items=self.items(f);before=self.sqlstate(f)
        request=self.request(f,[self.decision(items[0]),self.decision(items[1],expected_revision=99)])
        out=self.decide(f,request);self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'STALE_DISPOSITION')
        self.assertEqual(before,self.sqlstate(f))

    def test_fault_before_commit_rolls_back_and_identical_retry_can_commit_once(self):
        f=self.fresh();self.save(f);request=self.request(f,[self.decision(self.items(f)[0])]);before=self.sqlstate(f)
        def fail(name,core,details):
            if name=='pm65_dispositions_written':raise ValueError('fixture rollback before commit')
        f.core.fault_hook=fail
        try:out=self.decide(f,request)
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok']);self.assertEqual(before,self.sqlstate(f))
        out=self.decide(f,request);self.assertTrue(out['ok'],out)
        self.assertEqual(len(self.rows(f,'pm65_consolidation_decisions')),1)

    def test_crash_after_commit_is_resolved_from_operation_status_without_repeating_effect(self):
        f=self.fresh();self.save(f);request=self.request(f,[self.decision(self.items(f)[0])])
        def crash(name,core,details):
            if name=='pm65_dispositions_committed':raise SystemExit('fixture lost reply')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):self.decide(f,request)
        finally:f.core.fault_hook=None
        before=self.sqlstate(f)
        status=self.invoke_child(f,'operation_status',f.m1_helper.resume_request(f,operation_id=request['operation_id']))
        self.assertTrue(status['ok'],status);self.assertEqual(len(status['data']['items']),1)
        receipt=self.query(f,'SELECT receipt_id FROM pm_continuity_receipts WHERE operation_id=?',
            (request['operation_id'],),plane='continuity')[0]['receipt_id']
        self.assertEqual(status['receipt_id'],receipt)
        self.assertFalse(status['continuity_committed']);self.assertEqual(before,self.sqlstate(f))

    def test_foreign_identity_hash_origin_and_oversized_review_refuse_without_mutation(self):
        f=self.fresh();self.save(f);item=self.items(f)[0];request=self.request(f,[self.decision(item)]);before=self.sqlstate(f)
        cases=[{**request,'host_session_key':'codex:foreign'},{**request,'context_generation':1},
            {**request,'items':[self.decision(item,payload_sha256='0'*64)]},
            {**request,'items':[self.decision(item,origin_key='0'*64)]},
            {**request,'items':[self.decision(item)]*11},
            {**request,'items':[self.decision(item,reason='日'*400)]},
            {**request,'items':[self.decision(item,'promoted')]},
            {**request,'current_input_confirmed':True}]
        for value in cases:
            out=self.decide(f,value);self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))

    def test_pending_input_blocks_decisions_and_checkpoint_anchors(self):
        f=self.fresh();self.save(f);items=self.items(f)
        decision=self.request(f,[self.decision(items[0])]);anchor=self.anchor_request(f,items)
        capture_cases.CaptureTests().observe(f);before=self.sqlstate(f)
        for op,req in (('consolidation_disposition',decision),('checkpoint_task',anchor)):
            out=f.core.execute(op,req);self.assertFalse(out['ok'],out)
            self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING');self.assertEqual(before,self.sqlstate(f))

    def test_missing_current_baseline_cannot_make_dispositions_or_anchor(self):
        f=self.fresh();self.save(f);items=self.items(f)
        reset=f.core.execute('context_reset',f.m1_helper.resume_request(f,operation_id=str(uuid.uuid4()),
            previous_context_generation=0,reason='compaction'))
        self.assertTrue(reset['ok'],reset);f.identity['context_generation']=1
        before=self.sqlstate(f)
        decision=self.request(f,[self.decision(items[0])]);anchor=self.anchor_request(f,items)
        for op,req in (('consolidation_disposition',decision),('checkpoint_task',anchor)):
            out=f.core.execute(op,req);self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONTEXT_REQUIRED')
            self.assertEqual(before,self.sqlstate(f))

    def test_verified_manual_and_requested_checkpoints_are_ingested_by_existing_scheduler(self):
        h=scheduler_cases.S3WatchTests();self.addCleanup(h.doCleanups);f,b=h.setup_scheduler()
        f.queue=queue_cases.ConsolidationQueueTests();self.addCleanup(f.queue.doCleanups)
        with (f.memory/'config.yaml').open('a') as stream:
            stream.write('  v65_consolidation_enabled: true\n  checkpoint_request_cooldown_seconds: 0\n')
        self.save(f,evidence=['Manual milestone']);b.observe(f)
        rows=self.rows(f,'pm65_consolidation_checkpoints');self.assertEqual(len(rows),1)
        b.sample(f,11000);b.observe(f)  # Fresh sample establishes the verified-save baseline.
        created=h.due(f,b);saved=f.core.execute('checkpoint_task',b.checkpoint(f,created));self.assertTrue(saved['ok'],saved)
        b.observe(f);self.assertEqual(len(self.rows(f,'pm65_consolidation_checkpoints')),2)
        ledger=self.rows(f,'pm65_consolidation_items')
        self.assertTrue(all(x['disposition']=='undecided' for x in ledger if x['category']=='candidate'))
        old=[x for x in ledger if x['category']=='transient' and x['checkpoint_id']==rows[0]['checkpoint_id']]
        self.assertTrue(old);self.assertTrue(all(x['disposition']=='transient' for x in old))
        new=[x for x in ledger if x['category']=='transient' and x['checkpoint_id']==saved['data']['checkpoint_id']]
        self.assertTrue(new);self.assertTrue(all(x['disposition']=='kept_provisional' for x in new))

    def test_anchor_provenance_commits_with_checkpoint_without_changing_payload_format_or_request(self):
        f=self.fresh();self.save(f,evidence=['Earlier observation']);items=self.items(f)
        before=self.sqlstate(f)['durable'];request=self.anchor_request(f,items)
        out=f.core.execute('checkpoint_task',request);self.assertTrue(out['ok'],out)
        self.assertEqual(before,self.sqlstate(f)['durable']);self.assertEqual(out['data']['consolidation']['origin_count'],2)
        anchor=self.rows(f,'pm65_consolidation_anchors')[0]
        self.assertEqual(anchor['active_request_json'],f.module.canonical(request['active_request_ref']))
        self.assertEqual(anchor['operation_id'],request['operation_id'])
        body=json.loads(self.query(f,'SELECT payload_json FROM checkpoints WHERE checkpoint_id=?',(out['data']['checkpoint_id'],),plane='continuity')[0]['payload_json'])
        self.assertEqual(body['payload_version'],3);self.assertNotIn('consolidates',body)
        self.assertEqual({x['origin_key'] for x in self.rows(f,'pm65_consolidation_anchor_items')},{x['origin_key'] for x in items})
        self.assertTrue(all(x['disposition']=='undecided' for x in self.rows(f,'pm65_consolidation_items') if x['category']=='candidate'))

    def test_anchor_retry_is_exact_and_changed_provenance_cannot_reuse_operation(self):
        f=self.fresh();self.save(f,evidence=['One']);items=self.items(f);request=self.anchor_request(f,items)
        one=f.core.execute('checkpoint_task',request);self.assertTrue(one['ok'],one);before=self.sqlstate(f)
        retry=f.core.execute('checkpoint_task',{**request,'request_id':str(uuid.uuid4())});self.assertTrue(retry['ok'],retry)
        self.assertEqual(one['receipt_id'],retry['receipt_id']);self.assertEqual(before,self.sqlstate(f))
        changed=copy.deepcopy(request);changed['consolidates'][0]['origin_keys'].pop()
        out=f.core.execute('checkpoint_task',changed);self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE')
        self.assertEqual(before,self.sqlstate(f))

    def test_anchor_rejects_decided_or_missing_origins_and_rolls_back_new_checkpoint(self):
        f=self.fresh();self.save(f);item=self.items(f)[0]
        out=self.decide(f,self.request(f,[self.decision(item,'rejected')]));self.assertTrue(out['ok'],out)
        before=self.sqlstate(f);out=f.core.execute('checkpoint_task',self.anchor_request(f,[item]))
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'CONSOLIDATION_ITEM_LOCKED');self.assertEqual(before,self.sqlstate(f))
        request=self.anchor_request(f,[{**item,'origin_key':'0'*64}]);out=f.core.execute('checkpoint_task',request)
        self.assertFalse(out['ok']);self.assertEqual(before,self.sqlstate(f))

    def test_anchor_failure_before_commit_preserves_checkpoint_head_and_all_origins(self):
        f=self.fresh();self.save(f);request=self.anchor_request(f,self.items(f));before=self.sqlstate(f)
        def fail(name,core,details):
            if name=='pm65_anchor_written':raise ValueError('fixture rollback')
        f.core.fault_hook=fail
        try:out=f.core.execute('checkpoint_task',request)
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok']);self.assertEqual(before,self.sqlstate(f))
        out=f.core.execute('checkpoint_task',request);self.assertTrue(out['ok'],out)
        self.assertEqual(len(self.rows(f,'pm65_consolidation_anchors')),1)

    def test_old_generation_anchor_keeps_original_generation_without_rebinding_history(self):
        f=self.fresh();saved=self.save(f);items=self.items(f)
        reset=f.core.execute('context_reset',f.m1_helper.resume_request(f,operation_id=str(uuid.uuid4()),
            previous_context_generation=0,reason='compaction'));self.assertTrue(reset['ok'],reset)
        f.identity['context_generation']=1;f.m1_helper.ready(f)
        request=self.anchor_request(f,items);out=f.core.execute('checkpoint_task',request);self.assertTrue(out['ok'],out)
        origin=self.rows(f,'pm65_consolidation_checkpoints')[0];anchor=self.rows(f,'pm65_consolidation_anchors')[0]
        self.assertEqual(origin['context_generation'],0);self.assertEqual(anchor['context_generation'],1)
        self.assertEqual(origin['checkpoint_id'],saved['data']['checkpoint_id']);self.assertNotEqual(anchor['anchor_id'],origin['checkpoint_id'])

    def test_changed_instructions_require_new_anchor_and_existing_rebind_still_refuses(self):
        f=self.fresh();saved=self.save(f);items=self.items(f);old_ref=saved['data']['active_request_ref']
        h=capture_cases.CaptureTests();self.addCleanup(h.doCleanups)
        body=h.body(f,rid=f.active_request_id);body['objective']='Revised current instruction: preserve the observation, defer publishing.'
        h.capture(f,mode='revise',rid=f.active_request_id,body=body);f.m1_helper.ready(f)
        current=f.m1_helper.current(f)['ref'];self.assertNotEqual(current,old_ref)
        clone=f.core.execute('rebind_task_checkpoint',f.m1_helper.resume_request(f,operation_id=str(uuid.uuid4()),
            active_request_ref=current,checkpoint_id=saved['data']['checkpoint_id'],confirmed=True))
        self.assertFalse(clone['ok']);self.assertEqual(clone['error']['code'],'STALE_REQUEST')
        out=f.core.execute('checkpoint_task',self.anchor_request(f,items));self.assertTrue(out['ok'],out)
        original=self.rows(f,'pm65_consolidation_checkpoints')[0];anchor=self.rows(f,'pm65_consolidation_anchors')[0]
        self.assertEqual(json.loads(original['active_request_json']),old_ref)
        self.assertEqual(json.loads(anchor['active_request_json']),current)

    def test_disabling_consolidation_stops_new_writes_but_exact_receipt_remains_recoverable(self):
        f=self.fresh();self.save(f);item=self.items(f)[0];request=self.request(f,[self.decision(item)])
        saved=self.decide(f,request);self.assertTrue(saved['ok'],saved)
        path=f.memory/'config.yaml';path.write_text(path.read_text().replace('v65_consolidation_enabled: true','v65_consolidation_enabled: false'))
        before=self.sqlstate(f);retry=self.decide(f,request);self.assertTrue(retry['ok'],retry)
        self.assertEqual(retry['receipt_id'],saved['receipt_id']);self.assertEqual(before,self.sqlstate(f))
        new={**request,'operation_id':str(uuid.uuid4())};out=self.decide(f,new)
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'CONSOLIDATION_DISABLED');self.assertEqual(before,self.sqlstate(f))

    def test_small_response_budget_rolls_back_all_ten_decisions(self):
        f=self.fresh();self.save(f,evidence=['Item '+str(i) for i in range(9)])
        request=self.request(f,[self.decision(x) for x in self.items(f)],budget={'max_bytes':2048})
        before=self.sqlstate(f);out=self.decide(f,request)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'CONTEXT_INCOMPLETE')
        self.assertEqual(before,self.sqlstate(f))

    def test_tampered_disposition_history_cannot_be_read_as_a_valid_review(self):
        f=self.fresh();self.save(f);item=self.items(f)[0]
        self.assertTrue(self.decide(f,self.request(f,[self.decision(item)]))['ok'])
        # Explicit corruption in this disposable fixture, preserving actual checkpoints.
        old={k:getattr(f.core,k,None) for k in ('_supported_durable_schema','_supported_continuity_schema','_writer_protocol')}
        f.core._supported_durable_schema=8;f.core._supported_continuity_schema=3;f.core._writer_protocol=2
        try:
            with f.core.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                conn.pm_authorized=True
                conn.execute("UPDATE pm65_consolidation_decisions SET disposition='rejected' WHERE origin_key=?",(item['origin_key'],))
        finally:
            for k,value in old.items():
                if value is None:f.core.__dict__.pop(k,None)
                else:setattr(f.core,k,value)
        before=self.sqlstate(f);out=self.queue(f)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')
        self.assertNotIn('items',out['data']);self.assertEqual(before,self.sqlstate(f))

    def test_two_processes_with_the_same_expected_revision_have_one_winner(self):
        f=self.fresh();self.save(f);item=self.items(f)[0];go=f.root/'decision-go';children=[]
        code='''import json,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import memory_db as L
import memory_v61 as V
request=json.loads(sys.argv[5])
Path(sys.argv[4]).write_text('ready')
until=time.monotonic()+10
while not Path(sys.argv[3]).exists():
 if time.monotonic()>until:raise RuntimeError('fixture barrier timeout')
 time.sleep(.01)
print(json.dumps(V.Core(L,sys.argv[2],direct_io=True).execute('consolidation_disposition',request)))
'''
        try:
            for index,choice in enumerate(('kept_provisional','rejected')):
                ready=f.root/('decision-ready-'+str(index))
                request=self.request(f,[self.decision(item,choice)],deadline_ms=10000)
                child=subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),str(go),str(ready),json.dumps(request)],
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                children.append((child,ready))
            until=time.monotonic()+10
            while not all(ready.exists() for _,ready in children):
                self.assertLess(time.monotonic(),until);time.sleep(.01)
            go.write_text('go');results=[]
            for child,_ in children:
                stdout,stderr=child.communicate(timeout=15);self.assertEqual(child.returncode,0,stderr)
                results.append(json.loads(stdout))
            self.assertEqual(sum(result['ok'] for result in results),1,results)
            loser=next(result for result in results if not result['ok'])
            self.assertEqual(loser['error']['code'],'STALE_DISPOSITION')
            self.assertEqual(len(self.rows(f,'pm65_consolidation_decisions')),1)
        finally:
            for child,_ in children:
                if child.poll() is None:child.kill();child.communicate()

    def test_existing_task_lease_requires_its_exact_live_fence(self):
        f=self.fresh();self.save(f);item=self.items(f)[0]
        prepared=f.m1_helper.ready(f);current=f.m1_helper.current(f)['ref']
        claim=f.core.execute('task_claim',f.m1_helper.resume_request(f,operation_id=str(uuid.uuid4()),
            active_request_ref=current,context_id=prepared['data']['context_id'],task_id='TASK-A',expected_fence=0,lease_seconds=60))
        self.assertTrue(claim['ok'],claim);fence=claim['data']['fence']
        ready=f.core.execute('prepare_context',f.m1_helper.prepare_request(f,task_fence=fence))
        self.assertTrue(ready['ok'],ready)
        before=self.sqlstate(f);out=self.decide(f,self.request(f,[self.decision(item)]))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'FENCE_EXPIRED');self.assertEqual(before,self.sqlstate(f))
        out=self.decide(f,self.request(f,[self.decision(item)],task_fence=fence))
        self.assertTrue(out['ok'],out);self.assertFalse(out['data']['mutation_ready'])


if __name__=='__main__':unittest.main()
