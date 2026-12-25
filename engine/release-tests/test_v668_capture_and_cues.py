# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8: waiting messages never dead-end saving (F55/F59/F60) and importance cues (F62).

Real disposable stores through the guarded API; synthetic prompts only.
"""
import uuid
import unittest
from pathlib import Path
import sys

import test_v620_m2_capture as capture_cases
from test_v620_m2_capture import PROFILES

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts'))
import memory_v65_priority as priority  # noqa: E402


class WaitingMessagesTests(capture_cases.CaptureTests):
    for _name in [n for n in vars(capture_cases.CaptureTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def notice_for_run(self, f, **observation):
        n = self.notice(f, observation={'task_run_id': f.identity['task_run_id'], **observation})
        out = f.core.execute('request_notice', n)
        self.assertTrue(out['ok'], out)
        return out['data']['event_id']

    def test_a_notice_file_left_unimported_is_imported_by_the_next_prompt(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fixture(profile)
                stranded = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})

                def fail(name, c, d):
                    if name == 'm1_notice_before_commit':
                        raise OSError('injected: storage went away after the notice file was written')
                f.core.fault_hook = fail
                out = f.core.execute('request_notice', stranded)
                f.core.fault_hook = None
                self.assertFalse(out['ok'], out)
                self.assertTrue(out['notice_persisted'])
                self.assertEqual(self.query(f, 'SELECT * FROM pm_input_events'), [])
                newer = self.notice_for_run(f)    # the next prompt brings the stranded one in first
                rows = self.query(f, 'SELECT event_id,predecessor_event_id,state FROM pm_input_events ORDER BY arrival_seq')
                self.assertEqual([r['event_id'] for r in rows], [stranded['notice']['event_id'], newer])
                self.assertEqual(rows[1]['predecessor_event_id'], stranded['notice']['event_id'])
                req = self.capture_request(f)
                self.assertEqual(req['pending_event_ids'], [stranded['notice']['event_id'], newer])
                cap = f.core.execute('request_capture', req)
                self.assertTrue(cap['ok'], cap)
                result = self.result(cap)
                self.assertEqual((result['order_basis'], result['order_flagged']), ('recorded_chain', False))

    def test_status_alone_imports_a_stranded_notice_instead_of_refusing(self):
        f = self.fixture()
        stranded = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})

        def fail(name, c, d):
            if name == 'm1_notice_before_commit':
                raise OSError('injected')
        f.core.fault_hook = fail
        self.assertFalse(f.core.execute('request_notice', stranded)['ok'])
        f.core.fault_hook = None
        status = self.status(f)
        self.assertEqual(status['error']['code'], 'REQUEST_CAPTURE_PENDING', status)
        self.assertEqual(status['data']['pending_event_ids'], [stranded['notice']['event_id']])

    def test_more_than_64_waiting_messages_are_paged_not_a_dead_end(self):
        f = self.fixture()
        self.capture(f)                           # a request exists; then a long read-only stretch
        events = [self.notice_for_run(f) for _ in range(66)]
        status = self.status(f)
        d = status['data']
        self.assertEqual(d['pending_event_ids'], events[:64])
        self.assertTrue(d['more_pending'])
        self.assertIn('More than 64', status['error']['message'])
        whole = self.capture_request(f, mode='no_request_change')
        out = f.core.execute('request_capture', whole)
        self.assertEqual(out['error']['code'], 'REQUEST_CAPTURE_PENDING', out)
        self.assertIn('classify the oldest 64', out['error']['message'])
        page = self.capture_request(f, mode='no_request_change')
        page['classify_subset'] = True
        out = f.core.execute('request_capture', page)
        self.assertTrue(out['ok'], out)
        rest = self.status(f)['data']
        self.assertEqual(rest['pending_event_ids'], events[64:])
        self.assertFalse(rest['more_pending'])
        out = f.core.execute('request_capture', self.capture_request(f, mode='no_request_change'))
        self.assertTrue(out['ok'], out)
        self.assertEqual(self.status(f)['data']['pending_event_ids'], [])

    def test_a_message_recorded_without_its_task_names_the_exact_binding_step(self):
        # 6.6.8: still fail closed (never assigned to a task by guessing), but the refusal
        # carries what the explicit notice_bind needs, so the agent can carry on.
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f = self.fixture(profile)
                out = f.core.execute('request_notice', self.notice(f, observation={}))   # routing failed
                self.assertTrue(out['ok'], out)
                event = out['data']['event_id']
                refused = f.core.execute('request_capture', self.capture_request(f))
                self.assertEqual(refused['error']['code'], 'REQUEST_BINDING_REQUIRED', refused)
                self.assertIn('notice_bind', refused['error']['message'])
                details = refused['error']['details']
                self.assertEqual(details['unbound_event_ids'], [event])
                self.assertEqual(details['task_run_id'], f.identity['task_run_id'])
                bind = self.req(f, operation_id=str(uuid.uuid4()), event_id=event, confirmed=True,
                                expected_envelope_sha256=details['expected_envelope_sha256'][event])
                self.assertTrue(f.core.execute('notice_bind', bind)['ok'])
                cap = f.core.execute('request_capture', self.capture_request(f))
                self.assertTrue(cap['ok'], cap)

    def test_a_steer_and_a_quick_reply_are_captured_together_in_order(self):
        f = self.fixture()
        self.capture(f)
        quick = self.notice_for_run(f, turn_id='turn-2')    # answered without recording
        steer = self.notice_for_run(f, turn_id='turn-3')
        steer2 = self.notice_for_run(f, turn_id='turn-3')   # a steer keeps the running turn's id
        req = self.capture_request(f, mode='no_request_change')
        self.assertEqual(req['pending_event_ids'], [quick, steer, steer2])
        out = f.core.execute('request_capture', req)
        self.assertTrue(out['ok'], out)
        result = self.result(out)
        self.assertEqual((result['order_basis'], result['order_flagged']), ('recorded_chain', False))


class ImportanceCueTests(unittest.TestCase):
    def test_cues_in_the_persons_own_words(self):
        samples = {
            'This is important: every page must work offline.': 'explicit',
            "Don't forget this when you save.": 'explicit',
            'We decided to drop the old invoice format.': 'decision',
            "Let's go with option B.": 'decision',
            'From now on, use British spelling.': 'steer',
            'Scratch that, keep the old layout.': 'steer',
            'Milestone: login is done.': 'milestone',
            'Phase 2 is complete.': 'milestone',
            'We shipped it this morning.': 'milestone',
        }
        for text, code in samples.items():
            with self.subTest(text=text):
                self.assertEqual(priority.cue(text), code)

    def test_no_cue_for_plain_negated_or_quoted_text(self):
        for text in ('Add a footer to the page.', 'This is not important.', "It isn't that crucial.",
                     '> This is important: quoted from the old ticket.\nFix the typo please.',
                     'Run this:\n```\nprint("this is important")\n```', '', None, 42):
            with self.subTest(text=text):
                self.assertIsNone(priority.cue(text))

    def test_mid_turn_means_the_last_event_was_a_tool_call_a_short_while_ago(self):
        state = {'turn_id': 'turn-1', 'last_hook_event': 'PostToolUse', 'last_hook_ms': 1000}
        self.assertTrue(priority.mid_turn(state, now_ms=1000 + 60000))
        self.assertFalse(priority.mid_turn(state, now_ms=1000 + 16 * 60000))     # hours later: a resume
        self.assertFalse(priority.mid_turn(dict(state, last_hook_event='Stop'), now_ms=2000))
        self.assertFalse(priority.mid_turn({}, now_ms=2000))
        self.assertFalse(priority.mid_turn(dict(state, turn_id=None), now_ms=2000))

    def test_a_prompt_after_a_turn_stopped_before_its_first_tool_call_is_mid_turn(self):
        # 6.6.8 live test G1: Codex sends no Stop for a stopped turn, and prompts never reach the
        # scheduler; the previous prompt (at 1000) came after the last scheduler event (a Stop at 500).
        state = {'last_hook_event': 'Stop', 'last_hook_ms': 500, 'turn_id': 'turn-a'}
        self.assertTrue(priority.mid_turn(state, now_ms=52000, previous_prompt_ms=1000))
        self.assertFalse(priority.mid_turn(state, now_ms=1000 + 16 * 60000, previous_prompt_ms=1000))
        self.assertFalse(priority.mid_turn(state, now_ms=52000))                      # no earlier prompt
        ended = dict(state, last_hook_ms=4000)                                         # its Stop came later
        self.assertFalse(priority.mid_turn(ended, now_ms=52000, previous_prompt_ms=1000))
        self.assertTrue(priority.mid_turn({}, now_ms=52000, previous_prompt_ms=1000))  # a new chat's first turn

    def test_hourly_cap_and_one_open_marker(self):
        state = {}
        for i in range(8):
            marker = priority.mark(state, watch_key='w', event_id='e' + str(i), cue_code='explicit', turn_id='t' + str(i),
                                   input_revision=i + 1, context_generation=0, now_ms=1000 + i * 60000, max_per_hour=3)
            if marker['state'] == 'pending':
                priority.settle(state, {'input_revision': i + 1, 'checkpoint_id': 'cp' + str(i)}, now_ms=1000 + i * 60000)
        self.assertEqual(len(state['priority_history']), 3)
        self.assertEqual(state['priority_checkpoint']['state'], 'suppressed')
        # An open marker is moved forward by a newer important message, not duplicated, and is
        # asked for again at once (6.6.8 review: a merge that kept 'requested' never asked again
        # once its request had run out of deliveries). It does not count against the cap again.
        state = {}
        first = priority.mark(state, watch_key='w', event_id='a', cue_code='steer', turn_id='t', input_revision=4,
                              context_generation=0, now_ms=1000)
        state['priority_checkpoint'].update(state='requested', request_id='CPREQ-x')
        second = priority.mark(state, watch_key='w', event_id='b', cue_code='mid_turn', turn_id='t', input_revision=6,
                               context_generation=0, now_ms=2000)
        self.assertNotEqual(first['marker_id'], second['marker_id'])
        self.assertEqual((second['state'], second.get('request_id'), second['input_revision'], second['merged']),
                         ('pending', None, 6, 1))
        self.assertEqual(len(state['priority_history']), 1)
        self.assertFalse(priority.settle(state, {'input_revision': 5, 'checkpoint_id': 'cp'}, now_ms=3000))
        self.assertTrue(priority.settle(state, {'input_revision': 6, 'checkpoint_id': 'cp'}, now_ms=3000))
        self.assertEqual(len(state['priority_history']), 1)


if __name__ == '__main__':
    unittest.main()
