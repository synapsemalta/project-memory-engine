# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Real batch promotion into disposable stores; fixture attestors are not native evidence."""
import copy
import json
import sys
import unittest
import uuid
from test_v620_m1 import M1Fixture,SCRIPTS
# Match the script/MCP entrypoint's sibling-module import path. The retained
# source fixture loads its core by absolute path without that entrypoint setup.
sys.path.insert(0,str(SCRIPTS))
import test_v620_m2_source_commit as source_cases
import test_v620_m2_full_recovery as recovery_cases
import test_v620_m2_capture as capture_cases


class ConsolidationBatchTests(M1Fixture):
    def fresh(self,count=5,provider=False,*,max_items_per_pass=None):
        h=source_cases.SourceCommitTests();self.addCleanup(h.doCleanups);f=h.ready(provider=provider);f.h=h
        with (f.memory/'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  v65_consolidation_enabled: true\n')
            if max_items_per_pass is not None:stream.write('  consolidation_max_items_per_pass: '+str(max_items_per_pass)+'\n')
        ready=f.core.execute('prepare_context',h.prepare_request(f));self.assertTrue(ready['ok'],ready)
        claim=f.core.execute('task_claim',h.request(f,context_id=ready['data']['context_id'],
            task_id='TASK-A',expected_fence=0,lease_seconds=600));self.assertTrue(claim['ok'],claim)
        f.fence=claim['data']['fence'];self.prepare(f)
        cp=recovery_cases.FullRecoveryTests.checkpoint_request(h,f)
        cp.update(task_fence=f.fence);cp['payload']['evidence']=['Observation '+str(i) for i in range(count-1)]
        saved=f.core.execute('checkpoint_task',cp);self.assertTrue(saved['ok'],saved);f.saved=saved
        f.items=[];cursor=None
        for _ in range(20):
            request=self.base(f,**({'cursor':cursor} if cursor else {}));request.pop('operation_id');request.pop('task_fence')
            out=f.core.execute('consolidation_queue',request);self.assertTrue(out['ok'],out)
            f.items.extend(out['data']['items']);cursor=out['data']['next_cursor']
            if cursor is None:break
        self.assertEqual(len(f.items),count)
        return f

    def base(self,f,**changes):
        return {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),**f.identity2,
            'task_run_id':f.identity['task_run_id'],'context_generation':f.identity['context_generation'],
            'active_request_ref':copy.deepcopy(f.h.current(f)['ref']),'task_fence':f.fence,**changes}

    def prepare(self,f):
        out=f.core.execute('prepare_context',f.h.prepare_request(f,task_fence=f.fence))
        self.assertTrue(out['ok'],out);f.source_context=out['data']['context_id'];return out

    def refs(self,items):
        result={}
        for item in items:
            cp=item['checkpoint_id'];result.setdefault(cp,{'checkpoint_id':cp,'payload_sha256':item['payload_sha256'],'origin_keys':[]})
            result[cp]['origin_keys'].append(item['origin_key'])
        return list(result.values())

    def begin(self,f):
        out=f.core.execute('consolidation_begin',self.base(f,origins=self.refs(f.items)))
        self.assertTrue(out['ok'],out);f.pass_id=out['data']['pass_id'];return out

    def anchor(self,f,items):
        req=recovery_cases.FullRecoveryTests.checkpoint_request(f.h,f)
        req.update(task_fence=f.fence,trigger='consolidation_anchor',consolidates=self.refs(items))
        out=f.core.execute('checkpoint_task',req);self.assertTrue(out['ok'],out);return out

    def plan(self,f,items=None,anchor=None,prefix='MEM'):
        items=f.items if items is None else items;anchor=f.saved if anchor is None else anchor
        mutations=[{'action':'create','kind':'task','id':prefix+'-'+str(i),'expected_version':0,
                    'content':{'summary':'Weekly batch 21–27 September 2026'}} for i in range(len(items))]
        targets=[{'kind':x['kind'],'id':x['id']} for x in mutations]
        outputs={'batch-manifest':targets};mapping={item['origin_key']:[target] for item,target in zip(items,targets)}
        request=self.base(f,pass_id=f.pass_id,anchor_id=anchor['data']['checkpoint_id'],
            payload_sha256=anchor['data']['payload_sha256'],items=mutations,output_records=outputs,origin_records=mapping)
        out=f.core.execute('consolidation_plan',request);self.assertTrue(out['ok'],out)
        return {'plan_request':request,'result':out,'items':mutations,'output_records':outputs,
                'batch':out['data']['batch'],'anchor':anchor}

    def promotion(self,f,planned):
        batch=planned['batch'];action=batch['action_template']
        out=f.core.execute('request_plan_action',self.base(f,operation_id=batch['reservation_operation_id'],
            action=action,action_sha256=batch['action_sha256']));self.assertTrue(out['ok'],out)
        self.prepare(f)
        return self.base(f,operation_id=planned['batch']['operation_id'],checkpoint_id=planned['anchor']['data']['checkpoint_id'],
            consolidation_batch_id=planned['batch']['batch_id'],context_id=f.source_context,action_id=action['action_id'],
            expected_observation_revision=0,items=planned['items'],output_records=planned['output_records'],
            wait_for='saved',budget={'max_bytes':65536})

    def repair(self,f,planned):
        out=f.core.execute('consolidation_repair',self.base(f,batch_id=planned['batch']['batch_id']))
        self.assertTrue(out['ok'],out);return out

    def test_C1_five_items_one_promotion_receipt_and_one_request_version_advance(self):
        f=self.fresh();self.begin(f);planned=self.plan(f);request=self.promotion(f,planned)
        before=f.h.current(f)['ref'];out=f.core.execute('promote_task_checkpoint',request)
        self.assertTrue(out['ok'],out);self.assertTrue(out['durable_committed'])
        self.assertEqual(f.h.current(f)['ref']['record_version'],before['record_version']+1)
        self.assertEqual(out['data']['consolidation']['state'],'committed')
        rows=self.query(f,"SELECT * FROM pm65_consolidation_items WHERE disposition='promoted'",plane='continuity')
        self.assertEqual(len(rows),5)
        receipts=self.query(f,"SELECT * FROM pm_commits WHERE operation_type='promote_task_checkpoint'")
        self.assertEqual(len(receipts),1)
        self.assertEqual(len(self.query(f,'SELECT * FROM checkpoint_promotions')),5)
        self.assertTrue(all(json.loads(row['record_refs_json'])[0]['version']==1 for row in rows))

    def test_C6_commit_then_lost_ledger_is_repaired_from_original_receipt(self):
        f=self.fresh();self.begin(f);planned=self.plan(f);request=self.promotion(f,planned)
        def crash(name,core,details):
            if name=='pm65_promotion_before_ledger':raise SystemExit('fixture process exit after durable commit')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):f.core.execute('promote_task_checkpoint',request)
        finally:f.core.fault_hook=None
        durable=self.sqlstate(f)['durable'];repaired=self.repair(f,planned)
        self.assertEqual(repaired['data']['state'],'committed');self.assertTrue(repaired['data']['operation_status_checked'])
        self.assertFalse(repaired['data']['source_effect_repeated']);self.assertEqual(durable,self.sqlstate(f)['durable'])
        self.assertEqual(len(self.query(f,"SELECT * FROM pm65_consolidation_items WHERE disposition='promoted'",plane='continuity')),5)

    def test_C7_new_context_id_cannot_repeat_a_committed_source_operation(self):
        f=self.fresh();self.begin(f);planned=self.plan(f);request=self.promotion(f,planned)
        out=f.core.execute('promote_task_checkpoint',request);self.assertTrue(out['ok'],out)
        before=self.sqlstate(f);changed={**request,'context_id':'CTX-'+str(uuid.uuid4())}
        failed=f.core.execute('promote_task_checkpoint',changed);self.assertFalse(failed['ok'])
        self.assertEqual(failed['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))
        repaired=self.repair(f,planned);self.assertEqual(repaired['data']['state'],'committed')

    def test_C2_forty_origins_use_two_batches_and_a_fresh_current_anchor(self):
        f=self.fresh(40,max_items_per_pass=40);self.begin(f);first=self.plan(f,f.items[:32])
        out=f.core.execute('promote_task_checkpoint',self.promotion(f,first));self.assertTrue(out['ok'],out)
        self.prepare(f);anchor=self.anchor(f,f.items[32:]);second=self.plan(f,f.items[32:],anchor,prefix='NEXT')
        self.assertEqual(second['batch']['batch_no'],2)
        out=f.core.execute('promote_task_checkpoint',self.promotion(f,second));self.assertTrue(out['ok'],out)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm65_consolidation_items WHERE disposition='promoted'",plane='continuity')),40)
        receipts=self.query(f,"SELECT result_json FROM pm_commits WHERE operation_type='promote_task_checkpoint'")
        self.assertEqual(sorted(len(json.loads(row['result_json'])['records']) for row in receipts),[8,32])
        links=self.query(f,'SELECT origin_key FROM pm65_consolidation_anchor_items WHERE anchor_id=?',
            (anchor['data']['checkpoint_id'],),plane='continuity')
        self.assertEqual({r['origin_key'] for r in links},{r['origin_key'] for r in f.items[32:]})

    def test_C3_three_request_revisions_promote_through_one_current_anchor(self):
        f=self.fresh(1);origins=list(f.items)
        cap=capture_cases.CaptureTests();self.addCleanup(cap.doCleanups)
        for number in (2,3):
            current=f.h.current(f)['request'];body=cap.body(f,rid=f.active_request_id)
            body['objective']='Revised fixture memory work '+str(number)
            body['required_outputs']=current['required_outputs'];body['completion_conditions']=current['completion_conditions']
            cap.capture(f,mode='revise',rid=f.active_request_id,body=body,task_fence=f.fence);self.prepare(f)
            cp=recovery_cases.FullRecoveryTests.checkpoint_request(f.h,f);cp['task_fence']=f.fence
            cp['payload']['last_completed']='Observation from revision '+str(number)
            saved=f.core.execute('checkpoint_task',cp);self.assertTrue(saved['ok'],saved)
            request=self.base(f);request.pop('task_fence');request.pop('operation_id')
            queued=f.core.execute('consolidation_queue',request);self.assertTrue(queued['ok'],queued)
            origins.extend(item for item in queued['data']['items'] if item['checkpoint_id']==saved['data']['checkpoint_id'])
        f.items=origins;self.begin(f);anchor=self.anchor(f,origins);planned=self.plan(f,origins,anchor)
        out=f.core.execute('promote_task_checkpoint',self.promotion(f,planned));self.assertTrue(out['ok'],out)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm65_consolidation_items WHERE disposition='promoted'",plane='continuity')),3)
        refs=self.query(f,'SELECT active_request_json FROM pm65_consolidation_checkpoints',plane='continuity')
        self.assertEqual(len({json.loads(row['active_request_json'])['intent_revision'] for row in refs}),3)

    def test_uncommitted_batch_is_marked_stale_only_after_operation_lookup(self):
        f=self.fresh();self.begin(f);planned=self.plan(f);durable=self.sqlstate(f)['durable']
        out=self.repair(f,planned);self.assertEqual(out['data']['state'],'stale')
        self.assertTrue(out['data']['operation_status_checked']);self.assertEqual(durable,self.sqlstate(f)['durable'])
        items=self.query(f,"SELECT * FROM pm65_consolidation_items WHERE category='candidate'",plane='continuity')
        self.assertTrue(all(x['disposition']=='undecided' and x['batch_operation_id'] is None for x in items))

    def test_plan_retry_and_changed_source_cannot_replace_a_reserved_batch(self):
        f=self.fresh();self.begin(f);planned=self.plan(f);before=self.sqlstate(f)
        again=f.core.execute('consolidation_plan',{**planned['plan_request'],'request_id':str(uuid.uuid4())})
        self.assertTrue(again['ok'],again);self.assertEqual(again['receipt_id'],planned['result']['receipt_id'])
        self.assertEqual(before,self.sqlstate(f))
        changed=copy.deepcopy(planned['plan_request']);changed['items'][0]['content']['summary']='Changed'
        out=f.core.execute('consolidation_plan',changed);self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE')
        self.assertEqual(before,self.sqlstate(f))

    def test_source_hash_change_refuses_before_reserving_or_committing(self):
        f=self.fresh();self.begin(f);planned=self.plan(f);request=self.promotion(f,planned)
        request['items'][0]['content']['summary']='Changed after planning';before=self.sqlstate(f)
        out=f.core.execute('promote_task_checkpoint',request);self.assertFalse(out['ok'],out)
        self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE');self.assertEqual(before,self.sqlstate(f))

    def test_open_pass_and_open_batch_cannot_be_replaced_or_closed_blindly(self):
        f=self.fresh();self.begin(f);before=self.sqlstate(f)
        out=f.core.execute('consolidation_begin',self.base(f,origins=self.refs(f.items)))
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'CONSOLIDATION_PASS_OPEN');self.assertEqual(before,self.sqlstate(f))
        planned=self.plan(f);before=self.sqlstate(f)
        out=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='deferred',reason='Fixture defer'))
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'CONSOLIDATION_BATCH_OPEN');self.assertEqual(before,self.sqlstate(f))
        self.repair(f,planned)
        out=f.core.execute('consolidation_end',self.base(f,pass_id=f.pass_id,disposition='deferred',reason='Inspected no-effect batch'))
        self.assertTrue(out['ok'],out);self.assertFalse(out['data']['task_lease_released'])

    def test_C9_intervening_commit_requires_receipt_lookup_and_new_current_anchor(self):
        f=self.fresh();self.begin(f);planned=self.plan(f);request=self.promotion(f,planned)
        other=f.h.source_request(f,task_fence=f.fence,context_id=f.source_context)
        out=f.core.execute('commit_memory',other);self.assertTrue(out['ok'],out)
        before=self.sqlstate(f);failed=f.core.execute('promote_task_checkpoint',request)
        self.assertFalse(failed['ok']);self.assertEqual(failed['error']['code'],'STALE_REQUEST');self.assertEqual(before,self.sqlstate(f))
        repaired=self.repair(f,planned);self.assertEqual(repaired['data']['state'],'stale')
        self.prepare(f);anchor=self.anchor(f,f.items);next_batch=self.plan(f,anchor=anchor,prefix='REPLAN')
        self.assertEqual(next_batch['batch']['batch_no'],2)
        out=f.core.execute('promote_task_checkpoint',self.promotion(f,next_batch));self.assertTrue(out['ok'],out)

    def test_wrong_source_route_cannot_spend_the_batch_operation_id(self):
        f=self.fresh();self.begin(f);planned=self.plan(f);request=self.promotion(f,planned)
        wrong=copy.deepcopy(request);wrong['mutations']=wrong.pop('items')
        wrong.pop('checkpoint_id');wrong.pop('consolidation_batch_id');before=self.sqlstate(f)
        out=f.core.execute('commit_memory',wrong);self.assertFalse(out['ok'],out)
        self.assertEqual(out['error']['code'],'CONSOLIDATION_BATCH_REQUIRED');self.assertEqual(before,self.sqlstate(f))

    def test_unknown_output_and_more_than32_records_refuse_without_a_plan(self):
        f=self.fresh(40,max_items_per_pass=40);self.begin(f)
        mutations=[{'action':'create','kind':'task','id':'BOUND-'+str(i),'expected_version':0,
            'content':{'summary':'Weekly batch 21–27 September 2026'}} for i in range(33)]
        targets=[{'kind':x['kind'],'id':x['id']} for x in mutations]
        request=self.base(f,pass_id=f.pass_id,anchor_id=f.saved['data']['checkpoint_id'],payload_sha256=f.saved['data']['payload_sha256'],
            items=mutations,output_records={'batch-manifest':targets},origin_records={x['origin_key']:[target] for x,target in zip(f.items,targets)})
        before=self.sqlstate(f);out=f.core.execute('consolidation_plan',request)
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'VALIDATION_ERROR');self.assertEqual(before,self.sqlstate(f))
        request.update(items=mutations[:1],output_records={'undeclared-memory-output':targets[:1]},origin_records={f.items[0]['origin_key']:targets[:1]})
        out=f.core.execute('consolidation_plan',request);self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'],'COMPLETION_EVIDENCE_INCOMPLETE');self.assertEqual(before,self.sqlstate(f))

    def test_full_source_failure_keeps_only_reservation_until_safe_repair(self):
        f=self.fresh();self.begin(f);planned=self.plan(f);request=self.promotion(f,planned)
        durable=self.sqlstate(f)['durable']
        def fail(name,core,details):
            if name=='m2_source_before_commit':raise ValueError('fixture durable rollback')
        f.core.fault_hook=fail
        try:out=f.core.execute('promote_task_checkpoint',request)
        finally:f.core.fault_hook=None
        self.assertFalse(out['ok']);self.assertFalse(out['durable_committed']);self.assertEqual(durable,self.sqlstate(f)['durable'])
        batch=self.query(f,'SELECT state FROM pm65_consolidation_batches',plane='continuity')[0]
        self.assertEqual(batch['state'],'reserved')
        self.assertEqual(self.repair(f,planned)['data']['state'],'stale')

    def test_readonly_queue_validates_committed_batch_receipt_without_claiming_readback(self):
        f=self.fresh();self.begin(f);planned=self.plan(f)
        out=f.core.execute('promote_task_checkpoint',self.promotion(f,planned));self.assertTrue(out['ok'],out)
        request=self.base(f);request.pop('operation_id');request.pop('task_fence');before=self.sqlstate(f)
        queued=f.core.execute('consolidation_queue',request);self.assertTrue(queued['ok'],queued)
        self.assertTrue(all(x['disposition']=='promoted' and x['receipt_id']==out['receipt_id'] for x in queued['data']['items']))
        self.assertEqual(before,self.sqlstate(f))

    def test_status_recovers_exact_pass_and_batch_pointers_without_writes(self):
        f=self.fresh();self.begin(f);planned=self.plan(f)
        request={k:v for k,v in self.base(f).items() if k not in {'active_request_ref','task_fence','operation_id'}}
        before=self.sqlstate(f);out=self.invoke_child(f,'consolidation_status',request)
        self.assertTrue(out['ok'],out);self.assertEqual(out['data']['pass']['pass_id'],f.pass_id)
        self.assertEqual(out['data']['batches'][0]['operation_id'],planned['batch']['operation_id'])
        self.assertTrue(out['data']['batches'][0]['source_outcome_reinspection_required'])
        self.assertEqual(before,self.sqlstate(f))
        foreign=f.core.execute('consolidation_status',{**request,'host_session_key':'codex:another-chat'})
        self.assertFalse(foreign['ok']);self.assertEqual(before,self.sqlstate(f))

    def test_three_batch_limit_preserves_the_remaining_origin_for_a_later_pass(self):
        f=self.fresh(4);self.begin(f)
        for index in range(3):
            self.prepare(f)
            anchor=f.saved if index==0 else self.anchor(f,[f.items[index]])
            planned=self.plan(f,[f.items[index]],anchor,prefix='PASS'+str(index))
            out=f.core.execute('promote_task_checkpoint',self.promotion(f,planned));self.assertTrue(out['ok'],out)
        self.prepare(f);anchor=self.anchor(f,[f.items[3]])
        previous=copy.deepcopy(planned['plan_request'])
        previous.update(request_id=str(uuid.uuid4()),operation_id=str(uuid.uuid4()),active_request_ref=f.h.current(f)['ref'],
            anchor_id=anchor['data']['checkpoint_id'],payload_sha256=anchor['data']['payload_sha256'],
            origin_records={f.items[3]['origin_key']:[{'kind':'task','id':'LATER'}]},
            items=[{'action':'create','kind':'task','id':'LATER','expected_version':0,'content':{'summary':'Weekly batch 21–27 September 2026'}}],
            output_records={'batch-manifest':[{'kind':'task','id':'LATER'}]})
        before=self.sqlstate(f);out=f.core.execute('consolidation_plan',previous)
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'CONSOLIDATION_PASS_LIMIT');self.assertEqual(before,self.sqlstate(f))
        row=self.query(f,'SELECT disposition,batch_operation_id FROM pm65_consolidation_items WHERE origin_key=?',
            (f.items[3]['origin_key'],),plane='continuity')[0]
        self.assertEqual(row,{'disposition':'undecided','batch_operation_id':None})


if __name__=='__main__':unittest.main()
