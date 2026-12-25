# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.4: the smart budget. Disposable stores, synthetic provider only.

The AI had to guess how much room to ask for when it read memory: when a project's must-haves
(the always-applies rules and the current request) grew past the budget it sent, the read was
refused (CONTEXT_INCOMPLETE) and had to be sent again with a larger budget (6.7.2, 6.7.3; a real
chat sent 16,000 bytes for a 67,305-byte context). From 6.7.4 the must-haves always
come, past the budget sent, up to a ceiling (262,144 bytes for prepare_context and resume_task; the
65,536-byte maximum for a search or a status), and data.budget_note says so and which budget to send
next time. Optional extras only use room within the budget sent. A search whose rules do not fit
its budget in full lists them as the 6.7.1 index instead of refusing. Past the ceiling the refusal
still names a budget that fits, and guarded reads during an open recovery keep the recovery
allowance's own limits.
"""
import json
import sys
from types import SimpleNamespace
import unittest
import uuid

from test_v620_m1 import M1Fixture, SCRIPTS
from test_v620_m2_context_semantic import ContextSemanticTests
import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_capture as capture_cases
import test_v620_m2_source_commit as source_cases
import test_v650_recovery_guard as guard_cases
import test_v671_search_rule_index as index_cases
import test_v673_capture_guidance as guidance_cases

sys.path.insert(0, str(SCRIPTS))
import memory_v62_requests as requests_module          # noqa: E402
from memory_v65_response_accounting import _granted     # noqa: E402
from memory_v62 import VERSION, MILESTONE               # noqa: E402


def size(result):
    return len(json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode())


def assert_note(case, out, operation, asked):
    note = out['data']['budget_note']
    ceiling = requests_module.SMART_BUDGET_CEILING[operation]
    case.assertIs(note['past_requested_budget'], True)
    case.assertEqual(note['requested_max_bytes'], asked)
    case.assertEqual(note['ceiling_bytes'], ceiling)
    case.assertTrue(asked < note['granted_max_bytes'] <= ceiling, note)
    case.assertLessEqual(size(out), note['granted_max_bytes'], 'the reply fits the room it was given')
    step = requests_module.SMART_BUDGET_STEP[operation]
    case.assertEqual(note['suggested_max_bytes'] % step, 0)
    case.assertGreaterEqual(note['suggested_max_bytes'], note['granted_max_bytes'])
    case.assertIn(f"{note['granted_max_bytes']:,}", note['message'])
    case.assertIn(f"{asked:,}", note['message'])
    case.assertIn(f"{note['suggested_max_bytes']:,}", note['message'])
    case.assertNotIn('—', note['message'])
    return note


class SmartBudgetHelperTests(unittest.TestCase):
    def control(self, operation, **core):
        return SimpleNamespace(f=SimpleNamespace(operation=operation), c=SimpleNamespace(**core))

    def test_only_reads_outside_a_guarded_recovery_may_go_past_their_budget(self):
        for operation in ('prepare_context', 'resume_task', 'search_memory', 'request_status'):
            self.assertTrue(requests_module.smart_budget_allowed(self.control(operation)))
            self.assertFalse(requests_module.smart_budget_allowed(self.control(operation, pm65_recovery_internal=True)))
            self.assertFalse(requests_module.smart_budget_allowed(self.control(operation, pm65_recovery_preview=object())))
            self.assertFalse(requests_module.smart_budget_allowed(self.control(operation, pm65_hook_card={})))
        for operation in ('commit_memory', 'request_capture', 'expand_records', 'discover'):
            self.assertFalse(requests_module.smart_budget_allowed(self.control(operation)))

    def test_a_note_at_the_ceiling_is_never_shorter_than_a_real_one(self):
        # The engine measures with the note at the ceiling, then writes the real one.
        for operation, ceiling in requests_module.SMART_BUDGET_CEILING.items():
            longest = len(json.dumps(requests_module.smart_budget_note(operation, 2048, ceiling, 2048)))
            for granted in (2049, 9999, 10000, 65535, 65536, ceiling):
                if granted <= ceiling:
                    note = requests_module.smart_budget_note(operation, 2048, granted, 2048)
                    self.assertLessEqual(len(json.dumps(note)), longest, (operation, granted))
                    self.assertLessEqual(note['suggested_max_bytes'], ceiling)

    def test_suggested_budgets_round_up(self):
        note = requests_module.smart_budget_note('prepare_context', 16000, 67305)
        self.assertEqual(note['suggested_max_bytes'], 81920)
        self.assertNotIn('requested_max_tokens', note)
        self.assertEqual(requests_module.smart_budget_note('search_memory', 16000, 17409)['suggested_max_bytes'], 18432)
        self.assertEqual(requests_module.smart_budget_note('request_status', 2048, 70000 - 4464)['suggested_max_bytes'], 65536)

    def test_the_final_boundary_takes_only_a_noted_grant(self):
        self.assertEqual(_granted(SimpleNamespace(smart_budget={'granted_max_bytes': 67305})), 67305)
        # 7.5.0: a catch-up size the watcher raised can reach 393,216 bytes (memory_v75_watch_limits); never past it.
        self.assertEqual(_granted(SimpleNamespace(smart_budget={'granted_max_bytes': 393216})), 393216)
        for bad in (None, {}, {'granted_max_bytes': '67305'}, {'granted_max_bytes': 393217},
                    {'granted_max_bytes': 1024}, {'granted_max_bytes': True}, ['granted_max_bytes']):
            self.assertEqual(_granted(SimpleNamespace(smart_budget=bad)), 0, bad)
        self.assertEqual(_granted(None), 0)

    def test_the_milestone_names_the_real_version(self):
        self.assertEqual(MILESTONE, f'Project Memory {VERSION} engine')


class PrepareSmartBudgetTests(M1Fixture):
    for _name, _fn in vars(ContextSemanticTests).items():
        if callable(_fn) and not _name.startswith('test_'): locals()[_name] = _fn
    for _name in [n for n in dir(M1Fixture) if n.startswith('test')]:   # only this file's tests run here
        locals()[_name] = None

    def contexts(self, f):
        return [{k: row[k] for k in ('context_id', 'required_complete')} for row in self.query(f, 'SELECT * FROM pm_contexts')]

    def test_must_haves_past_the_budget_come_in_full_and_say_so(self):
        f = source_cases.SourceCommitTests.ready(self, 'local-direct')
        out = f.core.execute('prepare_context', self.prepare_request(f, query='Weekly', budget={'max_bytes': 2048}))
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['status'], 'context_prepared')
        data = out['data']
        note = assert_note(self, out, 'prepare_context', 2048)
        self.assertIn('optional search results only use room within the budget', note['message'])
        self.assertTrue(data['required_complete']); self.assertTrue(data['mutation_ready'])
        self.assertEqual(data['relevant'], [], 'optional extras only use room within the budget sent')
        usage = data['budget_usage']
        self.assertEqual(usage['max_bytes'], 2048, 'the budget sent is still reported as sent')
        self.assertIs(usage['past_requested_budget'], True)
        self.assertEqual(usage['granted_max_bytes'], note['granted_max_bytes'])
        self.assertEqual(usage['response_bytes_upper_bound'], note['granted_max_bytes'])
        self.assertIn({'context_id': data['context_id'], 'required_complete': 1}, self.contexts(f))
        # Following the note: the suggested budget holds it without going past.
        again = f.core.execute('prepare_context', self.prepare_request(
            f, query='Weekly', budget={'max_bytes': note['suggested_max_bytes']}))
        self.assertTrue(again['ok'], again)
        self.assertNotIn('budget_note', again['data'])
        self.assertNotIn('past_requested_budget', again['data']['budget_usage'])

    def test_a_token_budget_is_named_in_the_note(self):
        f = source_cases.SourceCommitTests.ready(self, 'local-direct')
        out = f.core.execute('prepare_context', self.prepare_request(
            f, query='Weekly', budget={'max_bytes': 4096, 'max_tokens': 2048}))
        self.assertTrue(out['ok'], out)
        note = assert_note(self, out, 'prepare_context', 2048)
        self.assertEqual(note['requested_max_tokens'], 2048)
        self.assertEqual(out['data']['budget_usage']['max_bytes'], 4096)
        self.assertEqual(out['data']['budget_usage']['max_tokens'], 2048)

    def test_a_budget_that_holds_everything_is_unchanged(self):
        f = source_cases.SourceCommitTests.ready(self, 'local-direct')
        out = f.core.execute('prepare_context', self.prepare_request(f, query='Weekly', budget={'max_bytes': 131072}))
        self.assertTrue(out['ok'], out)
        self.assertNotIn('budget_note', out['data'])
        self.assertLessEqual(size(out), 131072)

    def test_resume_task_past_its_budget_comes_in_full_and_says_so(self):
        f = source_cases.SourceCommitTests.ready(self, 'local-direct')
        out = f.core.execute('resume_task', self.resume_request(f, budget={'max_bytes': 2048}))
        self.assertNotEqual((out.get('error') or {}).get('code'), 'CONTEXT_INCOMPLETE', out)
        self.assertTrue(out['data']['requests'], out)
        note = assert_note(self, out, 'resume_task', 2048)
        # Room for a native connector's own short notes (an MCP server marks this read deferred_unverified).
        self.assertGreaterEqual(note['granted_max_bytes'] - size(out), 1024)


class SmartBudgetCeilingTests(index_cases.SearchRuleIndexTests):
    for _name in [n for n in dir(index_cases.SearchRuleIndexTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def seeded_big(self, chunk=30, body_chars=1900):
        """More always-included rules than the 262,144-byte ceiling: saved in chunks until the
        seeding read (at most 262,144 bytes before migration) can no longer hold them all."""
        f = self.fixture('local-direct', migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        f.core.approval_attestor = lambda mutation, actor: {
            'approved': True, 'actor': 'synthetic fixture human', 'source_ref': 'fixture:explicit-seed'}
        f.rules = 0
        while True:
            c = f.core.execute('prepare_context', f.req(query='Seed governed knowledge', budget={'max_bytes': 262144}))
            if not c['ok']:
                self.assertEqual(c['error']['code'], 'CONTEXT_INCOMPLETE', c)
                break
            muts = [{'action': 'create', 'kind': 'constraint' if n % 2 else 'decision', 'id': f'RULE-{n:03d}',
                     'expected_version': 0, 'status': 'accepted',
                     'content': {'summary': f'Rule {n} about ledger column {n}: keep the weekly figures exact',
                                 'body': (f'Approved wording for ledger column {n}, kept word for word. ' * 60)[:body_chars]}}
                    for n in range(f.rules, f.rules + chunk)]
            saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()),
                                                          context_id=c['data']['context_id'], mutations=muts))
            self.assertTrue(saved['ok'], saved)
            f.rules += chunk
            self.assertLess(f.rules, 400)
        migrated = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(migrated['ok'], migrated)
        f.identity2['host_session_key'] = 'portable:bootstrap-A'
        bootstrap_cases.BootstrapTests().opened(f)
        capture = capture_cases.CaptureTests(); capture.observe(f)
        q = capture.capture_request(f); out = f.core.execute('request_capture', q)
        self.assertTrue(out['ok'], out)
        f.active_request_id = q['structured_request']['active_request_id']
        self.adapter(f)
        return f

    def test_past_the_ceiling_the_refusal_still_names_a_budget_that_fits(self):
        f = self.seeded_big()
        before = self.query(f, 'SELECT * FROM pm_contexts')
        out = f.core.execute('prepare_context', self.prepare_request(f, budget={'max_bytes': 131072}))
        self.assertFalse(out['ok'], out)
        error = out['error']
        self.assertEqual(error['code'], 'CONTEXT_INCOMPLETE')
        self.assertIn('Retry with the budget in retry_with.', error['message'])
        self.assertGreater(error['details']['minimum_required_bytes'], 262144)
        fits = error['details']['retry_with']['budget']['max_bytes']
        self.assertTrue(262144 < fits <= 1048576 and fits % 16384 == 0, error['details'])
        self.assertNotIn('budget_note', out['data'])
        self.assertEqual(before, self.query(f, 'SELECT * FROM pm_contexts'), 'no context is registered')
        again = f.core.execute('prepare_context', self.prepare_request(f, budget={'max_bytes': fits}))
        self.assertTrue(again['ok'], again)
        self.assertNotIn('budget_note', again['data'])
        self.assertEqual(len(again['data']['required']), f.rules)


class SearchSmartBudgetTests(index_cases.SearchRuleIndexTests):
    for _name in [n for n in dir(index_cases.SearchRuleIndexTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def test_rules_too_big_for_the_budget_come_as_an_index_within_it(self):
        f = self.seeded_rules(rules=26)   # about 60 KB of rules: more than a 16,000-byte search
        result = self.search(f, budget={'max_bytes': 16000})
        self.assertTrue(result['ok'], result.get('error'))
        data = result['data']
        view = data['required_view']
        # 7.7.1: they come in full past the budget sent (7.7.0 listed them as lines within it), with results.
        self.assertEqual((view['mode'], view['in_full']), ('full', 26))
        self.assertIn('Every decision and rule', view['about'])
        self.assertEqual(sorted(self.ids(data)), [f'RULE-{n:03d}' for n in range(26)], 'no rule is left out')
        note = data['budget_note']
        self.assertEqual((note['requested_max_bytes'], note['ceiling_bytes']), (16000, 139264))
        self.assertLessEqual(self.size(result), note['granted_max_bytes'])
        self.assertIn('came in full', note['message'])
        self.assertTrue(data['relevant'], 'results keep their room')

    def test_with_no_budget_sent_the_rules_come_in_full_with_the_default_room_for_results(self):
        # 8.0.0: a search that sends no budget gets the rules in full plus the default room for every result tier;
        # nothing went past a budget, so there is no note.
        f = self.seeded_rules(rules=26)
        result = self.search(f)
        self.assertTrue(result['ok'], result.get('error'))
        data = result['data']
        self.assertEqual((data['required_view']['mode'], data['required_view']['in_full']), ('full', 26))
        self.assertNotIn('budget_note', data)
        choice = data['search_budget']
        self.assertEqual((choice['basis'], choice['room_for_results']), ('window_unknown', 22528))
        self.assertGreater(choice['max_bytes'], 60000)
        self.assertLessEqual(self.size(result), choice['max_bytes'])
        self.assertTrue(data['relevant'], 'results keep their room')

    def test_when_even_the_ids_do_not_fit_they_come_past_the_budget(self):
        f = self.seeded_rules(rules=60)
        result = self.search(f, budget={'max_bytes': 4096})
        self.assertTrue(result['ok'], result.get('error'))
        data = result['data']
        view = data['required_view']
        # 7.7.1: about 139 KB of rules, more than a search carries in full: the list with summaries (never IDs
        # alone), past a small budget, up to 65,536 bytes, with room for the results.
        self.assertEqual(view['mode'], 'index')
        self.assertGreaterEqual(view['summary_chars'], 60)
        self.assertEqual(sorted(self.ids(data)), [f'RULE-{n:03d}' for n in range(60)], 'no rule is left out')
        self.assertTrue(data['relevant'])
        note = data['budget_note']
        self.assertEqual((note['requested_max_bytes'], note['granted_max_bytes']), (4096, 65536))
        self.assertLessEqual(size(result), 65536)

    def test_a_search_that_fits_stays_within_its_budget(self):
        f = self.seeded_rules(rules=8)
        data = self.search(f, budget={'max_bytes': 65536})['data']
        self.assertEqual(data['required_view']['mode'], 'full')   # 7.7.1: in full again
        self.assertNotIn('budget_note', data)


class StatusSmartBudgetTests(guidance_cases.CaptureGuidanceTests):
    for _name in [n for n in dir(guidance_cases.CaptureGuidanceTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def test_a_status_past_its_budget_comes_in_full_and_says_so(self):
        f = self.fixture('local-direct')
        self.open_request(f)
        out = f.core.execute('request_status', self.req(f, budget={'max_bytes': 2048}))
        self.assertEqual(out['error']['code'], 'REQUEST_CAPTURE_PENDING', out)   # the follow-up still waits
        self.assertTrue(out['data']['pending_event_ids'])
        self.assertIn('request', out['data']['requests'][0], 'the request comes with its body')
        note = assert_note(self, out, 'request_status', 2048)
        self.assertIn('active_request_id', note['message'])


class GuardedRecoveryBudgetTests(guard_cases.RecoveryReadGuardTests):
    for _name in [n for n in dir(guard_cases.RecoveryReadGuardTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def test_a_guarded_recovery_read_keeps_the_recovery_limits(self):
        f = self.fresh()
        before = self.query(f, 'SELECT * FROM pm_contexts')
        result = self.prepare(f, budget={'max_bytes': 8192})
        self.assertFalse(result['ok'], result)
        self.assertEqual(result['error']['code'], 'CONTEXT_INCOMPLETE')
        self.assertNotIn('budget_note', result['data'])
        self.assertEqual(before, self.query(f, 'SELECT * FROM pm_contexts'))
        result = self.prepare(f)
        self.assertTrue(result['ok'], result)
        self.assertNotIn('budget_note', result['data'])


del ContextSemanticTests, M1Fixture

if __name__ == '__main__':
    unittest.main()
