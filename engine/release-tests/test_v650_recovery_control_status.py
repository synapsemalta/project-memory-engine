# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded recovery control replies; all input, stores and host metadata are synthetic."""
import copy
import json
import time
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v620_m2_capture as capture_cases
import test_v650_recovery_fit as fit_cases
import test_v650_recovery_card as card_cases
import test_v650_episode_store as episode_cases
import test_v650_watch_state as watch_cases


class RecoveryControlStatusTests(M1Fixture):
    def fresh(self,pending=True):
        original_setup=watch_cases.S3WatchTests.setup_scheduler
        original_card=card_cases.RecoveryCardTests.card
        def setup(owner):
            f,b=original_setup(owner);capture=capture_cases.CaptureTests()
            body=copy.deepcopy(capture.body(f,rid=f.active_request_id))
            body['completion_conditions'][0]['expected']['fixture_detail']='Keep fixture only. '*120
            body['progress']={'completed_stages':[],'remaining_stages':body['required_outputs'],
                'next_action':'Read the fixture output. '*50,'evidence_refs':[],'action_ids':[]}
            for attempt in range(2):
                capture.observe(f)
                request=capture.capture_request(f,mode='revise',rid=f.active_request_id,body=body)
                owner.assertTrue(f.core.execute('request_capture',request)['ok'])
                saved=capture.status(f)['data']['requests'][0]['request']
                size=len(f.module.canonical(saved).encode())
                if attempt==0:
                    length=len(body['completion_conditions'][0]['expected']['fixture_detail'])+5603-size
                    owner.assertGreater(length,0);owner.assertLessEqual(length,4000)
                    body['completion_conditions'][0]['expected']['fixture_detail']=('Keep fixture only. '*240)[:length]
            owner.assertEqual(size,5603);f.expected_request=saved
            f.m1_helper.ready(f)
            return f,b
        def card(owner,f,*args,**kw):
            # Time is advanced only inside disposable synthetic calls. The
            # observed capacity remains known while occupancy is stale.
            f.synthetic_now=time.time()+60
            with mock.patch('time.time',return_value=f.synthetic_now):
                return original_card(owner,f,*args,**kw)
        helper=fit_cases.RecoveryFitTests();self.addCleanup(helper.doCleanups)
        with mock.patch.object(watch_cases.S3WatchTests,'setup_scheduler',setup),mock.patch.object(card_cases.RecoveryCardTests,'card',card):
            f=helper.fresh(475000,window=475000)
        f.fit=helper
        if pending:capture_cases.CaptureTests().observe(f)
        return f

    def status_request(self,f,**kw):
        return {'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
            'task_run_id':f.identity['task_run_id'],'budget':{'max_bytes':65536},**kw}

    def call(self,f,tool,request):
        with mock.patch('time.time',return_value=f.synthetic_now):
            return f.fit.call(f,tool,request)

    def status(self,f,**kw):
        return self.call(f,'memory_request_status',self.status_request(f,**kw))

    def test_large_pending_intent_returns_complete_small_control_reply(self):
        f=self.fresh();before=f.cards.ledger(f)['charged_bytes'];durable=self.sqlstate(f)['durable']
        out,size=self.status(f);d=out['data'];ledger=f.cards.ledger(f)
        self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING')
        self.assertEqual(d['response_format'],'request-control-v1')
        self.assertTrue(d['pending_event_ids']);self.assertEqual(len(d['pending_set_sha256']),64)
        self.assertEqual(d['requests'][0]['ref']['id'],f.active_request_id)
        self.assertTrue(d['requests'][0]['selected']);self.assertEqual(d['requests'][0]['lifecycle'],'active')
        self.assertTrue(d['request_bodies_omitted']);self.assertTrue(d['action_bodies_omitted'])
        self.assertNotIn('request',d['requests'][0]);self.assertNotIn('actions',d['requests'][0])
        self.assertFalse(d['required_complete']);self.assertFalse(d['mutation_ready'])
        self.assertEqual(durable,self.sqlstate(f)['durable'])
        self.assertLess(size,3500);self.assertEqual(ledger['charged_bytes'],before+size+600)
        self.assertEqual(ledger['reserved_bytes'],0)
        self.assertEqual(json.loads(ledger['allowance_json'])['max_bytes'],12288)

    def test_estimated_size_refusal_never_delivers_refused_request_body(self):
        f=self.fresh(pending=False)
        out,size=self.status(f,budget={'max_bytes':9000})
        self.assertEqual(out['error']['code'],'CONTEXT_INCOMPLETE')
        self.assertEqual(out['data']['response_format'],'request-control-v1')
        self.assertNotIn('request',out['data']['requests'][0])
        self.assertFalse(out['data']['required_complete']);self.assertFalse(out['data']['mutation_ready'])
        self.assertLess(size,3500)

    def test_control_reply_cannot_clear_or_replace_changed_input(self):
        f=self.fresh();out,_=self.status(f);d=out['data']
        capture_cases.CaptureTests().observe(f)
        request={**self.status_request(f),'operation_id':str(uuid.uuid4()),'context_generation':f.generation,
            'expected_input_revision':d['input_revision'],'expected_binding_revision':d['binding_revision'],
            'pending_event_ids':d['pending_event_ids'],'pending_set_sha256':d['pending_set_sha256'],
            'mode':'no_request_change','reason':'Synthetic unchanged task.',
            'capture_provenance':{'mode':'agent_interpretation','source_ref':'fixture:stale-control'}}
        before=self.sqlstate(f);result,_=self.call(f,'memory_request_capture',request)
        self.assertFalse(result['ok']);self.assertEqual(before,self.sqlstate(f))

    def test_unknown_occupancy_sequence_preserves_full_intent_or_refuses_before_authority(self):
        f=self.fresh();status,sbytes=self.status(f);d=status['data']
        request={**self.status_request(f),'operation_id':str(uuid.uuid4()),'context_generation':f.generation,
            'expected_input_revision':d['input_revision'],'expected_binding_revision':d['binding_revision'],
            'pending_event_ids':d['pending_event_ids'],'pending_set_sha256':d['pending_set_sha256'],
            'mode':'no_request_change','reason':'Synthetic instruction continues the same task.',
            'capture_provenance':{'mode':'agent_interpretation','source_ref':'fixture:recovery-control'}}
        captured,_=self.call(f,'memory_request_capture',request);self.assertTrue(captured['ok'],captured)
        ref=copy.deepcopy(d['requests'][0]['ref'])
        ref['binding_revision']=captured['data']['persisted_operation_result']['binding_revision']
        package,pbytes=self.call(f,'memory_recovery_package',f.package_helper.request(f))
        self.assertTrue(package['ok'],package)
        prepared,cbytes=self.call(f,'memory_prepare_context',f.fit.prepare_request(f,active_request_ref=ref))
        # 7.5.0: with no fresh reading of the chat's size the complete baseline still comes, within the
        # must-have floor (32,768 bytes), and finishes the recovery; before, it was refused here.
        self.assertTrue(prepared['ok'],prepared)
        self.assertTrue(prepared['data']['required_complete'])
        self.assertIn('request_manifest',prepared['data'])
        self.assertEqual(prepared['data']['recovery_budget']['must_have_floor'],
                         {'floor_bytes':32768,'used':True,'standard_max_bytes':12288})
        ledger=f.cards.ledger(f)
        self.assertGreater(ledger['charged_bytes'],12288);self.assertLessEqual(ledger['charged_bytes'],32768)
        self.assertEqual(ledger['reserved_bytes'],0);self.assertEqual(ledger['state'],'prepared')
        self.assertEqual(json.loads(ledger['allowance_json'])['max_bytes'],12288)


if __name__=='__main__':unittest.main()
