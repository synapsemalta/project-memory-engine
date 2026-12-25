# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.7 fixes in the shared engine (both the Mac and the Windows package). Disposable stores only.

Found in real use and live tests:
- F6: Codex starts a helper chat after almost every real turn. The content-free chat-log
  flags the engine records (memory_v65_lifecycle._chat_log_flags) showed every helper chat
  arriving WITHOUT transcript_path (36 of 36 in two real projects) and every real
  chat naming an absolute one, sometimes before Codex had written it. 6.6.0 skipped only
  an absolute path that never appeared, so helpers got empty automatic tasks and a real
  chat whose log came late could have been skipped.
- F39: the identity screen refused IDs such as TASK-PM666-STATUS-20261019 as a "bank
  number" (IBAN shape, no check digits); unknown record fields were refused without names.
- F16: a message classified as changing nothing reopened a finished request, so finished
  work was listed as active.
"""
import json
import uuid

from test_v620_m2_actions import PROFILES
import test_v620_m2_capture as capture_cases
import test_v620_m2_completion as completion_cases
import test_v650_auto_binding as auto_cases

TASK_ID_WITH_DATE = 'TASK-PM666-STATUS-20261019'


class HelperChatTests(auto_cases.AutomaticBindingTests):
    """F6: Codex helper chats name no chat log; real chats always name one."""
    for _name in [n for n in vars(auto_cases.AutomaticBindingTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def nothing_written(self, f, before, out):
        self.assertIsNone(out['message'], out)
        self.assertEqual(out['automatic_binding']['mode'], 'skipped_no_chat_log')
        self.assertEqual(self.query(f, 'SELECT task_run_id FROM pm_task_runs'), [])
        self.assertEqual(self.query(f, 'SELECT event_id FROM pm_input_events'), [])
        self.assertEqual(before, self.sqlstate(f))

    def test_codex_prompt_without_any_chat_log_is_a_helper_chat(self):
        for value in (None, ''):
            with self.subTest(transcript_path=value):
                f = self.fresh(); before = self.sqlstate(f)
                self.nothing_written(f, before, self.command(f, transcript_path=value))

    def test_absent_chat_log_key_is_a_helper_chat_too(self):
        f = self.fresh(); before = self.sqlstate(f)
        event = self.event(f); event.pop('transcript_path')
        out = self.command_core(f, event)
        self.nothing_written(f, before, out)

    def test_named_log_not_written_yet_is_a_real_chat(self):
        root = os.path.abspath(os.sep)   # an absolute path on every system (Windows needs a drive)
        for path in (os.path.join(root, 'codex-sessions', '2026', '10', '19', 'rollout-not-written-yet.jsonl'),):
            with self.subTest(path=path):
                f = self.fresh()
                out = self.command(f, transcript_path=path)
                self.assertTrue(out['automatic_binding']['created'], out)
                self.assertEqual(len(self.query(f, 'SELECT task_run_id FROM pm_task_runs')), 1)
                self.assertEqual(len(self.query(f, 'SELECT event_id FROM pm_input_events')), 1)

    def test_a_bound_chat_keeps_its_route_when_a_later_prompt_names_no_log(self):
        f = self.fresh(); first = self.command(f)
        later = self.command(f, message='message-two', transcript_path=None)
        self.assertEqual(later['task_run_id'], first['task_run_id'], later)
        self.assertEqual(len(self.query(f, 'SELECT event_id FROM pm_input_events')), 2)

    def test_skip_is_codex_only_and_can_be_switched_off(self):
        f = self.fresh()
        with self.subTest(host='claude-code'):
            event = self.event(f, chat='claude-chat', transcript_path=None)
            handled, out = f.hook.handle(str(f.db.parent.parent), str(f.db), str(auto_cases.SCRIPTS / 'memory_db.py'),
                                         event, 'claude-code')
            self.assertTrue(handled, out)
            self.assertNotEqual((out.get('automatic_binding') or {}).get('mode'), 'skipped_no_chat_log', out)
        g = self.fresh()
        with (g.memory / 'config.yaml').open('a') as stream:
            stream.write('  automatic_binding_requires_transcript: false\n')
        with self.subTest(switch='off'):
            self.assertTrue(self.command(g, transcript_path=None)['automatic_binding']['created'])

    def test_the_skip_never_waits(self):
        import time
        f = self.fresh(); started = time.monotonic()
        self.command(f, transcript_path=None)
        self.assertLess(time.monotonic() - started, 5)
        decide = f.hook._no_chat_log
        for event, expected in (({}, True), ({'transcript_path': None}, True), ({'transcript_path': ''}, True),
                                ({'transcript_path': '/missing/rollout.jsonl'}, False), ({'transcript_path': 'x'}, False)):
            t0 = time.monotonic()
            self.assertIs(decide(event), expected, event)
            self.assertLess(time.monotonic() - t0, 0.05, event)


class IdentityScreenTests(auto_cases.AutomaticBindingTests):
    """F39: check digits decide, as for content redaction; refusals name the field."""
    for _name in [n for n in vars(auto_cases.AutomaticBindingTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def foundation(self, f):
        module = f.module.load_module('f39_foundation', 'memory_v62.py')
        return module.Foundation(f.core, vars(f.module))

    def test_ids_shaped_like_bank_or_card_numbers_without_valid_check_digits_are_accepted(self):
        f = self.fresh(); x = self.foundation(f)
        for value in (TASK_ID_WITH_DATE, 'TASK-DE44-RELEASE-NOTES-2026'):
            with self.subTest(value=value):
                self.assertEqual(f.legacy.redact_text(value), value)
                self.assertEqual(x._privacy_identifier(value, 'task_id'), value)
        # A run of 13-19 digits (dashes or spaces allowed between them) stays refused in
        # identities whatever its card check digits: metadata is screened more strictly than
        # content on purpose (6.6.2). Content keeps such a run when its check digits fail.
        self.assertEqual(f.legacy.redact_text('run-20261019143000123'), 'run-20261019143000123')
        for value in ('run-20261019143000123', 'TASK-AB12-2026-10-19-1430'):
            with self.subTest(refused=value):
                with self.assertRaises(f.module.PMError):
                    x._privacy_identifier(value, 'task_id')

    def test_real_bank_and_card_numbers_are_still_refused_and_the_field_is_named(self):
        f = self.fresh(); x = self.foundation(f)
        # GB82WEST12345698765432 is the standard example IBAN (valid check digits);
        # 4111111111111111 the standard Visa test number (valid Luhn).
        for value in ('TASK-GB82WEST12345698765432', 'run-4111111111111111', 'token:' + str(uuid.uuid4())):
            with self.subTest(value=value):
                with self.assertRaises(f.module.PMError) as caught:
                    x._privacy_identifier(value, 'task_id')
                self.assertEqual(caught.exception.code, 'UNSAFE_NOTICE_METADATA')
                self.assertIn('task_id', str(caught.exception))
                details = caught.exception.details or {}
                self.assertEqual(details.get('field'), 'task_id')
                self.assertNotIn(value, json.dumps(details))

    def test_unknown_record_fields_are_named_with_the_allowed_ones(self):
        f = self.fresh()
        core = f.core
        with self.assertRaises(f.module.PMError) as caught:
            core._mutations([{'action': 'create', 'kind': 'task', 'expected_version': 0,
                              'content': {'summary': 'x', 'details': 'not a task field', 'body': 'nor this'}}])
        details = caught.exception.details or {}
        self.assertEqual(details.get('unknown_fields'), ['body', 'details'])
        self.assertIn('summary', details.get('allowed_fields'))
        self.assertIn('details', str(caught.exception)); self.assertIn('Allowed:', str(caught.exception))


class FinishedRequestStaysFinishedTests(completion_cases.CompletionTests):
    """F16: a message classified as changing nothing keeps a finished request finished."""
    for _name in [n for n in vars(completion_cases.CompletionTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def finished(self, profile):
        f, saved = self.completion_fixture(profile)
        out = f.core.execute('request_complete', self.complete_request(f)); self.assertTrue(out['ok'], out)
        self.drain(f, out['receipt_id'])
        read = f.core.execute('resume_task', self.resume_request(f))
        self.assertEqual(read['data']['completion_state'], 'completed', read)
        return f, out

    def test_no_change_message_keeps_the_finished_request_finished(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f, completed = self.finished(profile)
                prior = self.query(f, 'SELECT * FROM pm_commits WHERE receipt_id=?', (completed['receipt_id'],))[0]
                cap = capture_cases.CaptureTests(); cap.observe(f)
                out = f.core.execute('request_capture', cap.capture_request(f, mode='no_request_change'))
                self.assertTrue(out['ok'], out)
                self.assertEqual(self.current(f)['request']['lifecycle'], 'completion_pending')
                read = f.core.execute('resume_task', self.resume_request(f)); self.assertTrue(read['ok'], read)
                self.assertEqual(read['data']['completion_state'], 'completed', read)
                self.assertEqual(read['data']['completion_receipt_id'], completed['receipt_id'], read)
                self.assertEqual(self.query(f, 'SELECT * FROM pm_commits WHERE receipt_id=?', (completed['receipt_id'],))[0], prior)

    def test_no_change_message_before_the_follow_up_ran_still_finishes(self):
        # On a slow machine the completion's own follow-up jobs often wait for the next call,
        # which can be the hook of the very next message ("thanks").
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f, saved = self.completion_fixture(profile)
                out = f.core.execute('request_complete', self.complete_request(f)); self.assertTrue(out['ok'], out)
                cap = capture_cases.CaptureTests(); cap.observe(f)
                captured = f.core.execute('request_capture', cap.capture_request(f, mode='no_request_change'))
                self.assertTrue(captured['ok'], captured)
                self.drain(f, out['receipt_id'])
                states = self.query(f, 'SELECT kind,state FROM pm_jobs WHERE receipt_id=? ORDER BY kind', (out['receipt_id'],))
                self.assertEqual([(row['kind'], row['state']) for row in states],
                                 [('continuity_delivery', 'succeeded'), ('projection_refresh', 'succeeded')])
                read = f.core.execute('resume_task', self.resume_request(f)); self.assertTrue(read['ok'], read)
                self.assertEqual(read['data']['completion_state'], 'completed', read)

    def test_a_changed_meaning_still_reopens(self):
        f, _ = self.finished('local-direct')
        cap = capture_cases.CaptureTests(); cap.observe(f)
        body = cap.body(f, rid=f.active_request_id); body['objective'] = body['objective'] + ' (and one more file)'
        out = f.core.execute('request_capture', cap.capture_request(f, mode='revise', rid=f.active_request_id, body=body))
        self.assertTrue(out['ok'], out)
        self.assertEqual(self.current(f)['request']['lifecycle'], 'active')

    def test_completion_reference_rule(self):
        from memory_v62_completion import completion_ref_holds
        ref = {'id': 'REQ-1', 'intent_revision': 2, 'record_version': 3, 'binding_revision': 4, 'input_revision': 5}
        self.assertTrue(completion_ref_holds(ref, dict(ref)))
        self.assertTrue(completion_ref_holds(ref, dict(ref, binding_revision=6, input_revision=9)))
        for change in ({'intent_revision': 3}, {'record_version': 4}, {'id': 'REQ-2'}, {'binding_revision': 3},
                       {'input_revision': 4}, {'record_version': True}, {'extra': 1}):
            with self.subTest(change=change):
                self.assertFalse(completion_ref_holds(ref, dict(ref, **change)))
        self.assertFalse(completion_ref_holds(None, ref))


import contextlib
import os
import sqlite3
import time
from unittest import mock

from test_v620_m1 import M1Fixture


def authorized(path):
    """Test-only direct write to a disposable fixture store (guards satisfied)."""
    conn = sqlite3.connect(str(path))
    conn.create_function('pm_write_authorized', 0, lambda: 1)
    conn.create_function('pm_maintenance_authorized', 0, lambda: 1)
    conn.create_function('pm_writer_api_version', 0, lambda: 2)
    return contextlib.closing(conn)


class LeftTaskRunTests(M1Fixture):
    """F42: a real project had 682 waiting jobs, most of them continuity
    deliveries of task runs older chats opened themselves (every chat did before 6.6) and
    never came back to. Only the owning chat may run its jobs, so they waited for good."""

    def meta(self, f):
        return {r['key']: r['value'] for r in self.query(f, 'SELECT key,value FROM meta')}

    def caller(self, f, run=None):
        meta = self.meta(f)
        return {'project_id': meta['pm_project_id'], 'store_epoch': meta['pm_store_epoch'],
                'host_session_key': 'codex:someone-else', 'agent_id': 'root', 'task_run_id': run}

    def age(self, f, days):
        shift = days * 86400000
        with authorized(f.db) as conn:
            conn.execute('UPDATE pm_task_runs SET updated_at_ms=updated_at_ms-?, created_at_ms=created_at_ms-?', (shift, shift))
            conn.execute('UPDATE pm_commits SET committed_at_ms=committed_at_ms-?', (shift,))
            conn.commit()

    def child(self, f):
        # The same storage contract the housekeeping child core sets up (memory_v62._housekeeping).
        core = f.core; core.pm65_recovery_internal = True
        core._supported_durable_schema = 8; core._supported_continuity_schema = 3; core._writer_protocol = 2
        core.request = {}; core.deadline = time.monotonic() + 30
        return core

    def close_left(self, f, days=14, run=None):
        from memory_v65_auto_bind import close_idle_manual
        return close_idle_manual(self.child(f), f.module, self.caller(f, run), days)

    def retire(self, f):
        from memory_v65_auto_bind import retire_settled_deliveries
        return retire_settled_deliveries(self.child(f), f.module, self.caller(f))

    def deliveries(self, f, run):
        # Older task_open receipts do not name the run; the delivery payload does.
        return [r for r in self.query(f, "SELECT job_id,state,payload_json,result_json FROM pm_jobs WHERE kind='continuity_delivery'")
                if json.loads(r['payload_json']).get('task_run_id') == run]

    def waiting(self, f, run):
        return [r for r in self.deliveries(f, run) if r['state'] in ('queued', 'retry_wait')]

    def test_a_run_left_for_two_weeks_is_closed_and_its_deliveries_settle(self):
        f = self.fixture(); run = f.identity['task_run_id']
        waiting = self.waiting(f, run); self.assertTrue(waiting)
        self.assertIsNone(self.close_left(f), 'a run used today is not left')
        self.age(f, 13); self.assertIsNone(self.close_left(f), '13 days is not two weeks')
        self.age(f, 2)
        closed = self.close_left(f)
        self.assertEqual(closed['closed_task_run_ids'], [run]); self.assertEqual(closed['retired_jobs'], len(waiting))
        self.assertEqual(self.query(f, 'SELECT status FROM pm_task_runs WHERE task_run_id=?', (run,)), [{'status': 'closed'}])
        self.assertEqual(self.waiting(f, run), [])
        reasons = {json.loads(r['result_json'])['reason'] for r in self.deliveries(f, run)}
        self.assertEqual(reasons, {'idle_task_run_closed'})
        receipt = self.query(f, "SELECT task_run_id,result_json FROM pm_commits WHERE operation_type='maintenance'")
        self.assertEqual(len(receipt), 1); self.assertIsNone(receipt[0]['task_run_id'])
        self.assertEqual(json.loads(receipt[0]['result_json'])['data']['closed_task_run_ids'], [run])
        marks = [k for k in self.meta(f) if k.startswith('pm_idle_closed_')]
        self.assertEqual(len(marks), 1, 'a chat that comes back gets a fresh task, as after an idle shell')
        self.assertIsNone(self.close_left(f))

    def test_the_calling_chat_and_switched_off_close_nothing(self):
        f = self.fixture(); run = f.identity['task_run_id']; self.age(f, 30)
        self.assertIsNone(self.close_left(f, run=run))
        self.assertIsNone(self.close_left(f, days=0))
        self.assertEqual(self.query(f, 'SELECT status FROM pm_task_runs WHERE task_run_id=?', (run,)), [{'status': 'active'}])

    def copy_delivery(self, f, job_id, **payload_changes):
        with authorized(f.db) as conn:
            conn.row_factory = sqlite3.Row
            row = dict(conn.execute('SELECT * FROM pm_jobs WHERE job_id=?', (job_id,)).fetchone())
            payload = json.loads(row['payload_json']); payload.update(payload_changes)
            row.update(job_id=str(uuid.uuid4()), dedupe_key=str(uuid.uuid4()),
                       payload_json=json.dumps(payload, sort_keys=True, separators=(',', ':')))
            conn.execute('INSERT INTO pm_jobs(' + ','.join(row) + ') VALUES (' + ','.join('?' * len(row)) + ')', tuple(row.values()))
            conn.commit()
        return row['job_id']

    def test_only_deliveries_that_could_only_end_obsolete_are_retired(self):
        f = self.fixture(); run = f.identity['task_run_id']
        original = self.waiting(f, run)[0]['job_id']
        closing = self.copy_delivery(f, original, reason='task_close')
        carrying = self.copy_delivery(f, original, continuity_update={'checkpoint': {'summary': 'kept as history'}})
        recorded = self.copy_delivery(f, original)
        with authorized(f.memory / 'runtime/continuity.sqlite') as conn:
            conn.execute('INSERT INTO pm_delivery_inbox(store_epoch,delivery_id,task_run_id,payload_sha256,applied_generation,'
                         'result_json,applied_at_ms) VALUES (?,?,?,?,?,?,?)',
                         (self.meta(f)['pm_store_epoch'], recorded, run, 'x', 0, '{"state":"applied"}', 1))
            conn.commit()
        self.assertIsNone(self.retire(f), 'nothing is settled while the run is active')
        with authorized(f.db) as conn:
            conn.execute("UPDATE pm_task_runs SET status='closed' WHERE task_run_id=?", (run,)); conn.commit()
        done = self.retire(f)
        self.assertEqual(done['job_ids'], [original])
        states = {r['job_id']: r['state'] for r in self.query(f, 'SELECT job_id,state FROM pm_jobs WHERE kind=?', ('continuity_delivery',))}
        self.assertEqual(states, {original: 'obsolete', closing: 'queued', carrying: 'queued', recorded: 'queued'})
        result = json.loads(self.query(f, 'SELECT result_json FROM pm_jobs WHERE job_id=?', (original,))[0]['result_json'])
        self.assertEqual((result['state'], result['reason']), ('obsolete', 'task_run_not_active'))
        self.assertIsNone(self.retire(f))

    def test_housekeeping_after_a_save_closes_left_runs(self):
        f = self.fixture(); left = f.identity['task_run_id']
        self.age(f, 20)
        _, foundation = self.foundation(f)
        request = dict(self.caller(f, run=str(uuid.uuid4())), context_generation=0)
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_HOUSEKEEPING': '1', 'PROJECT_MEMORY_HOOK_PROCESS': ''}):
            foundation._housekeeping('commit_memory', request, {'ok': True, 'commit_state': 'committed', 'durable_committed': True})
        self.assertEqual(self.query(f, 'SELECT status FROM pm_task_runs WHERE task_run_id=?', (left,)), [{'status': 'closed'}])
        self.assertEqual(self.waiting(f, left), [])


class LeftRunWithRequestTests(completion_cases.CompletionTests):
    """F42: a run bound to a request is never closed for being left (its request may be unfinished)."""
    for _name in [n for n in vars(completion_cases.CompletionTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name
    age = LeftTaskRunTests.age; meta = LeftTaskRunTests.meta; caller = LeftTaskRunTests.caller
    child = LeftTaskRunTests.child; close_left = LeftTaskRunTests.close_left

    def test_a_run_with_a_request_is_never_closed(self):
        f, _ = self.completion_fixture('local-direct')
        run = f.identity['task_run_id']; self.age(f, 60)
        self.assertIsNone(self.close_left(f))
        self.assertEqual(self.query(f, 'SELECT status FROM pm_task_runs WHERE task_run_id=?', (run,)), [{'status': 'active'}])


import asyncio
from types import SimpleNamespace as NS
from test_native_confirmation_wait import NativeWaitTests


class LateDeadlineIsReportedHonestlyTests(NativeWaitTests):
    """W7 (found on Linux): prepare_context whose deadline ran out late in its work
    returned "not committed" although its context row had been saved. 6.6.6 already reports
    what was saved; these deterministic cases keep it so (fault at the exact boundaries)."""
    for _name in [n for n in vars(NativeWaitTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def prepare_with_fault(self, point):
        f = self.fresh_captured('local-direct')
        module = f.module.load_module('test_w7_wait', 'memory_v621_mcp_input.py')
        before = len(self.query(f, 'SELECT * FROM pm_contexts'))
        def exhaust(name, core, details):
            if name == point:
                core.deadline = time.monotonic() - 1     # the request deadline runs out right here
        async def form(message, schema, related_request_id):
            return NS(action='accept', content={'current': True})
        ctx = NS(session=NS(client_params=NS(capabilities=NS(elicitation={})), elicit_form=form),
                 request_id='synthetic-w7-request', meta={'x-codex-turn-metadata': {
                     'thread_id': 'native-test-chat', 'turn_id': 'synthetic-w7-turn'}})
        async def invoke():
            f.core.recovery_input_attestor = module.registration(ctx, asyncio.get_running_loop())
            f.core.fault_hook = exhaust
            try:
                return await asyncio.to_thread(f.core.execute, 'prepare_context', self.prepare_request(f, deadline_ms=30000))
            finally:
                f.core.fault_hook = None
        result = asyncio.run(invoke())
        added = len(self.query(f, 'SELECT * FROM pm_contexts')) - before
        return result, added

    def test_deadline_after_the_context_is_saved_reports_it_saved(self):
        for point in ('m2_context_committed',):
            with self.subTest(point=point):
                result, added = self.prepare_with_fault(point)
                self.assertEqual(added, 1, result)
                self.assertEqual(result.get('commit_state'), 'committed', result)
                self.assertIs(result.get('durable_committed'), True, result)

    def test_deadline_before_the_context_is_saved_reports_nothing_saved(self):
        for point in ('m2_context_budget_prepared', 'm2_context_registered'):
            with self.subTest(point=point):
                result, added = self.prepare_with_fault(point)
                self.assertFalse(result['ok'], result)
                self.assertEqual(added, 0, result)
                self.assertNotEqual(result.get('commit_state'), 'committed', result)
                self.assertIsNot(result.get('durable_committed'), True, result)


class SlowMachineHousekeepingTests(M1Fixture):
    """F43 (seen on a Windows VM): a save's INDEX and continuity jobs waited 2-4 minutes for the
    next call, because the save left them no time and housekeeping's one second was too short."""

    def test_the_budget_follows_the_measured_call(self):
        from memory_v62 import housekeeping_budget_ms
        self.assertEqual(housekeeping_budget_ms(1000, 250), 1000, 'a fast machine keeps the configured second')
        self.assertEqual(housekeeping_budget_ms(1000, 2600), 2600)
        self.assertEqual(housekeeping_budget_ms(1000, 9000), 4000, 'never more than 4 s')
        self.assertEqual(housekeeping_budget_ms(5000, 9000), 5000, 'a larger configured value stands')
        self.assertEqual(housekeeping_budget_ms(1000, None), 1000)

    def test_the_call_time_is_measured_and_used(self):
        f = self.fixture(); _, foundation = self.foundation(f)
        seen = []
        original = type(f.core).execute
        def spy(core, operation, request, *a, **k):
            if operation == 'jobs_run':
                seen.append(request['deadline_ms'])
            return original(core, operation, request, *a, **k)
        out = self.api(f, 'discover'); self.assertTrue(out['ok'], out)
        self.assertIsInstance(foundation._call_elapsed_ms if hasattr(foundation, '_call_elapsed_ms') else 0, int)
        meta = {r['key']: r['value'] for r in self.query(f, 'SELECT key,value FROM meta')}
        request = {'project_id': meta['pm_project_id'], 'store_epoch': meta['pm_store_epoch'], 'host_session_key': 'test:chat-A',
                   'agent_id': 'root', 'task_run_id': f.identity['task_run_id'], 'context_generation': 0}
        with authorized(f.db) as conn:   # make the task's own delivery a job of this task's receipt
            conn.execute("UPDATE pm_commits SET task_run_id=? WHERE operation_type='task_open'", (f.identity['task_run_id'],)); conn.commit()
        foundation._call_elapsed_ms = 2600
        with mock.patch.object(type(f.core), 'execute', spy), \
             mock.patch.dict(os.environ, {'PROJECT_MEMORY_HOUSEKEEPING': '1', 'PROJECT_MEMORY_HOOK_PROCESS': ''}):
            foundation._housekeeping('commit_memory', request, {'ok': True, 'commit_state': 'committed', 'durable_committed': True})
        self.assertTrue(seen, 'the task\'s due delivery ran in housekeeping')
        self.assertGreater(seen[0], 1500, seen)


