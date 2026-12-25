# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""LIVE-TEST-6: batched memory calls reported hooks_not_observed while hooks ran.

Codex runs a PostToolUse hook after each tool call, memory calls included, but
the hook lands after the call returns and Codex often sends several calls at
once. A call now counts as hook-silent only after the settle window passes with
no new hook. In-memory monitor only; no store, host or hook is involved.
"""
import unittest
from memory_v65_health import HookActivityMonitor, SETTLE_SECONDS
from memory_v65_mcp_health import ServerHealth

OPTIONS={'identity_exact':True,'hooks_present':True}


class Clock:
    def __init__(self):self.now=0.0
    def __call__(self):return self.now


class HookSettleTests(unittest.TestCase):
    def setUp(self):
        self.clock=Clock();self.monitor=HookActivityMonitor(clock=self.clock)

    def call(self,marker='m0',at=None):
        if at is not None:self.clock.now=at
        self.monitor.begin('chat',marker);self.monitor.finish('chat',marker)

    def status(self,marker='m0',at=None):
        if at is not None:self.clock.now=at
        return self.monitor.inspect('chat',marker,**OPTIONS)

    def test_default_window_is_ten_seconds_in_the_server(self):
        self.assertEqual(SETTLE_SECONDS,10.0)
        self.assertEqual(ServerHealth().monitor.settle_seconds,10.0)

    def test_back_to_back_calls_whose_hooks_arrive_are_not_silence(self):
        self.call(at=0.0);self.call(at=0.3)
        self.assertNotEqual(self.status(at=0.3)['state'],'unavailable')
        # The two PostToolUse hooks land half a second later.
        report=self.status(marker='m1',at=0.8)
        self.assertEqual(report['completed_calls_since_hook'],0)
        self.call(marker='m1',at=6.0)
        self.assertNotEqual(self.status(marker='m1',at=20.0)['state'],'unavailable')

    def test_a_parallel_batch_waits_for_its_hooks(self):
        for _ in range(3):self.monitor.begin('chat','m0')
        for at in (0.1,0.2,0.4):
            self.clock.now=at;self.monitor.finish('chat','m0')
        report=self.status(at=0.4)
        self.assertNotEqual(report['state'],'unavailable')
        self.assertEqual((report['completed_calls_since_hook'],report['settled_calls_since_hook']),(3,0))

    def test_hooks_that_never_arrive_are_still_reported(self):
        self.call(at=0.0);self.call(at=0.3)
        report=self.status(at=10.3)
        self.assertEqual(report['reason'],'hooks_not_observed')
        self.assertEqual(report['settled_calls_since_hook'],2)
        self.assertIn('re-approve',report['trust_action'])

    def test_one_settled_call_is_not_enough(self):
        self.call(at=0.0);self.call(at=9.0)
        self.assertNotEqual(self.status(at=12.0)['state'],'unavailable')
        self.assertEqual(self.status(at=19.0)['reason'],'hooks_not_observed')

    def test_settle_time_is_bounded(self):
        for bad in (-1,3601,'10',None):
            with self.subTest(bad=bad),self.assertRaises(ValueError):HookActivityMonitor(settle_seconds=bad)


if __name__=='__main__':
    unittest.main()
