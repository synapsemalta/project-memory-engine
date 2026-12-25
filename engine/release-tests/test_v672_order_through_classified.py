# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2 (F63 follow-up): a no-change message classified in between does not break the chain.

memory_note_message (6.7.1) classifies each no-change message as it comes. Once four
linked messages with nine no-change ones between them were captured together in the right
order, but as 'arrival_inferred' and flagged: the links ran through the messages classified on
their own, which the chain did not follow. It now follows a link through them.
Disposable stores, synthetic prompts only.
"""
import test_v620_m2_capture as capture_cases


class OrderThroughClassifiedTests(capture_cases.CaptureTests):
    for _name in [n for n in vars(capture_cases.CaptureTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def message(self, f):
        n = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})
        out = f.core.execute('request_notice', n)
        self.assertTrue(out['ok'], out)
        return n['notice']['event_id']

    def classify_alone(self, f, event_id):
        status = self.status(f)['data']
        req = self.capture_request(f, mode='no_request_change')
        req.update(expected_input_revision=status['input_revision'], expected_binding_revision=status['binding_revision'],
                   pending_set_sha256=status['pending_set_sha256'], pending_event_ids=[event_id], classify_subset=True)
        out = f.core.execute('request_capture', req)
        self.assertTrue(out['ok'], out)

    def test_linked_messages_around_a_classified_one_keep_their_recorded_order(self):
        f = self.fixture()
        self.capture(f)
        first = self.message(f)
        quick = self.message(f)            # "thanks", no change
        self.classify_alone(f, quick)
        second = self.message(f)
        another = self.message(f)          # "ok", no change
        self.classify_alone(f, another)
        third = self.message(f)
        req = self.capture_request(f, mode='no_request_change')
        self.assertEqual(set(req['pending_event_ids']), {first, second, third})
        out = f.core.execute('request_capture', req)
        self.assertTrue(out['ok'], out)
        result = self.result(out)
        self.assertEqual((result['order_basis'], result['order_flagged']), ('recorded_chain', False))

    def test_a_link_to_an_unrecorded_message_is_still_flagged(self):
        f = self.fixture()
        self.capture(f)
        first = self.message(f)
        quick = self.message(f)
        self.classify_alone(f, quick)
        second = self.message(f)
        # The link of the second message now points at a message this store never saw.
        self.mutate_db(f, 'UPDATE pm_input_events SET predecessor_event_id=? WHERE event_id=?',
                       ('EVT-never-recorded', second))
        out = f.core.execute('request_capture', self.capture_request(f, mode='no_request_change'))
        self.assertTrue(out['ok'], out)
        result = self.result(out)
        self.assertEqual((result['order_basis'], result['order_flagged']), ('arrival_inferred', True))
