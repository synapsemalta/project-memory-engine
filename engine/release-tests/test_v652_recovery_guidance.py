# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""LIVE-TEST-3: what an agent needs to finish recovery is on the card and in refusals."""
from pathlib import Path
import sys
import unittest
from test_v620_m1 import M1Fixture
import test_v650_recovery_card as card_cases
import test_v651_hook_lease as lease_cases

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
import memory_v65_recovery_card as card
from memory_v65_response_accounting import diagnostic

RUN='00158434-fa96-4c80-9f97-718eb455aa9d'
REQUEST={'project_id':'P','store_epoch':'E','host_session_key':'codex:T','agent_id':'root',
         'task_run_id':RUN,'context_generation':1,'episode_id':'EP'}
REF={'id':'REQ-1','intent_revision':1,'record_version':1,'binding_revision':1,'input_revision':1}
CHECKPOINT={'checkpoint_id':'CP-1','payload_sha256':'0'*64,'support_eligible':True,
            'working_details':{'exact_next_action':'Run the three read-only commands.'}}


class CardGuidanceTests(unittest.TestCase):
    def render(self,lease=None):
        text,complete=card.render(REQUEST,CHECKPOINT,2000,active_request_ref=REF,lease=lease)
        self.assertTrue(complete);self.assertLessEqual(len(text.encode()),2000)
        return text

    def test_card_names_the_query_the_order_and_the_capture_ref(self):
        text=self.render()
        for phrase in ('memory_prepare_context once, before other reads','query=<task words>',
                       'persisted_operation_result','On refusal, only do what it names'):
            self.assertIn(phrase,text)
        self.assertNotIn('Task lease',text)

    def test_released_lease_tells_the_agent_how_to_claim_it(self):
        text=self.render({'fence':1,'owner_task_run_id':None,'live':False})
        self.assertIn('Task lease: released, fence 1; claim (expected_fence=1, expected_owner_task_run_id=null) before capture/saves.',text)

    def test_own_live_lease_reports_the_fence_to_keep_using(self):
        self.assertIn('Task lease: yours, fence 2.',self.render({'fence':2,'owner_task_run_id':RUN,'live':True}))

    def test_expired_and_foreign_leases(self):
        # 8.3.0: a chat keeps its own lease when the time ran out and nobody took it; only another chat's is claimed
        self.assertIn('Task lease: yours, fence 3.',self.render({'fence':3,'owner_task_run_id':RUN,'live':False}))
        self.assertIn('Task lease: expired, fence 3; claim (expected_fence=3, expected_owner_task_run_id=other)',self.render({'fence':3,'owner_task_run_id':'other','live':False}))
        self.assertIn('another run holds it',self.render({'fence':4,'owner_task_run_id':'other','live':True}))
        self.assertNotIn('Task lease',self.render({'fence':0,'owner_task_run_id':None,'live':False}))


class RefusalGuidanceTests(unittest.TestCase):
    def refused(self,message,code='VALIDATION_ERROR'):
        return diagnostic({'ok':False,'error':{'code':code,'message':message,'details':{}}})['error']

    def test_field_shape_refusals_name_the_field(self):
        for raw,field in (('query has invalid length or type.','query'),
                          ('Invalid context_generation','context_generation'),
                          ('Missing context_generation; this operation requires it.','context_generation'),
                          ('steering/classification reason has invalid length or type.','steering/classification reason')):
            with self.subTest(raw=raw):
                error=self.refused(raw)
                self.assertEqual(error['details']['field'],field)
                self.assertTrue(error['message'].startswith(field+' is missing or invalid.'))
                self.assertEqual(error['retry_action'],'correct_field_before_retrying')

    def test_unknown_intent_lists_the_choices(self):
        error=self.refused('Unknown retrieval intent.')
        self.assertEqual(error['details']['field'],'intent');self.assertIn('conceptual',error['message'])

    def test_other_text_stays_omitted(self):
        for raw in ('Private checkpoint said: buy 3 tickets.','query has invalid length or type. Extra',
                    'Invalid {"secret": 1}'):
            with self.subTest(raw=raw):
                error=self.refused(raw)
                self.assertNotIn('field',error['details']);self.assertNotIn('secret',error['message'])
                self.assertNotIn('tickets',error['message'])


class CardLeaseIntegrationTests(M1Fixture):
    set_lease=lease_cases.HookLeaseTests.set_lease
    query=card_cases.RecoveryCardTests.query if hasattr(card_cases.RecoveryCardTests,'query') else M1Fixture.query

    def test_real_card_after_compaction_names_the_released_lease_and_still_fits(self):
        cards=card_cases.RecoveryCardTests();self.addCleanup(cards.doCleanups)
        f=cards.fresh();self.set_lease(f,owner=None,fence=2,expires=None)
        message=cards.card(f)['message']
        self.assertIn('PROJECT MEMORY RECOVERY\n',message)
        self.assertIn('Task lease: released, fence 2; claim (expected_fence=2, expected_owner_task_run_id=null) before capture/saves.',message)
        self.assertIn('query=<task words>',message);self.assertLessEqual(len(message.encode()),2000)


if __name__=='__main__':
    unittest.main()