class CloseLeftRequestTests(completion_cases.CompletionTests):
    """F25 (seen on a Windows VM): only the chat that started a request can complete or cancel
    it, so a request whose chat never came back stayed "active" in history for good."""
    for _name in [n for n in vars(completion_cases.CompletionTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name
    age = LeftTaskRunTests.age; meta = LeftTaskRunTests.meta

    def second_chat(self, f, chat='portable:bootstrap-B'):
        """Another chat on the same project, set up as any chat saves: its own task, the
        person's current message captured, and a prepared context (its own request)."""
        if getattr(f, 'f25_chat', None):
            return f.f25_chat
        from test_v620_m2_bootstrap import BootstrapTests
        f.f25_owner = {'identity': dict(f.identity), 'identity2': dict(f.identity2), 'request': f.active_request_id}
        f.identity2['host_session_key'] = chat
        nr = f.core.execute('request_notice', self.notice(f)); self.assertTrue(nr['ok'], nr)
        q = BootstrapTests.open_request(self, f, task_id='TASK-B',
                                        identity_binding={'mode': 'portable_explicit', 'host': 'portable', 'source_ref': 'caller:' + chat})
        q['scope'] = dict(q['scope'], task_id='TASK-B')
        opened = f.core.execute('task_open', q); self.assertTrue(opened['ok'], opened)
        f.identity.update(task_run_id=opened['data']['task_run_id'], context_generation=opened['data']['context_generation'])
        bound = f.core.execute('notice_bind', {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
            **f.identity2, 'event_id': nr['data']['event_id'], 'expected_envelope_sha256': nr['data']['envelope_sha256'],
            'task_run_id': f.identity['task_run_id'], 'confirmed': True})
        self.assertTrue(bound['ok'], bound)
        cap = capture_cases.CaptureTests()
        body = cap.body(f, workflow='close-left-request')
        body['objective'] = 'Close the request the earlier chat left open.'
        body['scope'] = dict(body['scope'], task_id='TASK-B')
        capture = cap.capture_request(f, body=body)
        out = f.core.execute('request_capture', capture); self.assertTrue(out['ok'], out)
        f.active_request_id = capture['structured_request']['active_request_id']
        self.adapter(f)
        context = f.core.execute('prepare_context', self.prepare_request(f)); self.assertTrue(context['ok'], context)
        f.f25_chat = {'context_id': context['data']['context_id'], 'ref': self.current(f)['ref']}
        return f.f25_chat

    def close(self, f, rid=None, owner=False, **value):
        meta = self.meta(f)
        if owner:
            # The owning chat itself (its saved identity and task).
            identity, identity2 = f.f25_owner['identity'], f.f25_owner['identity2']
            extra = {'task_run_id': identity['task_run_id'], 'context_generation': identity['context_generation']}
        else:
            chat = self.second_chat(f); identity2 = f.identity2
            extra = {'task_run_id': f.identity['task_run_id'], 'context_generation': f.identity['context_generation'],
                     'active_request_ref': chat['ref'], 'context_id': chat['context_id']}
        return f.core.execute('maintenance', {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
            **identity2, **extra, 'action': 'close_abandoned_request', 'confirmed': True,
            'value': {'request_id': rid or f.f25_owner['request'], **value}})

    def label(self, f, rid):
        # What history (past_requests) shows for the request's current saved version.
        from memory_v62_search import _completion_label
        with contextlib.closing(sqlite3.connect('file:' + str(f.db) + '?mode=ro', uri=True)) as conn:
            version = conn.execute("SELECT current_version FROM pm_records WHERE kind='task' AND record_id=?", (rid,)).fetchone()[0]
            payload = json.loads(conn.execute("SELECT payload_json FROM pm_versions WHERE kind='task' AND record_id=? AND version=?",
                                              (rid, version)).fetchone()[0])
            return _completion_label(conn, rid, payload), version

    def test_a_left_request_can_be_closed_by_a_later_chat_without_rewriting_it(self):
        f, _ = self.completion_fixture('local-direct'); rid = f.active_request_id; self.second_chat(f)
        before = self.query(f, "SELECT * FROM pm_versions WHERE kind='task' AND record_id=?", (rid,))
        early = self.close(f)
        self.assertFalse(early['ok'], early); self.assertEqual(early['error']['code'], 'REQUEST_IN_USE')
        self.assertEqual(self.label(f, rid)[0], {})
        self.age(f, 25)
        out = self.close(f, reason='Left after the VM test; work finished in another chat.')
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['closed_request_id'], rid); self.assertFalse(out['data']['request_record_changed'])
        label, version = self.label(f, rid)
        self.assertEqual(label['lifecycle'], 'closed'); self.assertEqual(label['closed_by_receipt'], out['receipt_id'])
        self.assertEqual(label['closed_reason'], 'Left after the VM test; work finished in another chat.')
        self.assertEqual(self.query(f, "SELECT * FROM pm_versions WHERE kind='task' AND record_id=?", (rid,)), before)
        again = self.close(f)
        self.assertFalse(again['ok']); self.assertEqual(again['error']['code'], 'STALE_REQUEST')

    def test_the_owning_chat_cancels_its_own_request_instead(self):
        f, _ = self.completion_fixture('local-direct'); self.second_chat(f); self.age(f, 25)
        out = self.close(f, owner=True)
        self.assertFalse(out['ok'], out)
        self.assertIn(out['error']['code'], {'OWNER_MISMATCH', 'REQUEST_BINDING_REQUIRED', 'VALIDATION_ERROR'}, out)
        self.assertEqual(self.label(f, f.f25_owner['request'])[0], {})

    def test_without_the_persons_word_or_for_an_unknown_request_nothing_changes(self):
        f, _ = self.completion_fixture('local-direct'); chat = self.second_chat(f); self.age(f, 25)
        unconfirmed = f.core.execute('maintenance', {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
            **f.identity2, 'task_run_id': f.identity['task_run_id'], 'context_generation': f.identity['context_generation'],
            'active_request_ref': chat['ref'], 'context_id': chat['context_id'],
            'action': 'close_abandoned_request', 'value': {'request_id': f.f25_owner['request']}})
        self.assertFalse(unconfirmed['ok'], unconfirmed)
        missing = self.close(f, rid='REQ-' + str(uuid.uuid4()))
        self.assertFalse(missing['ok']); self.assertEqual(missing['error']['code'], 'REQUEST_BINDING_REQUIRED')
        self.assertEqual(self.label(f, f.f25_owner['request'])[0], {})

    def test_a_later_save_of_the_request_shows_it_open_again(self):
        f, _ = self.completion_fixture('local-direct'); rid = f.active_request_id; self.second_chat(f); self.age(f, 25)
        closed = self.close(f); self.assertTrue(closed['ok'], closed)
        f.identity, f.identity2 = dict(f.f25_owner['identity']), dict(f.f25_owner['identity2'])   # the owning chat comes back
        cap = capture_cases.CaptureTests(); cap.observe(f)
        body = cap.body(f, rid=rid); body['objective'] = body['objective'] + ' (picked up again)'
        out = f.core.execute('request_capture', cap.capture_request(f, mode='revise', rid=rid, body=body)); self.assertTrue(out['ok'], out)
        self.assertEqual(self.label(f, rid)[0], {}, 'the closing named an older saved version')


class PlainHealthReportTests(M1Fixture):
    """F21: health said "unknown" next to "verified in use" and "759 waiting" with no word on
    whether that mattered. The report gives a few plain lines and the same facts as fields."""

    def health(self, f, host='codex:chat-1', **extra):
        out = f.core.execute('health_status', {'api_version': 2, 'request_id': str(uuid.uuid4()),
            'project_id': f.identity2['project_id'], 'store_epoch': f.identity2['store_epoch'],
            'host_session_key': host, 'agent_id': 'root', **extra})
        self.assertTrue(out['ok'], out)
        return out['data']['report']

    def test_the_report_has_plain_lines_and_no_chat_content(self):
        f = self.fixture(open_task=False)
        # Hook entries are read from this project and the user's Codex hooks file, so the home folder
        # is isolated: the answer must not depend on the machine running the test (a hosted test run).
        import pathlib
        import tempfile
        with tempfile.TemporaryDirectory() as home, mock.patch.object(pathlib.Path, 'home', return_value=pathlib.Path(home)):
            report = self.health(f)
            self.assertEqual(report['hooks']['state'], 'not_installed')
            self.assertIn('Project Memory Setup', report['hooks']['line'])
            command = 'python3 /opt/project-memory/hook.py --host codex'
            (pathlib.Path(home) / '.codex').mkdir()
            (pathlib.Path(home) / '.codex' / 'hooks.json').write_text(json.dumps({'hooks': {
                event: [{'hooks': [{'type': 'command', 'command': command, 'timeout': 20}]}]
                for event in ('UserPromptSubmit', 'PostToolUse', 'Stop')}}))
            report = self.health(f)
        self.assertEqual(report['hooks']['state'], 'not_seen_yet')
        self.assertTrue(report['lines'][0].startswith('Hooks:'))
        self.assertIn('Background jobs:', ' '.join(report['lines']))
        self.assertIn(report['search']['loaded'], (True, False, None))
        self.assertEqual(report['lines'][-1], report['privacy'])
        self.assertFalse(report['jobs']['blocks_saving'])
        self.assertLess(len(json.dumps(report)), 3000)

    def test_hooks_that_stand_down_say_so_with_the_fix(self):
        f = self.fixture(open_task=False)
        (f.memory / 'runtime/hook-dispatcher.json').write_text(json.dumps(
            {'host': 'codex', 'event': 'UserPromptSubmit', 'at': time.time(), 'outcome': 'deferred', 'reason': 'local_hook'}))
        report = self.health(f)
        self.assertEqual(report['hooks']['state'], 'not_running')
        self.assertIn('not running', report['lines'][0]); self.assertIn('Project Memory Setup', report['lines'][0])

    def test_cowork_says_no_hooks_is_normal(self):
        f = self.fixture(open_task=False)
        report = self.health(f, host='cowork:chat-9')
        self.assertEqual(report['hooks']['state'], 'none_expected')
        self.assertIn('normal', report['hooks']['line'])

    def test_waiting_jobs_are_counted_by_whose_they_are(self):
        f = self.fixture(); run = f.identity['task_run_id']
        from memory_v65_health_report import jobs_part
        with contextlib.closing(sqlite3.connect('file:' + str(f.db) + '?mode=ro', uri=True)) as conn:
            mine = jobs_part(conn, run)
            other = jobs_part(conn, str(uuid.uuid4()))
        self.assertGreaterEqual(mine['this_chat'], 1)
        self.assertEqual(other['this_chat'], 0); self.assertGreaterEqual(other['open_chats'], 1)
        with authorized(f.db) as conn:
            conn.execute("UPDATE pm_task_runs SET status='closed' WHERE task_run_id=?", (run,)); conn.commit()
        with contextlib.closing(sqlite3.connect('file:' + str(f.db) + '?mode=ro', uri=True)) as conn:
            closed = jobs_part(conn, str(uuid.uuid4()))
        self.assertGreaterEqual(closed['closed_chats'], 1)
        self.assertIn('left by closed chats', closed['line']); self.assertIn('None blocks saving', closed['line'])

    def test_saving_switches_are_read_from_setup_without_content(self):
        from memory_v65_health_report import saving_part
        root = '/projects/example'
        projects = {root: {'hosts': ['codex', 'claude-code', 'cowork'], 'claude_code_grant': {'state': 'active', 'grant_id': 'x'},
                           'cowork_grant': {'state': 'revoked'}}}
        state = saving_part(root, projects)
        self.assertEqual((state['codex'], state['claude_code'], state['cowork']), ('through_hooks', 'on', 'off'))
        self.assertEqual(saving_part('/elsewhere', projects)['codex'], 'unknown')

    def test_one_answer_per_capability(self):
        from memory_v65_mcp_health import harmonize
        data = {'capabilities': {'mcp_connection': {'state': 'unknown'}, 'hook_execution': {'state': 'unavailable', 'reason': 'x'}},
                'report': {'lines': ['Hooks: working (last seen just now).', 'tail']}}
        live = {'capabilities': {'mcp_connection': {'state': 'verified_in_use'}, 'hook_execution': {'state': 'verified_in_use'}},
                'capability_tier': 'Assisted'}
        harmonize(data, live)
        self.assertEqual(data['capabilities']['mcp_connection']['state'], 'verified_in_use')
        self.assertEqual(data['capabilities']['hook_execution']['state'], 'unavailable', 'a stored failure stays')
        self.assertEqual(data['capability_tier'], 'Assisted')
        self.assertEqual(data['report']['lines'][0], 'Memory connection: working (this answer came through it).')
