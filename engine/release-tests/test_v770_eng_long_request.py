# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: a long chat never gets stuck (disposable stores, synthetic provider and host callbacks only).

A chat that revised one request for every new message grew its request status past the 65,536 bytes one status reply
can hold. The status refused, its completion check suggested a budget (81,920) that status itself refuses, and that
refusal reached the chat reworded as a recovery error, so it could no longer capture or save. Now:
- the waiting input and every request's reference come first and the request list is cut short (has_more);
- a suggested retry never asks for more than its own operation accepts;
- an ordinary validation error keeps its own code, message and details;
- status, capture and the prompt hook suggest a new request (mode additional) once a request has grown long;
- a refusal inside an open recovery (input waiting for capture, for example) reaches the chat with its own code
  instead of RECOVERY_DELIVERY_INCOMPLETE with only "cause: RuntimeError".
"""
import json
import sys
import unittest
import uuid

from test_v620_m1 import M1Fixture, SCRIPTS
import test_v620_m2_capture as capture_cases
import test_v620_m2_source_commit as source_cases
import test_routine_save_641 as routine_cases
import test_v650_recovery_guard as guard_cases
import test_v620_m2_completion as completion_cases

sys.path.insert(0, str(SCRIPTS))
import memory_v62_requests as requests_module                     # noqa: E402
import memory_v62_recovery as recovery_module                     # noqa: E402
import memory_v65_response_accounting as accounting               # noqa: E402

STATUS_MAXIMUM = 65536


def size(result):
    return len(json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode())


def long_text(n):
    return (f'Weekly figure detail {n} kept exact for the ledger. ' * 120)[:3500]


class LongRequestTests(M1Fixture):
    for _cls in (capture_cases.CaptureTests, source_cases.SourceCommitTests, routine_cases.RoutineSaveTests,
                 completion_cases.CompletionTests):
        for _name, _fn in vars(_cls).items():
            if callable(_fn) and not _name.startswith('test_'):
                locals()[_name] = _fn

    def big_body(self, f, rid=None, workflow='long-batch'):
        """A long request (about 15 KB): the batch manifest a source save records, and four long stages still to do."""
        body = self.body(f, rid, workflow)
        body['required_outputs'] = ['batch-manifest']
        body['completion_conditions'] = [
            {'condition_id': 'saved-output', 'validator': 'manifest_fields_equal', 'output_id': 'batch-manifest',
             'expected': {'summary': 'Weekly batch 21–27 September 2026'}},
            {'condition_id': 'source-jobs', 'validator': 'receipt_complete', 'output_id': 'batch-manifest',
             'expected': {'embeddings': 'disabled_allowed'}}]
        body['progress'] = {'completed_stages': [], 'remaining_stages': [long_text(n) for n in range(4)],
                            'next_action': 'Prepare the declared outputs.', 'evidence_refs': [], 'action_ids': []}
        self.assertLess(len(json.dumps(body).encode()), requests_module.MAX_REQUEST_BYTES)
        return body

    def grown(self):
        """A task whose request status is past 65,536 bytes: its own request revised ten times (each one long), then
        four more long requests alongside it; then a planned source action, as a long chat has."""
        f = self.fresh_captured('local-direct')
        rid = f.active_request_id
        workflow = self.current(f)['request']['workflow_id']
        for n in range(10):
            self.observe(f)
            body = self.big_body(f, rid=rid, workflow=workflow)
            body['objective'] = f'Prepare the weekly batch, revision {n}; do not publish.'
            out = f.core.execute('request_capture', self.capture_request(f, mode='revise', rid=rid, body=body))
            self.assertTrue(out['ok'], out)
        f.revised = out
        for n in range(4):
            self.capture(f, mode='additional', body=self.big_body(f, workflow=f'other-work-{n}'))
        plan, _ = self.reserve(f, typ='source_operation')
        f.source_plan = plan
        self.adapter(f)
        return f

    def test_a_status_past_65536_bytes_still_captures_and_saves(self):
        f = self.grown()
        hint = self.result(f.revised)['new_request_hint']
        self.assertEqual((hint['suggest_new_request'], hint['reason']), (True, 'revised_many_times'))
        self.assertIn('mode additional', hint['message'])
        self.observe(f)   # the next message of the long chat
        out = self.status(f)
        self.assertEqual(out['error']['code'], 'REQUEST_CAPTURE_PENDING', out.get('error'))
        data = out['data']
        # The waiting input and the revisions come first, always.
        self.assertEqual(len(data['pending_event_ids']), 1)
        for key in ('pending_set_sha256', 'input_revision', 'binding_revision', 'selected_request_id'):
            self.assertIsNotNone(data[key], key)
        # The list is cut short, says so, and still names every request by reference (the selected one first).
        self.assertIs(data['has_more'], True)
        self.assertEqual(data['request_list']['total'], 5)
        self.assertGreater(data['request_list']['needed_bytes'], STATUS_MAXIMUM)
        self.assertEqual(len(data['requests']), 5)
        self.assertTrue(all('ref' in item for item in data['requests']))
        self.assertIs(data['requests'][0]['selected'], True)
        self.assertIn('request', data['requests'][0], 'the selected request comes in full when it fits')
        self.assertGreaterEqual(data['requests_in_full'], 1)
        self.assertLess(data['requests_in_full'], 5)
        self.assertIn('has_more', data['request_list']['message'])
        self.assertIn('mode additional', data['request_list']['message'])
        self.assertEqual(data['new_request_hint']['reason'], 'revised_many_times')
        self.assertLessEqual(size(out), STATUS_MAXIMUM)
        self.assertNotIn('—', data['request_list']['message'])
        # Capture with what the status gave, then prepare and save.
        capture = self.capture_request(f, mode='no_request_change')
        out = f.core.execute('request_capture', capture)
        self.assertTrue(out['ok'], out)
        status = self.status(f)
        self.assertTrue(status['ok'], status)
        self.assertIs(status['data']['has_more'], True)
        prepared = f.core.execute('prepare_context', self.prepare_request(f))
        self.assertTrue(prepared['ok'], prepared)
        self.assertIs(prepared['data']['mutation_ready'], True)
        f.source_context = prepared['data']['context_id']
        _, saved = self.saved(f)
        self.assertIs(saved['durable_committed'], True)

    def test_a_named_request_too_big_with_its_actions_comes_without_them(self):
        f = self.grown()
        out = f.core.execute('request_status', self.req(f, active_request_id=f.active_request_id, budget={'max_bytes': 2048}))
        self.assertTrue(out['ok'], out)
        [item] = out['data']['requests']
        self.assertEqual(item['ref']['id'], f.active_request_id)
        self.assertLessEqual(size(out), STATUS_MAXIMUM)

    def test_a_finished_long_request_still_reports_its_status(self):
        # The long chat's own path: its work saved and completed, then the next status. The completion check inside
        # a status reads the whole request inventory (here past 65,536 bytes): before 7.7.0 the status refused and
        # suggested 81,920 bytes, a budget status itself refuses.
        f = self.grown()
        prepared = f.core.execute('prepare_context', self.prepare_request(f))
        self.assertTrue(prepared['ok'], prepared)
        f.source_context = prepared['data']['context_id']
        _, saved = self.saved(f)
        self.drain(f, saved['receipt_id'])
        out = f.core.execute('request_complete', self.complete_request(f))
        self.assertEqual(out['error']['code'], 'CONTEXT_INCOMPLETE', out)
        fits = out['error']['details']['retry_with']['budget']['max_bytes']
        self.assertTrue(65536 < fits <= recovery_module.budget_maximum('request_complete'), fits)
        out = f.core.execute('request_complete', self.request(f, context_id=f.source_context, budget={'max_bytes': fits}))
        self.assertTrue(out['ok'], out)   # the suggested retry is accepted by its own operation
        status = self.status(f)
        self.assertTrue(status['ok'], status)
        check = status['data']['completion_check']
        self.assertEqual((check['checked'], check['reason']), (False, 'request_too_large_for_status'))
        self.assertEqual(status['data']['completion_state'], 'unverified')
        self.assertIs(status['data']['has_more'], True)
        self.assertLessEqual(size(status), STATUS_MAXIMUM)
        self.observe(f)   # and the next message still captures
        captured = f.core.execute('request_capture', self.capture_request(f, mode='no_request_change'))
        self.assertTrue(captured['ok'], captured)

    def test_the_prompt_hook_suggests_a_new_request_for_a_long_one(self):
        f = self.grown()
        hook = f.module.load_module('pm770_test_hook', 'memory_v61_hook.py')
        # The prompt hook's core reads schema 8 with the API-2 writer protocol (memory_v61_hook._handle_v62).
        f.core._supported_durable_schema = 8; f.core._supported_continuity_schema = 3; f.core._writer_protocol = 2
        text = hook._new_request_hint(f.core, f.module, {'task_run_id': f.identity['task_run_id']})
        self.assertIn('revised 10 times', text)
        self.assertIn('mode additional', text)
        self.assertIn('mode revise', text)
        self.assertNotIn('—', text)


class SuggestedRetryTests(capture_cases.CaptureTests):
    for _name in [n for n in dir(capture_cases.CaptureTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def test_every_operation_names_its_own_largest_budget(self):
        self.assertEqual(recovery_module.budget_maximum('request_status'), STATUS_MAXIMUM)
        self.assertEqual(recovery_module.budget_maximum('task_close'), STATUS_MAXIMUM)
        for operation in ('prepare_context', 'resume_task', 'request_complete', 'recovery_package'):
            self.assertEqual(recovery_module.budget_maximum(operation), 1048576)

    def test_a_status_too_small_for_its_waiting_input_names_a_budget_status_accepts(self):
        # Outside a guarded recovery a status gets room past its budget, so this needs the hook card's view
        # (no smart budget there): the smallest reply still has to fit, and the retry it names is accepted.
        f = self.fixture('local-direct')
        self.capture(f, body=self.body(f))
        for _ in range(40):
            self.observe(f)
        f.core.pm65_hook_card = {}
        try:
            out = f.core.execute('request_status', self.req(f, budget={'max_bytes': 2048}))
            self.assertEqual(out['error']['code'], 'CONTEXT_INCOMPLETE', out)
            fits = out['error']['details']['retry_with']['budget']['max_bytes']
            self.assertTrue(2048 < fits <= STATUS_MAXIMUM, fits)
            again = f.core.execute('request_status', self.req(f, budget={'max_bytes': fits}))
            self.assertEqual(again['error']['code'], 'REQUEST_CAPTURE_PENDING', again)
            self.assertEqual(len(again['data']['pending_event_ids']), 40)
        finally:
            del f.core.pm65_hook_card


class ValidationWordingTests(capture_cases.CaptureTests):
    for _name in [n for n in dir(capture_cases.CaptureTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def refused(self, f, operation, request, code='VALIDATION_ERROR'):
        out = f.core.execute(operation, request)
        self.assertFalse(out['ok'], out)
        self.assertEqual(out['error']['code'], code, out)
        for text in (accounting.DIAGNOSTIC_MESSAGE, accounting.PLAIN_MESSAGE):
            self.assertNotEqual(out['error']['message'], text)
        self.assertNotIn('recovery', out['error']['message'].lower())
        return out

    def test_the_budget_the_long_chat_was_told_to_send_is_refused_in_its_own_words(self):
        f = self.fixture('local-direct')
        self.capture(f)
        out = self.refused(f, 'request_status', self.req(f, budget={'max_bytes': 81920}))
        self.assertEqual(out['error']['message'], 'Invalid budget.max_bytes: a whole number from 2048 to 65536.')
        self.assertEqual(out['error']['details'], {'field': 'budget.max_bytes', 'minimum': 2048, 'maximum': 65536})

    def test_other_validation_errors_keep_their_own_message_and_details(self):
        f = self.fixture('local-direct')
        self.capture(f)
        out = self.refused(f, 'request_status', self.req(f, active_request_id='REQ-not-a-uuid'))
        self.assertTrue(out['error']['message'].startswith('active_request_id must be "REQ-" followed by'))
        out = self.refused(f, 'request_status', self.req(f, unexpected_field=1))
        self.assertIn('unexpected_field', json.dumps(out['error']))
        out = self.refused(f, 'discover', {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2,
                                           'budget': {'max_bytes': 2000000}})
        self.assertEqual(out['error']['details'].get('field'), 'budget.max_bytes')
        self.assertIn('budget.max_bytes', out['error']['message'])

    def test_a_refusal_stays_small(self):
        f = self.fixture('local-direct')
        huge = {'error': {'code': 'VALIDATION_ERROR', 'message': 'Mode x takes no active_request_ref.',
                          'details': {'field': 'mode', 'listing': ['x' * 150] * 16, 'nested': {'deep': 'y' * 9000}}}}
        m, foundation = self.foundation(f)
        out = accounting.own_refusal(foundation, huge, 'request_scope_or_shape_not_validated')
        self.assertEqual(out['error']['message'], 'Mode x takes no active_request_ref.')
        self.assertEqual(out['error']['details'].get('field'), 'mode')
        self.assertNotIn('nested', out['error']['details'])
        self.assertIs(out['data']['error_details_omitted'], True)
        self.assertLessEqual(size(out), accounting.OWN_REFUSAL_BYTES)

    def test_outside_a_recovery_a_diagnostic_does_not_speak_of_one(self):
        plain = accounting.diagnostic({'error': {'code': 'CONTEXT_INCOMPLETE'}}, state='no_open_recovery')
        self.assertEqual(plain['error']['message'], accounting.PLAIN_MESSAGE)
        inside = accounting.diagnostic({'error': {'code': 'CONTEXT_INCOMPLETE'}}, state='charged_to_recovery')
        self.assertEqual(inside['error']['message'], accounting.DIAGNOSTIC_MESSAGE)


class RecoveryRefusalTests(guard_cases.RecoveryReadGuardTests):
    for _name in [n for n in dir(guard_cases.RecoveryReadGuardTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def native(self, f):
        """A stand-in for the Claude Code connector's finalizer: it refuses a reply it has no room for, as the real
        one does ('Mandatory response leaves no room for bounded native diagnostics.')."""
        def finalize(result, *, maximum_bytes=None):
            if maximum_bytes is not None and size(result) + 128 > maximum_bytes:
                raise RuntimeError('Mandatory response leaves no room for bounded native diagnostics.')
            result.setdefault('data', {})['native_diagnostics_complete'] = True
            return result
        f.core.recovery_response_finalize = finalize

    def test_the_cards_compact_prepare_with_input_waiting_gets_its_own_code(self):
        # After a compaction in a chat with no fresh size reading (the Claude Code desktop app runs no status line, so
        # its recovery room is a small guess) and with a new message waiting: the recovery card's compact prepare is
        # refused for the waiting input.
        f = self.fresh(no_meter=True)
        capture = capture_cases.CaptureTests()
        capture.observe(f)
        self.native(f)
        out = self.prepare(f, input_mode='current_request', response_format='compact')
        self.assertFalse(out['ok'], out)
        self.assertEqual(out['error']['code'], 'REQUEST_CAPTURE_PENDING', out['error'])
        self.assertEqual(out['error']['message'], accounting.CAPTURE_PENDING_MESSAGE)
        self.assertFalse(out['data']['mutation_ready'])
        self.assertIs(out['data']['memory_content_returned'], False)
        self.assertIn(out['data']['recovery_accounting']['state'], ('charged_to_recovery', 'outside_allowance_control_diagnostic'),
                      out)
        # The way forward it names works: status, capture, then a normal prepare.
        del f.core.recovery_response_finalize
        status = f.core.execute('request_status', capture.req(f, budget={'max_bytes': 65536}))
        pending = status['data'].get('pending_input') or status['data']
        captured = f.core.execute('request_capture', capture.req(
            f, operation_id=str(uuid.uuid4()), context_generation=pending['context_generation'], mode='no_request_change',
            expected_input_revision=pending['input_revision'], expected_binding_revision=pending['binding_revision'],
            pending_event_ids=pending['pending_event_ids'], pending_set_sha256=pending['pending_set_sha256'],
            capture_provenance={'mode': 'agent_interpretation', 'source_ref': 'fixture:current-input'},
            reason='The waiting message changes nothing.', budget={'max_bytes': 65536}))
        self.assertTrue(captured['ok'], captured)
        ref = captured['data']['persisted_operation_result']['changed_requests'] or None
        request_ref = ref[0] if ref else dict(f.saved['data']['active_request_ref'],
                                               binding_revision=captured['data']['persisted_operation_result']['binding_revision'],
                                               input_revision=captured['data']['persisted_operation_result']['input_revision'])
        again = self.prepare(f, active_request_ref=request_ref)
        self.assertTrue(again['ok'], again)

    def test_a_delivery_failure_names_its_reason_in_fixed_words(self):
        failed = guard_cases.RecoveryReadGuardTests  # noqa: F841 - the class under test lives in the guard module
        f = self.fresh()
        guard = f.module.load_module('pm770_test_guard', 'memory_v65_recovery_guard.py')
        m, foundation = self.foundation(f)
        foundation.pm65_managed_outcome = {'api_version': 2, 'data': {}}
        out = guard.failed_outcome(foundation, RuntimeError('Mandatory response leaves no room for bounded native diagnostics.'))
        self.assertEqual(out['error']['details'], {'cause': 'RuntimeError', 'reason': 'reply_exceeds_room_left'})
        shown = accounting.diagnostic(out)
        self.assertEqual(shown['error']['code'], 'RECOVERY_DELIVERY_INCOMPLETE')
        self.assertEqual(shown['error']['details'], {'cause': 'RuntimeError', 'reason': 'reply_exceeds_room_left'})
        self.assertEqual(shown['error']['message'], accounting.DELIVERY_REASONS['reply_exceeds_room_left'])
        other = guard.failed_outcome(foundation, RuntimeError('private text that is never shown'))
        self.assertEqual(other['error']['details'], {'cause': 'RuntimeError'})
        self.assertNotIn('private text', json.dumps(accounting.diagnostic(other)))


class HookWordingTests(unittest.TestCase):
    def test_the_capture_reminder_offers_a_new_request(self):
        source = (SCRIPTS / 'memory_v65_watch_scheduler.py').read_text(encoding='utf-8')
        self.assertIn('a separate new piece of work: \'\n            \'a new request, mode additional', source)

    def test_the_hint_thresholds(self):
        hint = requests_module.new_request_hint
        self.assertIsNone(hint({'intent_revision': 10, 'objective': 'short'}))     # revised 9 times
        found = hint({'intent_revision': 11})
        self.assertEqual((found['reason'], found['revisions']), ('revised_many_times', 10))
        self.assertEqual(hint({'intent_revision': 2, 'objective': 'x' * 12288})['reason'], 'near_size_limit')
        self.assertEqual(hint({'intent_revision': 2}, entry_bytes=40000)['reason'], 'status_entry_large')
        self.assertIsNone(hint(None))


if __name__ == '__main__':
    unittest.main()
