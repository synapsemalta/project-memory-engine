# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F62): pure scheduler priority path. Synthetic clocks and meters only."""
import copy
import unittest

import test_v650_scheduler as base


class PrioritySchedulerTests(base.SchedulerTests):
    for _name in [n for n in vars(base.SchedulerTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def mark(self, turn='turn-b', revision=1, marker='PRIO-1'):
        return {'marker_id': marker, 'cue': 'decision', 'turn_id': turn, 'input_revision': revision}

    def pstep(self, priority=None, **kw):
        # base.step() has no priority argument; wrap advance for this one call.
        original = base.advance
        base.advance = lambda *a, **k: original(*a, **dict(k, priority=priority))
        try:
            return self.step(**kw)
        finally:
            base.advance = original

    def verified_save(self):
        request = self.due()
        self.step(71000, tool='memory_checkpoint_task',
                  verified={'checkpoint_id': 'cp-1', 'checkpoint_request_id': request['request_id']})
        self.assertIsNone(self.request)

    def test_without_a_marker_right_after_a_save_nothing_is_asked(self):
        self.verified_save()
        self.assertIsNone(self.step(turn='turn-b')['action'])
        self.assertIsNone(self.step(name='Stop', turn='turn-b')['action'])

    def test_marker_right_after_a_save_bypasses_cooldown_growth_and_baseline(self):
        request = self.due()
        # A save seen with no new meter sample: the numeric baseline is still pending.
        self.step(tool='memory_checkpoint_task',
                  verified={'checkpoint_id': 'cp-1', 'checkpoint_request_id': request['request_id']})
        self.assertIsNone(self.request)
        self.assertIn('awaiting_baseline_after_sequence', self.state)
        out = self.pstep(self.mark(), tool='mcp__project_memory__memory_request_capture', turn='turn-b')
        self.assertEqual(out['action'], 'request')
        self.assertEqual(out['trigger_reason'], 'priority_cue')
        self.assertFalse(out['continue_turn'])

    def test_answer_only_turn_ends_in_one_continuation(self):
        self.verified_save()
        out = self.pstep(self.mark(), name='Stop', turn='turn-b')
        self.assertEqual(out['action'], 'request')
        self.assertTrue(out['continue_turn'])
        again = self.pstep(self.mark(), name='Stop', turn='turn-b')
        self.assertFalse(again['continue_turn'])
        recursive = self.pstep(self.mark(), name='Stop', turn='turn-b', active=True)
        self.assertFalse(recursive['continue_turn'])

    def test_newer_input_than_the_marker_still_ends_in_one_continuation(self):
        # 6.6.8: newer input (a further steer) does not switch the continuation off; the
        # request text tells the agent to capture it first, so the save includes it.
        self.verified_save()
        out = self.pstep(self.mark(revision=1), name='Stop', turn='turn-b', input_revision=2)
        self.assertTrue(out['continue_turn'])
        self.assertEqual(out['action'], 'request')

    def test_open_request_is_resent_once_per_marker_within_the_s3_cap(self):
        self.due()
        out = self.pstep(self.mark(), turn='turn-b')
        self.assertEqual(out['action'], 'redeliver')
        self.assertEqual(self.state['delivery']['attempts'], 2)
        self.assertIsNone(self.pstep(self.mark(), turn='turn-b')['action'])
        out = self.pstep(self.mark(marker='PRIO-2'), turn='turn-b')
        self.assertEqual(out['action'], 'redeliver')
        self.assertEqual(out['transition'], 'overdue')
        self.assertEqual(self.state['delivery']['attempts'], 3)

    def test_exhausted_request_is_overtaken_by_a_fresh_bounded_one(self):
        self.due()
        for _ in range(6):
            self.step(elapsed=120000)
        self.assertEqual(self.request['state'], 'overdue')
        old = copy.deepcopy(self.request)
        out = self.pstep(self.mark(), turn='turn-b')
        self.assertEqual(out['transition'], 'overtaken')
        self.assertEqual(out['action'], 'request')
        self.assertNotEqual(self.request['request_id'], old['request_id'])
        self.assertEqual(self.state['delivery']['attempts'], 1)

    def test_marker_never_bypasses_capture_episode_or_saved_readback(self):
        self.verified_save()
        self.assertIsNone(self.pstep(self.mark(), can=False, turn='turn-b')['action'])
        self.assertIsNone(self.pstep(self.mark(), pending_episode=True, turn='turn-b')['action'])
        self.due_after = self.pstep(self.mark(), turn='turn-b')
        self.request['state'] = 'saved'
        self.assertIsNone(self.pstep(self.mark(marker='PRIO-3'), turn='turn-b')['action'])

    def cstep(self, priority=None, **kw):
        original = base.advance
        base.advance = lambda *a, **k: original(*a, **dict(k, priority=priority, capture_first=True))
        try:
            return self.step(**kw)
        finally:
            base.advance = original

    def test_nothing_captured_yet_asks_to_capture_first_at_a_tool_event_and_the_stop(self):
        # 6.6.8 live test G2: no active request (can=False) but input waits.
        self.verified_save()
        tool = self.cstep(self.mark(), can=False, turn='turn-b')
        self.assertEqual((tool['action'], tool['trigger_reason'], tool['continue_turn']),
                         ('capture_first', 'priority_cue', False))
        self.assertIsNone(self.request)
        stop = self.cstep(self.mark(), can=False, name='Stop', turn='turn-b')
        self.assertEqual((stop['action'], stop['continue_turn']), ('capture_first', True))
        again = self.cstep(self.mark(), can=False, name='Stop', turn='turn-b')
        self.assertFalse(again['continue_turn'])          # one continuation per turn
        spent = dict(self.mark(), nudges=2)
        self.assertIsNone(self.cstep(spent, can=False, turn='turn-b')['action'])
        self.assertIsNone(self.cstep(self.mark(), can=False, pending_episode=True, turn='turn-b')['action'])
        self.assertIsNone(self.cstep(None, can=False, turn='turn-b')['action'])
        self.assertIsNone(self.pstep(self.mark(), can=False, turn='turn-b')['action'])  # not capture_first

    def test_ignored_reminders_at_tool_events_keep_the_stop_for_the_marked_message(self):
        # 6.7.1 (B1, live model tests): the marked steer was nudged twice at tool
        # events, ignored, and the Stop never continued the turn. One tool nudge now; the Stop
        # keeps the second and continues the turn.
        self.verified_save()
        self.assertEqual(self.cstep(self.mark(), can=False, turn='turn-b')['action'], 'capture_first')
        once = dict(self.mark(), nudges=1)
        self.assertIsNone(self.cstep(once, can=False, turn='turn-b')['action'])
        stop = self.cstep(once, can=False, name='Stop', turn='turn-b')
        self.assertEqual((stop['action'], stop['continue_turn']), ('capture_first', True))
        spent = dict(self.mark(), nudges=2)
        self.assertFalse(self.cstep(spent, can=False, name='Stop', turn='turn-c')['continue_turn'])

    def test_capture_first_never_replaces_a_request_once_one_can_be_asked(self):
        self.verified_save()
        out = self.cstep(self.mark(), turn='turn-b')
        self.assertEqual(out['action'], 'request')

    def test_invalid_marker_is_refused(self):
        with self.assertRaises(ValueError):
            self.pstep({'marker_id': 7, 'input_revision': 1})


if __name__ == '__main__':
    unittest.main()
