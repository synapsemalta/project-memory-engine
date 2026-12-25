# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0: the catch-up size is the person's setting (continuity.catch_up_max_bytes, 65,536-262,144).

prepare_context gives its must-haves room past the budget sent up to the catch-up size (6.7.4's
smart budget, whose ceiling was fixed at 262,144 bytes). A lower setting makes a larger set of
must-haves fall back to the refusal that names a budget that fits; an explicit budget still works.
discover reports the sizes in force. On Linux there is no Setup, so config.yaml carries the value
(on a Mac or Windows PC the control panel's settings.json does; test_v700_settings covers that).
"""
import uuid

import test_v674_smart_budget as smart_cases
import test_v620_m2_bootstrap as bootstrap_cases
import test_v620_m2_capture as capture_cases


class CatchUpSizeTests(smart_cases.SmartBudgetCeilingTests):
    for _name in [n for n in dir(smart_cases.SmartBudgetCeilingTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def seeded_rules(self, count=60, body_chars=1900):
        """About 120 KB of always-included rules: more than 65,536 bytes, well under 262,144."""
        f = self.fixture('local-direct', migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        f.core.approval_attestor = lambda mutation, actor: {
            'approved': True, 'actor': 'synthetic fixture human', 'source_ref': 'fixture:explicit-seed'}
        for start in range(0, count, 30):
            c = f.core.execute('prepare_context', f.req(query='Seed governed knowledge', budget={'max_bytes': 262144}))
            self.assertTrue(c['ok'], c)
            muts = [{'action': 'create', 'kind': 'constraint' if n % 2 else 'decision', 'id': f'RULE-{n:03d}',
                     'expected_version': 0, 'status': 'accepted',
                     'content': {'summary': f'Rule {n} about ledger column {n}: keep the weekly figures exact',
                                 'body': (f'Approved wording for ledger column {n}, kept word for word. ' * 60)[:body_chars]}}
                    for n in range(start, start + 30)]
            saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()),
                                                          context_id=c['data']['context_id'], mutations=muts))
            self.assertTrue(saved['ok'], saved)
        f.rules = count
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

    def set_catch_up(self, f, value):
        path = f.memory / 'config.yaml'
        text = path.read_text(encoding='utf-8')
        if 'continuity:' in text:
            text = text.replace('continuity:\n', 'continuity:\n  catch_up_max_bytes: ' + str(value) + '\n', 1)
        else:
            text = text.rstrip('\n') + '\ncontinuity:\n  catch_up_max_bytes: ' + str(value) + '\n'
        path.write_text(text, encoding='utf-8')

    def test_the_must_haves_come_up_to_the_catch_up_size(self):
        f = self.seeded_rules()
        found = f.core.execute('discover', {'api_version': 2, 'request_id': str(uuid.uuid4())})
        self.assertEqual(found['data']['budgets'], {'prepare_context_suggested_bytes': 131072,
                                                    'catch_up_max_bytes': 262144, 'search_must_haves_max_bytes': 65536})
        # 'none' where Setup does not run (Linux); 'not_set' where it does but has no entry for this disposable project
        # (a Mac or Windows PC with Setup installed: 7.2.1 Mac checks). config.yaml decides either way.
        self.assertIn(found['data']['person_settings'], ('none', 'not_set'), 'config.yaml decides')
        out = f.core.execute('prepare_context', self.prepare_request(f, budget={'max_bytes': 2048}))
        self.assertTrue(out['ok'], out)
        note = out['data']['budget_note']
        self.assertEqual(note['ceiling_bytes'], 262144)
        self.assertTrue(65536 < note['granted_max_bytes'] <= 262144, note)
        self.assertEqual(len(out['data']['required']), f.rules)

    def test_a_lower_catch_up_size_falls_back_to_the_refusal_that_names_a_budget(self):
        f = self.seeded_rules()
        self.set_catch_up(f, 65536)
        found = f.core.execute('discover', {'api_version': 2, 'request_id': str(uuid.uuid4())})
        self.assertEqual(found['data']['budgets']['catch_up_max_bytes'], 65536)
        before = self.query(f, 'SELECT * FROM pm_contexts')
        out = f.core.execute('prepare_context', self.prepare_request(f, budget={'max_bytes': 2048}))
        self.assertFalse(out['ok'], out)
        self.assertEqual(out['error']['code'], 'CONTEXT_INCOMPLETE')
        self.assertNotIn('budget_note', out['data'])
        fits = out['error']['details']['retry_with']['budget']['max_bytes']
        self.assertTrue(65536 < fits <= 1048576, out['error']['details'])
        self.assertEqual(before, self.query(f, 'SELECT * FROM pm_contexts'), 'no context is registered')
        again = f.core.execute('prepare_context', self.prepare_request(f, budget={'max_bytes': fits}))
        self.assertTrue(again['ok'], again)
        self.assertEqual(len(again['data']['required']), f.rules)

    def test_a_catch_up_size_out_of_range_keeps_the_ceiling(self):
        f = self.seeded_rules()
        self.set_catch_up(f, 999999)
        found = f.core.execute('discover', {'api_version': 2, 'request_id': str(uuid.uuid4())})
        self.assertEqual(found['data']['budgets']['catch_up_max_bytes'], 262144)
        out = f.core.execute('prepare_context', self.prepare_request(f, budget={'max_bytes': 2048}))
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['budget_note']['ceiling_bytes'], 262144)


if __name__ == '__main__':
    import unittest
    unittest.main()
