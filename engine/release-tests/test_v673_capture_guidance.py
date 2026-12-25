# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.3 (F68): capture refusals name the way forward.

A real project, in Codex: a short follow-up arrived while the
first request was still open. Mode new was refused with only "Use additional or replace", the
select_new refusal said "foreground/background choice" without naming the field, and an unknown
mode listed none, so the chat guessed several times and gave up saving until the user asked. The same
chats sent prepare and status budgets that were too small and got no budget that fits. Each
refusal now names what to send, and following it works. Synthetic provider only.
"""
import sys
import unittest

from test_v620_m1 import M1Fixture, SCRIPTS
from test_v620_m2_context_semantic import ContextSemanticTests
import test_v620_m2_capture as capture_cases
import test_v620_m2_source_commit as source_cases

MODES = ['revise', 'new', 'additional', 'replace', 'no_request_change', 'pause', 'resume', 'cancel']


class CaptureGuidanceTests(capture_cases.CaptureTests):
    for _name in [n for n in dir(capture_cases.CaptureTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def open_request(self, f):
        req, _ = self.capture(f)
        self.observe(f)   # the follow-up message
        return req['structured_request']

    def test_a_follow_up_while_a_request_is_open_is_told_to_revise_and_that_works(self):
        for profile in capture_cases.PROFILES:
            with self.subTest(profile=profile):
                f = self.fixture(profile)
                first = self.open_request(f)
                before = self.sqlstate(f)
                out = f.core.execute('request_capture', self.capture_request(f, mode='new'))
                self.assertEqual(out['error']['code'], 'REQUEST_CLARIFICATION_REQUIRED')
                self.assertEqual(self.sqlstate(f), before)
                message = out['error']['message']
                self.assertLessEqual(len(message), 300)   # messages are cut at 300 characters
                for words in ('mode revise', 'active_request_ref', 'additional or replace', 'select_new', 'no_request_change'):
                    self.assertIn(words, message)
                details = out['error']['details']
                self.assertEqual(details['modes'], MODES)
                self.assertEqual(set(details['how']), {'revise', 'additional', 'replace', 'no_request_change'})
                self.assertIn('select_new', details['how']['additional'])
                [shown] = details['open_requests']
                self.assertEqual(shown['workflow_id'], first['workflow_id'])
                self.assertTrue(shown['selected']); self.assertEqual(shown['lifecycle'], 'active')
                status = next(x for x in self.status(f)['data']['requests'] if x['ref']['id'] == first['active_request_id'])
                self.assertEqual(shown['active_request_ref'], status['ref'])
                # Following the refusal: revise with the reference it named.
                body = dict(first, objective=first['objective'] + ' Centre the quantities.')
                revise = self.capture_request(f, mode='revise', rid=first['active_request_id'], body=body,
                                              active_request_ref=shown['active_request_ref'])
                out = f.core.execute('request_capture', revise)
                self.assertTrue(out['ok'], out)
                self.assertEqual(self.result(out)['mode'], 'revise')

    def test_several_open_requests_are_named_selected_first(self):
        f = self.fixture('local-direct')
        a, _ = self.capture(f)
        b, _ = self.capture(f, mode='additional', body=self.body(f, workflow='second-week'))
        self.observe(f)
        out = f.core.execute('request_capture', self.capture_request(f, mode='new'))
        shown = out['error']['details']['open_requests']
        self.assertEqual([x['active_request_ref']['id'] for x in shown],
                         [a['structured_request']['active_request_id'], b['structured_request']['active_request_id']])
        self.assertEqual([x['selected'] for x in shown], [True, False])

    def test_additional_without_select_new_names_the_field(self):
        f = self.fixture('local-direct')
        self.open_request(f)
        request = self.capture_request(f, mode='additional', body=self.body(f, workflow='other-work'))
        del request['select_new']
        out = f.core.execute('request_capture', request)
        self.assertEqual(out['error']['code'], 'VALIDATION_ERROR')
        self.assertEqual(out['error']['details']['fields'], ['select_new'])
        self.assertIn('select_new (true or false)', out['error']['message'])
        self.assertIn('mode revise', out['error']['message'])
        request['select_new'] = True
        self.assertTrue(f.core.execute('request_capture', request)['ok'])

    def test_an_unknown_mode_lists_the_modes(self):
        f = self.fixture('local-direct')
        self.open_request(f)
        for guess in ('append', 'update'):
            with self.subTest(guess=guess):
                request = self.capture_request(f, mode='no_request_change')
                request['mode'] = guess
                out = f.core.execute('request_capture', request)
                self.assertEqual(out['error']['code'], 'VALIDATION_ERROR')
                self.assertEqual(out['error']['details']['fields'], ['mode'])
                self.assertEqual(out['error']['details']['modes'], MODES)
                self.assertIn('revise', out['error']['details']['how'])
                self.assertIn('Use one of: revise, new, additional', out['error']['message'])

    def test_a_status_that_does_not_fit_names_a_budget_that_does(self):
        # 6.7.4: the status now comes in full past the budget, and its budget_note names
        # the budget that fits (the refusal remains past the 65,536-byte maximum).
        f = self.fixture('local-direct')
        self.open_request(f)
        out = f.core.execute('request_status', self.req(f, budget={'max_bytes': 2048}))
        self.assertEqual(out['error']['code'], 'REQUEST_CAPTURE_PENDING', out)
        note = out['data']['budget_note']
        fits = note['suggested_max_bytes']
        self.assertGreaterEqual(fits, note['granted_max_bytes']); self.assertEqual(fits % 16384, 0)
        out = f.core.execute('request_status', self.req(f, budget={'max_bytes': fits}))
        self.assertIn('pending_event_ids', out['data'], out)
        self.assertNotIn('budget_note', out['data'])
        # During an open recovery a read refusal is shown as a bounded diagnostic: a status refusal
        # keeps its fixed text and budget.
        sys.path.insert(0, str(SCRIPTS))
        from memory_v65_response_accounting import diagnostic, STATUS_BUDGET_TEXTS
        refusal = {'ok': False, 'error': {'code': 'CONTEXT_INCOMPLETE', 'message': sorted(STATUS_BUDGET_TEXTS)[0],
                   'details': {'needed_bytes': 20000, 'retry_with': {'budget': {'max_bytes': 32768}}}}, 'data': {}}
        shown = diagnostic(refusal)['error']
        self.assertEqual(shown['message'], refusal['error']['message'])
        self.assertEqual(shown['details']['retry_with'], refusal['error']['details']['retry_with'])


class PrepareBudgetTests(M1Fixture):
    for _name, _fn in vars(ContextSemanticTests).items():
        if callable(_fn) and not _name.startswith('test_'): locals()[_name] = _fn
    for _name in [n for n in dir(M1Fixture) if n.startswith('test')]:
        locals()[_name] = None

    def test_a_context_that_does_not_fit_names_a_budget_that_does(self):
        # 12,288 bytes holds this request's inventory (F67) but not its whole context. 6.7.4:
        # the context comes past the budget, and its budget_note names the budget that fits.
        f = source_cases.SourceCommitTests.ready(self, 'local-direct')
        out = f.core.execute('prepare_context', self.prepare_request(f, query='Weekly', budget={'max_bytes': 12288}))
        self.assertTrue(out['ok'], out)
        note = out['data']['budget_note']
        self.assertEqual(note['requested_max_bytes'], 12288)
        fits = note['suggested_max_bytes']
        self.assertGreaterEqual(fits, out['data']['budget_usage']['response_bytes_upper_bound']); self.assertEqual(fits % 16384, 0)
        out = f.core.execute('prepare_context', self.prepare_request(f, query='Weekly', budget={'max_bytes': fits}))
        self.assertTrue(out['ok'], out)
        self.assertNotIn('budget_note', out['data'])


del ContextSemanticTests, M1Fixture

if __name__ == '__main__':
    unittest.main()
