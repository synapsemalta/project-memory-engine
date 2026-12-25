# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Full recovery with 24 required decisions, not a native-host qualification.

Required decisions arrive as operative summaries; complete records via expand_records.

The field byte sizes were measured through guarded read-only recall. All text,
project identities, input, hooks and SDK metadata here are disposable fixtures.
The accepted-record provenance is larger than the measured legacy provenance.
"""
import copy
import json
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v620_m2_bootstrap as bootstrap
import test_v620_m2_capture as capture
import test_v650_recovery_fit as fit_cases
import test_v650_episode_store as episode_cases
import test_v650_recovery_guard as guard_cases
from memory_v65_recovery_budget import allowance,settings
from memory_v65_required_fit import required_allowance,fit

# JSON UTF-8 bytes of body, rationale, summary and tags; no user policy text.
FIELD_SIZES=[(48,160,48,56),(55,175,55,67),(66,382,66,55),(54,22,54,45),
 (60,334,60,54),(67,490,67,46),(58,550,58,62),(62,624,62,50),(64,527,64,61),
 (55,386,55,65),(81,376,81,62),(82,851,82,87),(58,374,58,56),(70,446,70,71),
 (113,443,113,52),(92,351,92,56),(114,456,114,40),(123,678,123,56),
 (107,697,107,54),(80,285,80,63),(70,342,70,68),(95,279,95,59),
 (82,343,82,50),(83,293,83,50)]
size=lambda value:len(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode())


class RequiredFitTests(M1Fixture):
    def fresh(self,capacity=450000,*,window=475000,restart=True,extra_bytes=0,optional=False):
        helper=fit_cases.RecoveryFitTests();self.addCleanup(helper.doCleanups)
        expected={}
        def seed(owner,profile):
            f=owner.fixture(profile,migrate=False,open_task=False);f.open_task('TASK-REQUIRED-FIT-SEED')
            f.core.approval_attestor=lambda mutation,actor:{'approved':True,
                'actor':'synthetic fixture approver','source_ref':'fixture:24-required-decisions'}
            prepared=f.core.execute('prepare_context',f.req(query='Seed synthetic required volume'))
            owner.assertTrue(prepared['ok'],prepared)
            mutations=[]
            for index,lengths in enumerate(FIELD_SIZES):
                content={key:chr(97+index)*(length-2) for key,length in
                    zip(('body','rationale','summary','tags'),lengths)}
                if index==0:content['body']+='x'*extra_bytes
                rid='DEC-FIT-'+str(index+1).zfill(4);expected[rid]=content
                mutations.append({'action':'create','kind':'decision','id':rid,
                    'expected_version':0,'status':'accepted','content':content})
            if optional:
                mutations.append({'action':'create','kind':'task','id':'OPTIONAL-FIT',
                    'expected_version':0,
                    'content':{'summary':'recovery fit optional '+('optional detail '*100)}})
            saved=f.core.execute('commit_memory',f.req(operation_id=str(uuid.uuid4()),
                context_id=prepared['data']['context_id'],mutations=mutations))
            owner.assertTrue(saved['ok'],saved)
            owner.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])
            return f
        with mock.patch.object(bootstrap.BootstrapTests,'fresh',seed):
            f=helper.fresh(capacity,window=window,restart=restart)
        f.fit=helper;f.expected_required=expected
        f.identity['context_generation']=f.generation
        f.meter_writer.sample(f,10000 if capacity<450000 else 188225,window=window)
        return f

    def capture_pending(self,f):
        helper=capture.CaptureTests();helper.observe(f)
        request=f.fit.prepare_request(f)
        for key in ('active_request_ref','input_mode','response_format','max_records','query','intent','context_generation'):
            request.pop(key,None)
        status,status_bytes=f.fit.call(f,'memory_request_status',request)
        self.assertEqual(status['error']['code'],'REQUEST_CAPTURE_PENDING',status)
        data=status['data'];ref=next(x['ref'] for x in data['requests'] if x['selected'])
        body=helper.body(f,rid=ref['id'])
        body.update(objective='Synthetic complete recovery of 24 required decisions; save and verify a checkpoint.',
            date_scope=None,required_outputs=['baseline','checkpoint','health'],
            completion_conditions=[{'condition_id':'baseline-complete','validator':'manifest_fields_equal',
                'output_id':'baseline','expected':{'complete':True}}])
        result,reply_bytes=f.fit.call(f,'memory_request_capture',{**request,
            'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),'mode':'revise',
            'context_generation':f.generation,
            'expected_input_revision':data['input_revision'],'expected_binding_revision':data['binding_revision'],
            'active_request_ref':ref,'pending_event_ids':data['pending_event_ids'],
            'pending_set_sha256':data['pending_set_sha256'],
            'capture_provenance':{'mode':'agent_interpretation','source_ref':'fixture:pending-recovery-instruction'},
            'structured_request':body})
        self.assertTrue(result['ok'],result)
        receipt=result['data']['persisted_operation_result']
        active=next(x for x in receipt['changed_requests'] if x['id']==receipt['selected_request_id'])
        f.saved['data']['active_request_ref']=active
        f.active_request_id=active['id'];f.captured_body=body
        f.control_bytes=status_bytes+reply_bytes+1200
        return active

    def prepare(self,f,**extra):
        return f.fit.call(f,'memory_prepare_context',f.fit.prepare_request(f,
            recovery_episode_id=f.episode,**extra))

    def assert_required_summaries(self,f,data,*,expand=True):
        # Every required decision is listed with its operative text inline;
        # rationale/tags are declared and fetched on demand (complete record).
        rep=data['required_representation'];self.assertEqual(rep['format'],'operative_summary_v1')
        self.assertEqual(rep['records'],len(f.expected_required))
        self.assertEqual(sorted(x['id'] for x in data['required']),sorted(f.expected_required))
        for record in data['required']:
            expected=f.expected_required[record['id']]
            want={'summary':expected['summary']}
            if expected['body']!=expected['summary']:want['body']=expected['body']
            self.assertEqual(record['content'],want)
            self.assertEqual(record['details_bytes'],size(expected['rationale'])+size(expected['tags']))
            for field in ('provenance_summary','scope'):
                self.assertTrue(field in record or field in rep['shared'],(record['id'],field))
            self.assertNotIn('delivered_in',record)
        self.assertEqual(rep['details_on_demand_bytes'],
            sum(size(x['rationale'])+size(x['tags']) for x in f.expected_required.values()))
        if not expand:return
        # The complete content of every required record remains retrievable.
        refs=[{'kind':x['kind'],'id':x['id'],'version':x['version']} for x in data['required']]
        out=f.core.execute('expand_records',guard_cases.RecoveryReadGuardTests().base(f,
            context_id=data['context_id'],active_request_ref=f.saved['data']['active_request_ref'],
            refs=refs,max_records=len(refs),budget={'max_bytes':65536}))
        self.assertTrue(out['ok'],out)
        self.assertEqual({x['record']['id']:x['record']['content'] for x in out['data']['records']},f.expected_required)
        self.assertEqual(sum(size(x['record']['content']) for x in out['data']['records']),
            sum(size(x) for x in f.expected_required.values()))

    def assert_baseline(self,f,result,reply_bytes,before):
        self.assertTrue(result['ok'],result);data=result['data']
        self.assertTrue(data['required_complete']);self.assertTrue(data['mutation_ready'])
        self.assertTrue(data['current_request_bound']);self.assertFalse(data['current_input_confirmed'])
        # Expansion registers its own superset context; it is checked separately.
        self.assert_required_summaries(f,data,expand=False)
        self.assertEqual(data['request_manifest']['request']['objective'],f.captured_body['objective'])
        self.assertFalse(data['checkpoint']['used_as_current_intent'])
        self.assertFalse(data['checkpoint']['effects_authorized'])
        row=f.cards.ledger(f);budget=data['recovery_budget']
        self.assertEqual(row['state'],'prepared');self.assertEqual(row['reserved_bytes'],0)
        self.assertEqual(row['charged_bytes'],before['charged_bytes']+reply_bytes+600)
        self.assertLessEqual(row['charged_bytes'],budget['max_bytes'])
        self.assertLessEqual(budget['max_bytes'],49152)
        self.assertEqual(len(self.query(f,'SELECT context_id FROM pm_contexts')),f.contexts_before+1)
        return data['context_id']

    def checkpoint_and_readback(self,f):
        notice=f.lifecycle.ok(f,'PostToolUse','required-baseline-delivered',tool_name='memory_prepare_context')
        requested=notice['operation_result']['data']['request_created'];self.assertIsNotNone(requested)
        request=f.m1_helper.checkpoint_request(f)
        request.update(operation_id=requested['operation_id'],checkpoint_request_id=requested['request_id'])
        request['payload'].update(objective=f.captured_body['objective'],
            exact_next_action='Continue current authorized work with all 24 required decisions.',
            relevant_decision_ids=list(f.expected_required))
        saved,sbytes=f.fit.call(f,'memory_checkpoint_task',request);self.assertTrue(saved['ok'],saved)
        read,rbytes=f.fit.call(f,'memory_resume_task',f.m1_helper.resume_request(f))
        # Resume is provisional inspection, independent of the delivered baseline.
        # Its explicit incomplete-authority status must not hide full read-back.
        self.assertEqual((read.get('error') or {}).get('code'),'REQUEST_RECOVERY_INCOMPLETE',read)
        self.assertFalse(read['data']['mutation_ready'])
        self.assertTrue(read['data']['checkpoint']['details_complete'])
        checkpoint=read['data']['checkpoint']
        self.assertEqual(checkpoint['checkpoint_id'],saved['data']['checkpoint_id'])
        self.assertEqual(checkpoint['payload_sha256'],saved['data']['payload_sha256'])
        f.lifecycle.ok(f,'PostToolUse','required-checkpoint-saved',tool_name='memory_checkpoint_task')
        state=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        self.assertEqual(state['post_recovery_anchor']['state'],'verified')
        self.assertFalse(state['recovery_due'])
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_checkpoint_requests',plane='continuity')),1)
        return saved

    def test_full_restart_capture_24_decisions_baseline_checkpoint_and_readback(self):
        for capacity,window in ((256000,256000),(450000,475000),(1000000,1000000)):
            with self.subTest(capacity=capacity):
                f=self.fresh(capacity,window=window);self.capture_pending(f)
                before=f.cards.ledger(f);f.contexts_before=len(self.query(f,'SELECT context_id FROM pm_contexts'))
                result,reply_bytes=self.prepare(f)
                self.assert_baseline(f,result,reply_bytes,before)
                budget=result['data']['recovery_budget']
                if budget['max_bytes']>int(capacity*.06):self.assertIn('required_fit',budget)
                else:self.assertNotIn('required_fit',budget)
                self.assertLessEqual(budget['max_bytes'],49152)
                closed=copy.deepcopy(f.cards.ledger(f));self.checkpoint_and_readback(f)
                self.assertEqual(f.cards.ledger(f),closed)

    def test_compaction_uses_the_same_complete_required_fit(self):
        f=self.fresh(restart=False);self.capture_pending(f)
        before=f.cards.ledger(f);f.contexts_before=len(self.query(f,'SELECT context_id FROM pm_contexts'))
        result,reply_bytes=self.prepare(f)
        self.assert_baseline(f,result,reply_bytes,before);self.checkpoint_and_readback(f)

    def refuse(self,f,**extra):
        before=self.query(f,'SELECT context_id FROM pm_contexts')
        result,_=self.prepare(f,**extra)
        self.assertFalse(result['ok'],result)
        self.assertIn(result['error']['code'],{'CONTEXT_INCOMPLETE','RECOVERY_BUDGET_EXCEEDED'})
        self.assertFalse(result['data']['mutation_ready']);self.assertFalse(result['data']['required_complete'])
        self.assertEqual(self.query(f,'SELECT context_id FROM pm_contexts'),before)
        self.assertEqual(f.cards.ledger(f)['state'],'open')
        self.assertNotIn('required',result['data'])
        return result

    def config(self,f,values):
        with (f.memory/'config.yaml').open('a') as stream:
            for key,value in values.items():stream.write('  '+key+': '+json.dumps(value)+'\n')

    def test_explicit_byte_and_token_caps_and_project_optout_remain_hard(self):
        for change,request in (({}, {'budget':{'max_bytes':24000}}),
                ({}, {'budget':{'max_tokens':24000}}),
                ({'required_baseline_fit_enabled':False},{}),
                ({'recovery_capacity_fraction':0.06},{}),
                ({'recovery_allowance_max_bytes':28000},{})):
            with self.subTest(change=change,request=request):
                # Inline body text keeps this baseline above the standard 6% target.
                f=self.fresh(extra_bytes=16000);self.capture_pending(f);self.config(f,change)
                self.refuse(f,**request)
                self.assertLessEqual(json.loads(f.cards.ledger(f)['allowance_json'])['max_bytes'],28000)

    def test_oversized_required_set_still_refuses_without_truncation_or_authority(self):
        # Summaries shrink the baseline below the default 48 KiB ceiling for any
        # set this fixture can seed, so state a smaller hard ceiling explicitly.
        f=self.fresh(extra_bytes=16000);self.capture_pending(f)
        self.config(f,{'recovery_allowance_max_bytes':20000});self.refuse(f)

    def test_work_reserve_and_unknown_or_stale_occupancy_refuse_safely(self):
        for mode in ('tight','stale','missing'):
            with self.subTest(mode=mode):
                f=self.fresh();self.capture_pending(f)
                if mode=='tight':f.meter_writer.sample(f,260000,window=475000)
                else:
                    # Mutating synthetic observation state only; never native evidence.
                    helper=episode_cases.EpisodeStoreTests();self.addCleanup(helper.doCleanups)
                    with helper.tx(f) as conn:
                        key,raw=conn.execute('SELECT watch_key,state_json FROM pm65_watch').fetchone()
                        state=json.loads(raw)
                        state['recovery_meter']['available']=mode!='missing'
                        state['recovery_meter']['fresh']=False
                        state['recovery_meter']['sample']['timestamp_ms']=0
                        conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?',(json.dumps(state),key))
                    f.transcript.write_text('missing meter fixture\n')
                self.refuse(f)

    def test_optional_records_do_not_consume_the_additional_required_room(self):
        # Inline body text keeps the summary baseline above the standard target,
        # so the required stretch is admitted; optional records must not use it.
        f=self.fresh(optional=True,extra_bytes=16000);self.capture_pending(f)
        result,_=self.prepare(f,max_records=10,query='recovery fit optional',intent='implementation')
        self.assertTrue(result['ok'],result)
        self.assertIn('required_fit',result['data']['recovery_budget'])
        self.assertEqual(result['data']['relevant'],[])
        self.assert_required_summaries(f,result['data'])

    def test_pure_ceiling_retains_stronger_reserves_and_existing_policy_shape(self):
        for capacity,used,expected in ((256000,10000,49152),(450000,188225,49152),
                (1000000,10000,49152),(128000,70000,6800),(32000,0,0)):
            current=allowance(capacity,used,occupancy_fresh=True,meter_available=True)
            self.assertEqual(required_allowance(current).max_bytes,expected)
        current=allowance(256000,100000,occupancy_fresh=True,meter_available=True,
            policy={'recovery_reserve_fraction':0.55})
        self.assertEqual(required_allowance(current).max_bytes,15200)
        fitted=fit(allowance(450000,10000,occupancy_fresh=True,meter_available=True),40000)
        self.assertEqual(fitted.max_bytes,40000)
        self.assertEqual(set(settings(fitted)),set(settings()))
        for current in (allowance(256000),allowance(256000,10000,meter_available=True)):
            self.assertEqual(required_allowance(current),current)


if __name__=='__main__':unittest.main()
