# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Single-read recovery with actual cards/serializer and synthetic host metadata."""
import json
import time
import unittest
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_recovery_card as card_cases
import test_v650_recovery_fit as fit_cases


class DirectRecoveryTests(M1Fixture):
    def fresh(self):
        helper=fit_cases.RecoveryFitTests();self.addCleanup(helper.doCleanups)
        original=card_cases.RecoveryCardTests.card
        def card(owner,f,*args,**kw):
            f.synthetic_now=time.time()+60
            with mock.patch('time.time',return_value=f.synthetic_now):return original(owner,f,*args,**kw)
        with mock.patch.object(card_cases.RecoveryCardTests,'card',card):
            f=helper.fresh(475000,window=475000)
        f.fit=helper
        f.card_ref=json.loads(next(line[len('Active request: '):] for line in f.card['message'].splitlines()
            if line.startswith('Active request: ')))
        return f

    def call(self,f,**kw):
        with mock.patch('time.time',return_value=f.synthetic_now):
            return f.fit.call(f,'memory_prepare_context',
                f.fit.prepare_request(f,active_request_ref=f.card_ref),**kw)

    def test_actual_card_and_one_complete_prepare_fit_unknown_occupancy(self):
        f=self.fresh();self.assertEqual(f.card_ref,f.saved['data']['active_request_ref'])
        self.assertIn('memory_prepare_context once',f.card['message'])
        self.assertIn('On refusal, only do what it names; no read retries.',f.card['message'])
        out,size=self.call(f);self.assertTrue(out['ok'],out);d=out['data']
        self.assertTrue(d['required_complete']);self.assertTrue(d['mutation_ready'])
        # LIVE-TEST-5: the same call's continuity baseline acknowledgement must
        # not be refused because its own delivery is accounted after it.
        self.assertTrue(d['continuity_acknowledged'],out.get('warnings'))
        self.assertNotIn('CONTINUITY_UNAVAILABLE',[w.get('code') for w in out.get('warnings',[])])
        self.assertTrue(d['current_request_bound']);self.assertFalse(d['current_input_confirmed'])
        self.assertIn('request',d['request_manifest'])
        self.assertTrue(d['checkpoint']['details_complete']);self.assertTrue(d['checkpoint']['support_eligible'])
        self.assertEqual(d['checkpoint']['working_details']['current_subtask'],'Keep surviving catalogue and batch manifest')
        ledger=f.cards.ledger(f)
        self.assertEqual(json.loads(ledger['allowance_json'])['max_bytes'],12288)
        self.assertEqual(ledger['charged_bytes'],len(f.card['message'].encode())+200+size+600)
        self.assertLessEqual(ledger['charged_bytes'],12288);self.assertEqual(ledger['reserved_bytes'],0)
        self.assertEqual(ledger['state'],'prepared');self.assertLessEqual(len(f.card['message'].encode()),2000)

    def test_card_reference_never_attests_a_different_native_turn(self):
        f=self.fresh();before=self.query(f,'SELECT context_id FROM pm_contexts')
        out,_=self.call(f,turn='different-synthetic-turn')
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'CURRENT_REQUEST_CAPTURE_REQUIRED')
        self.assertFalse(out['data']['mutation_ready']);self.assertEqual(before,self.query(f,'SELECT context_id FROM pm_contexts'))
        self.assertEqual(f.cards.ledger(f)['state'],'open')


if __name__=='__main__':unittest.main()
