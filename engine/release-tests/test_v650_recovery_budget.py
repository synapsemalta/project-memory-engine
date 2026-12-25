# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Recovery arithmetic and serialized-byte limits; no recovery integration claim."""
import dataclasses
import json
import sys
import unittest
from test_v620_m1 import SCRIPTS
sys.path.insert(0,str(SCRIPTS))
from memory_v65_recovery_budget import (
    RecoveryBudgetExceeded, allowance, charge, delivery_cost,
    no_meter_core_allowance, payload_limit, remaining, utf8_bytes)


class RecoveryBudgetTests(unittest.TestCase):
    def fresh(self,e,u):
        return allowance(e,u,occupancy_fresh=True,meter_available=True)

    def test_R2_small_window_keeps_51200_tokens_for_work(self):
        a=self.fresh(128000,70000)
        self.assertEqual((a.max_bytes,a.reserve_tokens),(6800,51200))
        self.assertFalse(a.core_only)

    def test_R3_one_million_window_still_caps_recovery_at_48_kib(self):
        a=self.fresh(1000000,60000)
        self.assertEqual(a.max_bytes,49152);self.assertEqual(a.reserve_tokens,400000)
        self.assertGreaterEqual(1000000-60000-a.max_bytes,a.reserve_tokens)

    def test_R4_tight_space_refuses_whole_core_without_a_partial_charge(self):
        a=self.fresh(256000,150000);self.assertEqual(a.max_bytes,3600)
        before=dataclasses.asdict(a)
        with self.assertRaises(RecoveryBudgetExceeded) as found:charge(a,0,'x'*3001)
        self.assertEqual(found.exception.minimum_required_bytes,3601)
        self.assertEqual(found.exception.remaining_bytes,3600)
        self.assertEqual(found.exception.reason,'limited_space')
        self.assertEqual(dataclasses.asdict(a),before)

    def test_R5_unknown_occupancy_is_core_only_and_matches_documented_examples(self):
        for e,expected in ((256000,7680),(475000,12288),(1000000,12288),(None,3000)):
            with self.subTest(capacity=e):
                a=allowance(e,meter_available=True)
                self.assertEqual(a.max_bytes,expected);self.assertTrue(a.core_only)
                self.assertIsNone(a.occupancy_tokens);self.assertIsNone(a.reserve_tokens)

    def test_stale_or_unavailable_meter_cannot_claim_known_free_space(self):
        for fresh,meter in ((False,True),(True,False),(False,False)):
            a=allowance(475000,10000,occupancy_fresh=fresh,meter_available=meter)
            self.assertEqual(a.max_bytes,12288);self.assertTrue(a.core_only)
            self.assertIsNone(a.occupancy_tokens)

    def test_known_occupancy_without_capacity_still_has_no_verified_fit(self):
        a=allowance(None,50000,occupancy_fresh=True,meter_available=True)
        self.assertEqual(a.max_bytes,3000);self.assertTrue(a.core_only)

    def test_R6_no_meter_core_fallback_keeps_old_charges_and_cannot_grow_per_call(self):
        a=allowance();spent=charge(a,0,'c'*1000,kind='card')
        b=no_meter_core_allowance(a)
        self.assertEqual(b.max_bytes,8192);self.assertTrue(b.core_only)
        self.assertEqual(b.basis,'unverified_no_meter_core')
        self.assertEqual(payload_limit(b,spent),6392)
        self.assertEqual(no_meter_core_allowance(b),b)
        with self.assertRaises(ValueError):no_meter_core_allowance(allowance(256000,meter_available=True))

    def test_R1_card_package_prepare_and_two_reads_share_one_allowance(self):
        a=self.fresh(475000,50000);self.assertEqual(a.max_bytes,28500)
        spent=charge(a,0,'c'*1900,kind='card')
        for length in (8000,9000,3000,4000):
            self.assertGreaterEqual(payload_limit(a,spent),length)
            spent=charge(a,spent,'x'*length)
        self.assertEqual(spent,28500);self.assertEqual(remaining(a,spent),0)
        with self.assertRaises(RecoveryBudgetExceeded):charge(a,spent,'another page')

    def test_R7_multilingual_card_is_limited_by_bytes_not_characters(self):
        a=self.fresh(475000,50000)
        for text in ('日'*667,'ع'*1001,'🙂'*501,'e\u0301'*667):
            self.assertLess(len(text),2000)
            with self.assertRaises(RecoveryBudgetExceeded) as found:charge(a,0,text,kind='card')
            self.assertEqual(found.exception.reason,'card_limit')
        self.assertEqual(charge(a,0,'🙂'*500,kind='card'),2200)

    def test_actual_json_serialization_is_measured_and_intentional_redelivery_costs_again(self):
        a=self.fresh(256000,40000)
        data={'next':'日本語 🙂','constraints':['a\nb','e\u0301']}
        text=json.dumps(data,ensure_ascii=False,indent=2)
        cost=len(text.encode('utf-8'))+600
        self.assertEqual(delivery_cost(text),cost)
        once=charge(a,0,text);twice=charge(a,once,text)
        self.assertEqual(twice,2*cost)
        with self.assertRaises(ValueError):utf8_bytes(data)

    def test_concurrent_reservation_and_capacity_drop_never_replenish_used_budget(self):
        a=self.fresh(475000,50000)
        self.assertEqual(payload_limit(a,charged_bytes=10000,reserved_bytes=12000),5900)
        b=self.fresh(128000,70000)
        self.assertEqual(remaining(b,10000,12000),0)
        with self.assertRaises(RecoveryBudgetExceeded):charge(b,10000,'x')

    def test_zero_allowance_and_over_capacity_occupancy_grant_nothing(self):
        for e,u in ((16000,0),(32000,1),(256000,300000)):
            a=self.fresh(e,u);self.assertEqual(a.max_bytes,0)
            self.assertEqual(payload_limit(a,kind='card'),0)
            with self.assertRaises(RecoveryBudgetExceeded):charge(a,0,'',kind='card')

    def test_bad_units_booleans_and_invalid_utf8_are_rejected(self):
        for kwargs in ({'capacity_tokens':True},{'capacity_tokens':0},{'occupancy_tokens':-1},
                       {'capacity_tokens':256000.0},{'occupancy_fresh':1},{'meter_available':'yes'}):
            with self.assertRaises(ValueError):allowance(**kwargs)
        with self.assertRaises(UnicodeError):utf8_bytes(b'\xff')
        with self.assertRaises(ValueError):remaining(allowance(),True)
        with self.assertRaises(ValueError):delivery_cost('x',kind='unknown')

    def test_large_capacities_use_integer_math_and_do_not_scale_the_hard_cap(self):
        e=2**60+7;a=self.fresh(e,1000)
        self.assertEqual(a.reserve_tokens,e*40//100)
        self.assertEqual(a.max_bytes,49152)


if __name__=='__main__':unittest.main()
