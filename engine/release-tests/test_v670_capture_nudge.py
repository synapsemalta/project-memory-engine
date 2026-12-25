# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.0 (G3, live test): ordinary work is saved even when the agent never captures by itself.

Pure scheduler path with synthetic clocks and meters only. A model that never calls
memory_request_capture had no captured request, so no checkpoint request could ever be
made and ordinary work was never saved. The scheduler now asks for the capture first
(bounded), and the checkpoint request follows at the first tool event that sees it.
"""
import unittest

import test_v650_scheduler as base

CAPTURE_TOOL = 'mcp__project_memory__memory_request_capture'


class CaptureNudgeTests(base.SchedulerTests):
    for _name in [n for n in vars(base.SchedulerTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def cstep(self, capture_first=True, **kw):
        original = base.advance
        base.advance = lambda *a, **k: original(*a, **dict(k, capture_first=capture_first))
        try:
            return self.step(**kw)
        finally:
            base.advance = original

    def test_growth_with_nothing_captured_asks_to_capture_first_twice_at_most(self):
        self.cstep(used=10000, can=False)
        one = self.cstep(used=70000, can=False)
        self.assertEqual(one['action'], 'capture_first')
        self.assertNotEqual(one['trigger_reason'], 'priority_cue')
        self.assertTrue(one['trigger_reason'])
        self.assertFalse(one['continue_turn'])
        self.assertIsNone(self.request)
        # 6.7.1 (B1): the second reminder is kept for the Stop, never used by a tool event.
        self.assertIsNone(self.cstep(can=False)['action'])
        stop = self.cstep(can=False, name='Stop')
        self.assertEqual((stop['action'], stop['continue_turn']), ('capture_first', True))
        self.assertIsNone(self.cstep(can=False)['action'])          # bounded
        self.assertIsNone(self.cstep(can=False, name='Stop', turn='turn-2')['action'])
        # New input (a new revision) may be asked for again.
        self.assertEqual(self.cstep(can=False, input_revision=2)['action'], 'capture_first')

    def test_ignored_tool_reminders_never_use_up_the_stop(self):
        # 6.7.1 (B1, a live model test): reminders at tool events were ignored and used
        # both nudges, so the Stop never continued the turn and nothing was saved.
        self.cstep(used=10000, can=False)
        self.assertEqual(self.cstep(used=70000, can=False)['action'], 'capture_first')
        for _ in range(4):
            self.assertIsNone(self.cstep(can=False)['action'])
        stop = self.cstep(can=False, name='Stop')
        self.assertEqual((stop['action'], stop['continue_turn']), ('capture_first', True))

    def test_no_pending_input_means_no_nudge(self):
        self.cstep(used=10000, can=False, capture_first=False)
        self.assertIsNone(self.cstep(used=70000, can=False, capture_first=False)['action'])

    def test_no_nudge_before_the_growth_is_due(self):
        self.cstep(used=10000, can=False)
        self.assertIsNone(self.cstep(used=20000, can=False)['action'])

    def test_the_capture_itself_carries_the_checkpoint_request(self):
        self.cstep(used=10000, can=False)
        self.assertEqual(self.cstep(used=70000, can=False)['action'], 'capture_first')
        # The status call still sees nothing captured: nothing new is asked.
        self.assertIsNone(self.cstep(can=False, tool='mcp__project_memory__memory_request_status')['action'])
        out = self.cstep(can=True, tool=CAPTURE_TOOL, capture_first=False)
        self.assertEqual(out['action'], 'request')
        self.assertFalse(self.state['capture_nudge']['awaiting'])
        # Without a nudge, a memory tool event never makes a request by itself.
        self.setUp()
        self.cstep(used=10000, can=True, capture_first=False)
        self.assertIsNone(self.cstep(used=70000, can=True, tool=CAPTURE_TOOL, capture_first=False)['action'])

    def test_stop_continues_the_turn_once_for_the_capture(self):
        self.cstep(used=10000, can=False)
        self.cstep(used=70000, can=False, capture_first=False)       # tool event, no input yet
        stop = self.cstep(can=False, name='Stop')
        self.assertEqual((stop['action'], stop['continue_turn']), ('capture_first', True))
        again = self.cstep(can=False, name='Stop')
        self.assertFalse(again['continue_turn'])
        recursive = self.cstep(can=False, name='Stop', active=True)
        self.assertFalse(recursive['continue_turn'])

    def test_cooldown_after_a_save_still_applies(self):
        request = self.due()
        self.step(71000, tool='memory_checkpoint_task',
                  verified={'checkpoint_id': 'cp-1', 'checkpoint_request_id': request['request_id']})
        self.assertIsNone(self.request)
        self.assertIsNone(self.cstep(can=False, input_revision=2)['action'])
        self.assertIsNone(self.cstep(can=False, input_revision=2, name='Stop')['action'])

    def test_episode_interrupt_and_model_switch_are_left_alone(self):
        self.cstep(used=10000, can=False)
        self.assertIsNone(self.cstep(used=70000, can=False, pending_episode=True)['action'])
        self.assertIsNone(self.cstep(can=False, name='Interrupt')['action'])
        self.assertIsNone(self.cstep(can=False, name='PreModelSwitch')['action'])

    def test_a_save_made_without_a_request_clears_the_follow_up(self):
        self.cstep(used=10000, can=False)
        self.assertEqual(self.cstep(used=70000, can=False)['action'], 'capture_first')
        out = self.cstep(can=True, tool='memory_checkpoint_task', capture_first=False,
                         verified={'checkpoint_id': 'cp-own', 'checkpoint_request_id': None})
        self.assertIsNone(out['action'])
        self.assertFalse(self.state['capture_nudge']['awaiting'])


if __name__ == '__main__':
    unittest.main()
